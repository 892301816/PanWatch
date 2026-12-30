"""选股工作台 HTTP 接口。"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from src.modules.screener import ai_parse, auction, desk, concepts, engine, snapshot, theme_atlas, theme_strength, topics
from src.modules.screener.constants import (
    DISCLAIMER,
    FIELD_CATALOG,
    OPS,
    PRESETS,
)
from src.platform.persistence.database import get_db
from src.platform.persistence.models import LimitUpPoolRun, ScreenerRule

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
def get_sentiment_history(
    days: int = Query(default=20, ge=5, le=60),
    date: str | None = Query(default=None, description="截止日期，盘中传当日"),
):
    """最近 N 个交易日的情绪序列，用于判断退潮趋势。优先读已落库快照。"""
    from src.modules.screener import sentiment

    points = sentiment.stored_points(days, date)
    if len(points) >= 5:
        return {
            "trade_date": date or (points[-1].get("trade_date") if points else ""),
            "days": days,
            "points": points,
            "source": "store",
        }
    return sentiment.history(days, date)


@router.get("/sentiment")
def get_sentiment(date: str | None = Query(default=None, description="YYYY-MM-DD")):
    """打板情绪温度：涨停/炸板/溢价/晋级率 + 龙一状态与接力强度。优先读库。"""
    from src.modules.screener import sentiment

    stored = sentiment.stored_snapshot(date)
    if stored:
        return {**stored, "source": "store"}
    return sentiment.compute_sentiment(date)


@router.post("/sentiment/precompute")
def precompute_sentiment(days: int = Query(default=20, ge=1, le=60)):
    """手动补算并落库（定时任务在收盘后也会跑一次）。"""
    from src.modules.screener import sentiment

    payload = sentiment.compute_sentiment(None)
    history = sentiment.history(min(max(days, 5), 60), None)
    return {
        "stored": bool(payload.get("available")),
        "trade_date": payload.get("trade_date"),
        "history_points": len(history.get("points") or []),
    }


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


@router.get("/home-summary")
def get_home_summary(db: Session = Depends(get_db)):
    """Homepage preview from the saved ladder and the frozen candidate pool."""
    from src.modules.screener import limit_up_service

    day = snapshot.latest_trade_date().isoformat()
    ladder_day = db.scalar(select(LimitUpPoolRun.trade_date).where(
        LimitUpPoolRun.trade_date <= day).order_by(LimitUpPoolRun.trade_date.desc()).limit(1))
    ladder = None
    if ladder_day:
        _, items = limit_up_service._read_run(db, ladder_day)
        levels = {}
        for item in sorted(items, key=lambda item: item["first_seal_time"] or "99:99"):
            level = item["limit_up_days"]
            if level > 0:
                levels.setdefault(level, []).append(item["name"] or item["symbol"])
        ladder = {
            "trade_date": ladder_day, "limit_up": len(items), "max_days": max(levels, default=0),
            "levels": [{"days": level, "count": len(levels[level]), "names": levels[level][:2]}
                       for level in sorted(levels, reverse=True)[:3]],
        }

    latest_pool = db.scalar(select(desk.DeskArchive).where(
        desk.DeskArchive.version == desk.VERSION, desk.DeskArchive.kind == "pool",
        desk.DeskArchive.day <= desk.latest_completed(),
    ).order_by(desk.DeskArchive.day.desc()).limit(1))
    candidates = None
    if latest_pool:
        pool = latest_pool.data
        rows = {}
        for mode in desk.GROUPS:
            for item in pool.get(mode, []):
                rows.setdefault(item["symbol"], {
                    "symbol": item["symbol"], "name": item["name"], "mode": mode, "score": item.get("score"),
                })
        previews = sorted(rows.values(), key=lambda item: -(item["score"] if item["score"] is not None else -1))
        candidates = {
            "trade_date": pool["trade_date"], "observation_date": pool["observation_date"],
            "count": len(rows), "items": previews[:3],
        }
    return {"candidates": candidates, "ladder": ladder}


@router.get("/board-prefs")
def get_board_prefs():
    """天梯板块显示配置：模式（theme/all）、隐藏名、置顶名。"""
    from src.modules.screener import board_prefs

    return board_prefs.get_prefs()


@router.put("/board-prefs")
def update_board_prefs(payload: dict):
    from src.modules.screener import board_prefs

    try:
        return board_prefs.save_prefs(payload)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.get("/desk/custom-stocks")
def get_desk_custom_stocks():
    """接力候选池自定义股票列表。"""
    from src.modules.screener import custom_stocks

    return {"items": custom_stocks.get_custom_stocks()}


@router.put("/desk/custom-stocks")
def update_desk_custom_stocks(payload: dict):
    """整体保存自定义股票列表（按添加顺序，最多 20 只）。"""
    from src.modules.screener import custom_stocks

    try:
        return {"items": custom_stocks.save_custom_stocks(payload)}
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.get("/desk/strong-peers")
def get_desk_strong_peers(
    date: str = Query(description="YYYY-MM-DD"),
    theme: str = Query(description="题材板块代码"),
    exclude: str = Query(default="", description="逗号分隔的排除股票代码（同身位成员）"),
    observe: str | None = Query(default=None, description="观察日 YYYY-MM-DD"),
    limit: int = Query(default=8, ge=1, le=20),
):
    """同题材较强（非涨停）对照：给候选池的同身位对比做参照。"""
    from src.modules.screener import desk

    excluded = [item.strip() for item in str(exclude or "").split(",") if item.strip()]
    items = desk.strong_peers(date, theme, excluded, limit=limit, observe=observe)
    leader_tags, _ = _candidate_leader_tags(date)
    for item in items:
        tags = leader_tags.get(str(item.get("symbol") or ""))
        item["leader_tags"] = [dict(tag) for tag in tags] if tags else []
    return {
        "trade_date": date,
        "theme_code": theme,
        "items": items,
    }


@router.get("/stock-search")
def search_stocks(
    q: str = Query(min_length=1, max_length=20, description="代码前缀或名称片段"),
    limit: int = Query(default=12, ge=1, le=30),
):
    """按代码前缀或名称片段搜个股（名称支持部分匹配）。"""
    from src.platform.marketdata.stock_list import get_stock_list

    keyword = str(q or "").strip()
    if not keyword:
        return {"items": []}
    lowered = keyword.lower()
    exact: list[dict] = []
    starts: list[dict] = []
    contains: list[dict] = []
    try:
        rows = get_stock_list() or []
    except Exception:  # noqa: BLE001
        rows = []
    for row in rows:
        symbol = str(row.get("symbol") or "")
        name = str(row.get("name") or "")
        if not symbol:
            continue
        item = {"symbol": symbol, "name": name or symbol}
        if symbol == keyword:
            exact.append(item)
        elif symbol.startswith(keyword):
            starts.append(item)
        elif lowered in name.lower():
            contains.append(item)
        if len(exact) + len(starts) + len(contains) >= 200:
            break
    items = (exact + starts + contains)[: max(1, int(limit))]
    return {"items": items, "total": len(items)}


@router.post("/limit-up/backfill")
def post_limit_up_backfill(days: int = Query(default=10, ge=1, le=20)):
    """回补最近 N 个交易日涨停池（封单/首封缺失时用东财重刷）。"""
    from src.modules.screener import limit_up_service

    return limit_up_service.backfill_recent(days)


@router.get("/themes/strength/ai")
def theme_strength_ai(date: str | None = Query(default=None)):
    from src.modules.screener import theme_ai

    return theme_ai.get_theme_analysis(date)


@router.post("/themes/strength/ai")
async def theme_strength_ai_generate(date: str | None = Query(default=None)):
    from src.modules.screener import theme_ai

    return await theme_ai.generate_theme_analysis(date, force=True)


@router.get("/themes/strength")
def get_theme_strength(
    date: str | None = Query(default=None, description="YYYY-MM-DD"),
    limit: int = Query(default=40, ge=10, le=100),
    q: str | None = Query(default=None, description="按题材名或代码搜索"),
):
    """题材强度榜：读取每日定时落库的快照，不做实时计算。"""
    return theme_strength.read_snapshot(date, limit=limit, q=q)


@router.get("/themes/strength/history")
def get_theme_strength_history(
    days: int = Query(default=10, ge=2, le=30),
    codes: str | None = Query(default=None, description="逗号分隔题材代码"),
):
    """近 N 日题材强度曲线（读取快照）。"""
    code_list = [item.strip() for item in str(codes or "").split(",") if item.strip()][:80]
    return theme_strength.history(days=days, codes=code_list)


@router.post("/themes/strength/backfill")
def post_theme_strength_backfill(days: int = Query(default=10, ge=1, le=20)):
    """立即补齐最近 N 个交易日的题材强度快照。"""
    return theme_strength.persist_recent(days=days)


@router.get("/theme-atlas")
def get_theme_atlas_endpoint(
    refresh: bool = Query(default=False, description="忽略短时缓存，重新向官方 API 取数"),
):
    """题材版图：官方 API 的题材目录 + 涨停池 + 连板天梯 + 热榜。"""
    try:
        return theme_atlas.get_theme_atlas(refresh=refresh)
    except theme_atlas.ThemeAtlasError as exc:
        logger.warning("[选股] 题材版图加载失败: %s", exc)
        raise HTTPException(502, f"题材版图加载失败: {exc}") from exc
    except Exception as exc:  # noqa: BLE001
        logger.exception("[选股] 题材版图加载失败")
        raise HTTPException(500, f"题材版图加载失败: {exc}") from exc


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


@router.get("/concepts/{symbol}")
def stock_concepts(symbol: str):
    """Read the same dated concept index and ordering used by the limit-up ladder."""
    trade_date = snapshot.latest_trade_date().isoformat()
    memberships = concepts.get_concept_map(trade_date).get(symbol, [])
    ordered = concepts.theme_first(memberships)
    themes = {}
    for item in ordered:
        name = item["name"]
        if name not in themes and concepts.classify_board(name) == "theme":
            themes[name] = {key: item.get(key) for key in ("code", "name", "change_pct")}
    return {"symbol": symbol, "source_date": concepts.latest_index_date(trade_date), "items": list(themes.values())}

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


# ── 连板概率打分 / 竞价 / 候选池 / 回测校准 ───────────────────────────

@router.get("/auction")
def get_auction(date: str | None = Query(default=None, description="YYYY-MM-DD")):
    """9:25 集合竞价快照（当日抓取）。"""
    day = date or snapshot.latest_trade_date().isoformat()
    snaps = auction.snapshot_map(day)
    return {
        "trade_date": day,
        "count": len(snaps),
        "items": [
            {"symbol": symbol, **{k: v for k, v in row.items()}}
            for symbol, row in snaps.items()
        ],
    }


@router.post("/auction/backfill")
def post_auction_backfill(
    date: str | None = Query(default=None),
    symbols: str | None = Query(default=None, description="逗号分隔；不传则用当日候选范围"),
):
    """盘后补抓某日竞价（近 5 个交易日内有效）。"""
    day = date or snapshot.latest_trade_date().isoformat()
    wanted = (
        [item.strip() for item in str(symbols).split(",") if item.strip()]
        if symbols
        else None
    )
    rows = auction.backfill(day, symbols=wanted)
    return {"trade_date": day, "backfilled": len(rows)}


@router.get("/auction/history")
def get_auction_history(
    symbols: str = Query(description="逗号分隔的股票代码"),
    days: int = Query(default=10, ge=1, le=60),
    date: str | None = Query(default=None, description="截止日期 YYYY-MM-DD"),
):
    """近 N 日竞价快照（竞价量柱用）。每天 9:25 采集后落本地库，历史随天数累积。"""
    wanted = [item.strip() for item in str(symbols or "").split(",") if item.strip()][:40]
    return {
        "days": days,
        "items": auction.history(wanted, days=days, end=date),
    }


@router.post("/auction/capture")
def post_auction_capture(date: str | None = Query(default=None)):
    """手动补抓当日竞价快照（仅在 09:25–09:30 之间有效）。"""
    day = date or snapshot.latest_trade_date().isoformat()
    rows = auction.capture(day)
    return {
        "trade_date": day,
        "captured": len(rows),
        "note": "集合竞价只在 09:25–09:30 之间可抓；其它时间返回 0",
    }


def _candidate_leader_tags(day: str) -> tuple[dict[str, list[dict]], str | None]:
    """候选池龙头标签：只在候选日与题材版图交易日一致时附加，避免把最新标签贴到历史候选上。"""
    try:
        atlas = theme_atlas.get_theme_atlas()
    except Exception as exc:  # noqa: BLE001
        logger.warning("[候选池] 读取题材版图龙头标签失败: %s", exc)
        return {}, None
    if not isinstance(atlas, dict) or atlas.get("trade_date") != day:
        return {}, None
    return theme_atlas.leader_tags_by_symbol(atlas), day


@router.get("/candidates")
def get_candidates(date: str | None = Query(default=None, description="YYYY-MM-DD")):
    """盘后候选池：一进二 / 二进三 / 弱转强观察（附竞价数据和龙头标签）。"""
    from datetime import date as Date
    from src.modules.screener import candidates
    from src.modules.screener.desk_rounds import candidate_changes
    day = date or desk.latest_completed()
    try:
        Date.fromisoformat(day)
    except ValueError as exc:
        raise HTTPException(422, "候选日格式无效") from exc
    now = desk.local_now()
    if day > now.date().isoformat() or day == now.date().isoformat() and now.hour < 15:
        raise HTTPException(422, "收盘前请查看上一交易日的候选")
    pool = desk.freeze(day)
    observation = pool["observation_date"]
    snaps = auction.snapshot_map(observation)
    result = {k:v for k,v in pool.items() if k != "companions"}
    for mode in desk.GROUPS:
        result[mode] = [candidates.with_auction(row, observation, snaps) for row in pool[mode]]
    from src.modules.screener import pullback_reversal as _pullback
    for row in result.get("weak_pullback") or []:
        row["auction_status"] = _pullback.auction_status(row.get("auction_pct"), observation)
    result["weak_to_strong_confirmed"] = [r for r in result["weak_to_strong"] if (r.get("auction_pct") or 0) >= 2]
    result["groups"] = [{**g, "auctions": {m["symbol"]: snaps[m["symbol"]] for m in g["members"] if m["symbol"] in snaps}}
                        for g in pool["groups"]]
    result["auction_count"] = len(snaps)
    result["observation_changes"] = candidate_changes(pool, now)
    result["dates"] = sorted(set(candidates.available_days(40)) | {day}, reverse=True)
    leader_tags, leader_tags_date = _candidate_leader_tags(day)
    for mode in desk.GROUPS:
        for row in result.get(mode) or []:
            tags = leader_tags.get(str(row.get("symbol") or ""))
            row["leader_tags"] = [dict(tag) for tag in tags] if tags else []
    for group in result.get("groups") or []:
        for member in group.get("members") or []:
            tags = leader_tags.get(str(member.get("symbol") or ""))
            member["leader_tags"] = [dict(tag) for tag in tags] if tags else []
    result["leader_tags_date"] = leader_tags_date
    return result


@router.get("/pullback-reversal")
def get_pullback_reversal(date: str | None = Query(default=None, description="YYYY-MM-DD")):
    """回调弱转强：涨停（1–2板）→ 回调 1–3 天 → 次日竞价/盘中分时转强。"""
    from src.modules.screener import pullback_reversal

    day = date or desk.latest_completed()
    try:
        data = pullback_reversal.scan(day)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    observation = data["observation_date"]
    snaps = auction.snapshot_map(observation)
    items = []
    for item in data["items"]:
        row = dict(item)
        snap = snaps.get(row["symbol"]) or {}
        pct = snap.get("pct")
        row["auction_pct"] = pct
        row["auction_volume"] = snap.get("volume")
        row["auction_fetched_at"] = snap.get("fetched_at")
        row["auction_status"] = pullback_reversal.auction_status(pct, observation)
        items.append(row)
    result = {**data, "items": items, "auction_count": len(snaps)}
    result.pop("_ts", None)
    return result


class CadenceIn(BaseModel):
    key: str = Field(min_length=1,max_length=160)
    minutes: int


@router.put("/desk/cadence")
def update_desk_cadence(payload: CadenceIn):
    if payload.minutes not in (0, 10, 30):
        raise HTTPException(422, "周期仅支持关闭、10 或 30 分钟")
    desk.set_cadence(payload.key, payload.minutes)
    return {"minutes": payload.minutes}


@router.get("/desk/history")
def desk_history(day: str, key: str):
    from src.modules.screener.desk_rounds import comparison_metrics, reconstruct
    pools = desk.records(day, "pool")
    group = next((g for g in pools[0]["data"]["groups"] if g["key"] == key), None) if pools else None
    if not group:
        raise HTTPException(404,"无此竞争组")
    rounds = desk.records(day, "round", key)
    if not any(r["observed"] == "15:00" for r in rounds):
        rebuilt = reconstruct(pools[0]["data"],group)
        if rebuilt:
            rounds.append(rebuilt)
    baseline = comparison_metrics(day, group["members"])
    closing = {}
    if any(row["observed"] == "15:00" for row in rounds):
        closing = comparison_metrics(pools[0]["data"]["observation_date"], group["members"])
    return {"rounds": rounds, "reviews": desk.records(day, "ai", key), "minutes": desk.cadence(key),
            "baseline": baseline, "closing": closing}


@router.get("/desk/evaluation")
def desk_evaluation(start: str="2000-01-01", end: str="9999-12-31", holdout: str | None=None):
    from src.modules.screener.desk_outcomes import evaluate
    return evaluate(start,end,holdout)


@router.get("/score/backtest")
def get_score_backtest(days: int = Query(default=120, ge=30, le=500)):
    """连板打分历史回测：分层（整体 + 分板位）统计次日连板率。

    首次计算约 2-4 分钟（120 个交易日），结果按 days 缓存。
    """
    from src.modules.screener import score_backtest

    return score_backtest.run_backtest(days)


@router.get("/score/samples")
def get_score_samples(
    days: int = Query(default=120, ge=30, le=500),
    score_min: int | None = Query(default=None, ge=0, le=100),
    level: int | None = Query(default=None, ge=1, le=20),
):
    """回测样本明细（可按分数/板位筛选），用于在 K 线工作台逐笔核对。"""
    from src.modules.screener import score_backtest

    result = score_backtest.run_backtest(days)
    rows = result.get("samples") or []
    if score_min is not None:
        rows = [row for row in rows if (row.get("score") or 0) >= score_min]
    if level is not None:
        rows = [row for row in rows if (row.get("limit_up_days") or 0) == level]
    rows.sort(key=lambda row: (-(row.get("score") or 0), row["trade_date"]))
    return {"total": len(rows), "items": rows[:200]}

# ── 候选池关注与胜率跟踪 ─────────────────────────────────────────────



_WATCH_AI_SYSTEM = (
    "你是 A 股短线打板研究员。基于给定数据，判断这只票明天可能的走势与风险。\n"
    "只输出 JSON：{\"verdict\":\"看多/中性/看空\",\"thesis\":\"两句话内的核心逻辑\","
    "\"risks\":[\"风险点\"],\"plan\":\"次日操作建议（竞价/开盘/止损）\",\"confidence\":0-100}\n"
    "要求：结论必须落到可执行动作，不写空话；数据不足时明确说不确定。"
)


def _watch_ai_text(result: dict) -> str:
    parts = [
        str(result.get("verdict") or ""),
        str(result.get("thesis") or ""),
    ]
    risks = result.get("risks") or []
    if risks:
        parts.append("风险：" + "、".join(str(item) for item in risks))
    if result.get("plan"):
        parts.append("计划：" + str(result.get("plan")))
    return " | ".join(part for part in parts if part)


async def generate_watch_ai(row: dict, model_id: int | None = None) -> dict:
    """生成个股 AI 研判并写入跟踪表（供手动接口与新增跟踪时自动调用）。"""
    import asyncio
    import json
    import os
    from datetime import datetime

    from src.platform.ai.ai_failover import get_configured_failover_client
    from src.platform.persistence.database import SessionLocal

    day = str(row.get("trade_date") or snapshot.latest_trade_date().isoformat())
    context = {
        "symbol": row.get("symbol"),
        "signal_day": day,
        "name": row.get("name"),
        "score": row.get("score"),
    }
    try:
        context.update(_stock_context(str(row.get("symbol")), day))
    except Exception:  # noqa: BLE001
        logger.warning("[关注] 读取个股上下文失败", exc_info=True)

    db = SessionLocal()
    try:
        client = get_configured_failover_client(db, model_id)
        content = await asyncio.wait_for(
            client.chat(
                _WATCH_AI_SYSTEM,
                json.dumps(context, ensure_ascii=False)[:6000],
                temperature=0.3,
            ),
            timeout=float(os.environ.get("AI_WATCH_TIMEOUT", "60")),
        )
    finally:
        db.close()

    raw = (content or "").strip()
    if raw.startswith("```"):
        raw = raw.split("\n", 1)[-1].rsplit("```", 1)[0].strip()
    start, end = raw.find("{"), raw.rfind("}")
    try:
        result = json.loads(raw[start:end + 1]) if start >= 0 and end > start else {"verdict": "", "thesis": raw}
    except ValueError:
        result = {"verdict": "", "thesis": raw}
    text = _watch_ai_text(result)

    from src.modules.screener import watchtrack

    local = SessionLocal()
    try:
        record = local.query(watchtrack.CandidateTrack).filter(watchtrack.CandidateTrack.id == row.get("id")).first()
        if record is not None:
            record.ai_view = text
            record.ai_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            local.commit()
    finally:
        local.close()
    try:
        from src.modules.screener import watch_automation

        await watch_automation.generate_plan_for_track(row.get("id"))
    except Exception:  # noqa: BLE001
        logger.warning("[关注] 自动生成操作计划失败 %s", row.get("symbol"), exc_info=True)
    return {"analysis": result, "text": text}


def _auto_watch_ai_worker(row: dict) -> None:
    import asyncio

    try:
        asyncio.run(generate_watch_ai(row))
    except Exception:  # noqa: BLE001
        logger.warning("[关注] 自动生成 AI 研判失败 %s", row.get("symbol"), exc_info=True)


class WatchIn(BaseModel):
    symbol: str = Field(min_length=1, max_length=16)
    name: str = ""
    source: str = Field(default="yijiner", pattern="^(yijiner|erjinsan|weak|weak_pullback|intraday)$")
    score: int | None = None
    date: str | None = None
    add_to_watchlist: bool = True
    group_key: str = Field(default="", max_length=160)


@router.post("/watch")
def add_watch(payload: WatchIn, db: Session = Depends(get_db)):
    """关注候选票：写入跟踪表，并加入自选股。"""
    from src.modules.screener import watchtrack

    day = payload.date or snapshot.latest_trade_date().isoformat()
    row = watchtrack.add(day, payload.symbol, payload.name, source=payload.source, score=payload.score, group_key=payload.group_key)

    added = False
    if payload.add_to_watchlist:
        try:
            from src.platform.persistence.models import Stock

            exists = (
                db.query(Stock)
                .filter(Stock.symbol == payload.symbol, Stock.market == "CN")
                .first()
            )
            if not exists:
                from sqlalchemy import func

                max_order = db.query(func.max(Stock.sort_order)).scalar() or 0
                db.add(
                    Stock(
                        symbol=payload.symbol,
                        name=payload.name or payload.symbol,
                        market="CN",
                        sort_order=int(max_order) + 1,
                    )
                )
                db.commit()
                added = True
        except Exception as exc:  # noqa: BLE001
            logger.warning("[关注] 加入自选失败 %s: %s", payload.symbol, exc)
    try:
        import threading

        threading.Thread(
            target=_auto_watch_ai_worker,
            args=(dict(row),),
            daemon=True,
            name=f"watch-ai-{row.get('symbol')}",
        ).start()
    except Exception:  # noqa: BLE001
        logger.warning("[关注] 启动自动 AI 研判失败 %s", row.get("symbol"))
    return {**row, "watchlist_added": added}


@router.get("/watch")
def list_watch(date: str | None = Query(default=None), days: int = Query(default=10, ge=1, le=30),
               with_context: bool = False):
    from src.modules.screener import watchtrack

    result = watchtrack.listing(date, days)
    if with_context:
        result["items"] = watchtrack.with_desk_context(result["items"])
    from src.platform.persistence.database import SessionLocal
    from src.platform.persistence.models import OperationPlan, PriceAlertRule

    local = SessionLocal()
    try:
        for item in result["items"]:
            plan = (
                local.query(OperationPlan)
                .filter(OperationPlan.stock_symbol == item["symbol"], OperationPlan.market == "CN")
                .order_by(OperationPlan.plan_date.desc(), OperationPlan.id.desc())
                .first()
            )
            if plan is None:
                continue
            item["plan_id"] = plan.id
            item["plan_date"] = plan.plan_date
            item["plan_summary"] = (plan.summary or plan.overall_judgment or "").strip()[:160]
            item["plan_status"] = plan.status
            item["plan_alert_count"] = (
                local.query(PriceAlertRule)
                .filter(PriceAlertRule.source_plan_id == plan.id)
                .count()
            )
    finally:
        local.close()
    return result


@router.put("/watch/{track_id}/archive")
def archive_watch(track_id: int):
    from src.modules.screener import watchtrack

    row = watchtrack.archive(track_id)
    if row is None:
        raise HTTPException(404, "跟踪记录不存在")
    return row


@router.delete("/watch/{track_id}")
def delete_watch(track_id: int):
    from src.modules.screener import watchtrack

    return {"removed": watchtrack.remove(track_id)}


class WatchAutomationIn(BaseModel):
    auto_plan: bool | None = None
    auto_alert: bool | None = None
    intraday: bool | None = None
    plan_mode: str | None = Field(default=None, pattern="^(candidate|operation_plan)$")


@router.post("/watch/candidate-test")
def watch_candidate_test():
    from src.modules.screener import candidate_alerts

    result = candidate_alerts.send_test_alert()
    if result is None:
        raise HTTPException(404, "暂无可测试的跟踪股票")
    return result


@router.post("/watch/decision-ai")
async def watch_decision_ai():
    from src.modules.screener import candidate_decision

    return await candidate_decision.ai_review()


@router.get("/watch/decision-board")
def watch_decision_board():
    from src.modules.screener import candidate_decision

    return candidate_decision.build_board()


@router.post("/watch/decision-scan")
def watch_decision_scan(notify: bool = Query(default=False)):
    from src.modules.screener import candidate_decision

    return candidate_decision.scan_and_notify() if notify else {"board": candidate_decision.build_board(), "fired": 0}


@router.get("/watch/candidate-rules")
def watch_candidate_rules():
    from src.modules.screener.candidate_alerts import CANDIDATE_RULES

    return {"rules": CANDIDATE_RULES}


@router.get("/watch/automation")
def get_watch_automation():
    from src.modules.screener import watch_automation
    from src.platform.persistence.database import SessionLocal

    db = SessionLocal()
    try:
        return watch_automation.get_automation(db)
    finally:
        db.close()


@router.put("/watch/automation")
def update_watch_automation(payload: WatchAutomationIn):
    from src.modules.screener import watch_automation
    from src.platform.persistence.database import SessionLocal

    db = SessionLocal()
    try:
        return watch_automation.set_automation(db, payload.model_dump(exclude_none=True))
    finally:
        db.close()


@router.post("/watch/{track_id}/plan")
async def generate_watch_plan(track_id: int):
    from src.modules.screener import watch_automation

    plan_id = await watch_automation.generate_plan_for_track(track_id, force=True)
    if plan_id is None:
        raise HTTPException(502, "操作计划生成失败，请确认已配置 AI 模型")
    return {"plan_id": plan_id}


@router.get("/watch/alerts")
def watch_alerts(limit: int = Query(default=20, ge=1, le=100)):
    """跟踪股票的计划提醒（竞价/盘中），用于站内通知。"""
    from src.modules.screener import watchtrack
    from src.platform.persistence.database import SessionLocal
    from src.platform.persistence.models import StockSuggestion

    db = SessionLocal()
    try:
        symbols = [
            row.symbol
            for row in db.query(watchtrack.CandidateTrack)
            .filter(watchtrack.CandidateTrack.archived == 0)
            .all()
        ]
        if not symbols:
            return {"items": []}
        rows = (
            db.query(StockSuggestion)
            .filter(
                StockSuggestion.stock_symbol.in_(symbols),
                StockSuggestion.agent_name == "intraday_monitor",
            )
            .order_by(StockSuggestion.id.desc())
            .limit(limit * 3)
            .all()
        )
        items = [
            {
                "id": row.id,
                "symbol": row.stock_symbol,
                "name": row.stock_name,
                "label": row.action_label,
                "signal": row.signal,
                "reason": row.reason,
                "created_at": row.created_at.isoformat() if row.created_at else "",
                "plan_id": (row.meta or {}).get("plan_id"),
                "phase": (row.meta or {}).get("phase", ""),
            }
            for row in rows
            if (row.meta or {}).get("plan_id") or (row.meta or {}).get("strategy") in ("candidate", "decision")
        ][:limit]
        return {"items": items}
    finally:
        db.close()


@router.get("/watch/stats")
def watch_stats():
    from src.modules.screener import watchtrack

    return watchtrack.stats()


@router.post("/watch/settle")
def settle_watch(date: str | None = Query(default=None)):
    """手动回填结果（每日收盘后自动跑，也可手动触发）。"""
    from src.modules.screener import watchtrack

    return {"settled": watchtrack.settle_pending(date)}


class WatchAiIn(BaseModel):
    id: int | None = None
    symbol: str | None = None
    model_id: int | None = None


@router.post("/watch/ai")
async def watch_ai(payload: WatchAiIn, db: Session = Depends(get_db)):
    """对关注的票做 AI 研判，并把结论记录到跟踪表。"""
    import asyncio
    import json
    import os

    from src.modules.screener import watchtrack
    from src.platform.persistence.database import SessionLocal

    track = None
    if payload.id is not None:
        watchtrack.ensure_table()

        local = SessionLocal()
        try:
            track = local.query(watchtrack.CandidateTrack).filter(watchtrack.CandidateTrack.id == payload.id).first()
            if track:
                row = watchtrack._to_dict(track)
            else:
                row = None
        finally:
            local.close()
    elif payload.symbol:
        row = {"symbol": payload.symbol, "name": "", "trade_date": snapshot.latest_trade_date().isoformat(), "score": None}
    else:
        raise HTTPException(400, "需要 id 或 symbol")

    if not row:
        raise HTTPException(404, "跟踪记录不存在")

    as_day = row["trade_date"]
    pools = desk.records(as_day, "pool")
    groups = [g for g in pools[0]["data"]["groups"] if row["symbol"] in g["candidates"]] if pools else []
    group = next((g for g in groups if g["key"] == row.get("group_key")), groups[0] if groups else None)
    context = {"symbol":row["symbol"], "signal_day":as_day, "name":row.get("name"), "score":row.get("score")}
    if group:
        context["group"] = group
        rounds = desk.records(as_day, "round", group["key"])
        if rounds:
            context["evidence"] = rounds[-1]["data"]
            context["available_at"] = rounds[-1]["visible"]
    if "evidence" not in context:
        context.update(_stock_context(row["symbol"], as_day))
    system = (
        "你是 A 股短线打板研究员。基于给定数据，判断这只票明天可能的走势与风险。\n"
        "只输出 JSON：{\"verdict\":\"看多/中性/看空\",\"thesis\":\"两句话内的核心逻辑\","
        "\"risks\":[\"风险点\"],\"plan\":\"次日操作建议（竞价/开盘/止损）\",\"confidence\":0-100}\n"
        "要求：结论必须落到可执行动作，不写空话；数据不足时明确说不足。"
    )
    try:
        from src.platform.ai.ai_failover import get_configured_failover_client

        client = get_configured_failover_client(db, payload.model_id)
        content = await asyncio.wait_for(
            client.chat(system, json.dumps(context, ensure_ascii=False)[:6000], temperature=0.3),
            timeout=float(os.environ.get("AI_WATCH_TIMEOUT", "60")),
        )
        raw = (content or "").strip()
        if raw.startswith("```"):
            raw = raw.split("\n", 1)[-1].rsplit("```", 1)[0].strip()
        start, end = raw.find("{"), raw.rfind("}")
        result = json.loads(raw[start:end + 1]) if start >= 0 and end > start else {"verdict": "", "thesis": raw}
    except asyncio.TimeoutError:
        raise HTTPException(504, "AI 研判超时，请重试") from None
    except Exception as exc:  # noqa: BLE001
        logger.warning("[关注] AI 研判失败: %s", exc)
        raise HTTPException(502, f"AI 研判失败：{exc}") from exc

    text = " | ".join(
        part
        for part in [
            str(result.get("verdict") or ""),
            str(result.get("thesis") or ""),
            "风险：" + "、".join(result.get("risks") or []) if result.get("risks") else "",
            "计划：" + str(result.get("plan") or "") if result.get("plan") else "",
        ]
        if part
    )
    if group:
        desk.save(as_day,"manual",group["key"],desk.local_now().isoformat(timespec="microseconds"),{"symbol":row["symbol"],"text":text})
    if payload.id is not None:
        from datetime import datetime

        from src.platform.persistence.database import SessionLocal

        local = SessionLocal()
        try:
            record = local.query(watchtrack.CandidateTrack).filter(watchtrack.CandidateTrack.id == payload.id).first()
            if record:
                record.ai_view = text
                record.ai_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                local.commit()
        finally:
            local.close()
    return {"analysis": result, "text": text}


def _stock_context(symbol: str, day: str) -> dict:
    """拼装 AI 研判所需的个股上下文。"""
    from sqlalchemy import text as _text

    from src.platform.persistence.database import SessionLocal

    context: dict = {"symbol": symbol}
    db = SessionLocal()
    try:
        rows = db.execute(
            _text(
                "SELECT trade_date, close FROM daily_bars WHERE symbol = :s AND trade_date<=:day "
                "ORDER BY trade_date DESC LIMIT 25"
            ),
            {"s": symbol, "day":day},
        ).fetchall()
        closes = [float(row[1]) for row in rows[::-1] if row[1] is not None]
        if len(closes) >= 2:
            context["recent_pct"] = [round((closes[i] / closes[i - 1] - 1) * 100, 2) for i in range(1, len(closes))]
        if closes:
            context["latest_close"] = closes[-1]
        bar_rows = db.execute(
            _text(
                "SELECT trade_date, open, high, low, close, volume, amount FROM daily_bars "
                "WHERE symbol = :s AND trade_date <= :day ORDER BY trade_date DESC LIMIT 6"
            ),
            {"s": symbol, "day": day},
        ).fetchall()
        context["recent_bars"] = [
            {
                "date": str(row[0]),
                "open": round(float(row[1] or 0), 2),
                "high": round(float(row[2] or 0), 2),
                "low": round(float(row[3] or 0), 2),
                "close": round(float(row[4] or 0), 2),
                "volume": float(row[5] or 0),
                "amount": float(row[6] or 0),
            }
            for row in bar_rows[::-1]
        ]
        auction_row = db.execute(
            _text(
                "SELECT trade_date, pct, amount, volume FROM auction_snapshot "
                "WHERE symbol = :s AND trade_date <= :day ORDER BY trade_date DESC LIMIT 1"
            ),
            {"s": symbol, "day": day},
        ).fetchone()
        if auction_row:
            context["auction"] = {
                "date": str(auction_row[0]),
                "pct": auction_row[1],
                "amount": auction_row[2],
                "volume": auction_row[3],
            }
        context["intraday_note"] = "历史分时不落库，只能参考日线、竞价与涨停池字段"
        pool_row = db.execute(
            _text(
                "SELECT trade_date, limit_up_days, first_seal_time, break_count, seal_fund, "
                "turnover_rate, change_pct FROM limit_up_pool WHERE symbol = :s AND trade_date<=:day "
                "ORDER BY trade_date DESC LIMIT 1"
            ),
            {"s": symbol, "day":day},
        ).fetchone()
        if pool_row:
            context["limit_up"] = {
                "date": pool_row[0],
                "days": pool_row[1],
                "first_seal": pool_row[2],
                "breaks": pool_row[3],
                "seal_fund": pool_row[4],
                "turnover": pool_row[5],
                "change_pct": pool_row[6],
            }
    finally:
        db.close()
    try:
        from src.modules.screener import engine

        ladder = engine.get_ladder(day)
        context["sentiment"] = {
            "date": ladder.get("trade_date"),
            "max_days": (ladder.get("stats") or {}).get("max_days"),
            "limit_up": (ladder.get("stats") or {}).get("limit_up"),
        }
    except Exception:  # noqa: BLE001
        pass
    return context
