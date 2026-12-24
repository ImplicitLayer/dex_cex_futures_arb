from __future__ import annotations

from datetime import datetime

from constants import EXCHANGE_LINK, EXCHANGE_NAME
from models import Signal


def fmt_price(p: float) -> str:
    if p >= 1:
        return f"{p:,.4f}".rstrip("0").rstrip(".")
    return f"{p:.8f}".rstrip("0").rstrip(".")


def signal_message(sig: Signal, now: datetime | None = None) -> str:
    stamp = (now or datetime.now()).strftime("%H:%M:%S")
    name = EXCHANGE_NAME.get(sig.exchange, sig.exchange)
    link = EXCHANGE_LINK.get(sig.exchange, "").format(symbol=sig.symbol)
    c = sig.costs
    return "\n".join(
        [
            f"Пара: {sig.base}/USDT ({sig.chain}) · 24ч: {sig.change24_pct:+.1f}% · {stamp}",
            f"Контракт: {sig.token_address}",
            "",
            "📗Покупка на DEX (DexScreener)",
            sig.dex_url or "—",
            f"Цена: {fmt_price(sig.dex_price)} · ликвидность ≈ {sig.dex_liquidity_usd:,.0f}$ · объём 24ч {sig.dex_volume_usd:,.0f}$",
            "",
            f"📕Шорт фьючерса на {name}",
            link,
            f"Bid: {fmt_price(sig.cex_bid)}",
            "",
            f"Издержки: DEX-проскальзывание {c['dex_impact']:.2f}$ + комиссия DEX {c['dex_fee']:.2f}$ "
            f"+ комиссии фьючерса {c['cex_fees']:.2f}$ + газ {c['gas']:.2f}$",
            f"💰Чистый спред: {sig.net_usdt:.2f}$ ({sig.net_pct:.2f}% от {sig.notional:g}$), "
            f"сырой {sig.spread_pct:.2f}%",
        ]
    )
