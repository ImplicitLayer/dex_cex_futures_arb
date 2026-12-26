"""Bot memory between passes: price history (frozen pool, moves) and a journal of signals with their result."""

from __future__ import annotations

import csv
import logging
import time
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from models import CoinStats, Signal, Ticker

log = logging.getLogger(__name__)

DRAW_PCT = 0.1  # a result within +-0.1% counts as a draw
# Reasons that mean the spread really closed. Any other reason (a filter, no data) is not a convergence.
CONVERGED_REASONS = frozenset({"spread below minimum", "profit below minimum"})


class PriceHistory:
    """Short history (time, DEX price, futures bid) for every futures contract."""

    def __init__(self, keep_sec: float) -> None:
        self.keep_sec = keep_sec
        self._data: dict[str, deque[tuple[float, float, float]]] = {}

    def add(self, key: str, dex_price: float, bid: float, now: float | None = None) -> None:
        now = time.monotonic() if now is None else now
        q = self._data.setdefault(key, deque())
        q.append((now, dex_price, bid))
        while q and now - q[0][0] > self.keep_sec:
            q.popleft()

    def futures_move(self, key: str, window_sec: float, now: float | None = None) -> float | None:
        """Futures bid move over the window, %. Needs at least a minute of history, otherwise None."""
        now = time.monotonic() if now is None else now
        q = [x for x in self._data.get(key, ()) if now - x[0] <= window_sec]
        if len(q) < 2 or now - q[0][0] < 60 or q[0][2] <= 0:
            return None
        return (q[-1][2] / q[0][2] - 1.0) * 100.0

    def frozen(self, key: str, window_sec: float, min_move_pct: float, now: float | None = None) -> bool:
        """The DEX price did not change during the whole window while the futures moved: a dead pool."""
        now = time.monotonic() if now is None else now
        q = [x for x in self._data.get(key, ()) if now - x[0] <= window_sec]
        if len(q) < 3 or now - q[0][0] < 0.8 * window_sec:
            return False
        if len({x[1] for x in q}) > 1:
            return False
        bids = [x[2] for x in q]
        return min(bids) > 0 and (max(bids) / min(bids) - 1.0) * 100.0 >= min_move_pct


@dataclass
class OpenEvent:
    token_address: str
    base: str
    exchange: str
    symbol: str
    opened_at: float
    opened_dt: datetime
    entry_bid: float
    dex_price: float
    spread_pct: float
    missed: int = 0


@dataclass
class ClosedEvent:
    event: OpenEvent
    minutes: float
    exit_ask: float | None
    pnl_pct: float | None  # short estimate: entry at the bid, buy back at the ask, minus fees
    reason: str = ""  # why the coin stopped being a signal

    @property
    def converged(self) -> bool:
        return self.reason in CONVERGED_REASONS


class Journal:
    """Watches opportunities: when a coin stops being a signal, computes the result and writes a CSV row."""

    GRACE_PASSES = 2  # a single missed pass (DexScreener hiccup) is not a close

    def __init__(self, path: str, cex_fee_pct: float) -> None:
        self.path, self.fee = path, cex_fee_pct
        self._open: dict[str, OpenEvent] = {}
        self.last_opened: set[str] = set()  # events that started during the last pass
        # token -> [(closed at, minutes, result %)], restored from the CSV so history survives restarts
        self._records: dict[str, list[tuple[datetime, float, float]]] = {}
        self._load()

    def _load(self) -> None:
        if not self.path or not Path(self.path).exists():
            return
        try:
            with open(self.path, newline="", encoding="utf-8") as f:
                for row in csv.DictReader(f):
                    try:
                        opened = datetime.strptime(row["opened"], "%Y-%m-%d %H:%M:%S")
                        minutes, pnl = float(row["minutes"]), float(row["pnl_pct"])
                    except (KeyError, ValueError):
                        continue  # no result in this row
                    # rows written before the "reason" column existed count as converged
                    reason = row.get("reason") or (row.get(None) or [""])[0]
                    if reason and reason not in CONVERGED_REASONS:
                        continue  # the coin dropped out because of a filter: not a result
                    self._records.setdefault(row["token"], []).append(
                        (opened + timedelta(minutes=minutes), minutes, pnl)
                    )
        except OSError as exc:
            log.warning("Cannot read the journal %s: %s", self.path, exc)

    def stats(self, token_address: str, now: datetime | None = None) -> CoinStats | None:
        records = self._records.get(token_address)
        if not records:
            return None
        now = now or datetime.now()
        pnls = [r[2] for r in records]
        return CoinStats(
            closed=len(records),
            wins=sum(p > DRAW_PCT for p in pnls),
            draws=sum(-DRAW_PCT <= p <= DRAW_PCT for p in pnls),
            losses=sum(p < -DRAW_PCT for p in pnls),
            avg_minutes=sum(r[1] for r in records) / len(records),
            total_pct=sum(pnls),
            week_pct=sum(r[2] for r in records if now - r[0] <= timedelta(days=7)),
            day_pct=sum(r[2] for r in records if now - r[0] <= timedelta(days=1)),
        )

    def update(
        self,
        signals: list[Signal],
        tickers: dict[str, Ticker],
        now: float | None = None,
        reasons: dict[str, str] | None = None,
    ) -> list[ClosedEvent]:
        """reasons: token address -> why it was rejected on this pass."""
        now = time.monotonic() if now is None else now
        reasons = reasons or {}
        current = {s.token_address: s for s in signals}
        self.last_opened = set()
        for addr, sig in current.items():
            ev = self._open.get(addr)
            if ev:
                ev.missed = 0
            else:
                self.last_opened.add(addr)
                self._open[addr] = OpenEvent(addr, sig.base, sig.exchange, sig.symbol, now, datetime.now(),
                                             sig.cex_bid, sig.dex_price, sig.spread_pct)
        closed: list[ClosedEvent] = []
        for addr in [a for a in self._open if a not in current]:
            ev = self._open[addr]
            ev.missed += 1
            if ev.missed < self.GRACE_PASSES:
                continue
            del self._open[addr]
            t = tickers.get(f"{ev.exchange}:{ev.symbol}")
            ask = t.ask if t and t.ask > 0 else (t.bid if t and t.bid > 0 else None)
            pnl = None if ask is None else (ev.entry_bid - ask) / ev.entry_bid * 100.0 - 2 * self.fee
            result = ClosedEvent(ev, (now - ev.opened_at) / 60.0, ask, pnl, reasons.get(addr, "no longer a candidate"))
            if pnl is not None and result.converged:
                self._records.setdefault(addr, []).append((datetime.now(), result.minutes, pnl))
            self._write(result)
            closed.append(result)
        return closed

    def _write(self, c: ClosedEvent) -> None:
        if not self.path:
            return
        ev, new_file = c.event, not Path(self.path).exists()
        try:
            with open(self.path, "a", newline="", encoding="utf-8") as f:
                w = csv.writer(f)
                if new_file:
                    w.writerow(["opened", "minutes", "exchange", "symbol", "token", "entry_bid",
                                "exit_ask", "dex_price_open", "spread_open_pct", "pnl_pct", "reason"])
                w.writerow([ev.opened_dt.strftime("%Y-%m-%d %H:%M:%S"), f"{c.minutes:.1f}", ev.exchange, ev.symbol,
                            ev.token_address, ev.entry_bid, c.exit_ask or "", ev.dex_price,
                            f"{ev.spread_pct:.2f}", "" if c.pnl_pct is None else f"{c.pnl_pct:.2f}", c.reason])
        except OSError as exc:
            log.warning("Journal %s is not writable: %s", self.path, exc)
