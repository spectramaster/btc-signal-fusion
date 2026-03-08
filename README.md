# BTC Signal Fusion Engine

[![Python 3.9+](https://img.shields.io/badge/python-3.9+-blue.svg)](https://www.python.org/downloads/)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.115-009688.svg)](https://fastapi.tiangolo.com)

Multi-layer whale intent decoder — a 3-layer cross-validation signal system for Bitcoin.

Fuses **on-chain**, **derivatives**, and **macro** indicators into a single consensus score (0–100), exposed via REST API and a real-time terminal dashboard (TUI).

> **Disclaimer:** This project is for educational and research purposes only. It does NOT constitute financial advice. Use at your own risk.

## Features

- **3-Layer Signal Fusion** — On-chain (SOPR, exchange flow), derivatives (GEX, funding, basis), and macro (Fear & Greed, SSR) with configurable weights
- **Graceful Degradation** — Falls back to simulated data when API keys are missing or rate-limited
- **REST API** — FastAPI server with Swagger docs for programmatic consumption
- **Terminal Dashboard** — Rich-based TUI for 7×24 headless monitoring via SSH
- **Bilingual** — Full English / Chinese interface support
- **Extensible** — Registry-based indicator system; add custom indicators in minutes

## Architecture

```
┌─────────────────────────────────────────────────────┐
│  LAYER 0 — DATA INGESTION (Pluggable Fetchers)      │
│  ├─ Deribit API (free)     → Options, GEX, DVOL     │
│  ├─ CoinGlass API (free)   → Funding, OI, Liq       │
│  ├─ CryptoQuant API ($29)  → SOPR, Exchange Flow    │
│  ├─ Alternative.me (free)  → Fear & Greed           │
│  └─ Simulated fallback     → Dev/testing mode       │
├─────────────────────────────────────────────────────┤
│  LAYER 1 — SIGNAL ENGINE (Core)                     │
│  ├─ L1 On-Chain   (40%)  SOPR, ExFlow, AccumScore   │
│  ├─ L2 Derivatives(35%)  GEX, Funding×OI, Basis     │
│  ├─ L3 Macro      (25%)  F&G, SSR, DXY              │
│  └─ Fusion: weighted cross-validation → consensus    │
├─────────────────────────────────────────────────────┤
│  LAYER 2 — INTERFACES                              │
│  ├─ FastAPI REST Server  → GUI dashboard + agents   │
│  └─ Rich TUI (tui.py)   → Headless server monitor   │
├─────────────────────────────────────────────────────┤
│  LAYER 3 — EXECUTION (Future)                       │
│  └─ Freqtrade / AI Agent bridge                     │
└─────────────────────────────────────────────────────┘
```

## Quick Start

```bash
# 1. Clone the repository
git clone https://github.com/spectramaster/btc-signal-fusion.git
cd btc-signal-fusion

# 2. Create virtual environment
python -m venv .venv
source .venv/bin/activate  # Windows: .venv\Scripts\activate

# 3. Install dependencies
pip install -r requirements.txt

# 4. Configure API keys (optional — falls back to simulated data)
cp .env.example .env
# Edit .env with your API keys

# 5a. Run API server
python main.py
# http://localhost:8000/docs  (Swagger API docs)

# 5b. Or run TUI dashboard (for headless servers)
python tui.py              # Auto-detect layout, 60s refresh
python tui.py -i 30        # Refresh every 30 seconds
python tui.py --compact    # Force single-column mode
```

## TUI Mode

The TUI is designed for 7×24 monitoring on headless Linux servers.
SSH in, start `tui.py` inside `tmux`/`screen`, detach, done.

```bash
# Recommended: run inside tmux
tmux new -s btc-signals
python tui.py -i 60
# Ctrl+B D to detach, tmux attach -t btc-signals to reconnect
```

**Wide mode** (≥100 cols): Full layout with gauge, sparklines, indicator table, metrics grid.
**Compact mode** (<100 cols or `--compact`): Single-column, still all indicators + sparklines.

Both modes auto-refresh and color-code signals: green=bullish, red=bearish, yellow=neutral.

## API Endpoints

| Method | Endpoint | Description |
|--------|----------|-------------|
| GET | `/api/signals/fusion` | Full fused signal (main endpoint) |
| GET | `/api/signals/layers` | Per-layer breakdown with indicators |
| GET | `/api/signals/raw` | Raw time-series data |
| POST | `/api/signals/refresh` | Force immediate data refresh |
| GET | `/api/status` | Data source health check |
| GET | `/api/config` | Current engine configuration |

## API Keys Setup

| Source | Required | Cost | Covers |
|--------|----------|------|--------|
| Deribit | No (public API) | Free | Options chain, GEX, DVOL |
| CoinGlass | Optional | Free tier | Funding rates, OI |
| CryptoQuant | Optional | $29/mo | SOPR, Exchange Flow, Miner |
| Alternative.me | No (public) | Free | Fear & Greed Index |

Without API keys, the system runs in **simulated mode** with realistic synthetic data.

## Configuration

All parameters can be set via `.env` or environment variables:

| Parameter | Default | Description |
|-----------|---------|-------------|
| `WEIGHT_ONCHAIN` | 0.40 | L1 on-chain layer weight |
| `WEIGHT_DERIVATIVES` | 0.35 | L2 derivatives layer weight |
| `WEIGHT_MACRO` | 0.25 | L3 macro layer weight |
| `BULLISH_THRESHOLD` | 60.0 | Score threshold for bullish signal |
| `BEARISH_THRESHOLD` | 40.0 | Score threshold for bearish signal |
| `LANGUAGE` | en | Interface language (`en` / `zh`) |

## Adding Custom Indicators

```python
# In signals/indicators.py, register a new indicator:
@indicator_registry.register("my_custom_indicator", layer="onchain")
class MyIndicator(BaseIndicator):
    async def compute(self, data: dict) -> IndicatorResult:
        # Your logic here
        return IndicatorResult(value=..., signal=..., weight=...)
```

## Project Structure

```
btc-signal-fusion/
├── main.py                 # FastAPI server + endpoints
├── tui.py                  # Rich terminal dashboard
├── config.py               # Pydantic settings + .env loader
├── i18n.py                 # Bilingual translation system
├── data_fetchers/          # Pluggable data source layer
│   ├── base.py             # Abstract base with retry/cache
│   ├── deribit.py          # Options, GEX, DVOL
│   ├── coinglass.py        # Funding, OI, liquidations
│   ├── cryptoquant.py      # On-chain: SOPR, exchange flow
│   ├── binance.py          # Funding/OI fallback
│   ├── macro.py            # Fear & Greed, SSR
│   └── simulated.py        # Synthetic data fallback
├── signals/                # Signal computation layer
│   ├── models.py           # Pydantic schemas
│   ├── indicators.py       # Indicator registry + impls
│   └── engine.py           # Orchestrator: fetch → compute → fuse
├── locales/                # i18n translation files
│   ├── en.json
│   └── zh.json
├── tests/                  # Test suite
│   └── test_contract_fetchers.py
├── requirements.txt
├── .env.example            # Environment template
└── LICENSE
```

## Future: AI Agent Integration

The `/api/signals/fusion` endpoint returns a structured JSON payload
designed for programmatic consumption by trading agents:

```json
{
  "fusion_score": 72,
  "fusion_signal": "bullish",
  "confidence": "high",
  "layers": { "..." },
  "indicators": { "..." },
  "timestamp": "2026-03-07T10:00:00Z"
}
```

## Contributing

Contributions are welcome! Please feel free to submit a Pull Request.

## License

This project is licensed under the MIT License — see the [LICENSE](LICENSE) file for details.
