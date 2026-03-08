"""
Signal Engine — the brain of the system.

Orchestrates data fetching, indicator computation, layer scoring,
and multi-layer fusion with cross-validation.
"""
import asyncio
import logging
from datetime import datetime, timezone
from typing import Optional

from config import settings
from data_fetchers import (
    DeribitFetcher,
    BinanceFetcher,
    CoinGlassFetcher,
    CryptoQuantFetcher,
    MacroFetcher,
    SimulatedFetcher,
)
from .models import (
    FusionResult,
    LayerSignal,
    IndicatorResult,
    SignalType,
    ConfidenceLevel,
    DataStatus,
)
from .indicators import compute_layer_indicators

logger = logging.getLogger(__name__)


class SignalEngine:
    """
    Core engine that:
    1. Fetches data from all sources (with fallback)
    2. Computes indicators per layer
    3. Scores each layer
    4. Fuses into a single consensus signal
    """

    def __init__(self):
        # ── Data Fetchers ──
        self.deribit = DeribitFetcher()
        self.binance = BinanceFetcher()
        self.coinglass = CoinGlassFetcher(api_key=settings.coinglass_api_key)
        self.cryptoquant = CryptoQuantFetcher(api_key=settings.cryptoquant_api_key)
        self.macro = MacroFetcher()
        self.simulated = SimulatedFetcher()

        # ── State ──
        self._last_data: dict = {}
        self._last_result: Optional[FusionResult] = None
        self._last_fetch_time: Optional[datetime] = None
        self._source_status: dict[str, DataStatus] = {}

    async def refresh(self) -> FusionResult:
        """Full refresh: fetch all data → compute → fuse → return."""
        data = await self._fetch_all()
        result = self._compute(data)
        self._last_data = data
        self._last_result = result
        self._last_fetch_time = datetime.now(timezone.utc)
        return result

    async def get_latest(self) -> FusionResult:
        """Return cached result or refresh if stale."""
        if self._last_result is None:
            return await self.refresh()
        return self._last_result

    async def _fetch_all(self) -> dict:
        """
        Fetch from all sources concurrently.
        Falls back to simulated data for any source that fails.
        """
        data = {
            "onchain": {},
            "derivatives": {},
            "macro": {},
            "sources_used": [],
            "sources_simulated": [],
        }

        # Fetch all concurrently
        results = await asyncio.gather(
            self._fetch_onchain(),
            self._fetch_derivatives(),
            self._fetch_macro(),
            return_exceptions=True,
        )

        for i, (layer_name, layer_data) in enumerate(
            [("onchain", results[0]), ("derivatives", results[1]), ("macro", results[2])]
        ):
            if isinstance(layer_data, Exception):
                logger.error(f"Layer {layer_name} fetch failed: {layer_data}")
                layer_data = self._fallback(layer_name)
                data["sources_simulated"].append(layer_name)
            elif not layer_data.get("available", False):
                fallback = self._fallback(layer_name)
                # Keep reason/flags from upstream source, but keep simulated source identity.
                carry = {
                    k: v
                    for k, v in layer_data.items()
                    if v is not None and k not in {"source", "available"}
                }
                layer_data = {
                    **fallback,
                    **carry,
                    "source": "simulated",
                    "upstream_source": layer_data.get("source", layer_name),
                    "available": False,
                }
                data["sources_simulated"].append(layer_name)
            else:
                data["sources_used"].append(layer_data.get("source", layer_name))
            data[layer_name] = layer_data

        return data

    async def _fetch_onchain(self) -> dict:
        """Fetch on-chain data from CryptoQuant."""
        return await self.cryptoquant.fetch()

    async def _fetch_derivatives(self) -> dict:
        """Fetch derivatives data from Deribit + Binance + CoinGlass, merge."""
        deribit_data, binance_data, coinglass_data = await asyncio.gather(
            self.deribit.fetch(),
            self.binance.fetch(),
            self.coinglass.fetch(),
            return_exceptions=True,
        )

        merged = {"source": "live", "available": False}
        source_parts = []

        # Merge Deribit data
        if isinstance(deribit_data, dict) and deribit_data.get("available"):
            merged.update({
                "btc_price": deribit_data.get("btc_price"),
                "dvol": deribit_data.get("dvol"),
                "gamma_profile": deribit_data.get("gamma_profile", []),
                "max_pain": deribit_data.get("max_pain"),
                "put_call_ratio": deribit_data.get("put_call_ratio"),
                "cme_basis": deribit_data.get("cme_basis"),
                "total_oi_calls": deribit_data.get("total_oi_calls"),
                "total_oi_puts": deribit_data.get("total_oi_puts"),
            })
            merged["available"] = True
            source_parts.append("deribit")

        # Merge Binance data (free baseline for FR/OI/L-S)
        if isinstance(binance_data, dict):
            merged["binance_restricted"] = bool(binance_data.get("restricted", False))
            if binance_data.get("available"):
                merged.update({
                    "funding_rate": binance_data.get("funding_rate"),
                    "open_interest": binance_data.get("open_interest"),
                    "long_short_ratio": binance_data.get("long_short_ratio"),
                    "funding_oi_history": binance_data.get("funding_oi_history", []),
                })
                merged["available"] = True
                source_parts.append("binance")

        # Merge CoinGlass data (paid tier overrides Binance for aggregated market view)
        if isinstance(coinglass_data, dict):
            merged["coinglass_plan_limited"] = bool(coinglass_data.get("plan_limited", False))
            merged["coinglass_not_implemented"] = bool(coinglass_data.get("not_implemented", False))
            if coinglass_data.get("available"):
                if coinglass_data.get("funding_rate") is not None:
                    merged["funding_rate"] = coinglass_data.get("funding_rate")
                if coinglass_data.get("open_interest") is not None:
                    merged["open_interest"] = coinglass_data.get("open_interest")
                if coinglass_data.get("long_short_ratio") is not None:
                    merged["long_short_ratio"] = coinglass_data.get("long_short_ratio")
                if coinglass_data.get("liquidations_24h") is not None:
                    merged["liquidations_24h"] = coinglass_data.get("liquidations_24h")
                if coinglass_data.get("funding_oi_history"):
                    merged["funding_oi_history"] = coinglass_data.get("funding_oi_history", [])
                merged["available"] = True
                source_parts.append("coinglass")

        if source_parts:
            merged["source"] = "+".join(source_parts)
        deriv_reasons = []
        if merged.get("binance_restricted"):
            deriv_reasons.append("geo_blocked")
        if merged.get("coinglass_plan_limited"):
            deriv_reasons.append("plan_limited")
        if merged.get("coinglass_not_implemented"):
            deriv_reasons.append("not_implemented")
        merged["reason_codes"] = sorted(set(deriv_reasons))

        return merged

    async def _fetch_macro(self) -> dict:
        """Fetch macro data."""
        macro_data = await self.macro.fetch()
        # SSR needs to be computed or fetched separately
        # For now, include placeholder — can be extended
        if macro_data.get("available"):
            macro_data.setdefault("ssr", None)
            macro_data.setdefault("dxy", None)
        return macro_data

    def _fallback(self, layer: str) -> dict:
        """Generate simulated fallback data for a layer."""
        if layer == "onchain":
            return self.simulated.generate_onchain()
        elif layer == "derivatives":
            return self.simulated.generate_derivatives()
        elif layer == "macro":
            return self.simulated.generate_macro()
        return {}

    def _compute(self, data: dict) -> FusionResult:
        """Run all indicators, score layers, and fuse."""
        layers = []

        # ── Layer 1: On-Chain ──
        onchain_indicators = compute_layer_indicators("onchain", data["onchain"])
        l1_score = self._score_layer(onchain_indicators)
        l1_signal = self._classify_score(l1_score)
        layers.append(LayerSignal(
            layer="onchain",
            score=l1_score,
            signal=l1_signal,
            weight=settings.weight_onchain,
            indicators=onchain_indicators,
            source=data["onchain"].get("source", "unknown"),
        ))

        # ── Layer 2: Derivatives ──
        deriv_indicators = compute_layer_indicators("derivatives", data["derivatives"])
        l2_score = self._score_layer(deriv_indicators)
        l2_signal = self._classify_score(l2_score)
        layers.append(LayerSignal(
            layer="derivatives",
            score=l2_score,
            signal=l2_signal,
            weight=settings.weight_derivatives,
            indicators=deriv_indicators,
            source=data["derivatives"].get("source", "unknown"),
        ))

        # ── Layer 3: Macro ──
        macro_indicators = compute_layer_indicators("macro", data["macro"])
        l3_score = self._score_layer(macro_indicators)
        l3_signal = self._classify_score(l3_score)
        layers.append(LayerSignal(
            layer="macro",
            score=l3_score,
            signal=l3_signal,
            weight=settings.weight_macro,
            indicators=macro_indicators,
            source=data["macro"].get("source", "unknown"),
        ))

        # ── Fusion ──
        fusion_score = sum(l.score * l.weight for l in layers)
        fusion_score = max(0, min(100, round(fusion_score, 1)))
        fusion_signal = self._classify_score(fusion_score)

        # Confidence: how many layers agree?
        signals = [l.signal for l in layers]
        if len(set(signals)) == 1:
            confidence = ConfidenceLevel.HIGH
        elif signals.count(fusion_signal) >= 2:
            confidence = ConfidenceLevel.MEDIUM
        else:
            confidence = ConfidenceLevel.LOW

        # Extract flat metrics for quick access
        deriv = data["derivatives"]
        onchain = data["onchain"]
        macro = data["macro"]

        # Agent summary
        agent_summary = (
            f"BTC Signal: {fusion_signal.value} ({fusion_score:.0f}/100, "
            f"confidence={confidence.value}). "
            f"L1={l1_signal.value}({l1_score:.0f}), "
            f"L2={l2_signal.value}({l2_score:.0f}), "
            f"L3={l3_signal.value}({l3_score:.0f})."
        )

        return FusionResult(
            fusion_score=fusion_score,
            fusion_signal=fusion_signal,
            confidence=confidence,
            layers=layers,
            btc_price=deriv.get("btc_price"),
            sth_sopr=onchain.get("sth_sopr"),
            exchange_netflow=onchain.get("exchange_netflow"),
            accumulation_score=onchain.get("accumulation_score"),
            funding_rate=deriv.get("funding_rate"),
            open_interest=deriv.get("open_interest"),
            put_call_ratio=deriv.get("put_call_ratio"),
            cme_basis=deriv.get("cme_basis"),
            max_pain=deriv.get("max_pain"),
            dvol=deriv.get("dvol"),
            fear_greed=macro.get("fear_greed"),
            ssr=macro.get("ssr"),
            long_short_ratio=deriv.get("long_short_ratio"),
            timestamp=datetime.now(timezone.utc),
            data_sources=data.get("sources_used", []),
            stale_sources=data.get("sources_simulated", []),
            agent_summary=agent_summary,
        )

    @staticmethod
    def _score_layer(indicators: list[IndicatorResult]) -> float:
        """
        Score a layer 0-100 based on its indicators.
        Weighted average of indicator signals mapped to scores.
        """
        if not indicators:
            return 50.0  # No data = neutral

        signal_scores = {
            SignalType.BULLISH: 75,
            SignalType.NEUTRAL: 50,
            SignalType.BEARISH: 25,
        }

        total_weight = sum(i.weight for i in indicators)
        if total_weight == 0:
            return 50.0

        weighted_sum = sum(signal_scores[i.signal] * i.weight for i in indicators)
        return max(0, min(100, round(weighted_sum / total_weight, 1)))

    @staticmethod
    def _classify_score(score: float) -> SignalType:
        if score >= settings.bullish_threshold:
            return SignalType.BULLISH
        elif score <= settings.bearish_threshold:
            return SignalType.BEARISH
        return SignalType.NEUTRAL

    def get_raw_data(self) -> dict:
        """Return raw data for frontend charts."""
        return self._last_data

    def get_source_status(self) -> list[DataStatus]:
        """Return health status of all data sources."""
        sources = [
            ("Deribit", self.deribit.is_available, list(getattr(self.deribit, "reason_codes", []))),
            ("Binance", self.binance.is_available, list(getattr(self.binance, "reason_codes", []))),
            (
                "CoinGlass",
                self.coinglass.is_available and settings.coinglass_api_key is not None,
                list(getattr(self.coinglass, "reason_codes", [])),
            ),
            (
                "CryptoQuant",
                self.cryptoquant.is_available and settings.cryptoquant_api_key is not None,
                list(getattr(self.cryptoquant, "reason_codes", [])),
            ),
            ("Alternative.me", self.macro.is_available, list(getattr(self.macro, "reason_codes", []))),
        ]
        return [
            DataStatus(
                source=name,
                available=avail,
                reason_codes=sorted(set(reasons)),
                last_fetch=self._last_fetch_time,
            )
            for name, avail, reasons in sources
        ]

    async def close(self):
        """Cleanup HTTP clients."""
        await asyncio.gather(
            self.deribit.close(),
            self.binance.close(),
            self.coinglass.close(),
            self.cryptoquant.close(),
            self.macro.close(),
            return_exceptions=True,
        )
