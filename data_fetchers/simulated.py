"""
Simulated data fallback — realistic synthetic data for dev/testing.
Used when real API sources are unavailable.
"""
import math
import random
import time
import logging
from datetime import datetime, timezone, timedelta

logger = logging.getLogger(__name__)


class SimulatedFetcher:
    """Generates realistic synthetic data for all three layers."""

    def __init__(self, seed: int = 42):
        self._rng = random.Random(seed)
        # Slowly drifting seed so data changes over time
        self._base_ts = time.time()

    def _drift(self) -> float:
        """Slow random walk anchored to wall clock."""
        elapsed_min = (time.time() - self._base_ts) / 60
        return math.sin(elapsed_min * 0.1) * 0.3

    def generate_onchain(self) -> dict:
        """Simulate CryptoQuant-like on-chain data."""
        drift = self._drift()
        now = datetime.now(timezone.utc)

        # SOPR history (30 days)
        sopr_history = []
        for i in range(30, 0, -1):
            d = now - timedelta(days=i)
            base = 1.0 + drift * 0.05
            val = base + self._rng.gauss(0, 0.03)
            sopr_history.append({
                "date": d.strftime("%Y-%m-%d"),
                "value": round(max(0.85, min(1.15, val)), 4),
            })

        # STH-SOPR (current)
        sth_sopr = 0.97 + drift * 0.06 + self._rng.gauss(0, 0.02)
        sth_sopr = round(max(0.88, min(1.12, sth_sopr)), 4)

        # Exchange netflow history (30 days)
        netflow_history = []
        accum_scores = []
        for i in range(30, 0, -1):
            d = now - timedelta(days=i)
            # Negative = outflow = bullish, positive = inflow = bearish
            nf = (self._rng.gauss(0, 1) - drift * 0.5) * 3000
            netflow_history.append({
                "date": d.strftime("%Y-%m-%d"),
                "value": round(nf, 1),
            })
            # Accumulation score (0-1)
            accum = 0.5 + drift * 0.3 + self._rng.gauss(0, 0.1)
            accum_scores.append(round(max(0, min(1, accum)), 3))

        # 7-day average accumulation
        avg_accum = sum(accum_scores[-7:]) / 7

        return {
            "source": "simulated",
            "available": True,
            "sopr": sopr_history[-1]["value"],
            "sth_sopr": sth_sopr,
            "exchange_netflow": netflow_history[-1]["value"],
            "exchange_reserve": round(2350000 + self._rng.gauss(0, 50000), 0),
            "miner_reserve": round(1830000 + self._rng.gauss(0, 10000), 0),
            "sopr_history": sopr_history,
            "netflow_history": netflow_history,
            "accumulation_score": round(avg_accum, 3),
            "accumulation_scores": accum_scores,
        }

    def generate_derivatives(self) -> dict:
        """Simulate Deribit + CoinGlass derivatives data."""
        drift = self._drift()
        now = datetime.now(timezone.utc)
        btc_price = 92000 + drift * 5000 + self._rng.gauss(0, 1500)

        # GEX profile
        gamma_profile = []
        for offset in range(-8000, 8001, 500):
            strike = round(btc_price / 1000) * 1000 + offset
            # Bell curve centered at spot
            gamma_mag = math.exp(-((offset / 3000) ** 2)) * (4000 + self._rng.gauss(0, 800))
            net_gamma = gamma_mag if offset > 0 else -gamma_mag
            gamma_profile.append({
                "strike": strike,
                "price_label": f"{strike / 1000:.0f}k",
                "net_gamma": round(net_gamma, 2),
                "call_gamma": round(max(0, net_gamma), 2),
                "put_gamma": round(min(0, net_gamma), 2),
                "call_oi": round(abs(gamma_mag) * 0.3),
                "put_oi": round(abs(gamma_mag) * 0.2),
            })

        # Funding + OI history (7 days, hourly)
        funding_oi = []
        for i in range(168, 0, -1):
            t = now - timedelta(hours=i)
            funding = (self._rng.gauss(0, 1) + drift * 0.5) * 0.01
            oi = 20 + drift * 3 + self._rng.gauss(0, 1.5)
            funding_oi.append({
                "timestamp": int(t.timestamp()),
                "date": t.strftime("%m/%d %H:%M"),
                "funding": round(max(-0.05, min(0.05, funding)), 5),
                "oi": round(max(12, oi), 2),
            })

        put_call = 0.42 - drift * 0.1 + self._rng.gauss(0, 0.05)
        basis = 2.0 + drift * 1.5 + self._rng.gauss(0, 0.5)

        return {
            "source": "simulated",
            "available": True,
            "btc_price": round(btc_price, 2),
            "dvol": round(45 + self._rng.gauss(0, 5), 1),
            "gamma_profile": gamma_profile,
            "max_pain": round(btc_price / 1000) * 1000,
            "put_call_ratio": round(max(0.15, min(0.9, put_call)), 3),
            "total_oi_calls": round(150000 + self._rng.gauss(0, 20000)),
            "total_oi_puts": round(80000 + self._rng.gauss(0, 15000)),
            "funding_rate": round(funding_oi[-1]["funding"], 5),
            "open_interest": round(funding_oi[-1]["oi"], 2),
            "funding_oi_history": funding_oi,
            "cme_basis": round(max(0, basis), 2),
            "long_short_ratio": round(1.0 + drift * 0.3 + self._rng.gauss(0, 0.1), 2),
            "liquidations_24h": round(abs(self._rng.gauss(0, 1)) * 50_000_000, 0),
        }

    def generate_macro(self) -> dict:
        """Simulate macro indicators."""
        drift = self._drift()
        fg = int(50 + drift * 20 + self._rng.gauss(0, 8))
        fg = max(5, min(95, fg))
        fg_labels = {
            (0, 25): "Extreme Fear",
            (25, 45): "Fear",
            (45, 55): "Neutral",
            (55, 75): "Greed",
            (75, 100): "Extreme Greed",
        }
        fg_label = "Neutral"
        for (lo, hi), label in fg_labels.items():
            if lo <= fg < hi:
                fg_label = label
                break

        now = datetime.now(timezone.utc)
        fg_history = []
        for i in range(30, 0, -1):
            d = now - timedelta(days=i)
            v = int(50 + drift * 15 + self._rng.gauss(0, 10))
            fg_history.append({
                "timestamp": int(d.timestamp()),
                "value": max(5, min(95, v)),
            })

        return {
            "source": "simulated",
            "available": True,
            "fear_greed": fg,
            "fear_greed_label": fg_label,
            "fear_greed_history": fg_history,
            "ssr": round(9.5 + drift * 2 + self._rng.gauss(0, 1), 2),
            "dxy": round(103 + self._rng.gauss(0, 1.5), 2),
        }
