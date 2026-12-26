"""DexScreener: matches a CEX ticker with a DEX token and fetches its price and liquidity.

Public API, no key: https://api.dexscreener.com
  /latest/dex/search?q=SYMBOL        - up to 30 pairs per query
  /latest/dex/tokens/{addr1,addr2}   - pairs for a list of addresses (up to 30 per request)

The main risk is look-alike tickers: there are dozens of tokens called PEPE on DEXes. So only an exact
symbol match is taken, filtered by real liquidity and volume, and the pool with the highest volume is chosen.
For important coins the address can be pinned manually in token_map.json.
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


def _positive(value) -> float | None:
    number = _f(value)
    return number if number > 0 else None


def _count(txns) -> int:
    """Number of trades from {"buys": n, "sells": m}; -1 if there is no data."""
    if not isinstance(txns, dict):
        return -1
    return int(_f(txns.get("buys")) + _f(txns.get("sells")))


def real_liquidity(pair: dict) -> float:
    """Pool liquidity that can really be used.

    DexScreener prices the whole pool at the token price: 10 billion coins at 0.07$ = "700M$ of liquidity",
    even if the pool holds only 23$ of USDC. A fair estimate is twice the smaller side: 2 x min(token, quote).
    """
    liq = pair.get("liquidity") or {}
    usd = _f(liq.get("usd"))
    price_usd, price_native = _f(pair.get("priceUsd")), _f(pair.get("priceNative"))
    if "base" not in liq or "quote" not in liq or price_usd <= 0 or price_native <= 0:
        return usd  # no breakdown by pool side: keep the overall DexScreener estimate
    base_usd = _f(liq.get("base")) * price_usd
    quote_usd = _f(liq.get("quote")) * price_usd / price_native  # price of the quote token in $
    return 2.0 * min(base_usd, quote_usd)


class DexScreener:
    def __init__(
        self,
        min_liquidity_usd: float,
        allowed_chains: set[str] | None = None,
        manual_map_path: str = "token_map.json",
        min_volume_usd: float = 0.0,
        ambiguity_ratio: float = 0.0,
    ) -> None:
        self.min_liquidity_usd = min_liquidity_usd
        self.ambiguity_ratio = ambiguity_ratio
        self.min_volume_usd = min_volume_usd
        self.allowed_chains = {c.lower() for c in (allowed_chains or set())}
        self._session: aiohttp.ClientSession | None = None
        # search/pairs: ~300 req/min, keep a margin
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
            log.warning("Cannot read %s: %s", path, exc)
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
        """Finds a token by symbol: exact match, pool with the highest volume."""
        symbol = symbol.upper()
        if symbol in self._manual:
            return self._manual[symbol]
        if self.is_cached(symbol):
            return self.get_cached(symbol)

        # DexScreener answers 400 to single-letter and odd queries (for example q=W):
        # such tickers are treated as not found and not retried for an hour
        if len(symbol) < 2 or not symbol.isascii():
            self._cache[symbol] = (time.monotonic(), None)
            return None
        try:
            data = await self._get(f"/latest/dex/search?q={quote(symbol, safe='')}")
        except aiohttp.ClientResponseError as exc:
            if exc.status in (400, 404):
                log.info("DexScreener rejects the query %s (HTTP %s), skipping", symbol, exc.status)
                self._cache[symbol] = (time.monotonic(), None)
                return None
            raise
        best: dict | None = None
        volumes: dict[tuple[str, str], float] = {}  # (chain, address) -> total turnover of the matching pools
        for pair in data.get("pairs") or []:
            base = pair.get("baseToken") or {}
            chain = str(pair.get("chainId", ""))
            liq = real_liquidity(pair)
            vol = _f((pair.get("volume") or {}).get("h24"))
            # DexScreener liquidity is easily inflated (a pool with billions of tokens and a few dollars
            # of USDC looks like 700M$), so the main criterion is the real 24h trading volume
            if (
                str(base.get("symbol", "")).upper() != symbol
                or not self._chain_ok(chain)
                or liq < self.min_liquidity_usd
                or vol < self.min_volume_usd
                or _f(pair.get("priceUsd")) <= 0
            ):
                continue
            key = (chain.lower(), str(base.get("address", "")).lower())
            volumes[key] = volumes.get(key, 0.0) + vol
            if best is None or vol > _f((best.get("volume") or {}).get("h24")):
                best = pair

        # Several different tokens with this ticker and a noticeable volume: unclear which one is on the exchange
        if best and self.ambiguity_ratio > 0 and len(volumes) > 1:
            top = max(volumes.values())
            rivals = sorted(volumes.values(), reverse=True)[1]
            if rivals >= top * self.ambiguity_ratio:
                log.info("%s: several different tokens with this ticker on DEX, skipping "
                         "(pin the right one in token_map.json)", symbol)
                best = None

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
        """Current prices in batches of 30 addresses. The result is keyed by token address."""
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
                changes = pair.get("priceChange") or {}
                txns_all = pair.get("txns") or {}
                change, change5 = changes.get("h24"), changes.get("m5")
                txns, txns5 = txns_all.get("h1"), txns_all.get("m5")
                prev = result.get(token.address)
                if prev is None or vol > prev.volume24_usd:  # the price comes from the most traded pool
                    result[token.address] = DexPrice(
                        chain=token.chain,
                        address=token.address,
                        pair_address=pair.get("pairAddress", ""),
                        dex_id=str(pair.get("dexId", "")),
                        price_usd=price,
                        liquidity_usd=liq,
                        volume24_usd=vol,
                        url=pair.get("url", ""),
                        change_h24=None if change is None else _f(change),
                        txns_h1=_count(txns),
                        change_m5=None if change5 is None else _f(change5),
                        txns_m5=_count(txns5),
                        market_cap=_positive(pair.get("marketCap")),
                        fdv=_positive(pair.get("fdv")),
                    )
        return result
