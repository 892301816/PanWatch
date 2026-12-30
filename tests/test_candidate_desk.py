from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from src.modules.screener import desk, desk_rounds, limitup_score


def test_peers_below_score_cutoff_are_frozen():
    pool = [
        {"symbol": "600001", "name": "甲", "limit_up_days": 2},
        {"symbol": "600002", "name": "乙", "limit_up_days": 2},
    ]
    topic = {"code": "t1", "name": "芯片设备"}
    group, = desk.cohort_groups(pool, {"erjinsan": pool[:1]}, {r["symbol"]: [topic] for r in pool})
    quotes = {"600001": {"at_limit": True}, "600002": {"at_limit": False}}
    assert desk.group_result(group["members"], quotes, False) == "同身位观察"
    assert "唯一晋级" in desk.group_result(group["members"], quotes, True)
    assert desk.group_result(group["members"], {"600001": quotes["600001"]}, True) == "证据不足"


def test_topic_first_disagreement_needs_observed_boundary():
    def row(*names):
        return len(names), {"sealed": set(names), "leaders": set(names[:1])}

    history = [row(), row(), row("甲", "乙", "丙"), row("乙", "丙")]
    assert desk_rounds.theme_cycle(history) == "首次分歧"
    assert desk_rounds.theme_cycle(history[:-1] + [None, history[-1]]) == "历史不足"


def test_minute_evidence_excludes_other_dates_and_future(monkeypatch):
    from src.platform.marketdata import marketdata_client

    def point(time, date, price):
        return SimpleNamespace(time=time, trade_date=date, price=price, volume=25, amount=25000)

    points = [point("0938", "20261202", 11), point("0939", "20261203", 10.8),
              point("0940", "20261203", 11), point("0941", "20261203", 10.9)]
    monkeypatch.setattr(marketdata_client, "get_market_data",
                        lambda: SimpleNamespace(intraday=lambda *a, **k: (points, 10)))
    snapshot = desk_rounds.minute_quote("600001", "2026-12-03", "09:40")
    assert snapshot["events"] == [{"at": "0940", "event": "分钟价触及涨停"}]
    assert [row[0] for row in snapshot["minute_window"]] == ["0939", "0940"]


def test_missing_theme_and_open_counts_each_recorded_as_unknown():
    _, factors = limitup_score.score_item(
        {"symbol": "600001", "limit_up_days": 1, "break_count": 0},
        {"concept_available": False},
    )
    assert [(f["points"], f["missing"]) for f in factors if f["key"] == "linkage"] == [(0, True)]
    assert next(f["missing"] for f in factors if f["key"] == "break_count")
    assert limitup_score._tier_of("093015")[0] == 10


def test_auction_retry_preserves_other_symbols_and_rejects_stale_quotes(monkeypatch):
    from datetime import datetime
    from zoneinfo import ZoneInfo

    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from src.modules.screener import auction

    db = create_engine("sqlite://")
    auction.AuctionSnapshot.__table__.create(db)
    monkeypatch.setattr(auction, "SessionLocal", sessionmaker(db))
    monkeypatch.setattr(auction, "is_trading_day", lambda *_: True)
    monkeypatch.setattr(auction, "candidate_symbols", lambda _: ["600001", "600002"])

    class Clock:
        @staticmethod
        def now(_):
            return datetime(2026, 12, 3, 9, 25, 40, tzinfo=ZoneInfo("Asia/Shanghai"))

    def quote(symbol, time, pct):
        return {"symbol": symbol, "quote_time": time, "open_price": 10.2, "pct": pct}

    rounds = iter([
        [quote("600001", "20261203092520", 2), quote("600002", "20261203092520", 3)],
        [quote("600001", "20261203092539", 4), quote("600003", "20261202150000", 9)],
    ])
    monkeypatch.setattr(auction, "datetime", Clock)
    monkeypatch.setattr(auction, "fetch_symbols", lambda _: next(rounds))
    for _ in range(2):
        auction.capture("2026-12-03")
    assert {s: row["pct"] for s, row in auction.snapshot_map("2026-12-03").items()} == {
        "600001": 4, "600002": 3,
    }


def test_comparison_uses_same_session_and_settled_amounts(monkeypatch):
    from datetime import datetime

    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from src.platform.persistence.models import DailyBar, LimitUpPool, ScreenerSnapshot

    engine = create_engine("sqlite://")
    for model in (DailyBar, LimitUpPool, ScreenerSnapshot):
        model.__table__.create(engine)
    sessions = sessionmaker(engine)
    monkeypatch.setattr(desk_rounds, "SessionLocal", sessions)
    with sessions.begin() as db:
        db.add_all([
            DailyBar(symbol="600001", trade_date="2026-12-03", volume=1000, amount=1_000_000, close=10),
            ScreenerSnapshot(symbol="600001", trade_date="2026-12-03", market="CN",
                             updated_at=datetime(2026, 12, 3, 3), price=10,
                             float_mv=50_000_000, amount=200_000, turnover_rate=0.1),
            LimitUpPool(symbol="600001", trade_date="2026-12-02", first_seal_time="094200",
                        turnover_rate=9),
        ])
    result = desk_rounds.comparison_metrics("2026-12-03", [{"symbol": "600001"}])["600001"]
    assert result["amount"] == 1_000_000
    assert result["turnover"] == 2
    assert result["turnover_estimated"]
    assert "first_seal" not in result


def test_candidate_changes_keep_intraday_time_and_prefer_actual_closes(monkeypatch):
    from datetime import datetime

    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from src.platform.persistence.models import DailyBar

    engine = create_engine("sqlite://")
    for model in (DailyBar, desk.DeskArchive):
        model.__table__.create(engine)
    sessions = sessionmaker(engine)
    monkeypatch.setattr(desk, "SessionLocal", sessions)
    monkeypatch.setattr(desk_rounds, "SessionLocal", sessions)
    day, observation = "2026-12-03", "2026-12-04"
    pool = {"trade_date": day, "observation_date": observation,
            "groups": [{"candidates": ["600001", "600002", "600003", "600004"]}]}
    with sessions.begin() as db:
        db.add_all([
            DailyBar(symbol="600001", trade_date=day, close=10, volume=1000),
            DailyBar(symbol="600001", trade_date=observation, close=9.5, volume=1000),
            DailyBar(symbol="600002", trade_date=day, close=10, volume=1000),
            DailyBar(symbol="600002", trade_date=observation, close=10, volume=0),
        ])
    desk.save(day, "round", "g", "09:40", {"date": observation, "quotes": {
        "600001": {"pct": 3}, "600002": {"pct": 0}, "600006": {"pct": 8},
    }})
    desk.save(day, "round", "g", "13:10", {"date": observation, "quotes": {"600001": {"pct": 4}}})
    desk.save(day, "round", "g", "15:00", {"date": observation, "quotes": {"600003": {"pct": -4}}})
    desk.save(day, "eod", "g", "15:00", {"date": observation, "quotes": {"600004": {"pct": -2}}})

    assert desk_rounds.candidate_changes(pool, datetime(2026, 12, 3, 20)) == {}
    assert desk_rounds.candidate_changes(pool, datetime(2026, 12, 4, 10)) == {
        "600001": {"pct": 3, "time": "09:40", "source": "intraday"},
        "600002": {"pct": 0, "time": "09:40", "source": "intraday"},
    }
    assert desk_rounds.candidate_changes(pool, datetime(2026, 12, 4, 16)) == {
        "600001": {"pct": -5, "time": "15:00", "source": "close"},
        "600002": {"pct": 0, "time": "09:40", "source": "intraday"},
        "600003": {"pct": -4, "time": "15:00", "source": "close"},
        "600004": {"pct": -2, "time": "15:00", "source": "close"},
    }


def test_tracking_archive_and_restore_apply_to_one_candidate_day(monkeypatch):
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from src.modules.screener import watchtrack
    from src.platform.persistence.models import DailyBar

    engine = create_engine("sqlite://")
    DailyBar.__table__.create(engine)
    watchtrack.CandidateTrack.__table__.create(engine)
    monkeypatch.setattr(watchtrack, "SessionLocal", sessionmaker(engine))
    monkeypatch.setattr(watchtrack, "ensure_table", lambda: None)

    old = watchtrack.add("2026-12-02", "600001", "甲", group_key="t1/yijiner/1")
    new = watchtrack.add("2026-12-03", "600001", "甲", group_key="t2/erjinsan/2")
    assert old["id"] != new["id"]
    assert watchtrack.archive(old["id"])["archived"]
    assert not watchtrack.listing("2026-12-03")["items"][0]["archived"]
    restored = watchtrack.add("2026-12-02", "600001", "甲", group_key=old["group_key"])
    assert restored["id"] == old["id"] and not restored["archived"]
    assert restored["group_key"] == "t1/yijiner/1"


def test_intraday_monitor_lookup_respects_observation_day_and_replay_time(monkeypatch):
    from datetime import date, datetime

    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from src.modules.automation import suggestion_pool
    from src.platform.persistence.models import StockSuggestion

    engine = create_engine("sqlite://")
    StockSuggestion.__table__.create(engine)
    sessions = sessionmaker(engine)
    monkeypatch.setattr(suggestion_pool, "SessionLocal", sessions)
    with sessions.begin() as db:
        for label, timestamp, agent in [
            ("上个观察日", datetime(2026, 12, 3, 15, 59), "intraday_monitor"),
            ("当日上午", datetime(2026, 12, 4, 1, 38), "intraday_monitor"),
            ("当日下午", datetime(2026, 12, 4, 5, 30), "intraday_monitor"),
            ("其他分析", datetime(2026, 12, 4, 1, 39), "premarket_outlook"),
        ]:
            db.add(StockSuggestion(stock_symbol="600001", action="watch", action_label=label,
                                   agent_name=agent, created_at=timestamp))

    notes = suggestion_pool.get_suggestions_for_stock(
        "600001", "CN", include_expired=True, limit=3, agent_name="intraday_monitor",
        observation_date=date(2026, 12, 4), before=datetime.fromisoformat("2026-12-04T09:40:59+08:00"),
    )
    assert [note["action_label"] for note in notes] == ["当日上午"]


def test_frozen_pool_backfills_missing_names(monkeypatch):
    from src.modules.screener import desk, theme_strength

    called = {}

    def fake_names(symbols):
        called["symbols"] = list(symbols)
        return {"002642": "荣联科技", "000525": "红太阳"}

    monkeypatch.setattr(theme_strength, "_names_for", fake_names)
    data = {
        "weak_to_strong": [
            {"symbol": "002642", "name": ""},
            {"symbol": "000525", "name": "红太阳"},
        ],
        "groups": [{"members": [{"symbol": "002642", "name": ""}]}],
    }
    out, changed = desk._fill_pool_names(data)
    assert changed is True
    assert out["weak_to_strong"][0]["name"] == "荣联科技"
    assert out["weak_to_strong"][1]["name"] == "红太阳"
    assert out["groups"][0]["members"][0]["name"] == "荣联科技"
    assert called["symbols"] == ["002642"]

    out2, changed2 = desk._fill_pool_names(out)
    assert changed2 is False and out2["weak_to_strong"][0]["name"] == "荣联科技"


def test_custom_stocks_roundtrip_dedupe_and_validation(monkeypatch):
    from src.modules.screener import custom_stocks
    from src.platform.persistence.models import AppSettings

    engine = create_engine("sqlite://", connect_args={"check_same_thread": False})
    AppSettings.__table__.create(engine)
    Session = sessionmaker(bind=engine, autoflush=False)
    monkeypatch.setattr("src.platform.persistence.database.SessionLocal", lambda: Session())

    assert custom_stocks.get_custom_stocks() == []
    saved = custom_stocks.save_custom_stocks({
        "items": [
            {"symbol": "600900", "name": " 长江电力 "},
            {"symbol": "600900", "name": "重复"},
            {"symbol": "002439", "name": "启明星辰"},
        ]
    })
    assert saved == [
        {"symbol": "600900", "name": "长江电力"},
        {"symbol": "002439", "name": "启明星辰"},
    ]
    assert custom_stocks.get_custom_stocks() == saved
    assert custom_stocks.save_custom_stocks([]) == []
    assert custom_stocks.get_custom_stocks() == []
    with pytest.raises(ValueError):
        custom_stocks.save_custom_stocks({"items": [{"symbol": "abc", "name": "坏代码"}]})
    with pytest.raises(ValueError):
        custom_stocks.save_custom_stocks({"items": "not-a-list"})
