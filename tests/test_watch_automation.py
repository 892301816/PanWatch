"""候选池自动化：计划价位转提醒条件与有效期。"""

from __future__ import annotations

from src.modules.screener import watch_automation


def test_level_condition_entry_and_stop():
    scenario = {"entry_low": 10.0, "entry_high": 10.5, "stop_loss_num": 9.6,
                "target1_low": 11.2, "target1_high": 11.5}
    entry = watch_automation._level_condition("entry", scenario)
    stop = watch_automation._level_condition("stop_loss", scenario)
    target = watch_automation._level_condition("target1", scenario)
    assert entry["items"][0]["op"] == "between"
    assert entry["items"][0]["value"] == [10.0, 10.5]
    assert stop["items"][0]["value"] == 9.6
    assert target["items"][0]["value"] == 11.2


def test_level_condition_missing_returns_none():
    assert watch_automation._level_condition("entry", {}) is None
    assert watch_automation._level_condition("stop_loss", {}) is None


def test_expire_at_is_next_weekday():
    value = watch_automation._expire_at(None)
    assert value.endswith(" 15:00")
    assert len(value.split(" ")[0]) == 10
