from __future__ import annotations

import asyncio
from collections import deque
from datetime import datetime
from zoneinfo import ZoneInfo

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from src.modules.market import intraday_movements as mv
from src.platform.persistence.models import Base, DailyBar

TZ = ZoneInfo("Asia/Shanghai")
NOW = datetime(2026, 12, 28, 10, 30, tzinfo=TZ)


def _row(symbol: str, name: str, price: float, change: float, prev_close: float, low: float, high: float, amount: float = 1e9) -> dict:
    return {
        "symbol": symbol,
        "name": name,
        "price": price,
        "change_pct": change,
        "prev_close": prev_close,
        "low_price": low,
        "high_price": high,
        "open_price": prev_close,
        "amount": amount,
        "volume": 1e6,
        "is_st": False,
        "is_suspended": False,
    }


def _history(**samples: tuple[float, float]) -> dict[str, deque]:
    now_ts = NOW.timestamp()
    return {
        sym: deque([(now_ts - age, price, 1_000_000.0, 1_000_000_000.0)])
        for sym, (age, price) in samples.items()
    }


def test_detect_events_four_opportunity_types_and_risk_without_mutating():
    rows = [
        _row("000001", "拉升甲", 10.35, 5.61, 9.8, 9.8, 10.4),
        _row("000002", "弱转乙", 10.3, 3.0, 10.0, 9.8, 10.32),
        _row("000003", "突破丙", 10.15, 3.57, 9.8, 9.72, 10.18),
        _row("000004", "跳水丁", 9.65, -3.5, 10.0, 9.6, 10.1),
        _row("000005", "同题材戊", 10.9, 4.0, 10.5, 10.4, 10.95),
    ]
    history = _history(
        **{
            "000001": (180, 10.0),
            "000003": (180, 10.05),
            "000004": (180, 10.0),
            "000005": (180, 10.35),
        }
    )
    concepts = {
        "000001": ["测试题材"],
        "000002": ["测试题材"],
        "000003": ["测试题材"],
        "000004": ["测试题材"],
    }
    result = mv.detect_events(
        rows,
        history,
        NOW,
        mv.DEFAULT_SETTINGS,
        names={"000002": "弱转乙"},
        concept_map=concepts,
        concept_sizes={"测试题材": 10},
    )
    by_symbol: dict[str, list[str]] = {}
    for event in result:
        by_symbol.setdefault(event["symbol"], []).append(event["event_type"])
    assert "straight_surge" in by_symbol["000001"]
    assert "weak_to_strong" in by_symbol["000002"]
    assert "volume_breakout" in by_symbol["000003"]
    assert "high_dive" in by_symbol["000004"]
    assert any("sector_resonance" in types for types in by_symbol.values())
    weak = next(e for e in result if e["symbol"] == "000002" and e["event_type"] == "weak_to_strong")
    assert weak["name"] == "弱转乙"  # 名称优先用快照/名称缓存，不只剩代码
    assert weak["direction"] == "opportunity"
    dive = next(e for e in result if e["event_type"] == "high_dive")
    assert dive["direction"] == "risk"


def test_confirm_with_minute_requires_direction_and_volume():
    bars = []
    for i in range(15):
        close = 10.0 + i * 0.01 if i < 12 else (10.25, 10.35, 10.45)[i - 12]
        bars.append(
            {
                "date": f"2026-12-28 10:{20 + i:02d}",
                "open": close - 0.03,
                "high": close + 0.02,
                "low": close - 0.04,
                "close": close,
                "volume": 1000 + (2000 if i >= 12 else 0),
            }
        )
    ok = mv.confirm_with_minute("straight_surge", bars, mv.DEFAULT_SETTINGS)
    assert ok["confirmed"] is True
    assert ok["kline_metrics"]["kline_volume_ratio"] > 1.1

    falling = [
        {
            "date": str(i),
            "open": 10.0 - i * 0.01,
            "high": 10.0,
            "low": 9.8 - i * 0.01,
            "close": 9.99 - i * 0.04,
            "volume": 1000,
        }
        for i in range(10)
    ]
    dive = mv.confirm_with_minute("high_dive", falling, mv.DEFAULT_SETTINGS)
    assert dive["confirmed"] is True
    insufficient = mv.confirm_with_minute("straight_surge", bars[:2], mv.DEFAULT_SETTINGS)
    assert insufficient["confirmed"] is False


def test_scan_once_persists_events_and_cools_down(monkeypatch):
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    monkeypatch.setattr(mv, "SessionLocal", Session)
    monkeypatch.setattr(mv, "_send_movement_pushes", _noop_push)
    mv.reset_runtime_state()
    now = NOW
    history = _history(**{"000001": (180, 10.0)})
    rows = [_row("000001", "拉升甲", 10.35, 5.61, 9.8, 9.8, 10.4)]

    def bars_fetcher(symbol: str):
        result = []
        for i in range(15):
            close = 10.1 + i * 0.01 if i < 12 else (10.35, 10.45, 10.55)[i - 12]
            result.append(
                {
                    "date": f"2026-12-28 10:{20 + i:02d}",
                    "open": close - 0.03,
                    "high": close + 0.02,
                    "low": close - 0.04,
                    "close": close,
                    "volume": 1000 + (2000 if i >= 12 else 0),
                }
            )
        return result

    async def run():
        first = await mv.scan_once(now, rows=rows, minute_fetcher=bars_fetcher, force=True, history=history)
        second = await mv.scan_once(now, rows=rows, minute_fetcher=bars_fetcher, force=True, history=history)
        return first, second

    first, second = asyncio.run(run())
    assert first["ok"] is True
    assert first["created"] >= 1
    assert second["created"] == 0  # 同股同类型冷却 + 事件键去重
    db = Session()
    try:
        events = db.query(mv.IntradayMovementEvent).all()
        assert len(events) >= 1
        event = events[0]
        assert event.name == "拉升甲"
        assert event.event_type == "straight_surge"
        assert event.confirmed is True
        assert event.score >= 60
    finally:
        db.close()
    mv.reset_runtime_state()


async def _noop_push(events, settings):
    return 0, 0


def test_notify_event_types_default_subset_and_clear():
    assert mv._normalize_settings({})["notify_event_types"] == list(mv.EVENT_TYPES)
    selected = mv._normalize_settings(
        {"notify_event_types": ["weak_to_strong", "unknown", "straight_surge", "weak_to_strong"]}
    )
    assert selected["notify_event_types"] == ["straight_surge", "weak_to_strong"]
    cleared = mv._normalize_settings({"notify_event_types": []})
    assert cleared["notify_event_types"] == []


def test_board_exclusions_defaults_and_settings_normalization():
    defaults = mv._normalize_settings({})
    assert defaults["exclude_st"] is False
    assert defaults["exclude_chinext"] is False
    # 与前端列表历史默认值保持一致：新安装默认排除科创板。
    assert defaults["exclude_star"] is True
    normalized = mv._normalize_settings(
        {"exclude_st": "true", "exclude_chinext": 1, "exclude_star": "0"}
    )
    assert normalized["exclude_st"] is True
    assert normalized["exclude_chinext"] is True
    assert normalized["exclude_star"] is False


def test_push_eligibility_applies_st_and_board_exclusions_before_cap():
    def event(symbol: str, name: str, **extra) -> dict:
        return {
            "id": len(symbol) + int(symbol[-1]),
            "event_type": "straight_surge",
            "confirmed": True,
            "is_muted": False,
            "score": 85,
            "symbol": symbol,
            "name": name,
            **extra,
        }

    events = [
        event("300308", "中际旭创"),
        event("301001", "创业板样本"),
        event("688256", "寒武纪"),
        event("689009", "科创板样本"),
        event("000001", "ST甲"),
        event("600001", "主板甲", board="主板"),
        event("002943", "主板乙"),
    ]
    settings = {
        **mv.DEFAULT_SETTINGS,
        "exclude_st": True,
        "exclude_chinext": True,
        "exclude_star": True,
        "max_alerts_per_scan": 10,
    }
    result = mv._eligible_push_events(events, settings)
    assert [item["symbol"] for item in result] == ["600001", "002943"]

    # 排除项先于 max_alerts_per_scan 截断：关闭创业板/科创板后，不会占名额。
    settings["max_alerts_per_scan"] = 2
    result = mv._eligible_push_events(events, settings)
    assert [item["symbol"] for item in result] == ["600001", "002943"]

    no_chinext = {
        **settings,
        "max_alerts_per_scan": 10,
        "exclude_st": False,
        "exclude_star": False,
        "exclude_chinext": True,
    }
    assert [item["symbol"] for item in mv._eligible_push_events(events, no_chinext)] == [
        "688256", "689009", "000001", "600001", "002943",
    ]
    no_star = {
        **settings,
        "max_alerts_per_scan": 10,
        "exclude_st": False,
        "exclude_chinext": False,
        "exclude_star": True,
    }
    assert [item["symbol"] for item in mv._eligible_push_events(events, no_star)][:2] == ["300308", "301001"]
    # ST 以名称或事件标记判断，不依赖板块。
    no_st = {
        **settings,
        "max_alerts_per_scan": 10,
        "exclude_st": True,
        "exclude_chinext": False,
        "exclude_star": False,
    }
    assert "000001" not in [item["symbol"] for item in mv._eligible_push_events(events, no_st)]
    flagged = [event("000002", "普通名", is_st=True)]
    assert mv._eligible_push_events(flagged, no_st) == []

    # 默认设置（只排除科创板）下，创业板和主板仍可推送，688/689 不推送。
    defaults = {**mv.DEFAULT_SETTINGS, "max_alerts_per_scan": 10}
    default_symbols = [
        item["symbol"]
        for item in mv._eligible_push_events(events, defaults)
    ]
    assert "688256" not in default_symbols
    assert "689009" not in default_symbols
    assert "300308" in default_symbols
    assert "301001" in default_symbols
    assert "600001" in default_symbols
    # 事件显式带着 board 时也按 board 过滤，而不仅依赖代码前缀。
    explicit = [event("000003", "显式板块", board="创业板")]
    assert mv._eligible_push_events(explicit, {**defaults, "exclude_chinext": True}) == []


def test_push_eligibility_filters_event_types_before_alert_cap():
    def event(event_type: str, score: int, **extra) -> dict:
        return {
            "id": score,
            "event_type": event_type,
            "score": score,
            "confirmed": True,
            "is_muted": False,
            **extra,
        }

    events = [
        event("high_dive", 90),
        event("straight_surge", 70),
        event("weak_to_strong", 80),
        event("volume_breakout", 90),
    ]
    settings = {
        **mv.DEFAULT_SETTINGS,
        "notify_event_types": ["straight_surge", "weak_to_strong"],
        "max_alerts_per_scan": 1,
    }
    eligible = mv._eligible_push_events(events, settings)
    assert [item["event_type"] for item in eligible] == ["straight_surge"]

    settings["notify_event_types"] = ["straight_surge", "weak_to_strong", "high_dive"]
    settings["max_alerts_per_scan"] = 3
    eligible = mv._eligible_push_events(events, settings)
    assert [item["event_type"] for item in eligible] == ["high_dive", "straight_surge", "weak_to_strong"]

    # 旧调用方没有该字段时保持全选；显式清空则不推送。
    legacy = {**mv.DEFAULT_SETTINGS, "max_alerts_per_scan": 3}
    legacy.pop("notify_event_types")
    assert len(mv._eligible_push_events(events, legacy)) == 3
    assert mv._eligible_push_events(events, {**mv.DEFAULT_SETTINGS, "notify_event_types": []}) == []
    rejected = [event("straight_surge", 50), event("straight_surge", 90, confirmed=False), event("straight_surge", 90, is_muted=True)]
    assert mv._eligible_push_events(rejected, mv.DEFAULT_SETTINGS) == []
    assert mv._eligible_push_events(events, {**mv.DEFAULT_SETTINGS, "notify": False}) == []


def test_list_events_filters_st_chinext_and_counts(monkeypatch):
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    monkeypatch.setattr(mv, "SessionLocal", Session)
    from src.modules.market import message_service

    monkeypatch.setattr(
        message_service,
        "_load_tracked_symbols",
        lambda: ({"002943", "300308"}, set()),
    )
    db = Session()
    try:
        definitions = [
            ("t1", "300308", "中际旭创", "straight_surge", datetime(2026, 12, 28, 2, 0, 0)),
            ("t2", "688256", "寒武纪", "high_dive", datetime(2026, 12, 28, 2, 0, 1)),
            ("t3", "002943", "宇晶股份", "weak_to_strong", datetime(2026, 12, 28, 2, 0, 2)),
            ("t4", "600001", "*ST测试", "straight_surge", datetime(2026, 12, 28, 2, 0, 3)),
        ]
        for key, symbol, name, event_type, created_at in definitions:
            db.add(
                mv.IntradayMovementEvent(
                    event_key=key,
                    trade_date="2026-12-28",
                    symbol=symbol,
                    name=name,
                    event_type=event_type,
                    direction="opportunity",
                    level="normal",
                    title=event_type,
                    summary="",
                    price=10.5,
                    change_pct=5.0,
                    score=70,
                    confirmed=True,
                    metrics={},
                    created_at=created_at,
                    is_read=False,
                    is_muted=False,
                    notified=False,
                    notify_error="",
                )
            )
        db.commit()
    finally:
        db.close()

    all_data = mv.list_events("2026-12-28")
    assert all_data["count"] == 4
    assert all_data["counts"] == {
        "straight_surge": 2,
        "high_dive": 1,
        "weak_to_strong": 1,
    }
    assert {e["symbol"]: e["board"] for e in all_data["events"]} == {
        "300308": "创业板",
        "688256": "科创板",
        "002943": "主板",
        "600001": "主板",
    }
    assert next(e for e in all_data["events"] if e["symbol"] == "600001")["is_st"] is True
    assert next(e for e in all_data["events"] if e["symbol"] == "002943")["is_st"] is False

    no_st = mv.list_events("2026-12-28", exclude_st=True)
    assert no_st["count"] == 3
    assert {e["symbol"] for e in no_st["events"]} == {"300308", "688256", "002943"}
    assert no_st["counts"]["straight_surge"] == 1

    no_chinext = mv.list_events("2026-12-28", exclude_chinext=True)
    assert no_chinext["count"] == 3
    assert {e["symbol"] for e in no_chinext["events"]} == {"688256", "002943", "600001"}
    assert no_chinext["counts"] == {
        "straight_surge": 1,
        "high_dive": 1,
        "weak_to_strong": 1,
    }

    both = mv.list_events("2026-12-28", exclude_st=True, exclude_chinext=True)
    assert both["count"] == 2
    assert {e["symbol"] for e in both["events"]} == {"688256", "002943"}
    assert both["counts"] == {"high_dive": 1, "weak_to_strong": 1}

    no_star = mv.list_events("2026-12-28", exclude_star=True)
    assert no_star["count"] == 3
    assert {e["symbol"] for e in no_star["events"]} == {"300308", "002943", "600001"}
    assert no_star["counts"] == {"straight_surge": 2, "weak_to_strong": 1}

    no_growth_or_star = mv.list_events(
        "2026-12-28", exclude_chinext=True, exclude_star=True
    )
    assert {e["symbol"] for e in no_growth_or_star["events"]} == {"002943", "600001"}
    assert no_growth_or_star["counts"] == {"straight_surge": 1, "weak_to_strong": 1}

    watched = mv.list_events("2026-12-28", scope="watchlist", exclude_chinext=True)
    assert watched["count"] == 1
    assert [e["symbol"] for e in watched["events"]] == ["002943"]
    assert watched["counts"] == {"weak_to_strong": 1}

    dive_only = mv.list_events(
        "2026-12-28", event_type="high_dive", exclude_chinext=True
    )
    assert [e["symbol"] for e in dive_only["events"]] == ["688256"]
    assert dive_only["counts"] == {
        "straight_surge": 1,
        "high_dive": 1,
        "weak_to_strong": 1,
    }

    limited = mv.list_events("2026-12-28", limit=1, exclude_st=True)
    assert [e["symbol"] for e in limited["events"]] == ["002943"]


def test_attach_leader_tags_uses_matching_theme_atlas_day(monkeypatch):
    from src.modules.market.api import intraday_movements as api
    from src.modules.screener import theme_atlas

    atlas = {
        "trade_date": "2026-12-29",
        "items": [
            {
                "streak_leaders": [{"ticker": "002212"}],
                "rising_leaders": [{"ticker": "002212", "rising_rank": 1}],
                "hot_leaders": [{"ticker": "002212", "hot_theme_rank": 1}],
            }
        ],
    }
    monkeypatch.setattr(theme_atlas, "get_theme_atlas", lambda: atlas)
    payload = {
        "trade_date": "2026-12-29",
        "events": [
            {"symbol": "002212", "name": "天融信"},
            {"symbol": "600444", "name": "国机通用"},
        ],
    }

    result = api._attach_leader_tags(payload)

    assert result["leader_tags_date"] == "2026-12-29"
    tagged = next(e for e in result["events"] if e["symbol"] == "002212")
    assert [tag["label"] for tag in tagged["leader_tags"]] == [
        "连板龙头",
        "领涨龙头1",
        "人气龙头1",
    ]
    untagged = next(e for e in result["events"] if e["symbol"] == "600444")
    assert untagged["leader_tags"] == []

    stale = api._attach_leader_tags(
        {
            "trade_date": "2026-12-28",
            "events": [{"symbol": "002212", "name": "天融信"}],
        }
    )
    assert stale["leader_tags_date"] is None
    assert stale["events"][0]["leader_tags"] == []

    def _fail():
        raise RuntimeError("theme atlas unavailable")

    monkeypatch.setattr(theme_atlas, "get_theme_atlas", _fail)
    unavailable = api._attach_leader_tags(
        {
            "trade_date": "2026-12-29",
            "events": [{"symbol": "002212", "name": "天融信"}],
        }
    )
    assert unavailable["leader_tags_date"] is None
    assert unavailable["events"][0]["leader_tags"] == []


def test_prune_invalid_weak_events_uses_live_threshold(monkeypatch):
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    monkeypatch.setattr(mv, "SessionLocal", Session)
    db = Session()
    try:
        for key, symbol, event_type in [
            ("w-valid", "600001", "weak_to_strong"),
            ("w-stale", "600002", "weak_to_strong"),
            ("w-thin", "600003", "weak_to_strong"),
            ("other", "600004", "straight_surge"),
        ]:
            db.add(
                mv.IntradayMovementEvent(
                    event_key=key,
                    trade_date="2026-12-29",
                    symbol=symbol,
                    name=symbol,
                    event_type=event_type,
                    direction="opportunity",
                    level="normal",
                    title=event_type,
                    summary="",
                    price=10.5,
                    change_pct=5.0,
                    score=70,
                    confirmed=True,
                    metrics={},
                    is_read=False,
                    is_muted=False,
                    notified=False,
                    notify_error="",
                )
            )
        db.commit()
    finally:
        db.close()
    rows = [
        {"symbol": "600001", "price": 10.6, "prev_close": 10.0, "change_pct": 6.0},
        {"symbol": "600002", "price": 9.8, "prev_close": 10.0, "change_pct": -2.0},
        {"symbol": "600003", "price": 10.05, "prev_close": 10.0, "change_pct": 0.5},
        {"symbol": "600004", "price": 9.9, "prev_close": 10.0, "change_pct": -1.0},
    ]
    removed = mv.prune_invalid_weak_events(
        "2026-12-29", rows, {**mv.DEFAULT_SETTINGS, "weak_min_change_pct": 1.0}
    )
    assert removed == 2
    db = Session()
    try:
        keys = {row.event_key for row in db.query(mv.IntradayMovementEvent).all()}
        assert keys == {"w-valid", "other"}
    finally:
        db.close()


def test_list_events_hides_weak_events_that_closed_weak(monkeypatch):
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    monkeypatch.setattr(mv, "SessionLocal", Session)
    from src.modules.market import message_service

    monkeypatch.setattr(message_service, "_load_tracked_symbols", lambda: (set(), set()))
    db = Session()
    try:
        definitions = [
            ("w-valid", "600001", "weak_to_strong"),
            ("w-stale", "600002", "weak_to_strong"),
            ("w-thin", "600003", "weak_to_strong"),
            ("other", "600004", "straight_surge"),
        ]
        for key, symbol, event_type in definitions:
            db.add(
                mv.IntradayMovementEvent(
                    event_key=key,
                    trade_date="2026-12-29",
                    symbol=symbol,
                    name=symbol,
                    event_type=event_type,
                    direction="opportunity",
                    level="normal",
                    title=event_type,
                    summary="",
                    price=10.5,
                    change_pct=5.0,
                    score=70,
                    confirmed=True,
                    metrics={},
                    is_read=False,
                    is_muted=False,
                    notified=False,
                    notify_error="",
                )
            )
            db.add(
                DailyBar(
                    symbol=symbol,
                    trade_date="2026-12-28",
                    close=10.0,
                )
            )
        for symbol, close in [
            ("600001", 10.6),
            ("600002", 9.8),
            ("600003", 10.05),
            ("600004", 9.9),
        ]:
            db.add(DailyBar(symbol=symbol, trade_date="2026-12-29", close=close))
        db.commit()
    finally:
        db.close()
    # 盘中不做收盘复核，只由实时扫描器按最新行情剔除。
    monkeypatch.setattr(
        mv, "_now", lambda: datetime(2026, 12, 29, 14, 0, tzinfo=TZ)
    )
    intraday = mv.list_events("2026-12-29")
    assert intraday["count"] == 4
    # 收盘后按当日收盘价复核：收盘跌破昨收或涨幅低于阈值的不再展示。
    monkeypatch.setattr(
        mv, "_now", lambda: datetime(2026, 12, 29, 16, 0, tzinfo=TZ)
    )
    closed = mv.list_events("2026-12-29")
    assert closed["count"] == 2
    assert {e["symbol"] for e in closed["events"]} == {"600001", "600004"}
    assert closed["counts"] == {"weak_to_strong": 1, "straight_surge": 1}
    weak_only = mv.list_events("2026-12-29", event_type="weak_to_strong")
    assert [e["symbol"] for e in weak_only["events"]] == ["600001"]
