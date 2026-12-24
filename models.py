from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class Ticker:
    """Котировка бессрочного USDT-фьючерса на CEX."""

    exchange: str  # bybit | bingx
    symbol: str  # BTCUSDT (Bybit) / BTC-USDT (BingX)
    base: str  # BTC
    bid: float
    ask: float
    last: float
    volume24: float  # оборот за 24ч в USDT
    change24_pct: float  # изменение цены за 24ч, %

    @property
    def key(self) -> str:
        return f"{self.exchange}:{self.symbol}"


@dataclass(frozen=True)
class DexToken:
    """Токен на DEX, сопоставленный с базовой монетой фьючерса."""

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


@dataclass
class Signal:
    """Возможность: купить токен на DEX и зашортить фьючерс на CEX."""

    exchange: str
    symbol: str
    base: str
    chain: str
    token_address: str
    dex_url: str
    dex_price: float
    cex_bid: float
    spread_pct: float  # (bid фьючерса / цена DEX - 1), %
    net_pct: float  # чистый спред после издержек, % от номинала
    net_usdt: float
    notional: float
    change24_pct: float
    dex_liquidity_usd: float
    costs: dict[str, float] = field(default_factory=dict)
    dex_volume_usd: float = 0.0

    @property
    def key(self) -> str:
        return f"{self.exchange}:{self.symbol}"
