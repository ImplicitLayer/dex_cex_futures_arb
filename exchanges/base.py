from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

import aiohttp

from models import Ticker


class ExchangeError(RuntimeError):
    pass


def to_float(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


class Exchange(ABC):
    """An exchange with USDT perpetuals. Only public data is used: no API keys are needed."""

    name: str = ""

    def __init__(self, base_url: str, timeout: float = 10.0) -> None:
        self.base_url = base_url.rstrip("/")
        self._timeout = aiohttp.ClientTimeout(total=timeout)
        self._session: aiohttp.ClientSession | None = None

    async def close(self) -> None:
        if self._session and not self._session.closed:
            await self._session.close()

    async def _get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(timeout=self._timeout)
        try:
            async with self._session.get(self.base_url + path, params=params) as resp:
                return await resp.json(content_type=None)
        except (aiohttp.ClientError, TimeoutError, ValueError) as exc:
            raise ExchangeError(f"{self.name}: network error: {exc}") from exc

    @abstractmethod
    async def get_tickers(self) -> list[Ticker]:
        """All USDT perpetuals of the exchange in one request."""
