"""天梯「今日强势板块」的显示配置。

存一行 app_settings（key=ladder_board_prefs），支持：

- ``mode``：``theme`` 只看主题/概念板块（默认）｜``all`` 连风格板块一起看
- ``hide``：按板块名隐藏（例如不想看「昨日连板」这类条件板）
- ``prefer``：置顶展示的板块名，方便盯自己关注的题材

读不到配置时用默认值，不抛错；写配置时做白名单与长度校验。
"""

from __future__ import annotations

import json
import logging

logger = logging.getLogger(__name__)

SETTING_KEY = "ladder_board_prefs"
DEFAULT_PREFS: dict = {"mode": "theme", "hide": [], "prefer": []}
MODES = ("theme", "all")
MAX_NAMES = 30
MAX_NAME_LEN = 24


def _clean_names(values) -> list[str]:
    out: list[str] = []
    for value in values or []:
        name = str(value or "").strip()
        if not name:
            continue
        if len(name) > MAX_NAME_LEN:
            continue
        if name in out:
            continue
        out.append(name)
        if len(out) >= MAX_NAMES:
            break
    return out


def normalize_prefs(payload: dict | None) -> dict:
    payload = payload if isinstance(payload, dict) else {}
    mode = str(payload.get("mode") or DEFAULT_PREFS["mode"])
    if mode not in MODES:
        raise ValueError("显示模式只支持 theme / all")
    return {
        "mode": mode,
        "hide": _clean_names(payload.get("hide")),
        "prefer": _clean_names(payload.get("prefer")),
    }


def get_prefs() -> dict:
    from src.platform.persistence.database import SessionLocal
    from src.platform.persistence.models import AppSettings

    try:
        with SessionLocal() as db:
            row = db.query(AppSettings).filter(AppSettings.key == SETTING_KEY).one_or_none()
            if row is None or not row.value:
                return dict(DEFAULT_PREFS)
            return normalize_prefs(json.loads(row.value))
    except Exception:  # noqa: BLE001
        logger.exception("[板块] 读取显示配置失败，使用默认值")
        return dict(DEFAULT_PREFS)


def save_prefs(payload: dict) -> dict:
    from src.platform.persistence.database import SessionLocal
    from src.platform.persistence.models import AppSettings

    prefs = normalize_prefs(payload)
    with SessionLocal() as db:
        row = db.query(AppSettings).filter(AppSettings.key == SETTING_KEY).one_or_none()
        if row is None:
            row = AppSettings(key=SETTING_KEY, value="", description="天梯板块显示配置")
            db.add(row)
        row.value = json.dumps(prefs, ensure_ascii=False)
        db.commit()
    return prefs


def apply_prefs(items: list[dict], prefs: dict | None = None) -> list[dict]:
    """按配置过滤与置顶；不改变原有排序分值，只是展示顺序。"""
    prefs = prefs or get_prefs()
    hide = set(prefs.get("hide") or [])
    prefer = [name for name in (prefs.get("prefer") or [])]
    kept = [item for item in items if str(item.get("name") or "") not in hide]
    if not prefer:
        return kept
    order = {name: index for index, name in enumerate(prefer)}
    return sorted(
        kept,
        key=lambda item: order.get(str(item.get("name") or ""), len(order)),
    )
