"""
Indicator Registry — extensible, config-driven indicator system.

To add a new indicator:
1. Create a function decorated with @register_indicator
2. It receives the raw data dict and returns an IndicatorResult
3. The engine automatically picks it up

This design makes it trivial to add new indicators without touching the engine.
"""
from typing import Callable
from .models import IndicatorResult, SignalType
from i18n import t

# ── Registry Storage ──
_REGISTRY: dict[str, dict] = {}  # layer -> {name -> func}


def register_indicator(name: str, layer: str, weight: float = 1.0, description: str = ""):
    """Decorator to register an indicator function."""
    def decorator(func: Callable[[dict], IndicatorResult]):
        if layer not in _REGISTRY:
            _REGISTRY[layer] = {}
        _REGISTRY[layer][name] = {
            "func": func,
            "weight": weight,
            "description": description,
        }
        return func
    return decorator


def get_indicators(layer: str) -> dict:
    """Get all registered indicators for a layer."""
    return _REGISTRY.get(layer, {})


def compute_layer_indicators(layer: str, data: dict) -> list[IndicatorResult]:
    """Run all indicators for a layer and return results."""
    results = []
    for name, info in get_indicators(layer).items():
        try:
            result = info["func"](data)
            if result is not None:
                result.key = name
                result.name = t(f"indicator.name.{name}")
                result.weight = info["weight"]
                if not result.description:
                    result.description = t(f"indicator.desc.{name}")
                results.append(result)
        except Exception as e:
            # Log but don't crash — graceful degradation
            import logging
            logging.getLogger(__name__).warning(f"Indicator {name} failed: {e}")
    return results


# ── Helper ──
def _classify(value: float, bullish_above: float, bearish_below: float) -> SignalType:
    if value >= bullish_above:
        return SignalType.BULLISH
    elif value <= bearish_below:
        return SignalType.BEARISH
    return SignalType.NEUTRAL


# ═══════════════════════════════════════════════════
#  L1: ON-CHAIN INDICATORS
# ═══════════════════════════════════════════════════

@register_indicator("sth_sopr", layer="onchain", weight=1.2, description="Short-Term Holder SOPR — below 1.0 = retail capitulation")
def calc_sth_sopr(data: dict) -> IndicatorResult:
    val = data.get("sth_sopr")
    if val is None:
        return None
    # SOPR > 1.02 = taking profits (slightly bearish if sustained)
    # SOPR < 0.97 = capitulating (contrarian bullish)
    # SOPR crossing back above 1.0 from below = accumulation complete
    signal = _classify(val, bullish_above=1.02, bearish_below=0.97)
    # Contrarian logic: capitulation is bullish
    if val < 0.97:
        signal = SignalType.BULLISH
    elif val > 1.05:
        signal = SignalType.BEARISH  # Overheated profit-taking
    score = 50 + (val - 1.0) * 300  # Scale around 1.0
    return IndicatorResult(name="STH-SOPR", value=round(val, 4), signal=signal)


@register_indicator("exchange_netflow", layer="onchain", weight=1.0, description="Exchange net flow — negative = outflow = accumulation")
def calc_exchange_netflow(data: dict) -> IndicatorResult:
    val = data.get("exchange_netflow")
    if val is None:
        return None
    # Negative = coins leaving exchanges = bullish
    # Positive = coins entering exchanges = bearish
    if val < -2000:
        signal = SignalType.BULLISH
    elif val > 2000:
        signal = SignalType.BEARISH
    else:
        signal = SignalType.NEUTRAL
    return IndicatorResult(name="Exchange Netflow", value=round(val, 1), signal=signal)


@register_indicator("accumulation_score", layer="onchain", weight=1.3, description="7-day accumulation trend — >0.7 = whales accumulating")
def calc_accumulation(data: dict) -> IndicatorResult:
    val = data.get("accumulation_score")
    if val is None:
        # Try to compute from netflow history
        history = data.get("netflow_history", [])
        if len(history) >= 7:
            # Simple proxy: proportion of days with outflow
            recent = history[-7:]
            outflow_days = sum(1 for d in recent if d.get("value", 0) < 0)
            val = outflow_days / 7.0
        else:
            return None
    signal = _classify(val, bullish_above=0.65, bearish_below=0.35)
    return IndicatorResult(name="Accumulation Score", value=round(val, 3), signal=signal)


# ═══════════════════════════════════════════════════
#  L2: DERIVATIVES INDICATORS
# ═══════════════════════════════════════════════════

@register_indicator("put_call_ratio", layer="derivatives", weight=1.0, description="Put/Call OI ratio — <0.4 = bullish skew")
def calc_put_call(data: dict) -> IndicatorResult:
    val = data.get("put_call_ratio")
    if val is None:
        return None
    signal = _classify(1 - val, bullish_above=0.6, bearish_below=0.3)  # Inverted
    return IndicatorResult(name="Put/Call Ratio", value=round(val, 3), signal=signal)


@register_indicator("funding_rate", layer="derivatives", weight=0.8, description="Perpetual funding rate — high positive = overheated longs")
def calc_funding(data: dict) -> IndicatorResult:
    val = data.get("funding_rate")
    if val is None:
        return None
    # High positive funding = too many longs = bearish (contrarian)
    # Negative funding = shorts paying = bullish
    if val > 0.02:
        signal = SignalType.BEARISH
    elif val < -0.005:
        signal = SignalType.BULLISH
    else:
        signal = SignalType.NEUTRAL
    return IndicatorResult(name="Funding Rate", value=round(val, 5), signal=signal)


@register_indicator("cme_basis", layer="derivatives", weight=0.9, description="CME futures basis (annualized) — high = institutional demand")
def calc_basis(data: dict) -> IndicatorResult:
    val = data.get("cme_basis")
    if val is None:
        return None
    signal = _classify(val, bullish_above=3.0, bearish_below=0.5)
    return IndicatorResult(name="CME Basis", value=round(val, 2), signal=signal)


@register_indicator("funding_oi_divergence", layer="derivatives", weight=1.2, description="Funding × OI divergence — key hidden signal")
def calc_funding_oi_div(data: dict) -> IndicatorResult:
    """
    The key cross-metric: when OI rises but funding stays flat or negative,
    it means hedgers/shorts are building positions = potential squeeze setup.
    """
    funding_hist = data.get("funding_oi_history", [])
    if len(funding_hist) < 24:
        return None

    recent = funding_hist[-24:]  # Last 24 data points
    older = funding_hist[-48:-24] if len(funding_hist) >= 48 else funding_hist[:24]

    # Calculate OI trend
    oi_recent_avg = sum(d.get("oi", 0) for d in recent) / len(recent)
    oi_older_avg = sum(d.get("oi", 0) for d in older) / len(older)
    oi_change = (oi_recent_avg - oi_older_avg) / oi_older_avg if oi_older_avg > 0 else 0

    # Calculate funding trend
    fund_recent_avg = sum(d.get("funding", 0) for d in recent) / len(recent)

    # Divergence logic
    if oi_change > 0.05 and fund_recent_avg < 0.005:
        # OI up, funding flat/negative = shorts building = potential squeeze
        signal = SignalType.BULLISH
        div_score = 0.8
    elif oi_change < -0.05 and fund_recent_avg > 0:
        # OI down, funding still positive = longs unwinding orderly
        signal = SignalType.NEUTRAL
        div_score = 0.0
    elif oi_change > 0.05 and fund_recent_avg > 0.02:
        # OI up + high funding = overleveraged longs = danger
        signal = SignalType.BEARISH
        div_score = -0.8
    else:
        signal = SignalType.NEUTRAL
        div_score = 0.0

    return IndicatorResult(
        name="Funding×OI Divergence",
        value=round(div_score, 3),
        signal=signal,
        description=f"OI Δ={oi_change:+.1%}, Avg Funding={fund_recent_avg:.4f}",
    )


# ═══════════════════════════════════════════════════
#  L3: MACRO INDICATORS
# ═══════════════════════════════════════════════════

@register_indicator("fear_greed", layer="macro", weight=1.0, description="Fear & Greed Index — contrarian: extreme fear = buy")
def calc_fear_greed(data: dict) -> IndicatorResult:
    val = data.get("fear_greed")
    if val is None:
        return None
    # Contrarian indicator
    if val < 25:
        signal = SignalType.BULLISH
    elif val > 75:
        signal = SignalType.BEARISH
    elif val < 40:
        signal = SignalType.BULLISH
    elif val > 60:
        signal = SignalType.BEARISH
    else:
        signal = SignalType.NEUTRAL
    return IndicatorResult(name="Fear & Greed", value=float(val), signal=signal)


@register_indicator("ssr", layer="macro", weight=0.8, description="Stablecoin Supply Ratio — low = dry powder ready")
def calc_ssr(data: dict) -> IndicatorResult:
    val = data.get("ssr")
    if val is None:
        return None
    # Low SSR = lots of stablecoins relative to BTC mcap = buying power
    signal = _classify(-val, bullish_above=-8, bearish_below=-14)  # Inverted
    return IndicatorResult(name="SSR", value=round(val, 2), signal=signal)
