from types import SimpleNamespace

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
