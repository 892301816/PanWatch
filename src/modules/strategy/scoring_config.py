"""入场候选的打分配置（档位规则 + 加减项 + 有效门槛）。

默认值与 ``entry_candidates`` 里原来的硬编码一致；未配置时行为不变。
配置存在 ``app_settings`` 的 ``entry_scoring`` 键里，设置面板通过
``GET/PUT /api/recommendations/scoring-config`` 读写。
"""

from __future__ import annotations

import copy
import json
import logging
import math

logger = logging.getLogger(__name__)

SETTING_KEY = "entry_scoring"

DEFAULT_CONFIG: dict = {
    "base_scores": {
        "buy": 78.0,
        "add": 72.0,
        "hold": 58.0,
        "watch": 52.0,
        "alert": 45.0,
        "reduce": 30.0,
        "sell": 20.0,
        "avoid": 15.0,
    },
    # 档位判定：只看方向与形态，决定「要不要动手」
    "action_rules": {
        "ma_bull": 2.0,
        "ma_bear": -2.0,
        "macd_golden": 2.0,
        "macd_dead": -2.0,
        "volume_up": 1.0,
        "volume_down": -1.0,
        "volume_up_ratio": 1.8,
        "volume_down_ratio": 0.7,
        "pct_ok": 1.0,
        "pct_ok_min": 1.5,
        "pct_ok_max": 8.5,
        "pct_hot": -2.0,
        "pct_hot_min": 10.5,
        "pct_rebound": 1.0,
        "pct_rebound_max": -5.5,
        "support_near": 1.0,
        "support_near_pct": 3.0,
    },
    "action_thresholds": {"buy": 4, "add": 3, "avoid": -3},
    # 加减项：把动作折算成基准分后再调整，用于排序
    "score_rules": {
        "tag_each": 2.0,
        "tag_cap": 8.0,
        "pct_ok": 2.0,
        "pct_ok_min": 1.0,
        "pct_ok_max": 7.0,
        "pct_hot": -3.0,
        "pct_hot_min": 10.0,
        "turnover_high": 3.0,
        "turnover_high_amount": 3_000_000_000.0,
        "turnover_mid": 1.0,
        "turnover_mid_amount": 1_000_000_000.0,
        "ma_bull": 5.0,
        "ma_bear": -6.0,
    },
    # 自选 / Agent 建议的加减项
    "suggestion_rules": {
        "pct_ok": 2.0,
        "pct_ok_min": 0.5,
        "pct_ok_max": 6.0,
        "pct_hot": -3.0,
        "pct_hot_min": 10.0,
        "ma_bull": 8.0,
        "ma_bear": -8.0,
        "macd_golden": 5.0,
        "macd_dead": -5.0,
        "rsi_oversold": 2.0,
        "rsi_overbought": -3.0,
        "kdj_golden": 3.0,
        "kdj_dead": -3.0,
        "volume_high": 4.0,
        "volume_high_ratio": 2.0,
        "volume_mid": 2.0,
        "volume_mid_ratio": 1.3,
        "context_bonus_max": 5.0,
        "context_penalty_min": -3.0,
        "fresh_hours": 6,
        "fresh_bonus": 3.0,
        "stale_hours": 48,
        "stale_penalty": -3.0,
    },
    # 进「有效候选」的门槛
    "validity": {
        "market_min_score": 62.0,
        "watch_min_score": 55.0,
        "min_plan_quality": 90,
        "actions": ["buy", "add"],
    },
}

_NUMBER_PATHS = (
    ("base_scores", ("buy", "add", "hold", "watch", "alert", "reduce", "sell", "avoid")),
    ("action_rules", tuple(DEFAULT_CONFIG["action_rules"])),
    ("score_rules", tuple(DEFAULT_CONFIG["score_rules"])),
    ("suggestion_rules", tuple(DEFAULT_CONFIG["suggestion_rules"])),
)


def _deep_merge(base: dict, override: dict) -> dict:
    out = copy.deepcopy(base)
    for key, value in (override or {}).items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _deep_merge(out[key], value)
        else:
            out[key] = value
    return out


def validate(payload: dict | None) -> dict:
    """校验并补全默认值；不合法直接抛 ValueError。"""
    if payload is not None and not isinstance(payload, dict):
        raise ValueError("打分配置必须是对象")
    merged = _deep_merge(DEFAULT_CONFIG, payload or {})

    for section, keys in _NUMBER_PATHS:
        values = merged.get(section)
        if not isinstance(values, dict):
            raise ValueError(f"{section} 必须是对象")
        for key in keys:
            value = values.get(key)
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
                raise ValueError(f"{section}.{key} 必须是数字")
            values[key] = float(value)

    thresholds = merged.get("action_thresholds")
    if not isinstance(thresholds, dict):
        raise ValueError("action_thresholds 必须是对象")
    for key in ("buy", "add", "avoid"):
        value = thresholds.get(key)
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            raise ValueError(f"action_thresholds.{key} 必须是数字")
        thresholds[key] = float(value)
    if not thresholds["avoid"] < thresholds["add"] < thresholds["buy"]:
        raise ValueError("阈值需要满足 回避 < 加仓 < 建仓")

    validity = merged.get("validity")
    if not isinstance(validity, dict):
        raise ValueError("validity 必须是对象")
    for key in ("market_min_score", "watch_min_score"):
        value = validity.get(key)
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            raise ValueError(f"validity.{key} 必须是数字")
        if not 0 <= value <= 100:
            raise ValueError(f"validity.{key} 需要在 0~100 之间")
        validity[key] = float(value)
    quality = validity.get("min_plan_quality")
    if isinstance(quality, bool) or not isinstance(quality, (int, float)) or not 0 <= quality <= 100:
        raise ValueError("validity.min_plan_quality 需要在 0~100 之间")
    validity["min_plan_quality"] = int(quality)
    actions = validity.get("actions")
    if not isinstance(actions, list) or not actions:
        raise ValueError("validity.actions 不能为空")
    allowed = {"buy", "add", "hold", "watch", "alert", "reduce", "sell", "avoid"}
    if any(str(item) not in allowed for item in actions):
        raise ValueError("validity.actions 含未知动作")
    validity["actions"] = [str(item) for item in actions]
    return merged


_CACHE: dict = {"ts": 0.0, "config": None}
_CACHE_TTL_SEC = 60.0


def load() -> dict:
    """读取配置（60 秒缓存）；没有配置或读取失败时返回默认值（不抛错）。"""
    import time

    if _CACHE["config"] is not None and time.time() - float(_CACHE["ts"] or 0) < _CACHE_TTL_SEC:
        return copy.deepcopy(_CACHE["config"])
    try:
        from src.platform.persistence.database import SessionLocal
        from src.platform.persistence.models import AppSettings

        with SessionLocal() as db:
            row = db.query(AppSettings).filter(AppSettings.key == SETTING_KEY).one_or_none()
            config = validate(json.loads(row.value)) if row is not None and row.value else copy.deepcopy(DEFAULT_CONFIG)
    except Exception:  # noqa: BLE001
        logger.exception("[打分] 读取配置失败，使用默认值")
        config = copy.deepcopy(DEFAULT_CONFIG)
    _CACHE["ts"] = time.time()
    _CACHE["config"] = config
    return copy.deepcopy(config)


def save(payload: dict | None) -> dict:
    from src.platform.persistence.database import SessionLocal
    from src.platform.persistence.models import AppSettings

    config = validate(payload)
    with SessionLocal() as db:
        row = db.query(AppSettings).filter(AppSettings.key == SETTING_KEY).one_or_none()
        if row is None:
            row = AppSettings(key=SETTING_KEY, value="", description="机会打分规则")
            db.add(row)
        row.value = json.dumps(config, ensure_ascii=False)
        db.commit()
    _CACHE["ts"] = 0.0
    _CACHE["config"] = None
    return config


def reset() -> dict:
    return save(DEFAULT_CONFIG)
