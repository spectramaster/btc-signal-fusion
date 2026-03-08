"""
Binance Futures Public API — no key required.
Fetches: funding rate, open interest, global long/short ratio.
"""
import asyncio
import bisect
import logging
import time
from typing import Any, Optional

import httpx

from .base import BaseFetcher

logger = logging.getLogger(__name__)


class BinanceFetcher(BaseFetcher):
    def __init__(self):
        super().__init__(
            name="Binance",
            base_url="https://fapi.binance.com",
            cache_ttl=30,
        )
        self._restricted = False
        self._restricted_log_cooldown_sec = 300
        self._restricted_last_log_at = 0.0

    @property
    def reason_codes(self) -> list[str]:
        reasons = []
        if self._restricted:
            reasons.append("geo_blocked")
        return reasons

    def _log_restricted(self, reason: str, path: str) -> None:
        now = time.time()
        if now - self._restricted_last_log_at < self._restricted_log_cooldown_sec:
            return
        self._restricted_last_log_at = now
        logger.warning(
            f"[Binance] Geo-restricted ({reason}) for {path}; "
            f"suppressing repeats for {self._restricted_log_cooldown_sec}s"
        )

    @staticmethod
    def _to_float(val: Any) -> Optional[float]:
        try:
            if val is None:
                return None
            return float(val)
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _to_int(val: Any) -> Optional[int]:
        try:
            if val is None:
                return None
            return int(val)
        except (TypeError, ValueError):
            return None

    async def _get_json(self, path: str, params: Optional[dict] = None, retries: int = 2) -> Optional[Any]:
        for attempt in range(retries + 1):
            try:
                client = await self._get_client()
                resp = await client.get(path, params=params)

                if resp.status_code == 451:
                    self._restricted = True
                    self._available = False
                    self._log_restricted("451", path)
                    return None

                resp.raise_for_status()
                data = resp.json()

                if isinstance(data, dict):
                    msg = str(data.get("msg", "")).lower()
                    if "restricted location" in msg:
                        self._restricted = True
                        self._available = False
                        self._log_restricted("restricted location", path)
                        return None
                    if "code" in data and "msg" in data and data.get("symbol") is None:
                        code = data.get("code")
                        if code not in (0, "0", None):
                            logger.warning(f"[Binance] API error on {path}: code={code}, msg={data.get('msg')}")
                            return None

                self._available = True
                return data
            except httpx.HTTPStatusError as e:
                logger.warning(f"[Binance] HTTP {e.response.status_code} on {path}")
                if e.response.status_code in (429, 500, 502, 503, 504) and attempt < retries:
                    await asyncio.sleep(2 ** attempt)
                    continue
                return None
            except Exception as e:
                logger.warning(f"[Binance] Request error (attempt {attempt+1}) on {path}: {e}")
                if attempt < retries:
                    await asyncio.sleep(1)
                    continue
                return None
        self._available = False
        return None

    async def fetch(self) -> dict:
        result = {
            "source": "binance",
            "available": False,
            "restricted": False,
            "funding_rate": None,
            "open_interest": None,  # USD billions
            "long_short_ratio": None,
            "funding_oi_history": [],
        }

        self._restricted = False

        # 1) Current funding + mark price
        premium = await self._get_json("/fapi/v1/premiumIndex", params={"symbol": "BTCUSDT"})
        mark_price = None
        if isinstance(premium, dict):
            mark_price = self._to_float(premium.get("markPrice"))
            fr = self._to_float(premium.get("lastFundingRate"))
            if fr is not None:
                result["funding_rate"] = round(fr, 6)

        # 2) Current open interest (contract units -> USD with mark price)
        oi_now = await self._get_json("/fapi/v1/openInterest", params={"symbol": "BTCUSDT"})
        if isinstance(oi_now, dict):
            contracts = self._to_float(oi_now.get("openInterest"))
            if contracts is not None and mark_price:
                result["open_interest"] = round((contracts * mark_price) / 1e9, 2)

        # 3) Global long/short ratio
        ls_hist = await self._get_json(
            "/futures/data/globalLongShortAccountRatio",
            params={"symbol": "BTCUSDT", "period": "1h", "limit": 30},
        )
        if isinstance(ls_hist, list) and ls_hist:
            latest = ls_hist[-1]
            ratio = self._to_float(latest.get("longShortRatio"))
            if ratio is not None:
                result["long_short_ratio"] = round(ratio, 3)

        # 4) Funding/OI history for divergence indicator
        funding_hist = await self._get_json("/fapi/v1/fundingRate", params={"symbol": "BTCUSDT", "limit": 100})
        oi_hist = await self._get_json(
            "/futures/data/openInterestHist",
            params={"symbol": "BTCUSDT", "period": "1h", "limit": 100},
        )

        oi_points: list[tuple[int, float]] = []
        if isinstance(oi_hist, list):
            for row in oi_hist:
                if not isinstance(row, dict):
                    continue
                ts = self._to_int(row.get("timestamp"))
                oi_value = self._to_float(row.get("sumOpenInterestValue"))
                if oi_value is None:
                    contracts = self._to_float(row.get("sumOpenInterest"))
                    if contracts is not None and mark_price:
                        oi_value = contracts * mark_price
                if ts is not None and oi_value is not None:
                    oi_points.append((ts, oi_value / 1e9))

        oi_ts = [p[0] for p in oi_points]

        def oi_at(ts: int) -> float:
            if not oi_points:
                return float(result.get("open_interest") or 0.0)
            i = bisect.bisect_right(oi_ts, ts) - 1
            if i < 0:
                i = 0
            return oi_points[i][1]

        if isinstance(funding_hist, list):
            for row in funding_hist:
                if not isinstance(row, dict):
                    continue
                ts = self._to_int(row.get("fundingTime"))
                fr = self._to_float(row.get("fundingRate"))
                if ts is None or fr is None:
                    continue
                result["funding_oi_history"].append({
                    "timestamp": ts,
                    "funding": fr,
                    "oi": round(oi_at(ts), 4),
                })

        has_core = any(
            v is not None for v in (
                result["funding_rate"],
                result["open_interest"],
                result["long_short_ratio"],
            )
        )
        result["available"] = has_core
        result["restricted"] = self._restricted

        if has_core:
            logger.info(
                f"[Binance] Data loaded — "
                f"FR={result['funding_rate']}, "
                f"OI={result['open_interest']}B, "
                f"L/S={result['long_short_ratio']}"
            )
        elif self._restricted:
            logger.info("[Binance] Futures API is geo-restricted in current environment")
        else:
            self._available = False

        return result
