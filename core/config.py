from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

SUPPORTED_EXCHANGES = ("bybit", "bingx")


def load_env_file(path: str | Path = ".env") -> None:
    p = Path(path)
    if not p.exists():
        return
    for raw in p.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def _s(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def _f(name: str, default: float) -> float:
    raw = _s(name)
    return float(raw) if raw else default


def _i(name: str, default: int) -> int:
    raw = _s(name)
    return int(raw) if raw else default


def _list(name: str, default: str = "") -> list[str]:
    return [x.strip() for x in _s(name, default).split(",") if x.strip()]


@dataclass
class Settings:
    telegram_bot_token: str = ""
    telegram_chat_id: str = ""  # empty = write to whoever sent /start
    exchanges: list[str] = field(default_factory=lambda: ["bybit", "bingx"])

    volume_usdt: float = 100.0  # position size used for the calculation, USDT
    min_profit_usdt: float = 0.5  # minimum net profit, USDT
    min_spread_pct: float = 1.5  # minimum raw spread, %
    max_spread_pct: float = 40.0  # above this it is almost certainly a different token

    min_dex_liquidity_usd: float = 5_000.0
    min_dex_volume_usd: float = 5_000.0  # pool 24h turnover: filters out dead pools
    min_cex_volume_usd: float = 20_000.0
    min_dex_txns_1h: int = 20  # pool trades in the last hour: too few means a stale price
    min_dex_txns_5m: int = 1  # pool trades in the last 5 minutes: the price must be fresh
    freeze_window_sec: float = 120.0  # DEX price unchanged for this many seconds while the futures moved = dead pool (0 = off)
    freeze_min_move_pct: float = 0.5
    origin_window_sec: float = 300.0  # window for the futures move shown in the message, seconds
    repeat_sec: float = 0.0  # 0 = one message per opportunity; otherwise repeat no more often than every N seconds
    journal_path: str = "signals_log.csv"  # journal of closed signals (empty = disabled)
    ambiguity_ratio: float = 0.3  # another token with the same ticker and this share of the volume: skip the coin (0 = off)
    allowed_chains: set[str] = field(default_factory=set)
    black_list: set[str] = field(default_factory=set)
    watch: set[str] = field(default_factory=set)  # always checked; the console shows why each one was rejected

    cex_fee_pct: float = 0.04  # futures fee per side, %

    poll_interval_sec: float = 10.0
    candidates_limit: int = 100  # how many top gainers to check on each exchange
    resolve_per_tick: int = 15  # how many new tickers to match with the DEX per pass

    @classmethod
    def from_env(cls) -> "Settings":
        load_env_file()
        s = cls(
            telegram_bot_token=_s("TELEGRAM_BOT_TOKEN"),
            telegram_chat_id=_s("TELEGRAM_CHAT_ID"),
            exchanges=[x.lower() for x in _list("EXCHANGES", "bybit,bingx")],
            volume_usdt=_f("VOLUME", 100.0),
            min_profit_usdt=_f("MIN_PROFIT", 0.5),
            min_spread_pct=_f("MIN_SPREAD_PCT", 1.5),
            max_spread_pct=_f("MAX_SPREAD_PCT", 40.0),
            min_dex_liquidity_usd=_f("MIN_DEX_LIQUIDITY_USD", 5_000.0),
            min_dex_volume_usd=_f("MIN_DEX_VOLUME_USD", 5_000.0),
            min_cex_volume_usd=_f("MIN_CEX_VOLUME_USD", 20_000.0),
            min_dex_txns_1h=_i("MIN_DEX_TXNS_1H", 20),
            min_dex_txns_5m=_i("MIN_DEX_TXNS_5M", 1),
            freeze_window_sec=_f("FREEZE_WINDOW_SEC", 120.0),
            freeze_min_move_pct=_f("FREEZE_MIN_MOVE_PCT", 0.5),
            origin_window_sec=_f("ORIGIN_WINDOW_SEC", 300.0),
            repeat_sec=_f("REPEAT_SEC", 0.0),
            journal_path=_s("JOURNAL_PATH", "signals_log.csv"),
            ambiguity_ratio=_f("AMBIGUITY_RATIO", 0.3),
            allowed_chains={x.lower() for x in _list("ALLOWED_CHAINS")},
            black_list={x.upper() for x in _list("BLACK_LIST")},
            watch={x.upper() for x in _list("WATCH")},
            cex_fee_pct=_f("CEX_FEE_PCT", 0.04),
            poll_interval_sec=_f("POLL_INTERVAL_SEC", 10.0),
            candidates_limit=_i("CANDIDATES_LIMIT", 100),
            resolve_per_tick=_i("RESOLVE_PER_TICK", 15),
        )
        s.validate()
        return s

    def validate(self) -> None:
        unknown = [e for e in self.exchanges if e not in SUPPORTED_EXCHANGES]
        if not self.exchanges or unknown:
            raise ValueError(f"EXCHANGES: allowed values are {SUPPORTED_EXCHANGES}, got {self.exchanges}")
        if self.volume_usdt <= 0:
            raise ValueError("VOLUME must be > 0")
