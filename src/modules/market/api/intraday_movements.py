"""全市场盘中异动：事件流、开关、规则设置、加入候选跟踪与一键 Agent 分析。"""
from __future__ import annotations

import asyncio
import logging
from types import SimpleNamespace

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from src.modules.market import intraday_movements as service

logger = logging.getLogger(__name__)
router = APIRouter()
_ANALYSIS_TASKS: set[asyncio.Task] = set()


class MovementSettingsUpdate(BaseModel):
    enabled: bool | None = None
    notify: bool | None = None
    notify_event_types: list[str] | None = None
    include_risk: bool | None = None
    exclude_st: bool | None = None
    exclude_chinext: bool | None = None
    exclude_star: bool | None = None
    cooldown_minutes: int | None = Field(default=None, ge=5, le=120)
    notify_min_score: int | None = Field(default=None, ge=30, le=95)
    max_alerts_per_scan: int | None = Field(default=None, ge=1, le=10)
    min_amount_yi: float | None = Field(default=None, ge=0, le=100)
    surge_3m_pct: float | None = Field(default=None, ge=0.5, le=15)
    surge_5m_pct: float | None = Field(default=None, ge=0.5, le=20)
    dive_3m_pct: float | None = Field(default=None, ge=-15, le=-0.5)
    weak_recover_pct: float | None = Field(default=None, ge=0.5, le=20)
    weak_min_change_pct: float | None = Field(default=None, ge=0, le=10)
    breakout_min_change_pct: float | None = Field(default=None, ge=0.5, le=15)
    breakout_min_vol_ratio: float | None = Field(default=None, ge=0.5, le=10)
    resonance_min_count: int | None = Field(default=None, ge=2, le=12)


class MovementEventStateIn(BaseModel):
    is_read: bool | None = None
    is_muted: bool | None = None


class MovementReadAllIn(BaseModel):
    date: str | None = None


def _attach_leader_tags(payload: dict) -> dict:
    """给异动事件补上题材版图的龙头标签（只在版图交易日与列表日期一致时）。

    标签口径复用题材版图：连板龙头 / 领涨龙头N / 人气龙头N。版图不可用或
    日期不一致时保持空标签，不阻塞异动列表返回。
    """
    events = payload.get("events") or []
    for event in events:
        event["leader_tags"] = []
    payload["leader_tags_date"] = None
    day = str(payload.get("trade_date") or "")
    if not day or not events:
        return payload
    try:
        from src.modules.screener import theme_atlas

        atlas = theme_atlas.get_theme_atlas()
        if not isinstance(atlas, dict) or str(atlas.get("trade_date") or "") != day:
            return payload
        tags_by_symbol = theme_atlas.leader_tags_by_symbol(atlas)
    except Exception as exc:  # noqa: BLE001 — 标签失败不影响异动列表
        logger.warning("[盘中异动] 读取题材版图龙头标签失败: %s", exc)
        return payload
    for event in events:
        symbol = str(event.get("symbol") or "").strip().upper()
        tags = tags_by_symbol.get(symbol)
        if tags:
            event["leader_tags"] = [dict(tag) for tag in tags]
    payload["leader_tags_date"] = day
    return payload


@router.get("")
def list_movements(
    date: str | None = Query(default=None, description="YYYY-MM-DD"),
    scope: str = Query(default="all", pattern="^(all|watchlist|position)$"),
    event_type: str | None = Query(default=None, description="异动类型，多个用逗号分隔"),
    limit: int = Query(default=100, ge=1, le=300),
    unread_only: bool = Query(default=False),
    exclude_st: bool = Query(default=False, description="排除 ST 股票"),
    exclude_chinext: bool = Query(default=False, description="排除创业板"),
    exclude_star: bool = Query(default=False, description="排除科创板"),
):
    return _attach_leader_tags(
        service.list_events(
            date,
            scope=scope,
            event_type=event_type,
            limit=limit,
            unread_only=unread_only,
            exclude_st=exclude_st,
            exclude_chinext=exclude_chinext,
            exclude_star=exclude_star,
        )
    )


@router.get("/settings")
def get_movement_settings():
    settings = service.get_settings()
    return {"settings": settings, "status": service.get_status(settings)}


@router.put("/settings")
def update_movement_settings(payload: MovementSettingsUpdate):
    patch = payload.model_dump(exclude_unset=True)
    settings = service.update_settings(patch)
    return {"settings": settings, "status": service.get_status(settings)}


@router.post("/scan")
async def scan_movements():
    return await service.scan_once(force=False)


@router.put("/read-all")
def read_all(payload: MovementReadAllIn):
    return {"ok": True, "updated": service.mark_all_read(payload.date)}


@router.put("/{event_id}/state")
def update_event_state(event_id: int, payload: MovementEventStateIn):
    row = service.update_event_flags(
        event_id,
        is_read=payload.is_read,
        is_muted=payload.is_muted,
    )
    if row is None:
        raise HTTPException(404, "异动事件不存在")
    return row


@router.post("/{event_id}/track")
def track_movement(event_id: int):
    row = service.get_event_row(event_id)
    if row is None:
        raise HTTPException(404, "异动事件不存在")
    try:
        track = service.track_event(event_id)
    except Exception as exc:  # noqa: BLE001
        logger.exception("[盘中异动] 加入候选跟踪失败 %s", event_id)
        raise HTTPException(500, f"加入候选跟踪失败: {str(exc)[:120]}") from exc
    return {"ok": True, "track": track, "message": "已加入候选跟踪（来源：盘中异动）"}


async def _run_event_analysis(event_id: int, symbol: str, name: str, trace_id: str) -> None:
    try:
        from server import trigger_agent_for_stock
        from src.platform.persistence.database import SessionLocal
        from src.platform.persistence.models import Stock

        db = SessionLocal()
        try:
            stock = (
                db.query(Stock)
                .filter(Stock.symbol == symbol, Stock.market == "CN")
                .first()
            )
            if stock is not None:
                stock_ref = SimpleNamespace(
                    id=stock.id,
                    symbol=stock.symbol,
                    name=stock.name or name or symbol,
                    market=stock.market or "CN",
                )
            else:
                stock_ref = SimpleNamespace(id=0, symbol=symbol, name=name or symbol, market="CN")
        finally:
            db.close()
        await trigger_agent_for_stock(
            "intraday_monitor",
            stock_ref,
            suppress_notify=True,
            bypass_market_hours=True,
            trace_id=trace_id,
        )
    except Exception:  # noqa: BLE001
        logger.exception("[盘中异动] 后台 Agent 分析失败 event=%s symbol=%s", event_id, symbol)


@router.post("/{event_id}/analyze")
async def analyze_movement(event_id: int):
    row = service.get_event_row(event_id)
    if row is None:
        raise HTTPException(404, "异动事件不存在")
    trace_id = f"intraday-move-{event_id}-{int(asyncio.get_running_loop().time() * 1000)}"
    task = asyncio.create_task(
        _run_event_analysis(event_id, row.symbol, row.name or row.symbol, trace_id)
    )
    _ANALYSIS_TASKS.add(task)
    task.add_done_callback(_ANALYSIS_TASKS.discard)
    return {
        "ok": True,
        "queued": True,
        "trace_id": trace_id,
        "message": "已交给盘中 Agent 分析；即使当前不在交易时段也会用最近上下文分析，结果稍后在 Agent 记录查看。",
    }
