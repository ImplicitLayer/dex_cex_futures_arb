from __future__ import annotations

from datetime import datetime

from constants import EXCHANGE_LINK, EXCHANGE_NAME
from core.strategy import origin_label
from core.tracker import ClosedEvent
from models import CoinStats, Signal


def fmt_price(p: float) -> str:
    if p >= 1:
        return f"{p:,.4f}".rstrip("0").rstrip(".")
    return f"{p:.8f}".rstrip("0").rstrip(".")


def fmt_usd(value: float) -> str:
    for limit, suffix in ((1e9, "B"), (1e6, "M"), (1e3, "K")):
        if value >= limit:
            return f"${value / limit:.1f}{suffix}"
    return f"${value:.0f}"


def _pct(value: float | None) -> str:
    return "n/a" if value is None else f"{round(value, 1):g}%"


def _signed(value: float) -> str:
    return f"{value:+.1f}%" if abs(value) < 10 else f"{value:+.0f}%"


def _pool_activity(sig: Signal) -> str:
    parts = []
    if sig.dex_change24 is not None:
        parts.append(f"pool 24h {sig.dex_change24:+.1f}%")
    if sig.dex_txns_1h >= 0:
        parts.append(f"trades 1h {sig.dex_txns_1h}")
    return "Activity: " + " · ".join(parts) if parts else "Activity: no data"


def _history(stats: CoinStats | None) -> list[str]:
    if stats is None:
        return ["📈 History: no closed signals for this token yet"]
    return [
        f"⏳ Avg close time: {stats.avg_minutes:.0f} min",
        f"📈 Win / Draw / Lose: {stats.wins} / {stats.draws} / {stats.losses}",
        f"💰 Total / Week / 24H: {_signed(stats.total_pct)} / {_signed(stats.week_pct)} / {_signed(stats.day_pct)}",
    ]


def signal_message(sig: Signal, now: datetime | None = None) -> str:
    stamp = (now or datetime.now()).strftime("%H:%M:%S")
    name = EXCHANGE_NAME.get(sig.exchange, sig.exchange)
    link = EXCHANGE_LINK.get(sig.exchange, "").format(symbol=sig.symbol)
    c = sig.costs
    origin = origin_label(sig.futures_move_pct, sig.dex_move_pct, name)
    lines = [
        f"{'🆕 ' if sig.is_new else ''}Pair: {sig.base}/USDT ({sig.chain}) · 24h: {sig.change24_pct:+.1f}% · {stamp}",
        f"Contract: {sig.token_address}",
        "",
        "📗 DEX price (DexScreener)",
        sig.dex_url or "—",
        f"Price: {fmt_price(sig.dex_price)} · liquidity ≈ {sig.dex_liquidity_usd:,.0f}$ · volume 24h {sig.dex_volume_usd:,.0f}$",
    ]
    if sig.market_cap:
        lines.append(f"Market cap: {fmt_usd(sig.market_cap)}")
    elif sig.fdv:
        lines.append(f"FDV: {fmt_usd(sig.fdv)}")
    lines += [
        _pool_activity(sig),
        "",
        f"💥 Origin: {origin} [F: {_pct(sig.futures_move_pct)} VS D: {_pct(sig.dex_move_pct)}]",
        "",
        f"📕 Short futures on {name}",
        link,
        f"Bid: {fmt_price(sig.cex_bid)} · target (DEX price): {fmt_price(sig.dex_price)}",
    ]
    if sig.others:
        lines.append("Also on the other exchange, less profit: " + "; ".join(sig.others))
    lines += ["", *_history(sig.history), ""]
    lines += [
        f"Costs: futures fees {c['cex_fees']:.2f}$ + bid/ask gap {c['book_spread']:.2f}$",
        f"💰 Net profit of the short: {sig.net_usdt:.2f}$ ({sig.net_pct:.2f}% of {sig.notional:g}$), "
        f"raw spread {sig.spread_pct:.2f}%",
    ]
    return "\n".join(lines)


def close_message(closed: ClosedEvent) -> str:
    ev = closed.event
    name = EXCHANGE_NAME.get(ev.exchange, ev.exchange)
    ask = fmt_price(closed.exit_ask) if closed.exit_ask else "n/a"
    prices = f"Entry (bid): {fmt_price(ev.entry_bid)} → now (ask): {ask}"
    if closed.pnl_pct is None:
        estimate = "short estimate: futures price unavailable"
    else:
        estimate = f"short estimate {closed.pnl_pct:+.2f}% (entry at bid, buy back at ask, incl. fees)"
    if closed.converged:
        head = "✅" if closed.pnl_pct is not None and closed.pnl_pct > 0 else "❌"
        return "\n".join(
            [
                f"{head} {ev.base} ({name}): spread converged after {closed.minutes:.0f} min",
                prices,
                f"Spread at entry: {ev.spread_pct:.2f}% · {estimate}",
            ]
        )
    return "\n".join(
        [
            f"⚪ {ev.base} ({name}): dropped out of signals after {closed.minutes:.0f} min, not a convergence",
            f"Reason: {closed.reason}",
            prices,
            f"Spread at entry: {ev.spread_pct:.2f}% · {estimate}. Not counted in the statistics.",
        ]
    )
