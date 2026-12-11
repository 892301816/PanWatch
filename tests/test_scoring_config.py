"""打分配置：默认值、校验与档位/打分对配置的响应。"""

from __future__ import annotations

import pytest

from src.modules.strategy import scoring_config
from src.modules.strategy import entry_candidates as ec


def test_default_config_matches_legacy_numbers():
    cfg = scoring_config.validate({})
    assert cfg["base_scores"]["buy"] == 78.0
    assert cfg["base_scores"]["watch"] == 52.0
    assert cfg["action_thresholds"]["buy"] == 4.0
    assert cfg["validity"]["market_min_score"] == 62.0
    assert cfg["validity"]["min_plan_quality"] == 90


def test_validate_rejects_inverted_thresholds():
    with pytest.raises(ValueError):
        scoring_config.validate({"action_thresholds": {"buy": 2, "add": 3, "avoid": -3}})
    with pytest.raises(ValueError):
        scoring_config.validate({"validity": {"market_min_score": 120, "watch_min_score": 55, "min_plan_quality": 90, "actions": ["buy"]}})


def test_action_decision_follows_config_thresholds():
    quote = {"change_pct": 2.0, "current_price": 10.0}
    kline = {"trend": "多头排列", "macd_cross": "金叉", "volume_ratio": 1.9}

    cfg = scoring_config.validate({})
    default = ec._derive_decision_cfg(quote, kline, cfg)
    assert default["points"] == 6.0
    assert default["action"] == "buy"

    strict = scoring_config.validate({"action_thresholds": {"buy": 7, "add": 3, "avoid": -3}})
    assert ec._derive_decision_cfg(quote, kline, strict)["action"] == "add"

    loose = scoring_config.validate({"action_thresholds": {"buy": 1, "add": 0.5, "avoid": -3}})
    assert ec._derive_decision_cfg({"change_pct": -8.0}, {}, loose)["action"] == "buy"


def test_score_uses_configurable_weights():
    cfg = scoring_config.validate(
        {"base_scores": {"buy": 50}, "score_rules": {"tag_each": 0, "tag_cap": 0, "ma_bull": 0, "pct_ok": 0, "pct_hot": 0, "turnover_high": 0, "turnover_mid": 0}}
    )
    score, _ = ec._score_candidate_cfg(
        action="buy",
        quote={"change_pct": 3.0, "turnover": 5e9},
        kline={"trend": "多头排列"},
        strategy_tags=["trend_follow"],
        rules=cfg,
    )
    assert score == 50.0
