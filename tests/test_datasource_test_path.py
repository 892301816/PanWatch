"""数据源测试后端(quote/kline)切到 marketdata 包单源 Engine 的行为验证。"""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest import mock

from marketdata import Bar, Quote
from src.modules.market.data_collector import DataCollectorManager


def _make_source(**kwargs):
    defaults = dict(
        name="测试源",
        type="quote",
        provider="tencent",
        config={},
        test_symbols=["600519"],
    )
    defaults.update(kwargs)
    return SimpleNamespace(**defaults)


class TestQuoteSourceTestPath(unittest.IsolatedAsyncioTestCase):
    async def test_success_returns_items_and_count(self):
        """quote 测试:monkeypatch MarketData.quotes 返回固定数据,断言 count>0/items/无 error"""
        fixed_quotes = [
            Quote(
                symbol="600519",
                market="CN",
                current_price=1700.0,
                name="贵州茅台",
                change_pct=1.2,
            ),
        ]

        with mock.patch(
            "marketdata.MarketData.quotes",
            lambda self, symbols, *, market=None: fixed_quotes,
        ):
            manager = DataCollectorManager()
            source = _make_source(type="quote", provider="tencent", test_symbols=["600519"])
            result = await manager._test_quote_source(source, source.test_symbols)

        self.assertTrue(result.success)
        self.assertEqual(result.error, "")
        self.assertEqual(result.count, 1)
        self.assertEqual(
            result.data,
            [{"symbol": "600519", "name": "贵州茅台", "price": 1700.0, "change_pct": 1.2}],
        )

    async def test_unbacked_provider_returns_clean_error_not_raise(self):
        """quote 测试:provider 在包内无对应 vendor 应返回明确 error,不抛异常"""
        manager = DataCollectorManager()
        source = _make_source(
            type="quote", provider="not_a_real_vendor", test_symbols=["600519"]
        )
        result = await manager._test_quote_source(source, source.test_symbols)

        self.assertFalse(result.success)
        self.assertIn("not_a_real_vendor", result.error)
        self.assertEqual(result.count, 0)

    async def test_mootdx_missing_dependency_reports_clear_error(self):
        """未安装可选 mootdx 时测试应给出明确安装提示，不能只报无数据。"""
        with mock.patch(
            "marketdata.vendors.mootdx.missing_dependency_error",
            return_value="mootdx 未安装或不可用；请先安装可选依赖 requirements-mootdx.txt",
        ):
            manager = DataCollectorManager()
            source = _make_source(type="quote", provider="mootdx", test_symbols=["600519"])
            result = await manager._test_quote_source(source, source.test_symbols)
        self.assertFalse(result.success)
        self.assertIn("requirements-mootdx.txt", result.error)


class TestKlineSourceTestPath(unittest.IsolatedAsyncioTestCase):
    async def test_partial_results_include_symbol_level_errors(self):
        """kline 测试应保留无数据代码的原因,不能静默丢掉(例如 APPL 拼写错误)。"""
        fixed_bar = Bar(
            date="2026-07-16", open=1.1, close=1.2, high=1.3, low=1.0, volume=110.0
        )

        def fake_klines(self, symbol, *, market, days=120, min_count=1):
            return [fixed_bar] if symbol == "AAPL" else []

        with mock.patch("marketdata.MarketData.klines", fake_klines):
            manager = DataCollectorManager()
            source = _make_source(
                type="kline", provider="stooq", test_symbols=["AAPL", "APPL"]
            )
            result = await manager._test_kline_source(source, source.test_symbols)

        self.assertTrue(result.success)
        self.assertEqual(result.count, 1)
        self.assertEqual(
            result.errors,
            [{"symbol": "APPL", "market": "US", "error": "无数据"}],
        )

    def test_default_kline_symbols_cover_each_market_twice(self):
        """默认 K 线测试样本应覆盖 A/HK/US,每个市场两个代码。"""
        from src.modules.market.data_collector import DEFAULT_TEST_SYMBOLS_BY_MARKET, DEFAULT_TEST_SYMBOLS

        self.assertEqual(DEFAULT_TEST_SYMBOLS_BY_MARKET["CN"], ("600519", "601127"))
        self.assertEqual(DEFAULT_TEST_SYMBOLS_BY_MARKET["HK"], ("00700", "00386"))
        self.assertEqual(DEFAULT_TEST_SYMBOLS_BY_MARKET["US"], ("AAPL", "NVDA"))
        self.assertEqual(DEFAULT_TEST_SYMBOLS, ("600519", "601127", "00700", "00386", "AAPL", "NVDA"))

    def test_all_symbol_based_seed_tests_use_balanced_defaults(self):
        """所有带股票代码的内置数据源测试都应使用三市场各两条默认样本。"""
        from server import DATA_SOURCE_SEEDS
        from src.modules.market.data_collector import DEFAULT_TEST_SYMBOLS

        for seed in DATA_SOURCE_SEEDS:
            if seed["test_symbols"]:
                self.assertEqual(seed["test_symbols"], list(DEFAULT_TEST_SYMBOLS), seed["name"])

    async def test_empty_symbols_report_effective_defaults(self):
        """未配置 test_symbols 时,测试结果应返回实际使用的六个默认代码。"""
        fixed_bar = Bar(
            date="2026-07-16", open=1.1, close=1.2, high=1.3, low=1.0, volume=110.0
        )

        with mock.patch("marketdata.MarketData.klines", lambda *args, **kwargs: [fixed_bar]):
            manager = DataCollectorManager()
            source = _make_source(type="kline", provider="stooq", test_symbols=[])
            result = await manager.test_source(source)

        self.assertEqual(
            result.test_symbols,
            ["600519", "601127", "00700", "00386", "AAPL", "NVDA"],
        )

    async def test_success_returns_items_and_count(self):
        """kline 测试:monkeypatch MarketData.klines 返回固定数据,断言 count>0/items/无 error"""
        fixed_bars = [
            Bar(date="2026-07-15", open=1.0, close=1.1, high=1.2, low=0.9, volume=100.0),
            Bar(date="2026-07-16", open=1.1, close=1.2, high=1.3, low=1.0, volume=110.0),
        ]

        with mock.patch(
            "marketdata.MarketData.klines",
            lambda self, symbol, *, market, days=120, min_count=1: fixed_bars,
        ):
            manager = DataCollectorManager()
            source = _make_source(type="kline", provider="tencent", test_symbols=["600519"])
            result = await manager._test_kline_source(source, source.test_symbols)

        self.assertTrue(result.success)
        self.assertEqual(result.error, "")
        self.assertEqual(result.count, 1)
        self.assertEqual(
            result.data,
            [{"symbol": "600519", "last_close": 1.2, "last_date": "2026-07-16", "count": 2}],
        )

    async def test_unbacked_provider_returns_clean_error_not_raise(self):
        """kline 测试:provider 在包内无对应 vendor(如 tushare)应返回明确 error,不抛异常"""
        manager = DataCollectorManager()
        source = _make_source(type="kline", provider="tushare", test_symbols=["600519"])
        result = await manager._test_kline_source(source, source.test_symbols)

        self.assertFalse(result.success)
        self.assertIn("tushare", result.error)
        self.assertEqual(result.count, 0)

    async def test_mootdx_test_uses_minute_endpoint_not_daily(self):
        """mootdx 只提供分钟K：数据源页测试应走 minute_klines(m5)，不能误测日线。"""
        from marketdata import Bar

        fixed_bar = Bar(
            date="2026-12-25 10:30", open=1.0, close=1.1, high=1.2, low=0.9,
            volume=100.0, amount=110000.0,
        )
        seen = {}

        def fake_fetch(self, symbols, config):
            seen.update(symbols=[s.code for s in symbols], config=config)
            return [fixed_bar] if symbols[0].code == "600519" else []

        with mock.patch(
            "marketdata.vendors.mootdx.missing_dependency_error", return_value=""
        ), mock.patch(
            "marketdata.vendors.mootdx.MootdxKlineVendor.fetch", fake_fetch
        ), mock.patch(
            "marketdata.MarketData.klines",
            side_effect=AssertionError("mootdx kline test must not call daily klines"),
        ), mock.patch(
            "marketdata.MarketData.minute_klines",
            side_effect=AssertionError("mootdx test should call its vendor directly"),
        ):
            manager = DataCollectorManager()
            source = _make_source(
                type="kline", provider="mootdx", config={"server": "127.0.0.1:7709"},
                test_symbols=["600519"],
            )
            result = await manager._test_kline_source(source, source.test_symbols)

        self.assertTrue(result.success)
        self.assertEqual(result.count, 1)
        self.assertEqual(result.data[0]["last_close"], 1.1)
        self.assertEqual(result.data[0]["last_date"], "2026-12-25 10:30")
        self.assertEqual(seen["symbols"], ["600519"])
        self.assertEqual(seen["config"]["period"], "m5")
        self.assertEqual(seen["config"]["days"], 5)
        self.assertEqual(seen["config"]["server"], "127.0.0.1:7709")

    async def test_mootdx_kline_test_only_uses_a_share_samples(self):
        """数据源测试面板对 mootdx 只测 A 股，不再把港股/美股报成无数据。"""
        from marketdata import Bar

        fixed_bar = Bar(
            date="2026-12-25 10:30", open=1.0, close=1.1, high=1.2, low=0.9,
            volume=100.0, amount=110000.0,
        )
        seen = []

        def fake_fetch(self, symbols, config):
            seen.append([s.code for s in symbols])
            return [fixed_bar]

        with mock.patch(
            "marketdata.vendors.mootdx.missing_dependency_error", return_value=""
        ), mock.patch(
            "marketdata.vendors.mootdx.MootdxKlineVendor.fetch", fake_fetch
        ):
            manager = DataCollectorManager()
            source = _make_source(
                type="kline", provider="mootdx", test_symbols=[]
            )
            result = await manager.test_source(source)

        self.assertTrue(result.success)
        self.assertEqual(result.test_symbols, ["600519", "601127"])
        self.assertEqual(seen, [["600519"], ["601127"]])
        self.assertEqual(result.errors, [])
        self.assertEqual(result.count, 2)

    async def test_mootdx_kline_failure_reason_is_exposed(self):
        from marketdata.vendors.mootdx import MootdxError

        def fake_fetch(self, symbols, config):
            raise MootdxError("parse", "节点 10.0.0.1:7709 返回数据解析失败（struct.error）")

        with mock.patch(
            "marketdata.vendors.mootdx.missing_dependency_error", return_value=""
        ), mock.patch(
            "marketdata.vendors.mootdx.MootdxKlineVendor.fetch", fake_fetch
        ):
            manager = DataCollectorManager()
            source = _make_source(
                type="kline", provider="mootdx", test_symbols=["600519", "601127"]
            )
            result = await manager.test_source(source)

        self.assertFalse(result.success)
        self.assertIn("解析错误", result.error)
        self.assertEqual(result.test_symbols, ["600519", "601127"])
        self.assertEqual({item["error"] for item in result.errors}, {str(MootdxError("parse", "节点 10.0.0.1:7709 返回数据解析失败（struct.error）"))})

    async def test_mootdx_quote_test_only_uses_a_share_samples(self):
        from marketdata import Quote

        seen = []

        def fake_fetch(self, symbols, config):
            seen.append([s.code for s in symbols])
            return [
                Quote(symbol=s.code, market="CN", current_price=10.0, change_pct=1.0, name="")
                for s in symbols
            ]

        with mock.patch(
            "marketdata.vendors.mootdx.missing_dependency_error", return_value=""
        ), mock.patch(
            "marketdata.vendors.mootdx.MootdxQuoteVendor.fetch", fake_fetch
        ):
            manager = DataCollectorManager()
            source = _make_source(
                type="quote", provider="mootdx", test_symbols=[]
            )
            result = await manager.test_source(source)

        self.assertTrue(result.success)
        self.assertEqual(result.test_symbols, ["600519", "601127"])
        self.assertEqual(seen, [["600519", "601127"]])
        self.assertEqual(result.count, 2)
        self.assertEqual(result.errors, [])

    async def test_mootdx_quote_failure_reason_is_exposed(self):
        from marketdata.vendors.mootdx import MootdxError

        def fake_fetch(self, symbols, config):
            raise MootdxError("timeout", "节点 10.0.0.1:7709 请求超时（TimeoutError: timed out）")

        with mock.patch(
            "marketdata.vendors.mootdx.missing_dependency_error", return_value=""
        ), mock.patch(
            "marketdata.vendors.mootdx.MootdxQuoteVendor.fetch", fake_fetch
        ):
            manager = DataCollectorManager()
            source = _make_source(
                type="quote", provider="mootdx", test_symbols=["600519", "00700", "AAPL"]
            )
            result = await manager.test_source(source)

        self.assertFalse(result.success)
        self.assertIn("超时", result.error)
        self.assertEqual(result.test_symbols, ["600519"])
        self.assertEqual(result.errors[0]["symbol"], "600519")
        self.assertIn("超时", result.errors[0]["error"])

    async def test_mootdx_kline_missing_dependency_reports_clear_error(self):
        with mock.patch(
            "marketdata.vendors.mootdx.missing_dependency_error",
            return_value="mootdx 未安装或不可用；请先安装可选依赖 requirements-mootdx.txt",
        ):
            manager = DataCollectorManager()
            source = _make_source(type="kline", provider="mootdx", test_symbols=["600519"])
            result = await manager._test_kline_source(source, source.test_symbols)
        self.assertFalse(result.success)
        self.assertIn("requirements-mootdx.txt", result.error)


if __name__ == "__main__":
    unittest.main()
