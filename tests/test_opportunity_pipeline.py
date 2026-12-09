"""机会中心 P1：观察单幂等、策略内配额、零命中状态、推送不重复、到期结算。"""

from __future__ import annotations

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import src.platform.persistence.models  # noqa: F401  注册 ORM 模型
from src.modules.opportunity import pipeline, watches
from src.platform.persistence.database import Base
from src.platform.persistence.models import OpportunityWatch, StrategyPlaybook


@pytest.fixture()
def db():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine, autocommit=False, autoflush=False)()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


@pytest.fixture(autouse=True)
def _stub_market(monkeypatch):
    """单测不碰真实情绪与日K：情绪给「震荡」，锚点给固定价。"""
    from src.modules.opportunity import anchors, emotion

    monkeypatch.setattr(
        emotion,
        "stage_of",
        lambda day: {"available": True, "stage": "震荡", "score": 60},
    )
    monkeypatch.setattr(
        anchors,
        "anchors",
        lambda symbol, day: {
            "trigger_price": 10.0,
            "invalid_price": 9.0,
            "trigger_desc": "站上 10.00",
            "data_as_of": day,
        },
    )
    monkeypatch.setattr(anchors, "close_of", lambda symbol, day: 10.5)


def _builder(rows):
    def build(trade_date):
        return {
            "trade_date": trade_date,
            "yijiner": rows,
            "erjinsan": [],
            "weak_to_strong": [],
        }

    return build


def _checker(verdicts):
    def call(symbols, db=None):
        items = []
        for symbol in symbols:
            spec = verdicts.get(symbol)
            if spec is None:
                items.append(
                    {
                        "symbol": symbol,
                        "verdict": "数据不足",
                        "has_playbook": True,
                        "error": "历史数据不足(需至少 60 根日K)",
                    }
                )
                continue
            verdict, hits, total = spec
            items.append(
                {
                    "symbol": symbol,
                    "name": "接力精选",
                    "verdict": verdict,
                    "has_playbook": True,
                    "revision_id": 7,
                    "rules_hash": "abc123",
                    "buy_hits": hits,
                    "buy_total": total,
                    "as_of": "2026-12-05",
                    "buy_checks": [{"label": "量比", "ok": hits == total}],
                }
            )
        return {"items": items}

    return call


def _enable_playbook(db, *, quota=2, expire_days=2, emotion_gate="push"):
    db.add(
        StrategyPlaybook(
            scope="global",
            symbol="",
            name="接力精选",
            enabled=True,
            watch_quota=quota,
            expire_days=expire_days,
            emotion_gate=emotion_gate,
        )
    )
    db.commit()


def test_watch_identity_prevents_duplicate_rows(db):
    kwargs = dict(
        market="CN",
        symbol="600001",
        name="甲",
        strategy_id=0,
        revision_id=7,
        enter_date="2026-12-05",
    )
    first, created_first = watches.upsert_watch(db, **kwargs)
    second, created_second = watches.upsert_watch(db, **kwargs)
    db.commit()

    assert created_first is True
    assert created_second is False
    assert first.id == second.id
    assert db.query(OpportunityWatch).count() == 1


def test_quota_keeps_only_top_ranked_per_strategy(db, monkeypatch):
    _enable_playbook(db, quota=2)
    rows = [
        {"symbol": "600001", "name": "甲", "score": 86},
        {"symbol": "600002", "name": "乙", "score": 81},
        {"symbol": "600003", "name": "丙", "score": 74},
    ]
    verdicts = {row["symbol"]: ("符合买入", 3, 3) for row in rows}
    monkeypatch.setattr(pipeline.messages, "send_close_summary", lambda *a, **k: 1)

    result = pipeline.run_close(
        "2026-12-05",
        db=db,
        builder=_builder(rows),
        checker=_checker(verdicts),
    )

    assert result["status"] == "ok"
    assert result["hit_count"] == 2
    kept = watches.list_watches(db, trade_date="2026-12-05")
    assert [item["symbol"] for item in kept] == ["600001", "600002"]
    assert [item["rank_in_strategy"] for item in kept] == [1, 2]
    assert kept[0]["strategy_name"] == "接力精选"
    assert kept[0]["revision_id"] == 7


def test_missing_data_counted_separately_and_never_watched(db, monkeypatch):
    _enable_playbook(db)
    rows = [
        {"symbol": "600001", "name": "甲", "score": 86},
        {"symbol": "600004", "name": "丁", "score": 70},
    ]
    verdicts = {"600001": ("符合买入", 3, 3)}
    monkeypatch.setattr(pipeline.messages, "send_close_summary", lambda *a, **k: 1)

    result = pipeline.run_close(
        "2026-12-05",
        db=db,
        builder=_builder(rows),
        checker=_checker(verdicts),
    )

    assert result["checked"] == 1
    assert result["missing_data"] == 1
    assert [item["symbol"] for item in result["items"]] == ["600001"]


def test_zero_hits_is_ok_not_failed(db, monkeypatch):
    """有候选、但一条都不满足策略 → 零命中，仍然是运行成功。"""
    _enable_playbook(db)
    monkeypatch.setattr(pipeline.messages, "send_close_summary", lambda *a, **k: 1)
    rows = [{"symbol": "600001", "name": "甲", "score": 86}]
    verdicts = {"600001": ("观察", 1, 3)}

    result = pipeline.run_close(
        "2026-12-05",
        db=db,
        builder=_builder(rows),
        checker=_checker(verdicts),
    )

    assert result["status"] == "ok"
    assert result["hit_count"] == 0
    assert result["items"] == []


def test_empty_universe_is_partial_not_ok(db, monkeypatch):
    """候选池为空说明行情没就绪，不能记成「零命中」。"""
    _enable_playbook(db)
    monkeypatch.setattr(pipeline.messages, "send_close_summary", lambda *a, **k: 1)

    result = pipeline.run_close(
        "2026-12-05",
        db=db,
        builder=_builder([]),
        checker=_checker({}),
    )

    assert result["status"] == "partial"
    assert result["universe_size"] == 0


def test_rerun_does_not_push_twice(db, monkeypatch):
    _enable_playbook(db)
    rows = [{"symbol": "600001", "name": "甲", "score": 86}]
    verdicts = {"600001": ("符合买入", 3, 3)}
    sent = []
    monkeypatch.setattr(
        pipeline.messages,
        "send_close_summary",
        lambda *a, **k: sent.append(1) or 1,
    )

    first = pipeline.run_close("2026-12-05", db=db, builder=_builder(rows), checker=_checker(verdicts))
    second = pipeline.run_close("2026-12-05", db=db, builder=_builder(rows), checker=_checker(verdicts))

    assert first["pushed"] == 1
    assert second["pushed"] == 0
    assert len(sent) == 1


def test_falls_back_to_pool_when_no_strategy_matches_universe(db, monkeypatch):
    """候选里没有适用的策略卡（只有别只股票的单票卡）时，按候选分兜底，避免永远零命中。"""
    _enable_playbook(db)
    rows = [
        {"symbol": "600001", "name": "甲", "score": 86},
        {"symbol": "600002", "name": "乙", "score": 81},
        {"symbol": "600003", "name": "丙", "score": 74},
    ]

    def no_card(symbols, db=None):
        return {"items": [{"symbol": s, "verdict": "未配置策略", "has_playbook": False} for s in symbols]}

    monkeypatch.setattr(pipeline.messages, "send_close_summary", lambda *a, **k: 1)
    result = pipeline.run_close("2026-12-05", db=db, builder=_builder(rows), checker=no_card)

    assert result["status"] == "ok"
    assert result["hit_count"] == 2
    assert {item["enter_source"] for item in result["items"]} == {"screener_pool"}
    assert [item["symbol"] for item in result["items"]] == ["600001", "600002"]


def test_rejections_record_not_matched_and_below_quota(db, monkeypatch):
    """落选原因要能分开：没满足条件 vs 命中了但排不进名额。"""
    _enable_playbook(db, quota=1)
    rows = [
        {"symbol": "600001", "name": "甲", "score": 86},
        {"symbol": "600002", "name": "乙", "score": 81},
        {"symbol": "600003", "name": "丙", "score": 70},
    ]
    verdicts = {
        "600001": ("符合买入", 3, 3),
        "600002": ("符合买入", 3, 3),
        "600003": ("观察", 1, 3),
    }
    monkeypatch.setattr(pipeline.messages, "send_close_summary", lambda *a, **k: 1)

    pipeline.run_close("2026-12-05", db=db, builder=_builder(rows), checker=_checker(verdicts))

    kinds = {}
    for row in watches.rejections(db, trade_date="2026-12-05"):
        kinds[row["kind"]] = kinds.get(row["kind"], 0) + 1
    assert kinds.get("below_quota") == 1
    assert kinds.get("not_matched") == 1


def test_emotion_gate_record_marks_skipped_and_does_not_push(db, monkeypatch):
    """退潮期 + record：照样建单，但明确标成只记录不推送。"""
    _enable_playbook(db, emotion_gate="record")
    from src.modules.opportunity import emotion

    monkeypatch.setattr(
        emotion,
        "stage_of",
        lambda day: {"available": True, "stage": "退潮", "score": 20},
    )
    sent = []
    monkeypatch.setattr(pipeline.messages, "send_close_summary", lambda *a, **k: sent.append(1) or 1)
    rows = [{"symbol": "600001", "name": "甲", "score": 86}]

    result = pipeline.run_close(
        "2026-12-05",
        db=db,
        builder=_builder(rows),
        checker=_checker({"600001": ("符合买入", 3, 3)}),
    )

    assert result["emotion"]["action"] == "record"
    assert result["items"][0]["push_state"] == "skipped"
    assert result["pushed"] == 0
    assert sent == []


def test_emotion_gate_off_blocks_watch_creation(db, monkeypatch):
    """退潮期 + off：不建单，并在落选里写明是情绪门控。"""
    _enable_playbook(db, emotion_gate="off")
    from src.modules.opportunity import emotion

    monkeypatch.setattr(
        emotion,
        "stage_of",
        lambda day: {"available": True, "stage": "冰点", "score": 10},
    )
    monkeypatch.setattr(pipeline.messages, "send_close_summary", lambda *a, **k: 1)
    rows = [{"symbol": "600001", "name": "甲", "score": 86}]

    result = pipeline.run_close(
        "2026-12-05",
        db=db,
        builder=_builder(rows),
        checker=_checker({"600001": ("符合买入", 3, 3)}),
    )

    assert result["emotion"]["action"] == "block"
    assert result["items"] == []
    assert db.query(OpportunityWatch).count() == 0
    assert any(row["kind"] == "emotion_gate" for row in watches.rejections(db, trade_date="2026-12-05"))


def test_trigger_fires_once_and_pushes_once(db, monkeypatch):
    """价格穿过触发价只触发一次、只推一次；重跑判定不会重复打扰。"""
    from src.modules.opportunity import triggers

    watch, _ = watches.upsert_watch(
        db,
        market="CN",
        symbol="600001",
        name="甲",
        enter_date="2026-12-09",
        trigger_price=10.0,
        invalid_price=9.0,
        expire_date="2026-12-11",
    )
    db.commit()
    sent = []
    monkeypatch.setattr(triggers.messages, "send_trigger_summary", lambda *a, **k: sent.append(1) or 1)

    first = triggers.evaluate("2026-12-10", quotes={"600001": {"last": 10.5}}, db=db)
    second = triggers.evaluate("2026-12-10", quotes={"600001": {"last": 10.6}}, db=db)

    assert first["triggered"] == 1 and first["pushed"] == 1
    assert second["triggered"] == 0 and second["pushed"] == 0
    assert len(sent) == 1
    assert watch.status == "triggered"
    assert watches.events(db, watch.id)[0]["kind"] == "trigger"


def test_invalid_price_marks_watch_invalidated(db):
    from src.modules.opportunity import triggers

    watch, _ = watches.upsert_watch(
        db,
        market="CN",
        symbol="600002",
        enter_date="2026-12-09",
        trigger_price=10.0,
        invalid_price=9.0,
        expire_date="2026-12-11",
    )
    db.commit()

    result = triggers.evaluate("2026-12-10", quotes={"600002": {"last": 8.8}}, db=db, notify=False)

    assert result["invalidated"] == 1
    assert watch.status == "invalidated"


def test_same_day_close_does_not_trigger(db):
    """入池日收盘价等于最高价是常态，不能当天就判触发。"""
    from src.modules.opportunity import triggers

    watch, _ = watches.upsert_watch(
        db,
        market="CN",
        symbol="600003",
        enter_date="2026-12-09",
        trigger_price=10.0,
        invalid_price=9.0,
        expire_date="2026-12-11",
    )
    db.commit()

    result = triggers.evaluate("2026-12-09", quotes={"600003": {"last": 10.6}}, db=db, notify=False)

    assert result["checked"] == 0
    assert result["triggered"] == 0
    assert watch.status == "pending"


def test_review_counts_days(db):
    from datetime import date

    today = date.today().isoformat()
    watches.upsert_watch(db, market="CN", symbol="600001", enter_date=today)
    triggered, _ = watches.upsert_watch(db, market="CN", symbol="600002", enter_date=today)
    triggered.status = watches.TRIGGERED
    db.commit()

    data = pipeline.review(days=5, db=db)

    assert data["totals"]["created"] == 2
    assert data["totals"]["triggered"] == 1
    assert data["totals"]["trigger_rate"] == 0.5


def test_template_catalog_and_fork(db):
    from types import SimpleNamespace

    from src.modules.strategy.api.playbooks import template_catalog, template_fork

    catalog = template_catalog()
    assert catalog["total"] == 26
    spec = next(item for item in catalog["items"] if item["id"] == "trend_breakout")
    assert spec["params"], "内置模板应能读到参数"

    result = template_fork(
        "trend_breakout",
        SimpleNamespace(scope="global", symbol="", name=None, market="CN", params={}),
        db=db,
    )
    assert result["ok"] is True
    assert result["draft"]["name"].startswith("趋势突破") or result["draft"]["name"]


def test_expire_stale_closes_only_past_due_pending(db):
    watch, _ = watches.upsert_watch(
        db,
        market="CN",
        symbol="600001",
        enter_date="2026-12-01",
        expire_date="2026-12-03",
    )
    fresh, _ = watches.upsert_watch(
        db,
        market="CN",
        symbol="600002",
        enter_date="2026-12-05",
        expire_date="2026-12-09",
    )
    db.commit()

    expired = watches.expire_stale(db, day="2026-12-05")
    db.commit()

    assert expired == 1
    assert watch.status == "expired"
    assert fresh.status == "pending"
    assert watches.events(db, watch.id)[0]["kind"] == "expire"
