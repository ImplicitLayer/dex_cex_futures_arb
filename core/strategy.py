"""Spread evaluation DEX <-> CEX futures (no network, easy to test).

Idea from the article: during a pump the CEX futures price rises above the token price on a DEX.
We open only a short on the futures and close it when the futures price returns to the DEX price.
Nothing is bought on the DEX, so there are no pool fees, slippage or gas in the calculation. The DEX
price and liquidity serve as the reference ("fair") price and as a check that this price can be trusted.
"""

from __future__ import annotations

from core.config import Settings
from models import DexPrice, Signal, Ticker
from utils.helpers import pct


def check(ticker: Ticker, dex: DexPrice, s: Settings) -> tuple[Signal | None, str]:
    """Returns (signal, "") or (None, reason for rejection)."""
    if ticker.bid <= 0 or dex.price_usd <= 0:
        return None, "no price"
    if dex.liquidity_usd < s.min_dex_liquidity_usd:
        return None, "DEX liquidity"
    if dex.volume24_usd < s.min_dex_volume_usd:
        return None, "DEX pool volume"
    if ticker.volume24 < s.min_cex_volume_usd:
        return None, "futures volume"
    if 0 <= dex.txns_h1 < s.min_dex_txns_1h:
        return None, "too few pool trades in 1h"
    if 0 <= dex.txns_m5 < s.min_dex_txns_5m:
        return None, "no pool trades in 5 min"

    spread = pct(ticker.bid, dex.price_usd)
    if spread < s.min_spread_pct:
        return None, "spread below minimum"
    if spread > s.max_spread_pct:
        return None, "spread above maximum"

    notional = s.volume_usdt
    # Entry: limit short at the bid. Exit: buy back at the ask once the futures price meets the DEX price.
    ask = ticker.ask if ticker.ask >= ticker.bid else ticker.bid
    book = (ask - ticker.bid) / ticker.bid  # bid/ask gap: paid when buying back
    exit_price = dex.price_usd * (1.0 + book)
    gross = (ticker.bid - exit_price) / ticker.bid
    cex_fees = 2 * s.cex_fee_pct / 100.0  # opening and closing the short

    net_usdt = (gross - cex_fees) * notional
    if net_usdt < s.min_profit_usdt:
        return None, "profit below minimum"

    return (
        Signal(
            exchange=ticker.exchange,
            symbol=ticker.symbol,
            base=ticker.base,
            chain=dex.chain,
            token_address=dex.address,
            dex_url=dex.url,
            dex_price=dex.price_usd,
            cex_bid=ticker.bid,
            cex_ask=ask,
            spread_pct=spread,
            net_pct=net_usdt / notional * 100.0,
            net_usdt=net_usdt,
            notional=notional,
            change24_pct=ticker.change24_pct,
            dex_liquidity_usd=dex.liquidity_usd,
            dex_change24=dex.change_h24,
            dex_txns_1h=dex.txns_h1,
            dex_volume_usd=dex.volume24_usd,
            dex_move_pct=dex.change_m5,
            market_cap=dex.market_cap,
            fdv=dex.fdv,
            costs={"cex_fees": cex_fees * notional, "book_spread": book * notional},
        ),
        "",
    )


def evaluate(ticker: Ticker, dex: DexPrice, s: Settings) -> Signal | None:
    return check(ticker, dex, s)[0]


def origin_label(
    futures_move: float | None, dex_move: float | None, futures_name: str = "Futures", min_move: float = 1.0
) -> str:
    """Who created the spread: the side that moved more over the short window."""
    if futures_move is None or dex_move is None:
        return "n/a"
    if max(abs(futures_move), abs(dex_move)) < min_move:
        return "none (idle spread)"
    if abs(futures_move) >= abs(dex_move):
        return f"{futures_name} (" + ("PUMP" if futures_move > 0 else "DUMP") + ")"
    return "DEX (" + ("PUMP" if dex_move > 0 else "DUMP") + ")"
