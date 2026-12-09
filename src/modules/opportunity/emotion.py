"""情绪门控：把情绪阶段当环境变量用，不用来给个股加分。

同日给所有股票加同分不区分谁更好；情绪只决定「今天该不该出手」：

- ``push``   ：风险阶段照常建单、照常推送
- ``record`` ：风险阶段仍建单，但只记录不推送（默认）
- ``off``    ：风险阶段不建单（退潮期不接飞刀）
"""

from __future__ import annotations

import logging

logger = logging.getLogger(__name__)

# 明确不做多的阶段；「分歧」仍可低仓位参与，故不列入
RISK_STAGES = {"退潮", "退潮初期", "冰点"}

GATE_LABELS = {
    "push": "正常推送",
    "record": "只记录不推送",
    "off": "退潮期不建单",
}

ALLOW = "allow"
RECORD = "record"
BLOCK = "block"


def stage_of(day: str) -> dict:
    """读当日情绪阶段；算不出来时如实返回不可用，不猜。"""
    try:
        from src.modules.screener import sentiment

        data = sentiment.compute_sentiment(day) or {}
    except Exception:  # noqa: BLE001
        logger.exception("[机会中心] 情绪阶段读取失败 day=%s", day)
        return {"available": False, "stage": "", "score": None}
    return {
        "available": bool(data.get("available")),
        "stage": str(data.get("stage") or ""),
        "score": data.get("score"),
    }


def decide(gate: str, stage: str, available: bool) -> str:
    """把「门控档位 + 阶段」折成 allow / record / block 三种动作。"""
    gate = gate if gate in GATE_LABELS else "record"
    risky = bool(available) and stage in RISK_STAGES
    if not risky:
        return ALLOW
    if gate == "off":
        return BLOCK
    if gate == "record":
        return RECORD
    return ALLOW


def pick_gate(gates: list[str]) -> str:
    """多条策略各自配置时取最严格的一档：off > record > push。"""
    known = [gate for gate in gates if gate in GATE_LABELS]
    if not known:
        return "record"
    for strictest in ("off", "record", "push"):
        if strictest in known:
            return strictest
    return "record"
