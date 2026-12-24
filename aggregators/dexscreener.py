"""DexScreener: сопоставление тикера CEX с токеном на DEX и получение цены/ликвидности.

Публичный API без ключа: https://api.dexscreener.com
  /latest/dex/search?q=SYMBOL        — до 30 пар по запросу
  /latest/dex/tokens/{addr1,addr2}   — пары для списка адресов (до 30 за запрос)

Главный риск — тикеры-двойники: на DEX десятки токенов с символом PEPE. Поэтому берём только
точное совпадение символа, фильтруем по ликвидности, выбираем пул с максимальной ликвидностью,
а для критичных монет можно зафиксировать адрес вручную в token_map.json.
"""

from __future__ import annotations

import json
import logging
import time
from pathlib import Path

from urllib.parse import quote

import aiohttp

from models import DexPrice, DexToken
from utils.helpers import RateLimiter

log = logging.getLogger(__name__)

BASE_URL = "https://api.dexscreener.com"
RESOLVE_TTL_SEC = 15 * 60
MISS_TTL_SEC = 60 * 60


def _f(value, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def real_liquidity(pair: dict) -> float:
    """Ликвидность пула, которую реально можно задействовать.

    DexScreener оценивает весь пул по цене токена: 10 млрд монет по 0.07$ = «700M$ ликвидности», даже
    если USDC в пуле на 23$. Честная оценка — удвоенная меньшая из двух сторон: 2 × min(токен, котируемая).
    """
    liq = pair.get("liquidity") or {}
    usd = _f(liq.get("usd"))
    price_usd, price_native = _f(pair.get("priceUsd")), _f(pair.get("priceNative"))
    if "base" not in liq or "quote" not in liq or price_usd <= 0 or price_native <= 0:
        return usd  # нет разбивки по сторонам пула — остаётся общая оценка DexScreener
    base_usd = _f(liq.get("base")) * price_usd
    quote_usd = _f(liq.get("quote")) * price_usd / price_native  # цена котируемого токена в $
    return 2.0 * min(base_usd, quote_usd)


class DexScreener:
    def __init__(
        self,
        min_liquidity_usd: float,
        allowed_chains: set[str] | None = None,
        manual_map_path: str = "token_map.json",
        min_volume_usd: float = 0.0,
    ) -> None:
        self.min_liquidity_usd = min_liquidity_usd
        self.min_volume_usd = min_volume_usd
        self.allowed_chains = {c.lower() for c in (allowed_chains or set())}
        self._session: aiohttp.ClientSession | None = None
        # search/pairs: ~300 req/min, держим запас
        self._limiter = RateLimiter(0.25)
        self._cache: dict[str, tuple[float, DexToken | None]] = {}
        self._manual: dict[str, DexToken] = self._load_manual(manual_map_path)

    @staticmethod
    def _load_manual(path: str) -> dict[str, DexToken]:
        """token_map.json: {"PEPE": {"chain": "ethereum", "address": "0x..."}}"""
        p = Path(path)
        if not p.exists():
            return {}
        try:
            raw = json.loads(p.read_text(encoding="utf-8"))
            return {
                sym.upper(): DexToken(sym.upper(), v["chain"].lower(), v["address"], v.get("pair", ""))
                for sym, v in raw.items()
            }
        except (OSError, ValueError, KeyError) as exc:
            log.warning("Не удалось прочитать %s: %s", path, exc)
            return {}

    async def close(self) -> None:
        if self._session and not self._session.closed:
            await self._session.close()

    def _get_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10))
        return self._session

    async def _get(self, path: str) -> dict:
        await self._limiter.wait()
        async with self._get_session().get(BASE_URL + path) as resp:
            if resp.status == 429:
                raise RuntimeError("DexScreener rate limit (429)")
            resp.raise_for_status()
            return await resp.json(content_type=None)

    def _chain_ok(self, chain: str) -> bool:
        return not self.allowed_chains or chain.lower() in self.allowed_chains

    def is_cached(self, symbol: str) -> bool:
        item = self._cache.get(symbol)
        if not item:
            return symbol in self._manual
        ttl = RESOLVE_TTL_SEC if item[1] else MISS_TTL_SEC
        return time.monotonic() - item[0] < ttl

    def get_cached(self, symbol: str) -> DexToken | None:
        if symbol in self._manual:
            return self._manual[symbol]
        item = self._cache.get(symbol)
        return item[1] if item else None

    async def resolve(self, symbol: str) -> DexToken | None:
        """Находит токен по символу: точное совпадение, максимальная ликвидность."""
        symbol = symbol.upper()
        if symbol in self._manual:
            return self._manual[symbol]
        if self.is_cached(symbol):
            return self.get_cached(symbol)

        # DexScreener отвечает 400 на односимвольные и «странные» запросы (например, q=W):
        # такие тикеры считаем ненайденными и не повторяем запрос целый час
        if len(symbol) < 2 or not symbol.isascii():
            self._cache[symbol] = (time.monotonic(), None)
            return None
        try:
            data = await self._get(f"/latest/dex/search?q={quote(symbol, safe='')}")
        except aiohttp.ClientResponseError as exc:
            if exc.status in (400, 404):
                log.info("DexScreener не принимает запрос %s (HTTP %s), пропускаю", symbol, exc.status)
                self._cache[symbol] = (time.monotonic(), None)
                return None
            raise
        best: dict | None = None
        for pair in data.get("pairs") or []:
            base = pair.get("baseToken") or {}
            chain = str(pair.get("chainId", ""))
            liq = real_liquidity(pair)
            vol = _f((pair.get("volume") or {}).get("h24"))
            # «Ликвидность» у DexScreener легко завышается (пул с миллиардами токена и парой долларов
            # USDC выглядит как 700M$), поэтому главный критерий — реальный объём торгов за сутки
            if (
                str(base.get("symbol", "")).upper() != symbol
                or not self._chain_ok(chain)
                or liq < self.min_liquidity_usd
                or vol < self.min_volume_usd
                or _f(pair.get("priceUsd")) <= 0
            ):
                continue
            if best is None or vol > _f((best.get("volume") or {}).get("h24")):
                best = pair

        token = None
        if best:
            token = DexToken(
                symbol=symbol,
                chain=str(best["chainId"]).lower(),
                address=best["baseToken"]["address"],
                pair_address=best.get("pairAddress", ""),
            )
        self._cache[symbol] = (time.monotonic(), token)
        return token

    async def prices(self, tokens: list[DexToken]) -> dict[str, DexPrice]:
        """Актуальные цены пачками по 30 адресов. Ключ результата — адрес токена."""
        result: dict[str, DexPrice] = {}
        by_key = {(t.chain, t.address.lower()): t for t in tokens}
        addresses = sorted({t.address for t in tokens})
        for i in range(0, len(addresses), 30):
            chunk = addresses[i : i + 30]
            try:
                data = await self._get("/latest/dex/tokens/" + ",".join(chunk))
            except (aiohttp.ClientError, RuntimeError, TimeoutError) as exc:
                log.warning("DexScreener tokens: %s", exc)
                continue
            for pair in data.get("pairs") or []:
                base = pair.get("baseToken") or {}
                key = (str(pair.get("chainId", "")).lower(), str(base.get("address", "")).lower())
                token = by_key.get(key)
                price = _f(pair.get("priceUsd"))
                liq = real_liquidity(pair)
                if token is None or price <= 0:
                    continue
                vol = _f((pair.get("volume") or {}).get("h24"))
                prev = result.get(token.address)
                if prev is None or vol > prev.volume24_usd:  # цена — из самого торгуемого пула
                    result[token.address] = DexPrice(
                        chain=token.chain,
                        address=token.address,
                        pair_address=pair.get("pairAddress", ""),
                        dex_id=str(pair.get("dexId", "")),
                        price_usd=price,
                        liquidity_usd=liq,
                        volume24_usd=vol,
                        url=pair.get("url", ""),
                    )
        return result
