from types import SimpleNamespace

from src.modules.market import etf_flow, home_pulse


def test_fflow_parse_and_merge_main_flow():
    payload = {
        "data": {
            "klines": [
                "2026-12-31 09:31,100000000,0,0,-10000000,110000000",
                "2026-12-31 09:32,150000000,0,0,-50000000,200000000",
            ]
        }
    }
    day, points = home_pulse.parse_fflow_payload(payload)
    assert day == "2026-12-31"
    assert points == {"09:31": 1.0, "09:32": 1.5}

    merged = home_pulse.build_main_flow_payload(
        day, points, day, {"09:31": -0.5, "09:32": -0.2}
    )
    assert merged["available"] is True
    assert merged["main_net_inflow"] == 1.3
    assert merged["sh_main_net_inflow"] == 1.5
    assert merged["sz_main_net_inflow"] == -0.2
    assert [row["time"] for row in merged["series"]] == ["09:31", "09:32"]
    assert merged["series"][-1] == {"time": "09:32", "sh": 1.5, "sz": -0.2, "total": 1.3}


def test_movers_payload_counts_tags_and_board_labels():
    def item(code, name, pct, days, industry, first="093000"):
        return SimpleNamespace(
            code=code,
            name=name,
            change_pct=pct,
            limit_up_days=days,
            industry=industry,
            first_seal_time=first,
            break_count=0,
        )

    payload = home_pulse.build_movers_payload(
        "2026-12-31",
        [item("003029", "吉大正元", 10.01, 3, "软件开发"), item("605318", "法狮龙", 10.0, 1, "装修建材")],
        [item("600665", "天地源", 7.49, 1, "房地产开发")],
        [item("000926", "福星股份", -10.81, 1, "房地产开发")],
    )
    assert payload["counts"] == {"limit_up": 2, "limit_down": 1, "broken": 1}
    assert payload["limit_up"][0]["symbol"] == "003029"
    assert payload["limit_up"][0]["tag"] == "涨停"
    assert payload["limit_up"][0]["board"] == "3连板"
    assert payload["limit_up"][1]["board"] == "首板"
    assert payload["broken"][0]["tag"] == "炸板"
    assert payload["limit_down"][0]["tag"] == "跌停"
    assert payload["available"] is True


def test_get_movers_falls_back_to_local_limit_up(monkeypatch):
    fallback = {
        "available": True,
        "trade_date": "2026-12-30",
        "counts": {"limit_up": 1, "limit_down": 0, "broken": 0},
        "limit_up": [{"symbol": "600001", "name": "甲"}],
        "limit_down": [],
        "broken": [],
        "warnings": ["fallback"],
    }
    monkeypatch.setattr(home_pulse, "_fetch_live_movers", lambda: None)
    monkeypatch.setattr(home_pulse, "_db_limit_up_movers", lambda: fallback)
    home_pulse.clear_caches()
    try:
        assert home_pulse.get_movers(force=True) is fallback
        # TTL cache avoids repeating the fallback work on the next homepage call.
        assert home_pulse.get_movers() is fallback
    finally:
        home_pulse.clear_caches()


def test_broad_etf_classifier_excludes_non_broad():
    assert etf_flow.is_broad_etf("沪深300ETF华泰柏瑞")
    assert etf_flow.is_broad_etf("中证1000ETF华夏")
    assert etf_flow.is_broad_etf("A500ETF国泰")
    assert etf_flow.is_broad_etf("创业板ETF易方达")
    assert etf_flow.is_broad_etf("科创50ETF华夏")
    assert not etf_flow.is_broad_etf("半导体ETF华夏")
    assert not etf_flow.is_broad_etf("中证全指证券公司ETF")
    assert not etf_flow.is_broad_etf("黄金ETF华安")
    assert not etf_flow.is_broad_etf("沪深300价值ETF")


def test_etf_build_series_uses_share_change_times_close():
    dates = ["2026-12-29", "2026-12-30"]
    shares = {
        "510300": {"2026-12-29": 100.0, "2026-12-30": 120.0},
        "159338": {"2026-12-29": 50.0, "2026-12-30": 45.0},
    }
    prices = {
        "510300": {"2026-12-29": 4.0, "2026-12-30": 4.1},
        "159338": {"2026-12-29": 1.0, "2026-12-30": 1.0},
    }
    series, stats = etf_flow.build_series(dates, shares, prices, ["510300", "159338"])
    expected = round((20 * 4.1 + (-5) * 1.0) / 1e8, 2)
    assert series == [{"date": "2026-12-30", "net_inflow_yi": expected}]
    assert stats["codes_used_max"] == 2


def test_cached_payload_never_blocks_and_triggers_refresh_when_missing(monkeypatch):
    calls = []
    monkeypatch.setattr(etf_flow, "_load_cache", lambda: None)
    monkeypatch.setattr(etf_flow, "refresh_in_background", lambda only_if_stale=True: calls.append(only_if_stale))
    payload = etf_flow.get_cached_payload()
    assert payload["available"] is False
    assert payload["status"] == "loading"
    assert calls == [False]

    fresh = {
        "computed_at": __import__("datetime").datetime.now(etf_flow.TZ).isoformat(timespec="seconds"),
        "payload": {
            "available": True,
            "status": "ok",
            "latest_date": "2026-12-30",
            "latest_net_inflow_yi": 79.81,
            "series": [{"date": "2026-12-30", "net_inflow_yi": 79.81}],
        },
    }
    monkeypatch.setattr(etf_flow, "_load_cache", lambda: fresh)
    calls.clear()
    payload = etf_flow.get_cached_payload()
    assert payload["available"] is True
    assert payload["latest_net_inflow_yi"] == 79.81
    assert payload["stale"] is False
    assert calls == []


def test_etf_flow_daily_job_registration():
    from unittest.mock import Mock

    scheduler = Mock()
    scheduler.get_job.return_value = None
    etf_flow.register_etf_flow_jobs(scheduler)
    scheduler.add_job.assert_called_once()
    kwargs = scheduler.add_job.call_args.kwargs
    assert kwargs["id"] == etf_flow.JOB_ID
    assert kwargs["replace_existing"] is True
    scheduler.get_job.assert_called_once_with(etf_flow.JOB_ID)
