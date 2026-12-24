"""Bybit V5, линейные USDT-перпы: GET /v5/market/tickers?category=linear (публичный)."""

from __future__ import annotations

from exchanges.base import Exchange, ExchangeError, to_float
from models import Ticker


class Bybit(Exchange):
    name = "bybit"

    def __init__(self, base_url: str = "https://api.bybit.com") -> None:
        super().__init__(base_url)

    async def get_tickers(self) -> list[Ticker]:
        payload = await self._get("/v5/market/tickers", {"category": "linear"})
        if not isinstance(payload, dict) or payload.get("retCode") != 0:
            raise ExchangeError(f"bybit: {payload}")
        result: list[Ticker] = []
        for d in payload["result"].get("list", []):
            symbol = str(d.get("symbol", ""))
            # Только бессрочные USDT-контракты (датированные вроде BTC-26DEC25 пропускаем)
            if not symbol.endswith("USDT") or "-" in symbol:
                continue
            bid, ask = to_float(d.get("bid1Price")), to_float(d.get("ask1Price"))
            if bid <= 0 or ask <= 0:
                continue
            result.append(
                Ticker(
                    exchange=self.name,
                    symbol=symbol,
                    base=symbol[: -len("USDT")].upper(),
                    bid=bid,
                    ask=ask,
                    last=to_float(d.get("lastPrice")),
                    volume24=to_float(d.get("turnover24h")),
                    change24_pct=to_float(d.get("price24hPcnt")) * 100.0,  # доля → %
                )
            )
        return result
