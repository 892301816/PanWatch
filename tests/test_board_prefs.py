"""天梯板块显示配置与同题材较强对照。"""

from __future__ import annotations

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import src.platform.persistence.models  # noqa: F401
from src.modules.screener import board_prefs
from src.platform.persistence.database import Base


@pytest.fixture()
def db(monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, autoflush=False)
    monkeypatch.setattr("src.platform.persistence.database.SessionLocal", lambda: Session())
    session = Session()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


def test_board_prefs_defaults_and_roundtrip(db):
    assert board_prefs.get_prefs()["mode"] == "theme"

    saved = board_prefs.save_prefs({"mode": "all", "hide": ["昨日连板"], "prefer": ["华为概念"]})
    assert saved["mode"] == "all"
    assert board_prefs.get_prefs()["prefer"] == ["华为概念"]

    with pytest.raises(ValueError):
        board_prefs.save_prefs({"mode": "weird"})


def test_apply_prefs_hides_and_pins():
    items = [
        {"name": "华为概念", "score": 90},
        {"name": "昨日连板", "score": 88},
        {"name": "人形机器人", "score": 87},
    ]
    out = board_prefs.apply_prefs(items, {"mode": "theme", "hide": ["昨日连板"], "prefer": ["人形机器人"]})

    assert [item["name"] for item in out] == ["人形机器人", "华为概念"]


def test_strong_peers_excludes_limit_up_and_picks_leaders(monkeypatch):
    from src.modules.screener import desk

    monkeypatch.setattr(
        "src.modules.screener.concepts.get_concept_map",
        lambda day: {
            "000001": [{"code": "t1", "name": "华为概念"}],
            "000002": [{"code": "t1", "name": "华为概念"}],
            "000003": [{"code": "t1", "name": "华为概念"}],
            "000004": [{"code": "t2", "name": "别的题材"}],
        },
    )
    monkeypatch.setattr(
        desk,
        "_day_changes",
        lambda day: {"000001": 9.9, "000002": 5.2, "000003": -1.0, "000004": 8.0},
    )
    monkeypatch.setattr(desk, "_names_of", lambda symbols: {s: f"股票{s[-1]}" for s in symbols})

    rows = desk.strong_peers("2026-12-08", "t1", ["000001"], limit=3)

    assert [row["symbol"] for row in rows] == ["000002"]
    assert rows[0]["change_pct"] == 5.2
