"""BingX Perpetual Swap v2: GET /openApi/swap/v2/quote/ticker (public, all contracts)."""

from __future__ import annotations

from exchanges.base import Exchange, ExchangeError, to_float
from models import Ticker


class BingX(Exchange):
    name = "bingx"

    def __init__(self, base_url: str = "https://open-api.bingx.com") -> None:
        super().__init__(base_url)

    async def get_tickers(self) -> list[Ticker]:
        payload = await self._get("/openApi/swap/v2/quote/ticker")
        if not isinstance(payload, dict) or str(payload.get("code", "0")) != "0":
            raise ExchangeError(f"bingx: {payload}")
        result: list[Ticker] = []
        for d in payload.get("data") or []:
            symbol = str(d.get("symbol", ""))
            if not symbol.endswith("-USDT"):
                continue
            last = to_float(d.get("lastPrice"))
            # If the response has no order book, use the last price
            bid = to_float(d.get("bidPrice")) or last
            ask = to_float(d.get("askPrice")) or last
            if bid <= 0 or ask <= 0:
                continue
            result.append(
                Ticker(
                    exchange=self.name,
                    symbol=symbol,
                    base=symbol.split("-")[0].upper(),
                    bid=bid,
                    ask=ask,
                    last=last,
                    volume24=to_float(d.get("quoteVolume")),
                    change24_pct=to_float(d.get("priceChangePercent")),  # already in percent
                )
            )
        return result
