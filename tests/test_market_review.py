from datetime import datetime
from zoneinfo import ZoneInfo

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from src.modules.market import market_review as review
from src.modules.market import review_maps as maps


def test_extract_json_from_fence():
    raw = '```json\n{"one_line":"测试","regime":"震荡"}\n```'
    assert review._extract_json(raw)["one_line"] == "测试"


def test_normalize_report_filters_refs_and_bounds_items():
    evidence = {
        "meta": {"allowed_refs": ["news:n1", "theme:t1", "sentiment:2026-12-18"]},
        "data_gaps": ["证据缺口"],
    }
    raw = {
        "one_line": "  市场偏震荡  ",
        "regime": "震荡",
        "market_review": "综述",
        "week_review": ["变化1", "变化1", ""],
        "news_review": [
            {"title": "事件", "direction": "利多", "evidence_refs": ["news:n1", "fake:1"]}
        ],
        "scenarios": [
            {"name": "基准情景", "direction": "震荡", "summary": "描述", "triggers": ["条件1"], "invalidations": ["失效1"]}
        ],
        "style_and_sectors": {"strong": ["强", "强"], "weak": ["弱"], "rotation": "均衡"},
        "watch_next": [{"indicator": "成交额", "condition": "放大", "meaning": "转强"}],
        "risks": ["风险1", "风险1"],
        "data_gaps": ["模型补充缺口"],
        "evidence_refs": ["news:n1", "fake:1", "theme:t1"],
    }
    report = review._normalize_report(raw, evidence)
    assert report["one_line"] == "市场偏震荡"
    assert report["week_review"] == ["变化1"]
    assert report["style_and_sectors"]["strong"] == ["强"]
    assert report["news_review"][0]["evidence_refs"] == ["news:n1"]
    assert report["evidence_refs"] == ["news:n1", "theme:t1"]
    assert "证据缺口" in report["data_gaps"]
    assert "模型补充缺口" in report["data_gaps"]


def test_resolve_mode_for_weekend_and_preopen():
    tz = ZoneInfo("Asia/Shanghai")
    assert review._resolve_mode("auto", datetime(2026, 12, 20, 18, 0, tzinfo=tz)) == "weekend"
    assert review._resolve_mode("weekend") == "weekend"
    assert review._resolve_mode("daily") == "daily"


def test_maps_helpers_and_risk_classification():
    assert maps._time_label("092500") == "09:25"
    red = maps._classify_risk(
        {"dt_count": 59, "prev_zt_premium": 1.78, "zhaban_rate": 28.8, "broken": {"avg_pct": -0.83}},
        big_loss_count=35,
        volume_down_count=23,
        high_board_broken_count=6,
    )
    assert red["level"] == "red" and "59" in " ".join(red["reasons"])
    green = maps._classify_risk(
        {"dt_count": 2, "prev_zt_premium": 2.1, "zhaban_rate": 15, "broken": {"avg_pct": 1.0}},
        big_loss_count=0,
        volume_down_count=0,
        high_board_broken_count=0,
    )
    assert green["level"] == "green"


def test_build_market_maps_integration_with_temp_db(monkeypatch):
    from src.modules.screener import sentiment as board_sentiment
    from src.platform.marketdata import index_store

    engine = create_engine("sqlite://")
    with engine.begin() as conn:
        conn.exec_driver_sql(
            "CREATE TABLE daily_bars (symbol TEXT, trade_date TEXT, open REAL, high REAL, low REAL, close REAL, volume REAL, amount REAL)"
        )
        conn.exec_driver_sql(
            "CREATE TABLE screener_snapshots (trade_date TEXT, symbol TEXT, name TEXT, market TEXT, industry TEXT, is_st INTEGER, is_suspended INTEGER, float_mv REAL, total_mv REAL)"
        )
        conn.exec_driver_sql(
            "CREATE TABLE limit_up_pool (trade_date TEXT, symbol TEXT, name TEXT, limit_up_days INTEGER, first_seal_time TEXT, seal_fund REAL, break_count INTEGER, industry TEXT, amount REAL, turnover_rate REAL, float_market_cap REAL, board TEXT, is_st INTEGER, raw TEXT)"
        )
        bars = [
            ("000001", "2026-12-25", 9.5, 10.1, 9.4, 10.0, 800, 8.0e8),
            ("000001", "2026-12-28", 10.05, 11.0, 10.0, 11.0, 1200, 1.3e9),
            ("000002", "2026-12-25", 9.5, 10.1, 9.4, 10.0, 700, 7.0e8),
            ("000002", "2026-12-28", 10.0, 11.0, 9.9, 11.0, 900, 1.0e9),
            ("000003", "2026-12-25", 9.5, 10.1, 9.4, 10.0, 600, 6.0e8),
            ("000003", "2026-12-28", 10.0, 11.0, 9.9, 11.0, 800, 9.0e8),
            ("000004", "2026-12-25", 10.0, 10.5, 9.8, 10.2, 500, 5.0e8),
            ("000004", "2026-12-28", 10.1, 10.2, 9.8, 10.1, 600, 6.0e8),
            ("000005", "2026-12-25", 9.6, 10.0, 9.5, 9.9, 800, 8.0e8),
            ("000005", "2026-12-28", 9.6, 9.9, 9.5, 10.05, 1000, 9.0e8),
            ("000006", "2026-12-25", 9.8, 10.1, 9.7, 10.0, 700, 7.0e8),
            ("000006", "2026-12-28", 10.3, 11.0, 9.3, 9.4, 900, 8.0e8),
        ]
        conn.exec_driver_sql(
            "INSERT INTO daily_bars VALUES (?,?,?,?,?,?,?,?)", bars
        )
        conn.exec_driver_sql(
            "INSERT INTO screener_snapshots VALUES (?,?,?,?,?,?,?,?,?)",
            [
                ("2026-12-28", f"00000{i}", name, "CN", industry, 0, 0, 1.0e10, 1.2e10)
                for i, name, industry in (
                    (1, "龙头A", "电池"),
                    (2, "跟风B", "电池"),
                    (3, "跟风C", "电池"),
                    (4, "高位D", "半导体"),
                    (5, "断板E", "电池"),
                    (6, "大面F", "电池"),
                )
            ],
        )
        conn.exec_driver_sql(
            "INSERT INTO limit_up_pool VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            [
                ("2026-12-28", "000001", "龙头A", 2, "092500", 2.0e8, 0, "电池", 1.3e9, 10.0, 1.0e10, "主板", 0, '{"last_seal_time":"092500"}'),
                ("2026-12-28", "000002", "跟风B", 1, "093500", 1.0e8, 0, "电池", 1.0e9, 8.0, 1.0e10, "主板", 0, '{"last_seal_time":"093500"}'),
                ("2026-12-28", "000003", "跟风C", 1, "100000", 0.8e8, 1, "电池", 9.0e8, 7.0, 1.0e10, "主板", 0, '{"last_seal_time":"100500"}'),
                ("2026-12-28", "000004", "高位D", 3, "093000", 1.5e8, 2, "半导体", 6.0e8, 5.0, 1.0e10, "主板", 0, '{"last_seal_time":"143500"}'),
                ("2026-12-25", "000005", "断板E", 2, "093000", 1.0e8, 0, "电池", 8.0e8, 9.0, 1.0e10, "主板", 0, "{}"),
                ("2026-12-25", "000001", "龙头A", 1, "093000", 1.0e8, 0, "电池", 8.0e8, 8.0, 1.0e10, "主板", 0, "{}"),
            ],
        )
    monkeypatch.setattr(
        board_sentiment,
        "stored_snapshot",
        lambda day=None: {
            "available": True,
            "trade_date": "2026-12-28",
            "score": 42,
            "stage": "退潮初期",
            "verdict": "接力转弱",
            "zt_count": 4,
            "dt_count": 12,
            "zhaban_rate": 40,
            "prev_zt_premium": 1.0,
            "promotion": {"1->2": 25.0, "2->3": 30.0},
            "broken": {"count": 2, "avg_pct": -2.5},
            "leader": {"name": "龙头A", "symbol": "000001", "height": 2},
            "relay": {"concept": "电池", "today_zt": 3},
            "reasons": ["测试"],
        },
    )
    monkeypatch.setattr(index_store, "load_closes", lambda: {})
    session_factory = sessionmaker(bind=engine)
    db = session_factory()
    try:
        result = maps.build_market_maps(db, "2026-12-28")
    finally:
        db.close()
    assert result["meta"]["trade_date"] == "2026-12-28"
    assert result["meta"]["prev_trade_date"] == "2026-12-25"
    sentiment = result["sentiment"]
    assert [row["days"] for row in sentiment["ladder"]] == [3, 2, 1]
    assert sentiment["ladder"][-1]["count"] == 2
    assert sentiment["sectors"][0]["name"] == "电池"
    assert sentiment["sectors"][0]["count"] == 3
    assert sentiment["sectors"][0]["resonant"] is True
    assert result["capital"]["top5"][0]["symbol"] == "000001"
    assert result["capital"]["seal_quality"]["late_seal_count"] == 1
    assert result["risk"]["big_loss_count"] >= 1
    action = result["action"]
    bucket_map = {bucket["key"]: bucket for bucket in action["buckets"]}
    leader_symbols = [item["symbol"] for item in bucket_map["leader"]["items"]]
    assert "000001" in leader_symbols
    broken_symbols = [item["symbol"] for item in bucket_map["broken_reverse"]["items"]]
    assert "000005" in broken_symbols
    assert len({item["symbol"] for bucket in action["buckets"] for item in bucket["items"]}) == sum(
        len(bucket["items"]) for bucket in action["buckets"]
    )


def test_snapshot_meta_uses_stock_names_fallback_when_snapshot_name_blank():
    engine = create_engine("sqlite://")
    with engine.begin() as conn:
        conn.exec_driver_sql(
            "CREATE TABLE screener_snapshots (trade_date TEXT, symbol TEXT, name TEXT, market TEXT, industry TEXT, is_st INTEGER, is_suspended INTEGER, float_mv REAL, total_mv REAL)"
        )
        conn.exec_driver_sql("CREATE TABLE stock_names (symbol TEXT, name TEXT)")
        conn.exec_driver_sql(
            "INSERT INTO screener_snapshots VALUES (?,?,?,?,?,?,?,?,?)",
            ("2026-12-28", "300308", "", "CN", "", 0, 0, 1e10, 1.2e10),
        )
        conn.exec_driver_sql("INSERT INTO stock_names VALUES (?,?)", ("300308", "中际旭创"))
    db = sessionmaker(bind=engine)()
    try:
        gaps: list[str] = []
        meta = maps._load_snapshot_meta(db, "2026-12-28", gaps)
        assert meta["300308"]["name"] == "中际旭创"
    finally:
        db.close()
