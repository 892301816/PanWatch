"""异动（异常波动）口径与策略锚点校验的回归测试。"""

from __future__ import annotations

import pytest

from src.modules.screener import engine


def test_thresholds_follow_regulatory_scope():
    assert engine._threshold_of("600000") == 20.0
    assert engine._threshold_of("000001") == 20.0
    assert engine._threshold_of("300001") == 30.0
    assert engine._threshold_of("688001") == 30.0
    assert engine._threshold_of("600000", "*ST海航") == 12.0
    assert engine._threshold_of("830001") == 40.0
    assert engine._threshold_of("bj430047") == 40.0


def test_index_codes_use_classification_indices():
    assert engine._index_code_of("600000") == "000002"   # 上证A指
    assert engine._index_code_of("sh600000") == "000002"
    assert engine._index_code_of("000001") == "399107"   # 深证A指
    assert engine._index_code_of("300001") == "399102"   # 创业板综
    assert engine._index_code_of("688001") == "000688"   # 科创50


def test_index_fallback_flags_when_proxy_used(monkeypatch):
    """分类指数缺失时必须标记 index_fallback，而不是静默按 0 算。"""
    series = {
        "399107": {},
        "399001": {"2026-12-01": 100.0, "2026-12-04": 101.0},
    }
    monkeypatch.setattr(engine, "_load_index_map", lambda code: series.get(code, {}))
    monkeypatch.setattr(
        engine,
        "_index_code_of",
        lambda symbol: "399107",
    )
    monkeypatch.setattr(engine, "_threshold_of", lambda symbol, name=None: 20.0)

    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from sqlalchemy.pool import StaticPool

    import src.platform.persistence.models  # noqa: F401
    from src.platform.persistence.database import Base

    mem = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(mem)
    Session = sessionmaker(bind=mem, autoflush=False)
    db = Session()
    from src.platform.persistence.models import DailyBar

    for day, close in (("2026-12-01", 10.0), ("2026-12-02", 10.5), ("2026-12-03", 11.0), ("2026-12-04", 11.5)):
        db.add(DailyBar(symbol="000001", trade_date=day, close=close, high=close, low=close, open=close))
    db.commit()
    db.close()

    monkeypatch.setattr("src.platform.persistence.database.SessionLocal", lambda: Session())
    out = engine.abnormal_metrics("2026-12-04", ["000001"])
    assert out["000001"]["index_fallback"] is True
    assert out["000001"]["index_code"] == "399001"


def test_anchor_config_is_validated():
    from src.modules.strategy.template_runtime import normalize_anchors

    ok = normalize_anchors(
        {
            "trigger": {"mode": "prev_high"},
            "invalid": {"mode": "pct", "value": 5},
            "expire_days": 3,
        }
    )
    assert ok["trigger"] == {"mode": "prev_high"}
    assert ok["invalid"] == {"mode": "pct", "value": 5.0}
    assert ok["expire_days"] == 3

    with pytest.raises(ValueError):
        normalize_anchors({"trigger": {"mode": "unknown"}})
    with pytest.raises(ValueError):
        normalize_anchors({"invalid": {"mode": "price", "value": -1}})
    with pytest.raises(ValueError):
        normalize_anchors({"extra": 1})


def test_resolve_anchors_from_strategy_spec(monkeypatch):
    from src.modules.opportunity import anchors

    rows = [
        ("2026-12-08", 12.5, 11.0, 12.0),   # 入池日
        ("2026-12-05", 12.9, 11.5, 12.4),   # 前一日
    ]
    monkeypatch.setattr(anchors, "_rows", lambda symbol, day, limit=5: rows)

    default = anchors.resolve(None, "600000", "2026-12-08")
    assert default["trigger_price"] == 12.5          # 入池日最高
    assert default["invalid_price"] == 11.0          # 近5日低点

    strategy = anchors.resolve(
        {"trigger": {"mode": "prev_high"}, "invalid": {"mode": "pct", "value": 5}, "expire_days": 3},
        "600000",
        "2026-12-08",
    )
    assert strategy["trigger_price"] == 12.9         # 前一日高点
    assert strategy["invalid_price"] == 11.4         # 12.0 * 0.95
    assert strategy["expire_days"] == 3
    assert "前一日高点" in strategy["trigger_desc"]
