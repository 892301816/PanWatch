"""选股工作台 HTTP 接口。"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from src.modules.screener import ai_parse, concepts, engine, snapshot, topics
from src.modules.screener.constants import (
    DISCLAIMER,
    FIELD_CATALOG,
    OPS,
    PRESETS,
)
from src.platform.persistence.database import get_db
from src.platform.persistence.models import ScreenerRule

logger = logging.getLogger(__name__)
router = APIRouter()


class ConditionIn(BaseModel):
    field: str
    op: str = "eq"
    value: Any = None


class ScreenIn(BaseModel):
    conditions: list[ConditionIn] = Field(default_factory=list)
    logic: str = "all"
    exclude: list[str] = Field(default_factory=lambda: ["st"])
    order_by: str = "change_pct desc"
    limit: int = 0          # 0 = 全部
    offset: int = 0         # 服务端分页起点
    save: bool = True       # 是否写入选股历史(自动记录可关闭)
    code: str = ""          # 来源标识: custom / preset xxx / rule:123
    with_spark: bool = False
    refresh: bool = False


class ParseIn(BaseModel):
    text: str = Field(min_length=2, max_length=300)
    model_id: int | None = None


class RuleIn(BaseModel):
    name: str = Field(min_length=1, max_length=40)
    conditions: list[ConditionIn] = Field(default_factory=list)
    logic: str = "all"
    exclude: list[str] = Field(default_factory=lambda: ["st"])
    order_by: str = "change_pct desc"
    limit: int = 100
    market: str = "CN"


def _rule_to_dict(row: ScreenerRule) -> dict:
    payload = row.conditions or {}
    return {
        "code": f"rule:{row.id}",
        "id": row.id,
        "name": row.name,
        "description": payload.get("explanation") or "",
        "conditions": payload.get("conditions") or [],
        "logic": payload.get("logic", "all"),
        "exclude": payload.get("exclude", ["st"]),
        "order_by": row.order_by or payload.get("order_by") or "change_pct desc",
        "limit": row.limit_n or payload.get("limit") or 100,
        "is_preset": False,
    }


@router.get("/meta")
def get_meta(db: Session = Depends(get_db)):
    """字段目录、算子、预设策略与用户分组。"""
    rules = (
        db.query(ScreenerRule)
        .filter(ScreenerRule.is_preset.is_(False))
        .order_by(ScreenerRule.sort_order.asc(), ScreenerRule.id.asc())
        .all()
    )
    return {
        "fields": FIELD_CATALOG,
        "ops": OPS,
        "presets": [
            {**p, "is_preset": True, "logic": p.get("logic", "all")} for p in PRESETS
        ],
        "rules": [_rule_to_dict(r) for r in rules],
        "status": {
            **snapshot.snapshot_status(),
            "concepts": concepts.concept_index_status(
                snapshot.latest_trade_date().isoformat()
            ),
        },
        "disclaimer": DISCLAIMER,
    }


@router.post("/run")
def run_screen(payload: ScreenIn):
    """执行选股。同步函数,由 FastAPI 放到线程池,不阻塞事件循环。"""
    logger.info(
        "[选股] 执行 logic=%s conditions=%s limit=%s offset=%s",
        payload.logic,
        [f"{c.field}:{c.op}:{c.value}" for c in payload.conditions],
        payload.limit,
        payload.offset,
    )
    try:
        return engine.run_screen(payload.model_dump())
    except Exception as exc:  # noqa: BLE001
        logger.exception("[选股] 执行失败")
        raise HTTPException(500, f"选股失败: {exc}")


@router.get("/sentiment/history")
def get_sentiment_history(days: int = Query(default=20, ge=5, le=60)):
    """最近 N 个交易日的情绪序列，用于判断退潮趋势。"""
    from src.modules.screener import sentiment

    return sentiment.history(days)


@router.get("/sentiment")
def get_sentiment(date: str | None = Query(default=None, description="YYYY-MM-DD")):
    """打板情绪温度：涨停/炸板/溢价/晋级率 + 龙一状态与接力强度。"""
    from src.modules.screener import sentiment

    return sentiment.compute_sentiment(date)


@router.get("/ladder/down")
def get_ladder_down(date: str | None = Query(default=None, description="YYYY-MM-DD")):
    """跌停天梯：按连续跌停天数分组。"""
    try:
        return engine.get_ladder_down(date)
    except Exception as exc:  # noqa: BLE001
        logger.exception("[选股] 跌停天梯失败")
        raise HTTPException(500, f"跌停天梯加载失败: {exc}")


@router.get("/ladder")
def get_ladder(
    date: str | None = Query(default=None, description="YYYY-MM-DD"),
    concept: str | None = Query(default=None, description="只看该概念板块的涨停股"),
):
    """连涨天梯:按连板数分组 + 板块名,可按概念板块过滤。"""
    try:
        return engine.get_ladder(date, concept=concept)
    except Exception as exc:  # noqa: BLE001
        logger.exception("[选股] 天梯失败")
        raise HTTPException(500, f"天梯加载失败: {exc}")


@router.get("/boards")
def get_boards(
    date: str | None = Query(default=None, description="YYYY-MM-DD"),
    limit: int = Query(default=30, ge=1, le=100),
    include_style: bool = Query(default=False, description="是否包含新高/破净/红利等风格板块"),
    q: str | None = Query(default=None, description="按板块/题材名搜索"),
    sort: str = Query(default="score", pattern="^(score|limit_up)$", description="排序：强度分(sort)或涨停家数(limit_up)"),
):
    """板块强弱榜(默认只返回主题/概念板块)。"""
    try:
        return engine.get_boards(date, limit=limit, include_style=include_style, sort=sort, q=q)
    except Exception as exc:  # noqa: BLE001
        logger.exception("[选股] 板块榜失败")
        raise HTTPException(500, f"板块榜加载失败: {exc}")


@router.get("/concepts")
def list_concepts():
    """今日索引里的概念名(供条件编辑器做候选,避免手输与索引口径不一致)。"""
    trade_date = snapshot.latest_trade_date().isoformat()
    concepts.refresh_index_background(trade_date)
    mapping = concepts.get_concept_map(trade_date)
    seen: dict[str, int] = {}
    for cons in mapping.values():
        for c in cons:
            name = str(c.get("name") or "").strip()
            if name and name not in seen:
                seen[name] = int(c.get("rank") or 9999)
    items = [
        {"name": name, "rank": rank}
        for name, rank in sorted(seen.items(), key=lambda x: (x[1], x[0]))
    ]
    return {
        "trade_date": trade_date,
        "items": items,
        "source": concepts.board_source(),
    }


@router.post("/parse")
async def parse_text(payload: ParseIn, db: Session = Depends(get_db)):
    """一句话 → 结构化条件(只翻译,不执行)。"""
    try:
        return await ai_parse.parse_text(db, payload.text, payload.model_id)
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"[选股] AI 解析失败: {exc}")
        raise HTTPException(503, f"AI 解析失败: {exc}")


@router.post("/refresh")
def refresh_snapshot():
    """请求后台刷新，立即返回已有快照状态。"""
    queued = snapshot.request_refresh(force=True)
    concepts.refresh_index_background(snapshot.latest_trade_date().isoformat())
    return {**snapshot.snapshot_status(), "queued": queued}


@router.get("/status")
def get_status():
    trade_date = snapshot.latest_trade_date().isoformat()
    return {
        "snapshot": snapshot.snapshot_status(),
        "concepts": concepts.concept_index_status(trade_date),
    }


@router.get("/rules")
def list_rules(db: Session = Depends(get_db)):
    rows = (
        db.query(ScreenerRule)
        .filter(ScreenerRule.is_preset.is_(False))
        .order_by(ScreenerRule.sort_order.asc(), ScreenerRule.id.asc())
        .all()
    )
    return [_rule_to_dict(r) for r in rows]


@router.post("/rules")
def create_rule(payload: RuleIn, db: Session = Depends(get_db)):
    conditions = payload.model_dump()
    row = ScreenerRule(
        name=payload.name.strip(),
        market=payload.market,
        conditions={
            "conditions": conditions["conditions"],
            "logic": conditions["logic"],
            "exclude": conditions["exclude"],
            "order_by": conditions["order_by"],
            "limit": conditions["limit"],
        },
        order_by=payload.order_by,
        limit_n=payload.limit,
        is_preset=False,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return _rule_to_dict(row)


@router.put("/rules/{rule_id}")
def update_rule(rule_id: int, payload: RuleIn, db: Session = Depends(get_db)):
    row = db.query(ScreenerRule).filter(ScreenerRule.id == rule_id).first()
    if not row:
        raise HTTPException(404, "分组不存在")
    data = payload.model_dump()
    row.name = payload.name.strip()
    row.market = payload.market
    row.conditions = {
        "conditions": data["conditions"],
        "logic": data["logic"],
        "exclude": data["exclude"],
        "order_by": data["order_by"],
        "limit": data["limit"],
    }
    row.order_by = payload.order_by
    row.limit_n = payload.limit
    db.commit()
    db.refresh(row)
    return _rule_to_dict(row)


@router.delete("/rules/{rule_id}")
def delete_rule(rule_id: int, db: Session = Depends(get_db)):
    row = db.query(ScreenerRule).filter(ScreenerRule.id == rule_id).first()
    if not row:
        raise HTTPException(404, "分组不存在")
    db.delete(row)
    db.commit()
    return {"deleted": rule_id}

# ── 题材合成：AI 识别 + 增删 ─────────────────────────────────────────

def _topic_concept_names() -> list[str]:
    try:
        boards = concepts.fetch_concept_boards() or []
    except Exception:  # noqa: BLE001
        return []
    return sorted({str(item.get("name")) for item in boards if item.get("name")})


def _topic_match_concepts(keywords: list[str], names: list[str]) -> list[str]:
    hits: list[str] = []
    for keyword in keywords:
        word = str(keyword).strip()
        if not word:
            continue
        for name in names:
            if word in name and name not in hits:
                hits.append(name)
    return hits


@router.get("/topics")
def list_topics():
    """内置 + 用户题材。"""
    items = [
        {"name": item["name"], "concepts": item["concepts"], "user": bool(item.get("user"))}
        for item in topics.load_topics()
    ]
    return {"items": items, "concept_total": len(_topic_concept_names())}


class TopicAiIn(BaseModel):
    text: str = Field(min_length=1, max_length=500)
    model_id: int | None = None


@router.post("/topics/ai")
async def ai_topic(payload: TopicAiIn, db: Session = Depends(get_db)):
    """一句话生成题材草案（不落库）。"""
    import asyncio
    import json
    import os

    names = _topic_concept_names()
    if not names:
        raise HTTPException(503, "概念索引不可用，请先刷新数据")
    text = payload.text.strip()
    guess = [name for name in names if any(ch in text for ch in name[:2])][:120] or names[:120]
    system = (
        "你是 A 股题材归类助手。用户会描述一个题材，你要给出题材名与关键词。\n"
        "规则：\n"
        "1) 只输出 JSON：{\"name\":\"题材名\",\"keywords\":[\"关键词\"],\"note\":\"一句话说明\"}\n"
        "2) name 与用户用词一致，不超过 10 个汉字；keywords 3-10 个，用于匹配已有概念板块名\n"
        "3) 关键词必须是概念板块里可能出现的词（如 芯片、存储、算力、液冷、光通信），不要编造\n"
        f"4) 可参考的概念板块名（节选）：{'、'.join(guess)}\n"
        "5) 只输出 JSON，不要解释。"
    )
    try:
        from src.platform.ai.ai_failover import get_configured_failover_client

        client = get_configured_failover_client(db, payload.model_id)
        content = await asyncio.wait_for(
            client.chat(system, text[:2000], temperature=0.2),
            timeout=float(os.environ.get("AI_TOPIC_TIMEOUT", "60")),
        )
        raw = (content or "").strip()
        if raw.startswith("```"):
            raw = raw.split("\n", 1)[-1].rsplit("```", 1)[0].strip()
        start, end = raw.find("{"), raw.rfind("}")
        data = json.loads(raw[start:end + 1]) if start >= 0 and end > start else json.loads(raw)
    except asyncio.TimeoutError:
        raise HTTPException(504, "AI 生成超时，请重试或简化描述") from None
    except Exception as exc:  # noqa: BLE001
        logger.warning("[题材] AI 生成失败: %s", exc)
        raise HTTPException(502, f"AI 生成失败：{exc}") from exc

    keywords = [str(item) for item in (data.get("keywords") or [])][:12]
    matched = _topic_match_concepts(keywords, names)
    return {
        "name": str(data.get("name") or "").strip()[:20],
        "keywords": keywords,
        "concepts": matched,
        "matched": len(matched),
        "note": str(data.get("note") or ""),
    }


class TopicSaveIn(BaseModel):
    name: str = Field(min_length=1, max_length=20)
    concepts: list[str] = Field(default_factory=list)


@router.post("/topics")
def save_topic(payload: TopicSaveIn):
    name = payload.name.strip()
    concepts_wanted = [item.strip() for item in payload.concepts if item.strip()]
    if not concepts_wanted:
        raise HTTPException(400, "至少选择一个概念")
    known = set(_topic_concept_names())
    unknown = [item for item in concepts_wanted if known and item not in known]
    if unknown:
        raise HTTPException(400, f"未知概念：{'、'.join(unknown[:5])}")
    items = [
        {"name": item["name"], "concepts": item["concepts"]}
        for item in topics.load_user_topics()
        if item.get("name") != name
    ]
    items.append({"name": name, "concepts": concepts_wanted})
    topics.save_user_topics(items)
    return {"name": name, "concepts": concepts_wanted, "saved": True}


@router.delete("/topics/{name}")
def delete_topic(name: str):
    items = [
        {"name": item["name"], "concepts": item["concepts"]}
        for item in topics.load_user_topics()
        if item.get("name") != name
    ]
    topics.save_user_topics(items)
    return {"name": name, "removed": True}
