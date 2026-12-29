"""A-share market overview helpers for assistant market questions."""

from __future__ import annotations

from src.modules.market import market_overview as mo


def _rows():
    return [
        {"symbol": "600001", "name": "主板涨停", "price": 11.0, "prev_close": 10.0,
         "change_pct": 10.0, "amount": 1_500_000_000, "is_st": False},
        {"symbol": "600002", "name": "主板跌停", "price": 9.0, "prev_close": 10.0,
         "change_pct": -10.0, "amount": 800_000_000, "is_st": False},
        {"symbol": "300001", "name": "创业板涨停", "price": 12.0, "prev_close": 10.0,
         "change_pct": 20.0, "amount": 2_000_000_000, "is_st": False},
        {"symbol": "688001", "name": "科创板上涨", "price": 10.3, "prev_close": 10.0,
         "change_pct": 3.0, "amount": 500_000_000, "is_st": False},
        {"symbol": "600003", "name": "*ST测试", "price": 10.5, "prev_close": 10.0,
         "change_pct": 5.0, "amount": 200_000_000, "is_st": True},
        {"symbol": "600004", "name": "停牌", "price": None, "prev_close": 10.0,
         "change_pct": None, "amount": None, "is_st": False},
    ]


def test_breadth_counts_and_limit_prices():
    breadth = mo._build_breadth(_rows())
    assert breadth is not None
    assert breadth["total"] == 5
    assert breadth["up"] == 4
    assert breadth["down"] == 1
    assert breadth["flat"] == 0
    assert breadth["limit_up"] == 3
    assert breadth["limit_down"] == 1
    assert breadth["up_ratio_pct"] == 80.0
    assert breadth["total_amount_yi"] == 50.0
    assert breadth["top_gainers"][0]["symbol"] == "300001"
    assert breadth["top_decliners"][0]["symbol"] == "600002"


def test_build_market_overview_uses_indices_and_live_breadth(monkeypatch):
    monkeypatch.setattr(mo, "MIN_COMPLETE_MARKET_ROWS", 1)
    monkeypatch.setattr(
        mo,
        "_index_quotes",
        lambda: [
            {"symbol": "000001", "current_price": 3562.5, "change_pct": 0.25,
             "change_amount": 8.8, "prev_close": 3553.6},
            {"symbol": "399001", "current_price": 10317.81, "change_pct": 0.42,
             "change_amount": 43.1, "prev_close": 10274.7},
            {"symbol": "399006", "current_price": 2199.48, "change_pct": 0.23,
             "change_amount": 5.0, "prev_close": 2194.5},
        ],
    )
    monkeypatch.setattr(mo, "_live_market_rows", lambda: _rows())
    data = mo.build_market_overview()
    assert data["market"] == "CN"
    assert data["trade_date"]
    assert [item["name"] for item in data["indices"]] == ["上证指数", "深证成指", "创业板指"]
    assert all(item["available"] for item in data["indices"])
    assert data["breadth"]["up"] == 4
    assert data["breadth_source"] == "全市场实时快照"
    assert data["data_issues"] == []
    assert "新浪全市场快照" in data["sources"]


def test_build_market_overview_falls_back_to_local_snapshot(monkeypatch):
    monkeypatch.setattr(mo, "_index_quotes", lambda: [])

    def _fail():
        raise RuntimeError("live snapshot down")

    monkeypatch.setattr(mo, "_live_market_rows", _fail)
    monkeypatch.setattr(mo, "_local_market_rows", lambda: ("2026-12-29", _rows()))
    data = mo.build_market_overview()
    assert data["trade_date"] == "2026-12-29"
    assert data["breadth_source"] == "本地全市场快照（可能非实时）"
    assert data["breadth"]["limit_up"] == 3
    assert any("实时全市场快照不可用" in issue for issue in data["data_issues"])
    assert all(item["available"] is False for item in data["indices"])


def test_build_market_overview_reports_missing_breadth(monkeypatch):
    monkeypatch.setattr(mo, "_index_quotes", lambda: [])

    def _fail():
        raise RuntimeError("all down")

    monkeypatch.setattr(mo, "_live_market_rows", _fail)
    monkeypatch.setattr(mo, "_local_market_rows", _fail)
    data = mo.build_market_overview()
    assert data["breadth"] is None
    assert any("全市场涨跌家数不可用" in issue for issue in data["data_issues"])
