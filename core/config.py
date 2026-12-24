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
    telegram_chat_id: str = ""  # пусто = писать тому, кто нажал /start
    exchanges: list[str] = field(default_factory=lambda: ["bybit", "bingx"])

    volume_usdt: float = 100.0  # на какую сумму считаем сделку
    min_profit_usdt: float = 1.0  # минимальная чистая прибыль
    min_spread_pct: float = 2.0  # минимальный сырой спред
    max_spread_pct: float = 40.0  # выше — почти наверняка не тот токен

    min_dex_liquidity_usd: float = 50_000.0
    min_dex_volume_usd: float = 50_000.0  # оборот пула за 24ч: отсекает «мёртвые» пулы
    min_cex_volume_usd: float = 500_000.0
    allowed_chains: set[str] = field(default_factory=set)
    black_list: set[str] = field(default_factory=set)

    dex_fee_pct: float = 0.3  # комиссия пула DEX, %
    cex_fee_pct: float = 0.04  # комиссия фьючерса за одну сторону, %
    gas_usd: float = 0.5

    poll_interval_sec: float = 10.0
    candidates_limit: int = 100  # сколько самых выросших фьючерсов проверять на каждой бирже
    resolve_per_tick: int = 15  # сколько новых тикеров сопоставлять с DEX за проход

    @classmethod
    def from_env(cls) -> "Settings":
        load_env_file()
        s = cls(
            telegram_bot_token=_s("TELEGRAM_BOT_TOKEN"),
            telegram_chat_id=_s("TELEGRAM_CHAT_ID"),
            exchanges=[x.lower() for x in _list("EXCHANGES", "bybit,bingx")],
            volume_usdt=_f("VOLUME", 100.0),
            min_profit_usdt=_f("MIN_PROFIT", 1.0),
            min_spread_pct=_f("MIN_SPREAD_PCT", 2.0),
            max_spread_pct=_f("MAX_SPREAD_PCT", 40.0),
            min_dex_liquidity_usd=_f("MIN_DEX_LIQUIDITY_USD", 50_000.0),
            min_dex_volume_usd=_f("MIN_DEX_VOLUME_USD", 50_000.0),
            min_cex_volume_usd=_f("MIN_CEX_VOLUME_USD", 500_000.0),
            allowed_chains={x.lower() for x in _list("ALLOWED_CHAINS")},
            black_list={x.upper() for x in _list("BLACK_LIST")},
            dex_fee_pct=_f("DEX_FEE_PCT", 0.3),
            cex_fee_pct=_f("CEX_FEE_PCT", 0.04),
            gas_usd=_f("GAS_USD", 0.5),
            poll_interval_sec=_f("POLL_INTERVAL_SEC", 10.0),
            candidates_limit=_i("CANDIDATES_LIMIT", 100),
            resolve_per_tick=_i("RESOLVE_PER_TICK", 15),
        )
        s.validate()
        return s

    def validate(self) -> None:
        unknown = [e for e in self.exchanges if e not in SUPPORTED_EXCHANGES]
        if not self.exchanges or unknown:
            raise ValueError(f"EXCHANGES: допустимы {SUPPORTED_EXCHANGES}, получено {self.exchanges}")
        if self.volume_usdt <= 0:
            raise ValueError("VOLUME должен быть > 0")
