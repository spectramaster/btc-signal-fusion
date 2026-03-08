"""
Data models — Pydantic schemas for the entire signal pipeline.
Designed for both dashboard consumption and future AI agent ingestion.
"""
from pydantic import BaseModel, Field
from typing import Optional
from enum import Enum
from datetime import datetime


class SignalType(str, Enum):
    BULLISH = "bullish"
    BEARISH = "bearish"
    NEUTRAL = "neutral"


class ConfidenceLevel(str, Enum):
    HIGH = "high"        # All 3 layers agree
    MEDIUM = "medium"    # 2 of 3 layers agree
    LOW = "low"          # Conflicting signals


class IndicatorResult(BaseModel):
    """Single indicator output."""
    key: str = ""         # Internal registry key (stable, for matching)
    name: str
    value: float
    signal: SignalType
    weight: float = 1.0
    description: str = ""
    raw_data: Optional[dict] = None


class LayerSignal(BaseModel):
    """Aggregated signal for one layer (L1/L2/L3)."""
    layer: str                    # "onchain", "derivatives", "macro"
    score: float                  # 0-100
    signal: SignalType
    weight: float                 # Layer weight in fusion
    indicators: list[IndicatorResult] = []
    source: str = "simulated"     # Data source used


class FusionResult(BaseModel):
    """
    Final fused signal — the main output consumed by dashboard and agents.
    This is the single source of truth for trading decisions.
    """
    # ── Core Signal ──
    fusion_score: float = Field(..., ge=0, le=100, description="Weighted fusion score 0-100")
    fusion_signal: SignalType
    confidence: ConfidenceLevel

    # ── Layer Breakdown ──
    layers: list[LayerSignal]

    # ── Key Metrics (flat, for quick access) ──
    btc_price: Optional[float] = None
    sth_sopr: Optional[float] = None
    exchange_netflow: Optional[float] = None
    accumulation_score: Optional[float] = None
    funding_rate: Optional[float] = None
    open_interest: Optional[float] = None
    put_call_ratio: Optional[float] = None
    cme_basis: Optional[float] = None
    max_pain: Optional[float] = None
    dvol: Optional[float] = None
    fear_greed: Optional[int] = None
    ssr: Optional[float] = None
    long_short_ratio: Optional[float] = None

    # ── Metadata ──
    timestamp: datetime
    data_sources: list[str] = []       # Which real APIs were used
    stale_sources: list[str] = []      # Which fell back to simulated

    # ── For Agents ──
    agent_summary: str = ""            # One-line machine-readable summary


class DataStatus(BaseModel):
    """Health check for all data sources."""
    source: str
    available: bool
    reason_codes: list[str] = Field(default_factory=list)
    last_fetch: Optional[datetime] = None
    error: Optional[str] = None
    cache_age_seconds: Optional[float] = None
