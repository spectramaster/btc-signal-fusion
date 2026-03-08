"""
CoinGlass API V4 — free tier available with API key.
Fetches: funding rates, open interest, liquidations, long/short ratio.
Docs: https://docs.coinglass.com/reference/getting-started-with-your-api
"""
import logging
from typing import Any, Optional
from .base import BaseFetcher

logger = logging.getLogger(__name__)


class CoinGlassFetcher(BaseFetcher):
    def __init__(self, api_key: Optional[str] = None):
        super().__init__(
            name="CoinGlass",
            base_url="https://open-api-v4.coinglass.com",
            cache_ttl=30,
        )
        self.api_key = api_key
        self._plan_limited = False
        self._not_implemented = False

    @property
    def reason_codes(self) -> list[str]:
        reasons = []
        if self._plan_limited:
            reasons.append("plan_limited")
        if self._not_implemented:
            reasons.append("not_implemented")
        return reasons

    def _default_headers(self) -> dict:
        headers = {"Accept": "application/json"}
        if self.api_key:
            # V4 docs commonly use CG-API-KEY. Keep coinglassSecret for compatibility.
            headers["CG-API-KEY"] = self.api_key
            headers["coinglassSecret"] = self.api_key
        return headers

    @staticmethod
    def _is_success(payload: dict[str, Any]) -> bool:
        if not isinstance(payload, dict):
            return False
        if payload.get("success") is True:
            return True
        code = payload.get("code")
        if code is None:
            return "data" in payload
        try:
            return int(code) in (0, 200)
        except (TypeError, ValueError):
            return False

    @staticmethod
    def _extract_data(payload: dict[str, Any]) -> Any:
        if not isinstance(payload, dict):
            return None
        if "data" in payload:
            return payload.get("data")
        return payload.get("result")

    def _extract_entries(self, endpoint: str, payload: Optional[dict]) -> list[dict]:
        if not payload:
            return []
        if not self._is_success(payload):
            code = payload.get("code")
            msg = payload.get("msg") or payload.get("message")
            if code is not None and str(code) == "401" and isinstance(msg, str) and "upgrade plan" in msg.lower():
                self._plan_limited = True
            if code is not None and str(code) == "404":
                self._not_implemented = True
            if code is not None:
                logger.info(f"[CoinGlass] {endpoint} unavailable: code={code}, msg={msg}")
            return []
        data = self._extract_data(payload)
        if isinstance(data, list):
            return [d for d in data if isinstance(d, dict)]
        if isinstance(data, dict):
            return [data]
        return []

    async def fetch(self) -> dict:
        """Fetch funding rates, OI, and liquidation data."""
        result = {
            "source": "coinglass",
            "available": False,
            "plan_limited": False,
            "not_implemented": False,
            "funding_rate": None,
            "open_interest": None,
            "long_short_ratio": None,
            "liquidations_24h": None,
            "funding_oi_history": [],
        }
        self._plan_limited = False
        self._not_implemented = False

        if not self.api_key:
            logger.info("[CoinGlass] No API key — skipping")
            return result

        # 1. Funding Rate — exchange list (current rates across exchanges)
        funding_endpoint = "/api/futures/funding-rate/exchange-list"
        funding = await self.get(
            funding_endpoint,
            params={"symbol": "BTC"},
        )
        rates = self._extract_entries(funding_endpoint, funding)
        total_rate = 0.0
        count = 0
        for item in rates:
            r = item.get("rate") or item.get("fundingRate")
            if r is not None:
                try:
                    total_rate += float(r)
                    count += 1
                except (ValueError, TypeError):
                    pass
        if count > 0:
            result["funding_rate"] = round(total_rate / count, 6)
            result["available"] = True
            logger.info(f"[CoinGlass] Funding rate: {result['funding_rate']} (avg of {count} exchanges)")

        # 2. Open Interest — exchange list (current snapshot)
        oi_endpoint = "/api/futures/open-interest/exchange-list"
        oi_data = await self.get(
            oi_endpoint,
            params={"symbol": "BTC"},
        )
        entries = self._extract_entries(oi_endpoint, oi_data)
        if entries:
            total_oi = 0.0
            for e in entries:
                v = e.get("openInterest")
                if v is None:
                    v = e.get("open_interest")
                try:
                    total_oi += float(v or 0)
                except (TypeError, ValueError):
                    pass
            if total_oi > 0:
                result["open_interest"] = round(total_oi / 1e9, 2)
                result["available"] = True

        # 3. Funding Rate OHLC History (for sparkline + divergence analysis)
        fr_hist_endpoint = "/api/futures/funding-rate/oi-weight-history"
        fr_hist = await self.get(
            fr_hist_endpoint,
            params={"symbol": "BTC", "interval": "h8", "limit": 90},
        )
        entries = self._extract_entries(fr_hist_endpoint, fr_hist)
        for e in entries:
            ts = e.get("t") or e.get("time") or e.get("timestamp")
            rate = e.get("c") or e.get("close") or e.get("value") or e.get("rate") or e.get("fundingRate")
            if ts and rate is not None:
                try:
                    result["funding_oi_history"].append({
                        "timestamp": int(ts),
                        "funding": float(rate),
                        "oi": float(e.get("openInterest") or e.get("oi") or result.get("open_interest") or 0),
                    })
                except (TypeError, ValueError):
                    continue

        # 4. Long/Short Ratio
        ls_endpoint = "/api/futures/global-long-short-account-ratio/history"
        ls_data = await self.get(
            ls_endpoint,
            params={"symbol": "BTC", "interval": "1h", "limit": 1},
        )
        entries = self._extract_entries(ls_endpoint, ls_data)
        if entries:
            latest = entries[-1]
            ratio = latest.get("longShortRatio")
            if ratio is None:
                long_rate = latest.get("longRate")
                short_rate = latest.get("shortRate")
                try:
                    if long_rate is not None and short_rate not in (None, 0, 0.0):
                        ratio = float(long_rate) / float(short_rate)
                except (TypeError, ValueError, ZeroDivisionError):
                    ratio = None
            if ratio is not None:
                try:
                    result["long_short_ratio"] = round(float(ratio), 3)
                    result["available"] = True
                except (TypeError, ValueError):
                    pass

        # 5. Liquidation — aggregated history
        liq_endpoint = "/api/futures/liquidation/aggregated-history"
        liq_data = await self.get(
            liq_endpoint,
            params={"symbol": "BTC", "interval": "1h", "limit": 24},
        )
        entries = self._extract_entries(liq_endpoint, liq_data)
        if entries:
            total_liq = 0.0
            for e in entries:
                long_liq = e.get("longLiquidationUsd") or e.get("buyVolUsd") or e.get("longLiquidation") or 0
                short_liq = e.get("shortLiquidationUsd") or e.get("sellVolUsd") or e.get("shortLiquidation") or 0
                try:
                    total_liq += float(long_liq) + float(short_liq)
                except (TypeError, ValueError):
                    continue
            if total_liq > 0:
                result["liquidations_24h"] = round(total_liq, 2)

        if result["available"]:
            logger.info(
                f"[CoinGlass] Data loaded — "
                f"FR={result['funding_rate']}, "
                f"OI={result['open_interest']}B, "
                f"L/S={result['long_short_ratio']}"
            )
        else:
            self._available = False
        result["plan_limited"] = self._plan_limited
        result["not_implemented"] = self._not_implemented

        return result
