"""
BTC Signal Fusion — FastAPI Server

Endpoints:
  GET  /api/signals/fusion      → Full fused signal (main endpoint for agents)
  GET  /api/signals/layers      → Per-layer breakdown
  GET  /api/signals/raw         → Raw data for frontend charts
  GET  /api/status              → Data source health check
  POST /api/signals/refresh     → Force data refresh
  GET  /api/config              → Current engine configuration
  GET  /                        → Serves frontend (if available)
"""
import asyncio
import logging
import sys
from contextlib import asynccontextmanager
from datetime import datetime, timezone

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from apscheduler.schedulers.asyncio import AsyncIOScheduler

from config import settings
from i18n import init as i18n_init, t
from signals.engine import SignalEngine
from signals.models import FusionResult

# ── Logging ──
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s │ %(levelname)-7s │ %(name)-20s │ %(message)s",
    datefmt="%H:%M:%S",
    stream=sys.stdout,
)
logger = logging.getLogger("btc-signal-fusion")

# ── Global Engine ──
engine = SignalEngine()
scheduler = AsyncIOScheduler()


async def background_refresh():
    """Periodic background data refresh."""
    try:
        result = await engine.refresh()
        logger.info(
            f"Refreshed │ Fusion={result.fusion_score:.0f} "
            f"({result.fusion_signal.value}/{result.confidence.value}) │ "
            f"Sources: {result.data_sources or 'simulated'}"
        )
    except Exception as e:
        logger.error(f"Background refresh failed: {e}")


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Startup and shutdown."""
    i18n_init(settings.language)
    logger.info("═" * 60)
    logger.info("  BTC SIGNAL FUSION ENGINE — Starting up")
    logger.info("═" * 60)

    # Log config
    api_status = []
    if settings.coinglass_api_key:
        api_status.append("CoinGlass ✓")
    else:
        api_status.append("CoinGlass ✗ (simulated)")
    if settings.cryptoquant_api_key:
        api_status.append("CryptoQuant ✓")
    else:
        api_status.append("CryptoQuant ✗ (simulated)")
    api_status.append("Deribit ✓ (public)")
    api_status.append("Binance ✓ (public)")
    api_status.append("Alternative.me ✓ (public)")

    logger.info(f"  Data sources: {' │ '.join(api_status)}")
    logger.info(f"  Weights: L1={settings.weight_onchain} L2={settings.weight_derivatives} L3={settings.weight_macro}")
    logger.info(f"  Refresh: onchain={settings.refresh_interval_onchain}s derivatives={settings.refresh_interval_derivatives}s macro={settings.refresh_interval_macro}s")

    # Initial fetch
    await background_refresh()

    # Schedule periodic refresh
    scheduler.add_job(
        background_refresh,
        "interval",
        seconds=min(settings.refresh_interval_onchain, settings.refresh_interval_derivatives, settings.refresh_interval_macro),
        id="signal_refresh",
    )
    scheduler.start()
    logger.info("  Scheduler started")
    logger.info("═" * 60)

    yield

    # Shutdown
    scheduler.shutdown()
    await engine.close()
    logger.info("Shutdown complete")


# ── App ──
app = FastAPI(
    title="BTC Signal Fusion",
    description="Multi-layer whale intent decoder — 3-layer cross-validation signal system",
    version="0.2.0",
    lifespan=lifespan,
)

# CORS for frontend
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],  # Lock down in production
    allow_methods=["*"],
    allow_headers=["*"],
)


# ══════════════════════════════════════
#  API ENDPOINTS
# ══════════════════════════════════════

@app.get("/api/signals/fusion", response_model=FusionResult)
async def get_fusion_signal():
    """
    Main endpoint — returns the fused multi-layer signal.
    This is the primary endpoint for trading agents.
    """
    result = await engine.get_latest()
    if result is None:
        raise HTTPException(status_code=503, detail=t("api.error.not_ready"))
    return result


@app.get("/api/signals/layers")
async def get_layer_signals():
    """Per-layer breakdown with individual indicators."""
    result = await engine.get_latest()
    if result is None:
        raise HTTPException(status_code=503, detail=t("api.error.not_ready"))
    return {
        "fusion": {
            "score": result.fusion_score,
            "signal": result.fusion_signal,
            "confidence": result.confidence,
        },
        "layers": [layer.model_dump() for layer in result.layers],
        "timestamp": result.timestamp,
    }


@app.get("/api/signals/raw")
async def get_raw_data():
    """
    Raw data for frontend chart rendering.
    Includes full time series, gamma profiles, etc.
    """
    data = engine.get_raw_data()
    if not data:
        raise HTTPException(status_code=503, detail=t("api.error.no_data"))
    return data


@app.post("/api/signals/refresh")
async def force_refresh():
    """Force an immediate data refresh."""
    result = await engine.refresh()
    return {
        "status": "refreshed",
        "fusion_score": result.fusion_score,
        "fusion_signal": result.fusion_signal,
        "confidence": result.confidence,
        "timestamp": result.timestamp,
    }


@app.get("/api/status")
async def get_status():
    """Data source health check."""
    sources = engine.get_source_status()
    return {
        "engine": "running",
        "last_refresh": engine._last_fetch_time,
        "sources": [s.model_dump() for s in sources],
    }


@app.get("/api/config")
async def get_config():
    """Current engine configuration (non-sensitive)."""
    return {
        "weights": {
            "onchain": settings.weight_onchain,
            "derivatives": settings.weight_derivatives,
            "macro": settings.weight_macro,
        },
        "thresholds": {
            "bullish": settings.bullish_threshold,
            "bearish": settings.bearish_threshold,
        },
        "refresh_intervals": {
            "onchain": settings.refresh_interval_onchain,
            "derivatives": settings.refresh_interval_derivatives,
            "macro": settings.refresh_interval_macro,
        },
    }


@app.get("/")
async def root():
    return {
        "name": "BTC Signal Fusion Engine",
        "version": "0.2.0",
        "docs": "/docs",
        "endpoints": {
            "fusion_signal": "/api/signals/fusion",
            "layer_breakdown": "/api/signals/layers",
            "raw_data": "/api/signals/raw",
            "force_refresh": "/POST /api/signals/refresh",
            "health": "/api/status",
        },
    }


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(
        "main:app",
        host=settings.host,
        port=settings.port,
        reload=settings.debug,
    )
