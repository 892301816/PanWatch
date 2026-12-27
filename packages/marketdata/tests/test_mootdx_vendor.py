"""mootdx provider: tdxdata 新协议适配、分钟K/报价解析、节点轮换与失败分类。"""

from __future__ import annotations

import struct

import pytest

import marketdata.vendors.mootdx as mv
from marketdata import MarketData, SourceConfig, StaticConfigProvider
from marketdata.symbol import Symbol
from marketdata.vendors.mootdx import MootdxError


class _FakeClient:
    def __init__(self, factory, server):
        self.factory = factory
        self.server = server
        self.host, self.port = server
        self.closed = False
        self.calls = []

    def bars(self, *args, **kwargs):
        self.calls.append(("bars", args, kwargs))
        return self.factory.bars_result(self, args, kwargs)

    def quotes(self, items):
        self.calls.append(("quotes", items, {}))
        return self.factory.quotes_result(self, items)

    def close(self):
        self.closed = True


class _FakeTDX:
    """Callable stand-in for mv._new_client(host, port, timeout)."""

    def __init__(self, bars_result=None, quotes_result=None):
        self.bars_result = bars_result or (lambda client, args, kwargs: _minute_rows())
        self.quotes_result = quotes_result or (lambda client, items: _quote_rows(items))
        self.fail_servers: dict[tuple[str, int], Exception] = {}
        self.created = []
        self.clients = []

    def __call__(self, host, port, timeout):
        self.created.append((host, port, timeout))
        if (host, port) in self.fail_servers:
            raise self.fail_servers[(host, port)]
        client = _FakeClient(self, (host, port))
        self.clients.append(client)
        return client


@pytest.fixture(autouse=True)
def _reset_mootdx_state():
    mv.reset_client()
    yield
    mv.reset_client()


def _minute_rows():
    return [
        {
            "datetime": "2026-12-25 10:35",
            "open": 11.2,
            "close": 11.3,
            "high": 11.4,
            "low": 11.1,
            "vol": 1200.0,  # tdxdata 分钟K单位是股
            "amount": 1_356_000.0,
        },
        {
            "datetime": "2026-12-25 10:30",
            "open": 11.0,
            "close": 11.2,
            "high": 11.25,
            "low": 10.98,
            "vol": 900.0,
            "amount": 1_008_000.0,
        },
    ]


def _quote_rows(items):
    return [
        {
            "market": market,
            "code": code,
            "price": 1500.0,
            "last_close": 1480.0,
            "open": 1485.0,
            "high": 1510.0,
            "low": 1470.0,
            "vol": 12345,
            "amount": 1_850_000_000.0,
        }
        for market, code in items
    ]


def test_period_mapping_parses_sorted_minute_bars_with_hands_and_amount(monkeypatch):
    fake = _FakeTDX()
    monkeypatch.setattr(mv, "_new_client", fake)
    out = mv.MootdxKlineVendor().fetch(
        [Symbol.parse("600519")],
        {
            "period": "m5",
            "days": 5,
            "server": "10.0.0.1:7709",
            "timeout": 1.5,
        },
    )

    assert [b.date for b in out] == ["2026-12-25 10:30", "2026-12-25 10:35"]
    assert out[0].open == 11.0 and out[0].close == 11.2
    # 分钟K成交量由股转手：900 股 -> 9 手；amount 原样为元
    assert out[0].volume == pytest.approx(9.0)
    assert out[0].amount == 1_008_000.0
    assert out[1].high == 11.4 and out[1].low == 11.1
    assert fake.created == [("10.0.0.1", 7709, 1.5)]
    assert fake.clients[0].calls == [
        ("bars", (0, "600519", 0, 5), {"market": 1}),
    ]


@pytest.mark.parametrize(
    ("period", "category"),
    [("m1", 8), ("m5", 0), ("m15", 1), ("m30", 2), ("m60", 3)],
)
def test_all_minute_periods_map_to_tdxdata_category(monkeypatch, period, category):
    fake = _FakeTDX()
    monkeypatch.setattr(mv, "_new_client", fake)
    mv.MootdxKlineVendor().fetch(
        [Symbol.parse("000001")],
        {"period": period, "days": 2, "server": "10.0.0.1:7709"},
    )
    assert fake.created[0][0:2] == ("10.0.0.1", 7709)
    args, kwargs = fake.clients[0].calls[0][1], fake.clients[0].calls[0][2]
    assert args[0] == category and args[1] == "000001"
    assert kwargs["market"] == 0


def test_daily_non_cn_and_bse_requests_return_empty_without_connecting(monkeypatch):
    def fail(*args, **kwargs):
        raise AssertionError("unsupported request must not open a TDX connection")

    monkeypatch.setattr(mv, "_new_client", fail)
    vendor = mv.MootdxKlineVendor()
    assert vendor.fetch([Symbol.parse("600519")], {"period": "day", "days": 30}) == []
    assert vendor.fetch([Symbol.parse("600519")], {"period": "intraday"}) == []
    assert vendor.fetch([Symbol.parse("00700", "HK")], {"period": "m5"}) == []
    assert vendor.fetch([Symbol.parse("830799")], {"period": "m5"}) == []


def test_malformed_bars_skipped_and_count_clamped(monkeypatch):
    rows = [
        {"datetime": "2026-12-25 10:30", "open": 1, "close": 2, "high": 3, "low": 0.5},
        {"datetime": "2026-12-25 10:31", "open": "bad", "close": 2, "high": 3, "low": 0.5},
        {"datetime": "", "open": 1, "close": 2, "high": 3, "low": 0.5},
        {"datetime": "2026-12-25 10:32", "open": 1, "close": 0, "high": 0, "low": 0},
    ]
    fake = _FakeTDX(bars_result=lambda client, args, kwargs: rows)
    monkeypatch.setattr(mv, "_new_client", fake)
    out = mv.MootdxKlineVendor().fetch(
        [Symbol.parse("600519")],
        {"period": "m1", "days": 99999, "server": "10.0.0.1:7709"},
    )
    assert len(out) == 1 and out[0].amount is None and out[0].volume == 0.0
    assert fake.clients[0].calls[0][1][3] == 800


def test_rotates_server_on_connect_failure_and_reuses_healthy_connection(monkeypatch):
    fake = _FakeTDX()
    fake.fail_servers[("10.0.0.1", 7709)] = ConnectionError("first node down")
    monkeypatch.setattr(mv, "_new_client", fake)
    vendor = mv.MootdxKlineVendor()
    cfg = {
        "period": "m5",
        "days": 2,
        "server": "10.0.0.1:7709,10.0.0.2:7709",
        "timeout": 1.0,
    }
    out = vendor.fetch([Symbol.parse("600519")], cfg)
    assert len(out) == 2
    assert [item[:2] for item in fake.created] == [("10.0.0.1", 7709), ("10.0.0.2", 7709)]

    out2 = vendor.fetch([Symbol.parse("600519")], cfg)
    assert len(out2) == 2
    assert len(fake.created) == 2
    assert len(fake.clients[0].calls) == 2


def test_empty_result_rotates_then_cooldown_skips_reconnect(monkeypatch):
    fake = _FakeTDX(bars_result=lambda client, args, kwargs: [])
    monkeypatch.setattr(mv, "_new_client", fake)
    vendor = mv.MootdxKlineVendor()
    cfg = {
        "period": "m5",
        "days": 2,
        "server": "10.0.0.1:7709,10.0.0.2:7709",
        "timeout": 1.0,
        "cooldown": 60,
    }
    with pytest.raises(MootdxError) as exc_info:
        vendor.fetch([Symbol.parse("600519")], cfg)
    assert exc_info.value.reason == "empty"
    assert "空数据" in str(exc_info.value)
    assert [item[:2] for item in fake.created] == [("10.0.0.1", 7709), ("10.0.0.2", 7709)]
    assert "空数据" in str(mv.last_failure())

    # 冷却期内不再尝试连接，直接让机会给备用源；测试面板仍能读到上次真实原因
    assert vendor.fetch([Symbol.parse("600519")], cfg) == []
    assert len(fake.created) == 2
    assert mv.last_failure() is not None and mv.last_failure().reason == "empty"


def test_mootdx_error_classifies_timeout_parse_and_empty(monkeypatch):
    vendor = mv.MootdxKlineVendor()

    fake = _FakeTDX()
    fake.fail_servers[("10.0.0.1", 7709)] = TimeoutError("timed out")
    monkeypatch.setattr(mv, "_new_client", fake)
    with pytest.raises(MootdxError) as exc_info:
        vendor.fetch([Symbol.parse("600519")], {"period": "m5", "server": "10.0.0.1:7709"})
    assert exc_info.value.reason == "timeout"
    assert str(exc_info.value).startswith("超时：")
    assert "timed out" in str(exc_info.value)

    mv.reset_client()

    def parse_fail(client, args, kwargs):
        raise struct.error("unpack requires a buffer of 4 bytes")

    fake = _FakeTDX(bars_result=parse_fail)
    monkeypatch.setattr(mv, "_new_client", fake)
    with pytest.raises(MootdxError) as exc_info:
        vendor.fetch([Symbol.parse("600519")], {"period": "m5", "server": "10.0.0.1:7709"})
    assert exc_info.value.reason == "parse"
    assert str(exc_info.value).startswith("解析错误：")
    assert "unpack requires a buffer of 4 bytes" in str(exc_info.value)

    mv.reset_client()
    fake = _FakeTDX(bars_result=lambda client, args, kwargs: [])
    monkeypatch.setattr(mv, "_new_client", fake)
    with pytest.raises(MootdxError) as exc_info:
        vendor.fetch([Symbol.parse("600519")], {"period": "m5", "server": "10.0.0.1:7709"})
    assert exc_info.value.reason == "empty"
    assert str(exc_info.value).startswith("空数据：")


def test_missing_dependency_raises_clear_error_and_engine_falls_back(monkeypatch):
    def no_dependency(*args, **kwargs):
        raise RuntimeError("tdxdata 未安装或不可用；请先安装可选依赖 requirements-mootdx.txt")

    monkeypatch.setattr(mv, "_new_client", no_dependency)
    with pytest.raises(RuntimeError, match="requirements-mootdx.txt"):
        mv.MootdxKlineVendor().fetch(
            [Symbol.parse("600519")],
            {"period": "m5", "days": 2, "server": "10.0.0.1:7709"},
        )

    # Engine 遇 provider 异常仍会切到下一数据源
    import marketdata.vendors.kline as kv

    fallback = [mv.Bar(date="2026-12-25 10:30", open=1, close=2, high=3, low=0.5, volume=7)]
    monkeypatch.setattr(
        kv.TencentKlineVendor,
        "fetch",
        lambda self, symbols, config: fallback if config.get("period") == "m5" else [],
    )
    mv.reset_client()
    md = MarketData(
        config=StaticConfigProvider(
            {
                "kline": [
                    SourceConfig(vendor="mootdx", priority=0, config={"server": "10.0.0.1:7709"}),
                    SourceConfig(vendor="tencent", priority=10),
                ]
            }
        )
    )
    assert md.minute_klines("600519", market="CN", period="m5", count=5) == fallback


def test_quotes_parsing_batch_and_dedupe(monkeypatch):
    seen_items = []

    def quotes_result(client, items):
        seen_items.append(list(items))
        return [
            {
                "market": market,
                "code": code,
                "price": 1500.0,
                "last_close": 1480.0,
                "open": 1485.0,
                "high": 1510.0,
                "low": 1470.0,
                "vol": 12345,
                "amount": 1_850_000_000.0,
            }
            for market, code in items
        ]

    fake = _FakeTDX(quotes_result=quotes_result)
    monkeypatch.setattr(mv, "_new_client", fake)
    out = mv.MootdxQuoteVendor().fetch(
        [Symbol.parse("600519"), Symbol.parse("600519"), Symbol.parse("00700", "HK")],
        {"server": "10.0.0.1:7709"},
    )
    assert len(out) == 1
    q = out[0]
    assert q.symbol == "600519" and q.market == "CN"
    assert q.current_price == 1500.0 and q.prev_close == 1480.0
    assert q.change_amount == 20.0 and q.change_pct == pytest.approx(20 / 1480 * 100)
    assert q.volume == 12345.0 and q.turnover == 1_850_000_000.0
    assert q.pe_ratio is None and q.turnover_rate is None
    assert seen_items == [[(1, "600519")]]

    # tdxdata 批量报价解析只识别 1/2/5 只，这里固定 2 只一批；同一连接复用
    mv.reset_client()
    fake2 = _FakeTDX()
    monkeypatch.setattr(mv, "_new_client", fake2)
    syms = [Symbol.parse(f"{600000 + i:06d}") for i in range(5)]
    out2 = mv.MootdxQuoteVendor().fetch(syms, {"server": "10.0.0.1:7709"})
    assert len(out2) == 5
    assert len(fake2.created) == 1
    calls = fake2.clients[0].calls
    assert [len(call[1]) for call in calls] == [2, 2, 1]


def test_quotes_skip_beijing_and_batch_parse_errors_are_classified(monkeypatch):
    fake = _FakeTDX(quotes_result=lambda client, items: [])
    monkeypatch.setattr(mv, "_new_client", fake)
    out = mv.MootdxQuoteVendor().fetch(
        [Symbol.parse("830799"), Symbol.parse("00700", "HK")],
        {"server": "10.0.0.1:7709"},
    )
    assert out == [] and fake.created == []

    def bad_quotes(client, items):
        return [{"code": "600519", "price": None}]

    mv.reset_client()
    fake = _FakeTDX(quotes_result=bad_quotes)
    monkeypatch.setattr(mv, "_new_client", fake)
    with pytest.raises(MootdxError) as exc_info:
        mv.MootdxQuoteVendor().fetch([Symbol.parse("600519")], {"server": "10.0.0.1:7709"})
    assert exc_info.value.reason == "parse"
    assert str(exc_info.value).startswith("解析错误：")
