"""Оценка спреда DEX ↔ фьючерс CEX (без сети, легко тестируется).

Идея из статьи: на пампе цена фьючерса на CEX уходит выше цены токена на DEX.
Если bid фьючерса заметно выше цены покупки токена на DEX — можно зашортить фьючерс
(и, при желании, купить токен на DEX), а закрыть, когда цены сойдутся.
"""

from __future__ import annotations

from core.config import Settings
from models import DexPrice, Signal, Ticker
from utils.helpers import pct


def dex_impact(notional_usdt: float, liquidity_usd: float) -> float:
    """Проскальзывание покупки в пуле x*y=k: ≈ 2·V / L (доля), не больше 100%."""
    return 1.0 if liquidity_usd <= 0 else min(2.0 * notional_usdt / liquidity_usd, 1.0)


def evaluate(ticker: Ticker, dex: DexPrice, s: Settings) -> Signal | None:
    """Сигнал «шорт фьючерса», если после всех издержек остаётся достаточная прибыль."""
    if ticker.bid <= 0 or dex.price_usd <= 0:
        return None
    if dex.liquidity_usd < s.min_dex_liquidity_usd or dex.volume24_usd < s.min_dex_volume_usd:
        return None
    if ticker.volume24 < s.min_cex_volume_usd:
        return None

    spread = pct(ticker.bid, dex.price_usd)
    if spread < s.min_spread_pct or spread > s.max_spread_pct:
        return None

    notional = s.volume_usdt
    impact = dex_impact(notional, dex.liquidity_usd)
    dex_fee = s.dex_fee_pct / 100.0
    buy_price = dex.price_usd * (1.0 + impact + dex_fee)  # реальная цена покупки на DEX
    gross = (ticker.bid - buy_price) / buy_price
    cex_fees = 2 * s.cex_fee_pct / 100.0  # открытие и закрытие шорта

    net_usdt = (gross - cex_fees) * notional - s.gas_usd
    if net_usdt < s.min_profit_usdt:
        return None

    return Signal(
        exchange=ticker.exchange,
        symbol=ticker.symbol,
        base=ticker.base,
        chain=dex.chain,
        token_address=dex.address,
        dex_url=dex.url,
        dex_price=dex.price_usd,
        cex_bid=ticker.bid,
        spread_pct=spread,
        net_pct=net_usdt / notional * 100.0,
        net_usdt=net_usdt,
        notional=notional,
        change24_pct=ticker.change24_pct,
        dex_liquidity_usd=dex.liquidity_usd,
        costs={
            "dex_impact": impact * notional,
            "dex_fee": dex_fee * notional,
            "cex_fees": cex_fees * notional,
            "gas": s.gas_usd,
        },
    )
