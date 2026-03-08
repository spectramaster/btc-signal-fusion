"""
CryptoQuant API.
Fetches: SOPR, STH-SOPR (if available), exchange netflow, exchange reserve, miner reserve.
"""
import asyncio
import logging
from typing import Any, Optional

import httpx

from .base import BaseFetcher

logger = logging.getLogger(__name__)


class CryptoQuantFetcher(BaseFetcher):
    def __init__(self, api_key: Optional[str] = None):
        super().__init__(
            name="CryptoQuant",
            base_url="https://api.cryptoquant.com/v1",
            cache_ttl=120,  # On-chain data updates slowly
        )
        self.api_key = api_key
        self._plan_limited = False
        self._not_implemented = False
        self._known_paths: Optional[set[str]] = None

    def _default_headers(self) -> dict:
        headers = {"Accept": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        return headers

    @property
    def reason_codes(self) -> list[str]:
        reasons = []
        if self._plan_limited:
            reasons.append("plan_limited")
        if self._not_implemented:
            reasons.append("not_implemented")
        return reasons

    @staticmethod
    def _to_float(val: Any) -> Optional[float]:
        try:
            if val is None:
                return None
            return float(val)
        except (TypeError, ValueError):
            return None

    async def _request_json(self, path: str, params: Optional[dict] = None, retries: int = 1) -> Optional[dict]:
        for attempt in range(retries + 1):
            try:
                client = await self._get_client()
                resp = await client.get(path, params=params)

                if resp.status_code == 403:
                    self._plan_limited = True
                    self._available = False
                    logger.info(f"[CryptoQuant] Forbidden for {path} (plan/authority limited)")
                    return None
                if resp.status_code == 404:
                    self._not_implemented = True
                    logger.info(f"[CryptoQuant] Endpoint not found: {path}")
                    return None
                if resp.status_code == 429 and attempt < retries:
                    await asyncio.sleep(2 ** attempt)
                    continue

                resp.raise_for_status()
                payload = resp.json()
                if not isinstance(payload, dict):
                    return None

                status_obj = payload.get("status") if isinstance(payload.get("status"), dict) else {}
                code = status_obj.get("code")
                if code == 403:
                    self._plan_limited = True
                    self._available = False
                    logger.info(f"[CryptoQuant] Forbidden payload for {path}: {status_obj.get('description')}")
                    return None
                if code not in (None, 0, 200):
                    logger.info(f"[CryptoQuant] API status {code} on {path}: {status_obj.get('message')}")
                    return None

                self._available = True
                return payload
            except httpx.HTTPStatusError as e:
                logger.warning(f"[CryptoQuant] HTTP {e.response.status_code} on {path}")
                if e.response.status_code in (429, 500, 502, 503, 504) and attempt < retries:
                    await asyncio.sleep(2 ** attempt)
                    continue
                self._available = False
                return None
            except Exception as e:
                logger.warning(f"[CryptoQuant] Request error (attempt {attempt+1}) on {path}: {e}")
                if attempt < retries:
                    await asyncio.sleep(1)
                    continue
                self._available = False
                return None
        self._available = False
        return None

    async def _ensure_discovery(self) -> None:
        if self._known_paths is not None:
            return
        payload = await self._request_json("/discovery/endpoints")
        known: set[str] = set()
        if payload and isinstance(payload.get("result"), dict):
            data = payload["result"].get("data", [])
            if isinstance(data, list):
                for item in data:
                    if not isinstance(item, dict):
                        continue
                    p = item.get("path")
                    if isinstance(p, str) and p.startswith("/v1/"):
                        known.add(p[3:])  # drop '/v1'
                    elif isinstance(p, str):
                        known.add(p)
        self._known_paths = known

    def _path_available(self, path: str) -> bool:
        if self._known_paths is None:
            return True
        if not self._known_paths:
            return True
        return path in self._known_paths

    @staticmethod
    def _rows(payload: Optional[dict]) -> list[dict]:
        if not payload:
            return []
        result = payload.get("result")
        if not isinstance(result, dict):
            return []
        data = result.get("data", [])
        if isinstance(data, list):
            return [x for x in data if isinstance(x, dict)]
        return []

    async def fetch(self) -> dict:
        """Fetch all on-chain indicators."""
        result = {
            "source": "cryptoquant",
            "available": False,
            "plan_limited": False,
            "not_implemented": False,
            "sopr": None,
            "sth_sopr": None,
            "exchange_netflow": None,
            "exchange_reserve": None,
            "miner_reserve": None,
            "sopr_history": [],
            "netflow_history": [],
        }

        self._plan_limited = False
        self._not_implemented = False

        if not self.api_key:
            logger.info("[CryptoQuant] No API key — skipping")
            self._available = False
            return result

        await self._ensure_discovery()

        # 1. SOPR
        if self._path_available("/btc/market-indicator/sopr"):
            sopr_data = await self._request_json(
                "/btc/market-indicator/sopr",
                params={"window": "day", "limit": 30},
            )
            entries = self._rows(sopr_data)
            if entries:
                last = entries[-1]
                result["sopr"] = self._to_float(last.get("sopr") or last.get("value"))
                result["sopr_history"] = [
                    {
                        "date": e.get("date"),
                        "value": self._to_float(e.get("sopr") or e.get("value")),
                    }
                    for e in entries
                    if self._to_float(e.get("sopr") or e.get("value")) is not None
                ]

        # 2. STH-SOPR (only if explicit endpoint exists on current API)
        if self._path_available("/btc/market-indicator/sopr-short-term-holders"):
            sth_data = await self._request_json(
                "/btc/market-indicator/sopr-short-term-holders",
                params={"window": "day", "limit": 30},
            )
            entries = self._rows(sth_data)
            if entries:
                last = entries[-1]
                result["sth_sopr"] = self._to_float(
                    last.get("sthSopr")
                    or last.get("sth_sopr")
                    or last.get("shortTermHolderSopr")
                    or last.get("sopr")
                )
        else:
            self._not_implemented = True

        # 3. Exchange Netflow
        if self._path_available("/btc/exchange-flows/netflow"):
            flow_data = await self._request_json(
                "/btc/exchange-flows/netflow",
                params={"window": "day", "limit": 30},
            )
            entries = self._rows(flow_data)
            if entries:
                result["exchange_netflow"] = self._to_float(entries[-1].get("netflow") or entries[-1].get("value"))
                result["netflow_history"] = [
                    {
                        "date": e.get("date"),
                        "value": self._to_float(e.get("netflow") or e.get("value")),
                    }
                    for e in entries
                    if self._to_float(e.get("netflow") or e.get("value")) is not None
                ]

        # 4. Exchange Reserve
        if self._path_available("/btc/exchange-flows/reserve"):
            reserve_data = await self._request_json(
                "/btc/exchange-flows/reserve",
                params={"window": "day", "limit": 7},
            )
            entries = self._rows(reserve_data)
            if entries:
                result["exchange_reserve"] = self._to_float(entries[-1].get("reserve") or entries[-1].get("value"))

        # 5. Miner Reserve
        if self._path_available("/btc/miner-flows/reserve"):
            miner_data = await self._request_json(
                "/btc/miner-flows/reserve",
                params={"window": "day", "limit": 7},
            )
            entries = self._rows(miner_data)
            if entries:
                result["miner_reserve"] = self._to_float(entries[-1].get("reserve") or entries[-1].get("value"))

        result["available"] = any(
            v is not None for v in (
                result["sopr"],
                result["sth_sopr"],
                result["exchange_netflow"],
                result["exchange_reserve"],
                result["miner_reserve"],
            )
        )
        result["plan_limited"] = self._plan_limited
        result["not_implemented"] = self._not_implemented
        self._available = result["available"]

        if result["available"]:
            logger.info(
                f"[CryptoQuant] Data loaded — "
                f"SOPR={result['sopr']}, "
                f"STH={result['sth_sopr']}, "
                f"Netflow={result['exchange_netflow']}"
            )
        elif self._plan_limited:
            logger.info("[CryptoQuant] API key is valid but plan has no authority for requested on-chain metrics")

        return result
