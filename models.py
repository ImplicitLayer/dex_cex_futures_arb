from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class Ticker:
    """Quote of a perpetual USDT futures contract on a CEX."""

    exchange: str  # bybit | bingx
    symbol: str  # BTCUSDT (Bybit) / BTC-USDT (BingX)
    base: str  # BTC
    bid: float
    ask: float
    last: float
    volume24: float  # 24h turnover in USDT
    change24_pct: float  # 24h price change, %

    @property
    def key(self) -> str:
        return f"{self.exchange}:{self.symbol}"


@dataclass(frozen=True)
class DexToken:
    """A DEX token matched with the base coin of a futures contract."""

    symbol: str
    chain: str
    address: str
    pair_address: str = ""


@dataclass(frozen=True)
class DexPrice:
    chain: str
    address: str
    pair_address: str
    dex_id: str
    price_usd: float
    liquidity_usd: float
    volume24_usd: float
    url: str = ""
    change_h24: float | None = None  # pool price change over 24h, % (None = no data)
    txns_h1: int = -1  # pool trades in the last hour (-1 = no data)
    change_m5: float | None = None  # pool price change over 5 minutes, %
    txns_m5: int = -1  # pool trades in the last 5 minutes
    market_cap: float | None = None
    fdv: float | None = None  # fully diluted valuation, used when the market cap is unknown


@dataclass(frozen=True)
class CoinStats:
    """Results of the previously closed signals for one token."""

    closed: int
    wins: int
    draws: int
    losses: int
    avg_minutes: float
    total_pct: float
    week_pct: float
    day_pct: float


@dataclass
class Signal:
    """Opportunity: short the futures on a CEX while it is above the DEX token price (nothing is bought on the DEX)."""

    exchange: str
    symbol: str
    base: str
    chain: str
    token_address: str
    dex_url: str
    dex_price: float
    cex_bid: float
    cex_ask: float
    spread_pct: float  # (futures bid / DEX price - 1), %
    net_pct: float  # net profit after costs, % of the position size
    net_usdt: float
    notional: float
    change24_pct: float
    dex_liquidity_usd: float
    costs: dict[str, float] = field(default_factory=dict)
    dex_volume_usd: float = 0.0
    dex_change24: float | None = None
    dex_txns_1h: int = -1
    futures_move_pct: float | None = None  # futures move over the ORIGIN window, %
    dex_move_pct: float | None = None  # pool move over 5 minutes, %
    others: list[str] = field(default_factory=list)  # the same coin on the other exchange
    is_new: bool = False  # the futures was listed after the bot started
    market_cap: float | None = None
    fdv: float | None = None
    history: CoinStats | None = None  # earlier closed signals for this token

    @property
    def key(self) -> str:
        return f"{self.exchange}:{self.symbol}"
