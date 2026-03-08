"""
Deribit Public API — no key required.
Fetches: options chain, computes GEX, max pain, put/call ratio, DVOL, basis proxy.
Docs: https://docs.deribit.com/
"""
import math
import logging
from datetime import datetime, timezone
from typing import Optional
from .base import BaseFetcher

logger = logging.getLogger(__name__)


class DeribitFetcher(BaseFetcher):
    def __init__(self):
        super().__init__(
            name="Deribit",
            base_url="https://www.deribit.com/api/v2",
            cache_ttl=30,
        )

    async def fetch(self) -> dict:
        """Fetch all derivatives data from Deribit."""
        result = {
            "source": "deribit",
            "available": False,
            "btc_price": None,
            "dvol": None,
            "cme_basis": None,
            "options": {},
            "gamma_profile": [],
            "max_pain": None,
            "put_call_ratio": None,
            "total_oi_calls": 0,
            "total_oi_puts": 0,
        }

        # 1. Get BTC index price
        price_data = await self.get("/public/get_index_price", params={"index_name": "btc_usd"})
        if not price_data or "result" not in price_data:
            logger.warning("[Deribit] Cannot fetch index price")
            return result

        btc_price = price_data["result"]["index_price"]
        result["btc_price"] = btc_price

        now_ts = int(datetime.now(timezone.utc).timestamp() * 1000)
        one_year_ms = 365 * 24 * 60 * 60 * 1000

        # 2. Get DVOL (BTC volatility index)
        dvol_data = await self.get(
            "/public/get_volatility_index_data",
            params={
                "currency": "BTC",
                "resolution": "1D",
                "start_timestamp": max(0, now_ts - one_year_ms),
                "end_timestamp": now_ts,
            },
        )
        if dvol_data and "result" in dvol_data:
            data_points = dvol_data["result"].get("data", [])
            if data_points:
                result["dvol"] = data_points[-1][4]  # close value

        # 3. Deribit futures basis proxy (annualized, %)
        # Uses nearest dated BTC future as proxy for CME basis direction/magnitude.
        futures_data = await self.get(
            "/public/get_instruments",
            params={"currency": "BTC", "kind": "future", "expired": "false"},
        )
        if futures_data and "result" in futures_data:
            futures = []
            for inst in futures_data["result"]:
                name = inst.get("instrument_name", "")
                exp = inst.get("expiration_timestamp")
                if not name or name == "BTC-PERPETUAL" or not isinstance(exp, int):
                    continue
                days_out = (exp - now_ts) / (86400 * 1000)
                if days_out > 1:
                    futures.append((exp, name, days_out))

            if futures:
                preferred = [f for f in futures if 5 <= f[2] <= 120]
                target = min(preferred, key=lambda x: x[0]) if preferred else min(futures, key=lambda x: x[0])
                _, fut_name, days_to_expiry = target
                fut_summary = await self.get(
                    "/public/get_book_summary_by_instrument",
                    params={"instrument_name": fut_name},
                )
                if fut_summary and "result" in fut_summary and fut_summary["result"]:
                    s = fut_summary["result"][0]
                    fut_price = (
                        s.get("mark_price")
                        or s.get("last")
                        or s.get("last_price")
                        or s.get("mid_price")
                    )
                    try:
                        fut_price = float(fut_price)
                        if btc_price > 0 and days_to_expiry > 0:
                            basis = ((fut_price - btc_price) / btc_price) * (365 / days_to_expiry) * 100
                            # Basic sanity clamp: keep only realistic annualized ranges.
                            if -200 < basis < 200:
                                result["cme_basis"] = round(basis, 2)
                    except (TypeError, ValueError, ZeroDivisionError):
                        pass

        # 4. Get all BTC option instruments
        instruments_data = await self.get(
            "/public/get_instruments",
            params={"currency": "BTC", "kind": "option", "expired": "false"},
        )
        if not instruments_data or "result" not in instruments_data:
            return result

        instruments = instruments_data["result"]

        # 5. Find the nearest monthly expiry (most liquid)
        expiries = set()
        for inst in instruments:
            exp = inst["expiration_timestamp"]
            # Only consider expiries > 1 day and < 45 days out
            days_out = (exp - now_ts) / (86400 * 1000)
            if 1 < days_out < 45:
                expiries.add(exp)

        if not expiries:
            return result

        # Pick the nearest expiry with enough instruments
        target_expiry = min(expiries)

        # Filter instruments for target expiry
        target_instruments = [
            i for i in instruments if i["expiration_timestamp"] == target_expiry
        ]

        # 6. Fetch book summaries for these instruments (batch)
        calls_oi = 0
        puts_oi = 0
        strike_data = {}  # strike -> {call_oi, put_oi, call_gamma, put_gamma}

        for inst in target_instruments:
            name = inst["instrument_name"]
            strike = inst["strike"]
            opt_type = inst["option_type"]  # "call" or "put"

            summary = await self.get(
                "/public/get_book_summary_by_instrument",
                params={"instrument_name": name},
            )
            if not summary or "result" not in summary:
                continue

            s = summary["result"][0]
            oi = s.get("open_interest", 0)
            mark_iv = s.get("mark_iv", 0)

            if strike not in strike_data:
                strike_data[strike] = {"call_oi": 0, "put_oi": 0, "call_gamma": 0, "put_gamma": 0}

            # Approximate gamma using BSM
            gamma = self._approx_gamma(btc_price, strike, mark_iv / 100, days_to_expiry=(target_expiry - now_ts) / (86400 * 1000))

            if opt_type == "call":
                calls_oi += oi
                strike_data[strike]["call_oi"] = oi
                strike_data[strike]["call_gamma"] = gamma * oi * btc_price * 0.01  # dollar gamma
            else:
                puts_oi += oi
                strike_data[strike]["put_oi"] = oi
                strike_data[strike]["put_gamma"] = -gamma * oi * btc_price * 0.01  # negative for puts

        result["total_oi_calls"] = calls_oi
        result["total_oi_puts"] = puts_oi
        result["put_call_ratio"] = round(puts_oi / calls_oi, 3) if calls_oi > 0 else None

        # 7. Compute GEX profile (aggregate gamma by strike)
        gamma_profile = []
        for strike in sorted(strike_data.keys()):
            d = strike_data[strike]
            net_gamma = d["call_gamma"] + d["put_gamma"]
            gamma_profile.append({
                "strike": strike,
                "price_label": f"{strike / 1000:.0f}k",
                "call_gamma": round(d["call_gamma"], 2),
                "put_gamma": round(d["put_gamma"], 2),
                "net_gamma": round(net_gamma, 2),
                "call_oi": d["call_oi"],
                "put_oi": d["put_oi"],
            })

        # Filter to strikes within ±15% of spot
        gamma_profile = [
            g for g in gamma_profile
            if btc_price * 0.85 <= g["strike"] <= btc_price * 1.15
        ]
        result["gamma_profile"] = gamma_profile

        # 8. Max Pain calculation
        result["max_pain"] = self._calc_max_pain(strike_data, btc_price)

        result["available"] = True
        result["expiry_date"] = datetime.fromtimestamp(
            target_expiry / 1000, tz=timezone.utc
        ).strftime("%Y-%m-%d")

        return result

    @staticmethod
    def _approx_gamma(spot: float, strike: float, iv: float, days_to_expiry: float) -> float:
        """Approximate BSM gamma. Good enough for GEX profile."""
        if iv <= 0 or days_to_expiry <= 0 or spot <= 0:
            return 0.0
        t = days_to_expiry / 365.0
        sqrt_t = math.sqrt(t)
        try:
            d1 = (math.log(spot / strike) + (0.5 * iv**2) * t) / (iv * sqrt_t)
            gamma = math.exp(-0.5 * d1**2) / (spot * iv * sqrt_t * math.sqrt(2 * math.pi))
            return gamma
        except (ValueError, ZeroDivisionError):
            return 0.0

    @staticmethod
    def _calc_max_pain(strike_data: dict, spot: float) -> Optional[float]:
        """Max pain = strike where total option holder loss is maximized."""
        if not strike_data:
            return None
        min_pain = float("inf")
        max_pain_strike = None
        strikes = sorted(strike_data.keys())
        for test_strike in strikes:
            total_pain = 0
            for s, d in strike_data.items():
                # Call holders lose if price < strike
                if test_strike < s:
                    total_pain += 0  # calls expire worthless, no loss beyond premium
                else:
                    total_pain += (test_strike - s) * d["call_oi"]
                # Put holders lose if price > strike
                if test_strike > s:
                    total_pain += 0
                else:
                    total_pain += (s - test_strike) * d["put_oi"]
            if total_pain < min_pain:
                min_pain = total_pain
                max_pain_strike = test_strike
        return max_pain_strike
