"""接力候选池的自定义股票列表。

存一行 app_settings（key=candidate_custom_stocks），内容是 ``[{"symbol", "name"}]``。
只接受 A 股 6 位代码，自动去重并限制数量；读取失败按空列表处理，不影响候选池主体。
"""

from __future__ import annotations

import json
import logging
import re

logger = logging.getLogger(__name__)

SETTING_KEY = "candidate_custom_stocks"
MAX_ITEMS = 20
MAX_NAME_LEN = 40
_SYMBOL_RE = re.compile(r"^\d{6}$")


def normalize_items(payload) -> list[dict]:
    raw = payload.get("items") if isinstance(payload, dict) else payload
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise ValueError("自定义股票列表格式不正确")
    out: list[dict] = []
    seen: set[str] = set()
    for row in raw:
        if not isinstance(row, dict):
            raise ValueError("自定义股票条目格式不正确")
        symbol = str(row.get("symbol") or "").strip()
        if not _SYMBOL_RE.fullmatch(symbol):
            raise ValueError(f"股票代码格式不正确: {symbol or '空'}")
        if symbol in seen:
            continue
        seen.add(symbol)
        name = str(row.get("name") or "").strip()[:MAX_NAME_LEN] or symbol
        out.append({"symbol": symbol, "name": name})
        if len(out) >= MAX_ITEMS:
            break
    return out


def get_custom_stocks() -> list[dict]:
    from src.platform.persistence.database import SessionLocal
    from src.platform.persistence.models import AppSettings

    try:
        with SessionLocal() as db:
            row = db.query(AppSettings).filter(AppSettings.key == SETTING_KEY).one_or_none()
            if row is None or not row.value:
                return []
            return normalize_items(json.loads(row.value))
    except Exception:  # noqa: BLE001
        logger.exception("[候选池] 读取自定义股票失败，使用空列表")
        return []


def save_custom_stocks(payload) -> list[dict]:
    from src.platform.persistence.database import SessionLocal
    from src.platform.persistence.models import AppSettings

    items = normalize_items(payload)
    with SessionLocal() as db:
        row = db.query(AppSettings).filter(AppSettings.key == SETTING_KEY).one_or_none()
        if row is None:
            row = AppSettings(
                key=SETTING_KEY,
                value="",
                description="接力候选池自定义股票",
            )
            db.add(row)
        row.value = json.dumps(items, ensure_ascii=False)
        db.commit()
    return items
