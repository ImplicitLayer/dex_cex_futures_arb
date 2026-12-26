"""One pass: futures tickers -> DEX price -> spread -> a message for every new opportunity."""

from __future__ import annotations

import asyncio
import dataclasses
import logging
import re
import time
from collections import Counter
from collections.abc import Awaitable, Callable

import aiohttp

from aggregators.dexscreener import DexScreener
from core.config import Settings
from core.strategy import check
from exchanges.base import Exchange, ExchangeError
from core.tracker import Journal, PriceHistory
from models import DexToken, Signal, Ticker
from constants import EXCHANGE_NAME
from utils.format import close_message, fmt_price, signal_message
from utils.helpers import pct

log = logging.getLogger(__name__)

_MULT_RE = re.compile(r"^(1000000|100000|10000|1000|1M)(.+)$")
_MULT = {"1000000": 1_000_000, "100000": 100_000, "10000": 10_000, "1000": 1000, "1M": 1_000_000}


def split_multiplier(base: str) -> tuple[str, int]:
    """'1000PEPE' → ('PEPE', 1000): such a futures contract costs 1000x the token price."""
    m = _MULT_RE.match(base.upper())
    return (m.group(2), _MULT[m.group(1)]) if m else (base.upper(), 1)


class Scanner:
    def __init__(
        self,
        settings: Settings,
        exchanges: dict[str, Exchange],
        dex: DexScreener,
        notify: Callable[[str], Awaitable[None]],
    ) -> None:
        self.s, self.exchanges, self.dex, self.notify = settings, exchanges, dex, notify
        self._known: dict[str, set[str]] = {}  # exchange -> futures already seen
        self._fresh: set[str] = set()  # futures listed after the bot started
        self.history = PriceHistory(max(settings.origin_window_sec, settings.freeze_window_sec) + 30)
        self.journal = Journal(settings.journal_path, settings.cex_fee_pct)
        self._sent_at: dict[str, float] = {}  # token -> when the last message was sent

    async def _fetch_tickers(self) -> list[Ticker]:
        names = list(self.exchanges)
        results = await asyncio.gather(
            *(self.exchanges[n].get_tickers() for n in names), return_exceptions=True
        )
        tickers: list[Ticker] = []
        for name, res in zip(names, results):
            if isinstance(res, Exception):
                log.warning("%s: tickers unavailable (%s)", name, res)
            else:
                tickers.extend(res)
        if not tickers:
            raise ExchangeError("no exchange returned tickers")
        return tickers

    def _track_new_listings(self, tickers: list[Ticker]) -> None:
        """A new futures contract is one that was not on the exchange in earlier passes (the first pass is the baseline)."""
        current: dict[str, set[str]] = {}
        for t in tickers:
            current.setdefault(t.exchange, set()).add(t.key)
        for exchange, keys in current.items():
            if exchange in self._known:
                self._fresh |= keys - self._known[exchange]
                self._known[exchange] |= keys
            else:
                self._known[exchange] = set(keys)

    def _watched(self, t: Ticker) -> bool:
        return bool(self.s.watch) and (t.base in self.s.watch or split_multiplier(t.base)[0] in self.s.watch)

    def _candidates(self, tickers: list[Ticker]) -> list[Ticker]:
        """New listings plus the top 24h gainers on each exchange (shorts are looked for on pumps)."""
        self._track_new_listings(tickers)
        fresh: list[Ticker] = []
        per_exchange: dict[str, list[Ticker]] = {}
        for t in tickers:
            if t.base in self.s.black_list:
                continue
            # new listings and watched coins skip the gainers ranking and the futures volume minimum
            if t.key in self._fresh or self._watched(t):
                fresh.append(t)
            elif t.volume24 >= self.s.min_cex_volume_usd:
                per_exchange.setdefault(t.exchange, []).append(t)
        picked = fresh
        for items in per_exchange.values():
            items.sort(key=lambda t: t.change24_pct, reverse=True)
            picked.extend(items[: self.s.candidates_limit])
        return picked

    async def _resolve_new(self, candidates: list[Ticker]) -> None:
        budget, seen = self.s.resolve_per_tick, set()
        for t in candidates:
            symbol, _ = split_multiplier(t.base)
            if symbol in seen or self.dex.is_cached(symbol):
                continue
            seen.add(symbol)
            if budget <= 0:
                break
            budget -= 1
            try:
                await self.dex.resolve(symbol)
            except (RuntimeError, aiohttp.ClientConnectionError, TimeoutError) as exc:
                # rate limit or network: pointless to continue now, retry on the next pass
                log.warning("DexScreener %s: %s", symbol, exc)
                break
            except Exception as exc:  # a problem with one ticker must not block the others
                log.warning("DexScreener %s: %s", symbol, exc)

    async def tick(self) -> int:
        """Returns the number of opportunities found."""
        all_tickers = await self._fetch_tickers()
        candidates = self._candidates(all_tickers)
        await self._resolve_new(candidates)

        tokens: dict[str, tuple[DexToken, int]] = {}
        for t in candidates:
            symbol, mult = split_multiplier(t.base)
            token = self.dex.get_cached(symbol)
            if token:
                tokens[t.key] = (token, mult)
        prices = await self.dex.prices(list({tok.address: tok for tok, _ in tokens.values()}.values()))

        signals: list[Signal] = []
        rejected, near = Counter(), []
        reasons: dict[str, str] = {}  # token address -> why it was rejected on this pass
        outcome: dict[str, str] = {}  # futures key -> final result of this pass, for WATCH
        no_cex_floor = dataclasses.replace(self.s, min_cex_volume_usd=0.0)
        for t in candidates:
            found = tokens.get(t.key)
            dex = prices.get(found[0].address) if found else None
            if dex is None:
                why = "token not found on DEX" if found is None else "no DEX price"
                rejected[why] += 1
                outcome[t.key] = why
                continue
            dex = dataclasses.replace(dex, price_usd=dex.price_usd * found[1])
            self.history.add(t.key, dex.price_usd, t.bid)
            is_new = t.key in self._fresh
            sig, reason = check(t, dex, no_cex_floor if is_new or self._watched(t) else self.s)
            if sig and self.s.freeze_window_sec > 0 and self.history.frozen(
                t.key, self.s.freeze_window_sec, self.s.freeze_min_move_pct
            ):
                sig, reason = None, "DEX price frozen"
            outcome[t.key] = reason or f"SIGNAL, net {sig.net_usdt:.2f}$"
            if sig:
                sig.is_new = is_new
                sig.futures_move_pct = self.history.futures_move(t.key, self.s.origin_window_sec)
                signals.append(sig)
            else:
                rejected[reason] += 1
                reasons[found[0].address] = reason
                near.append((pct(t.bid, dex.price_usd), t, reason))

        # Diagnostics: why there are no signals and which coins came closest
        top = sorted(near, key=lambda x: x[0], reverse=True)[:3]
        log.info(
            "candidates %d, signals %d. Rejected: %s. Closest: %s",
            len(candidates), len(signals),
            ", ".join(f"{r} — {n}" for r, n in rejected.most_common()) or "—",
            "; ".join(f"{t.base}/{t.exchange} {sp:+.1f}% ({r})" for sp, t, r in top) or "—",
        )

        self._log_watch(candidates, outcome)
        signals = self._best_per_coin(signals)
        closed_events = self.journal.update(signals, {t.key: t for t in all_tickers}, reasons=reasons)
        now = time.monotonic()
        for sig in signals:
            # one message per opportunity; repeated only if REPEAT_SEC is set
            last = self._sent_at.get(sig.token_address)
            if last is None or sig.token_address in self.journal.last_opened or (
                self.s.repeat_sec > 0 and now - last >= self.s.repeat_sec
            ):
                self._sent_at[sig.token_address] = now
                sig.history = self.journal.stats(sig.token_address)
                await self.notify(signal_message(sig))
        for closed in closed_events:
            self._sent_at.pop(closed.event.token_address, None)
            await self.notify(close_message(closed))
        return len(signals)

    def _log_watch(self, candidates: list[Ticker], outcome: dict[str, str]) -> None:
        """For every WATCH coin print what happened to it on this pass."""
        for coin in sorted(self.s.watch):
            found = [t for t in candidates if t.base == coin or split_multiplier(t.base)[0] == coin]
            if not found:
                log.info("WATCH %s: no futures contract on %s", coin, ", ".join(self.exchanges))
            for t in found:
                log.info("WATCH %s on %s: bid %s, 24h volume %.0f$, 24h %+.1f%% -> %s",
                         coin, t.exchange, fmt_price(t.bid), t.volume24, t.change24_pct, outcome.get(t.key, "not checked"))

    @staticmethod
    def _best_per_coin(signals: list[Signal]) -> list[Signal]:
        """A coin on two exchanges: keep the one with the higher net profit and mention the other in the message."""
        groups: dict[str, list[Signal]] = {}
        for sig in signals:
            groups.setdefault(sig.token_address, []).append(sig)
        best = []
        for group in groups.values():
            group.sort(key=lambda x: x.net_usdt, reverse=True)
            top = group[0]
            top.others = [
                f"{EXCHANGE_NAME.get(o.exchange, o.exchange)}: bid {fmt_price(o.cex_bid)}, net {o.net_usdt:.2f}$"
                for o in group[1:]
            ]
            best.append(top)
        best.sort(key=lambda x: x.net_usdt, reverse=True)
        return best
