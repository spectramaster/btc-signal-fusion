"""
Base data fetcher — async HTTP with retry, caching, and graceful fallback.
All concrete fetchers inherit from this.
"""
import httpx
import asyncio
import time
import logging
from abc import ABC, abstractmethod
from typing import Any, Optional

logger = logging.getLogger(__name__)


class BaseFetcher(ABC):
    """Abstract base for all data source fetchers."""

    def __init__(self, name: str, base_url: str, cache_ttl: int = 60):
        self.name = name
        self.base_url = base_url.rstrip("/")
        self.cache_ttl = cache_ttl
        self._cache: dict[str, Any] = {}
        self._cache_ts: dict[str, float] = {}
        self._client: Optional[httpx.AsyncClient] = None
        self._available = True

    async def _get_client(self) -> httpx.AsyncClient:
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(
                base_url=self.base_url,
                timeout=httpx.Timeout(15.0),
                headers=self._default_headers(),
            )
        return self._client

    def _default_headers(self) -> dict:
        return {"Accept": "application/json"}

    async def _request(
        self,
        method: str,
        path: str,
        params: Optional[dict] = None,
        cache_key: Optional[str] = None,
        retries: int = 2,
    ) -> Optional[dict]:
        """HTTP request with cache check, retry, and error handling."""
        # Cache check
        ck = cache_key or f"{method}:{path}:{params}"
        if ck in self._cache:
            age = time.time() - self._cache_ts.get(ck, 0)
            if age < self.cache_ttl:
                return self._cache[ck]

        # Request with retry
        for attempt in range(retries + 1):
            try:
                client = await self._get_client()
                resp = await client.request(method, path, params=params)
                resp.raise_for_status()
                data = resp.json()
                # Update cache
                self._cache[ck] = data
                self._cache_ts[ck] = time.time()
                self._available = True
                return data
            except httpx.HTTPStatusError as e:
                logger.warning(f"[{self.name}] HTTP {e.response.status_code} on {path}")
                if e.response.status_code == 429:  # Rate limit
                    await asyncio.sleep(2 ** attempt)
                    continue
                # Non-retriable HTTP errors should mark source unhealthy
                self._available = False
                return None
            except (httpx.RequestError, Exception) as e:
                logger.warning(f"[{self.name}] Request error (attempt {attempt+1}): {e}")
                if attempt < retries:
                    await asyncio.sleep(1)
                continue

        self._available = False
        logger.error(f"[{self.name}] All retries failed for {path}")
        return None

    async def get(self, path: str, params: Optional[dict] = None, **kw) -> Optional[dict]:
        return await self._request("GET", path, params=params, **kw)

    @abstractmethod
    async def fetch(self) -> dict:
        """Fetch all relevant data from this source. Returns structured dict."""
        ...

    @property
    def is_available(self) -> bool:
        return self._available

    async def close(self):
        if self._client and not self._client.is_closed:
            await self._client.aclose()
