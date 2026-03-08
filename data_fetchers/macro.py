"""
Macro data fetcher — all free, no API keys needed.
Fetches: Fear & Greed Index, stablecoin supply ratio (computed).
"""
import logging
from .base import BaseFetcher

logger = logging.getLogger(__name__)


class MacroFetcher(BaseFetcher):
    def __init__(self):
        super().__init__(
            name="Macro",
            base_url="https://api.alternative.me",
            cache_ttl=300,
        )

    async def fetch(self) -> dict:
        result = {
            "source": "macro",
            "available": False,
            "fear_greed": None,
            "fear_greed_label": None,
            "fear_greed_history": [],
            "ssr": None,
            "btc_market_cap": None,
            "stablecoin_market_cap": None,
        }

        # 1. Fear & Greed Index (current + history)
        fg_data = await self.get("/fng/", params={"limit": 30, "format": "json"})
        if fg_data and "data" in fg_data:
            entries = fg_data["data"]
            if entries:
                latest = entries[0]
                result["fear_greed"] = int(latest.get("value", 50))
                result["fear_greed_label"] = latest.get("value_classification", "Neutral")
                result["fear_greed_history"] = [
                    {
                        "timestamp": int(e.get("timestamp", 0)),
                        "value": int(e.get("value", 50)),
                        "label": e.get("value_classification", ""),
                    }
                    for e in entries
                ]
                result["available"] = True

        # 2. SSR = BTC market cap / stablecoin market cap (all free endpoints)
        cg_data = await self.get(
            "https://api.coingecko.com/api/v3/simple/price",
            params={"ids": "bitcoin", "vs_currencies": "usd", "include_market_cap": "true"},
        )
        btc_mcap = None
        if isinstance(cg_data, dict):
            btc = cg_data.get("bitcoin")
            if isinstance(btc, dict):
                try:
                    btc_mcap = float(btc.get("usd_market_cap"))
                except (TypeError, ValueError):
                    btc_mcap = None

        llama_data = await self.get("https://stablecoins.llama.fi/stablecoins")
        stable_mcap = 0.0
        if isinstance(llama_data, dict):
            assets = llama_data.get("peggedAssets", [])
            if isinstance(assets, list):
                for asset in assets:
                    if not isinstance(asset, dict):
                        continue
                    circ = asset.get("circulating", {})
                    if not isinstance(circ, dict):
                        continue
                    v = circ.get("peggedUSD")
                    try:
                        stable_mcap += float(v or 0)
                    except (TypeError, ValueError):
                        continue

        if btc_mcap and stable_mcap > 0:
            result["btc_market_cap"] = round(btc_mcap, 2)
            result["stablecoin_market_cap"] = round(stable_mcap, 2)
            result["ssr"] = round(btc_mcap / stable_mcap, 2)
            result["available"] = True

        return result
