import asyncio
import unittest

from data_fetchers.binance import BinanceFetcher
from data_fetchers.coinglass import CoinGlassFetcher
from data_fetchers.cryptoquant import CryptoQuantFetcher
from signals.engine import SignalEngine


def _cq_payload(rows):
    return {
        "status": {"code": 200, "message": "success"},
        "result": {"data": rows},
    }


class MockCoinGlassFetcher(CoinGlassFetcher):
    def __init__(self, responses):
        super().__init__(api_key="k")
        self._responses = responses

    async def get(self, path: str, params=None, **kw):
        return self._responses.get(path)


class MockBinanceFetcher(BinanceFetcher):
    def __init__(self, responses):
        super().__init__()
        self._responses = responses

    async def _get_json(self, path: str, params=None, retries: int = 2):
        payload = self._responses.get(path)
        if payload == "__restricted__":
            self._restricted = True
            self._available = False
            return None
        return payload


class MockCryptoQuantFetcher(CryptoQuantFetcher):
    def __init__(self, responses, known_paths):
        super().__init__(api_key="k")
        self._responses = responses
        self._known_paths = set(known_paths)
        self.called_paths = []

    async def _ensure_discovery(self):
        return

    async def _request_json(self, path: str, params=None, retries: int = 1):
        self.called_paths.append(path)
        payload = self._responses.get(path)
        if payload == "__plan_limited__":
            self._plan_limited = True
            self._available = False
            return None
        if payload == "__not_implemented__":
            self._not_implemented = True
            return None
        return payload


class FetcherContractTests(unittest.TestCase):
    def test_coinglass_contract_success(self):
        responses = {
            "/api/futures/funding-rate/exchange-list": {
                "code": "0",
                "data": [{"rate": "0.001"}, {"fundingRate": "0.003"}],
            },
            "/api/futures/open-interest/exchange-list": {
                "code": "0",
                "data": [{"openInterest": "6000000000"}, {"openInterest": "4000000000"}],
            },
            "/api/futures/funding-rate/oi-weight-history": {
                "code": "0",
                "data": [{"timestamp": 1, "value": "0.002", "openInterest": "10000000000"}],
            },
            "/api/futures/global-long-short-account-ratio/history": {
                "code": "0",
                "data": [{"longShortRatio": "1.25"}],
            },
            "/api/futures/liquidation/aggregated-history": {
                "code": "0",
                "data": [{"longLiquidationUsd": "100", "shortLiquidationUsd": "200"}],
            },
        }
        fetcher = MockCoinGlassFetcher(responses)
        result = asyncio.run(fetcher.fetch())

        self.assertTrue(result["available"])
        self.assertAlmostEqual(result["funding_rate"], 0.002, places=6)
        self.assertAlmostEqual(result["open_interest"], 10.0, places=2)
        self.assertAlmostEqual(result["long_short_ratio"], 1.25, places=3)
        self.assertEqual(result["liquidations_24h"], 300.0)
        self.assertEqual(fetcher.reason_codes, [])

    def test_coinglass_contract_plan_limited_reason(self):
        limited = {"code": "401", "msg": "Upgrade plan"}
        responses = {
            "/api/futures/funding-rate/exchange-list": limited,
            "/api/futures/open-interest/exchange-list": limited,
            "/api/futures/funding-rate/oi-weight-history": limited,
            "/api/futures/global-long-short-account-ratio/history": limited,
            "/api/futures/liquidation/aggregated-history": limited,
        }
        fetcher = MockCoinGlassFetcher(responses)
        result = asyncio.run(fetcher.fetch())

        self.assertFalse(result["available"])
        self.assertTrue(result["plan_limited"])
        self.assertIn("plan_limited", fetcher.reason_codes)

    def test_binance_contract_success(self):
        responses = {
            "/fapi/v1/premiumIndex": {"markPrice": "100000", "lastFundingRate": "0.0002"},
            "/fapi/v1/openInterest": {"openInterest": "100000"},
            "/futures/data/globalLongShortAccountRatio": [
                {"longShortRatio": "1.1"},
                {"longShortRatio": "1.2"},
            ],
            "/fapi/v1/fundingRate": [
                {"fundingTime": 10, "fundingRate": "0.0001"},
                {"fundingTime": 20, "fundingRate": "0.0002"},
            ],
            "/futures/data/openInterestHist": [
                {"timestamp": 10, "sumOpenInterestValue": "9000000000"},
                {"timestamp": 20, "sumOpenInterestValue": "10000000000"},
            ],
        }
        fetcher = MockBinanceFetcher(responses)
        result = asyncio.run(fetcher.fetch())

        self.assertTrue(result["available"])
        self.assertAlmostEqual(result["funding_rate"], 0.0002, places=6)
        self.assertAlmostEqual(result["open_interest"], 10.0, places=2)
        self.assertAlmostEqual(result["long_short_ratio"], 1.2, places=3)
        self.assertEqual(len(result["funding_oi_history"]), 2)
        self.assertEqual(fetcher.reason_codes, [])

    def test_binance_contract_geo_blocked_reason(self):
        responses = {
            "/fapi/v1/premiumIndex": "__restricted__",
            "/fapi/v1/openInterest": "__restricted__",
            "/futures/data/globalLongShortAccountRatio": "__restricted__",
            "/fapi/v1/fundingRate": "__restricted__",
            "/futures/data/openInterestHist": "__restricted__",
        }
        fetcher = MockBinanceFetcher(responses)
        result = asyncio.run(fetcher.fetch())

        self.assertFalse(result["available"])
        self.assertTrue(result["restricted"])
        self.assertIn("geo_blocked", fetcher.reason_codes)

    def test_cryptoquant_contract_paths_and_parse(self):
        known_paths = {
            "/btc/market-indicator/sopr",
            "/btc/exchange-flows/netflow",
            "/btc/exchange-flows/reserve",
            "/btc/miner-flows/reserve",
            # Intentionally missing '/btc/market-indicator/sopr-short-term-holders'
        }
        responses = {
            "/btc/market-indicator/sopr": _cq_payload(
                [{"date": "2026-03-01", "sopr": 1.01}, {"date": "2026-03-02", "sopr": 1.02}]
            ),
            "/btc/exchange-flows/netflow": _cq_payload(
                [{"date": "2026-03-01", "netflow": -100}, {"date": "2026-03-02", "netflow": -50}]
            ),
            "/btc/exchange-flows/reserve": _cq_payload([{"date": "2026-03-02", "reserve": 2000000}]),
            "/btc/miner-flows/reserve": _cq_payload([{"date": "2026-03-02", "reserve": 1800000}]),
        }
        fetcher = MockCryptoQuantFetcher(responses, known_paths)
        result = asyncio.run(fetcher.fetch())

        self.assertTrue(result["available"])
        self.assertAlmostEqual(result["sopr"], 1.02, places=3)
        self.assertAlmostEqual(result["exchange_netflow"], -50.0, places=3)
        self.assertAlmostEqual(result["exchange_reserve"], 2000000.0, places=3)
        self.assertAlmostEqual(result["miner_reserve"], 1800000.0, places=3)
        self.assertIn("/btc/exchange-flows/netflow", fetcher.called_paths)
        self.assertIn("/btc/miner-flows/reserve", fetcher.called_paths)
        # Missing STH endpoint in discovery is tracked as not_implemented
        self.assertTrue(result["not_implemented"])
        self.assertIn("not_implemented", fetcher.reason_codes)

    def test_cryptoquant_contract_plan_limited_reason(self):
        known_paths = {
            "/btc/market-indicator/sopr",
            "/btc/exchange-flows/netflow",
            "/btc/exchange-flows/reserve",
            "/btc/miner-flows/reserve",
        }
        responses = {
            "/btc/market-indicator/sopr": "__plan_limited__",
            "/btc/exchange-flows/netflow": "__plan_limited__",
            "/btc/exchange-flows/reserve": "__plan_limited__",
            "/btc/miner-flows/reserve": "__plan_limited__",
        }
        fetcher = MockCryptoQuantFetcher(responses, known_paths)
        result = asyncio.run(fetcher.fetch())

        self.assertFalse(result["available"])
        self.assertTrue(result["plan_limited"])
        self.assertIn("plan_limited", fetcher.reason_codes)

    def test_engine_status_reason_codes(self):
        engine = SignalEngine()
        engine.binance._restricted = True
        engine.binance._available = False
        engine.coinglass._plan_limited = True
        engine.coinglass._available = False
        engine.cryptoquant._not_implemented = True
        engine.cryptoquant._available = False

        status = {s.source: s for s in engine.get_source_status()}
        self.assertIn("geo_blocked", status["Binance"].reason_codes)
        self.assertIn("plan_limited", status["CoinGlass"].reason_codes)
        self.assertIn("not_implemented", status["CryptoQuant"].reason_codes)


if __name__ == "__main__":
    unittest.main()
