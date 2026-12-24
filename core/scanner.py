"""Один проход: тикеры фьючерсов → цена на DEX → спред → сообщение на каждую возможность."""

from __future__ import annotations

import asyncio
import dataclasses
import logging
import re
from collections.abc import Awaitable, Callable

import aiohttp

from aggregators.dexscreener import DexScreener
from core.config import Settings
from core.strategy import evaluate
from exchanges.base import Exchange, ExchangeError
from models import DexToken, Ticker
from utils.format import signal_message

log = logging.getLogger(__name__)

_MULT_RE = re.compile(r"^(1000000|100000|10000|1000|1M)(.+)$")
_MULT = {"1000000": 1_000_000, "100000": 100_000, "10000": 10_000, "1000": 1000, "1M": 1_000_000}


def split_multiplier(base: str) -> tuple[str, int]:
    """'1000PEPE' → ('PEPE', 1000): цена такого фьючерса в 1000 раз выше цены токена."""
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

    async def _fetch_tickers(self) -> list[Ticker]:
        names = list(self.exchanges)
        results = await asyncio.gather(
            *(self.exchanges[n].get_tickers() for n in names), return_exceptions=True
        )
        tickers: list[Ticker] = []
        for name, res in zip(names, results):
            if isinstance(res, Exception):
                log.warning("%s: тикеры недоступны (%s)", name, res)
            else:
                tickers.extend(res)
        if not tickers:
            raise ExchangeError("ни одна биржа не вернула тикеры")
        return tickers

    def _candidates(self, tickers: list[Ticker]) -> list[Ticker]:
        """На каждой бирже — самые выросшие за 24ч фьючерсы (шорты ищем на пампах)."""
        per_exchange: dict[str, list[Ticker]] = {}
        for t in tickers:
            if t.base in self.s.black_list or t.volume24 < self.s.min_cex_volume_usd:
                continue
            per_exchange.setdefault(t.exchange, []).append(t)
        picked: list[Ticker] = []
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
                # лимит запросов или сеть: дальше сейчас бессмысленно, повторим в следующий проход
                log.warning("DexScreener %s: %s", symbol, exc)
                break
            except Exception as exc:  # проблема с одним тикером не должна блокировать остальные
                log.warning("DexScreener %s: %s", symbol, exc)

    async def tick(self) -> int:
        """Возвращает число найденных возможностей."""
        candidates = self._candidates(await self._fetch_tickers())
        await self._resolve_new(candidates)

        tokens: dict[str, tuple[DexToken, int]] = {}
        for t in candidates:
            symbol, mult = split_multiplier(t.base)
            token = self.dex.get_cached(symbol)
            if token:
                tokens[t.key] = (token, mult)
        prices = await self.dex.prices(list({tok.address: tok for tok, _ in tokens.values()}.values()))

        signals = []
        for t in candidates:
            found = tokens.get(t.key)
            dex = prices.get(found[0].address) if found else None
            if dex is None:
                continue
            dex = dataclasses.replace(dex, price_usd=dex.price_usd * found[1])
            sig = evaluate(t, dex, self.s)
            if sig:
                signals.append(sig)

        signals.sort(key=lambda x: x.net_usdt, reverse=True)
        for sig in signals:  # каждый проход — своё сообщение на каждую монету, без кулдаунов
            await self.notify(signal_message(sig))
        return len(signals)
