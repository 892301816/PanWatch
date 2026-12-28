"""市场全景 AI 复盘 API。"""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from src.modules.market import market_review as service

router = APIRouter()


class MarketReviewGenerateIn(BaseModel):
    mode: Literal["auto", "daily", "weekend", "manual"] = "auto"
    force: bool = Field(default=False, description="证据未变化时也强制重新调用模型")


@router.get("/latest")
def get_latest(mode: str | None = None):
    """最近一次市场全景复盘；没有记录时返回 available=false。"""
    return service.get_latest_market_review(mode if mode in ("daily", "weekend") else None)


@router.get("/history")
def get_history(limit: int = 20):
    items = service.list_market_reviews(limit)
    return {"items": items, "count": len(items)}


@router.get("/maps")
def get_maps(date: str | None = None):
    """三张地图与明日行动板（确定性计算，可独立于 AI 报告读取）。"""
    return service.get_market_maps(date)


@router.get("/{report_id}")
def get_report(report_id: int):
    row = service.get_market_review(report_id)
    if row is None:
        raise HTTPException(404, "复盘报告不存在")
    return row


@router.post("/generate")
async def generate(payload: MarketReviewGenerateIn):
    result = await service.generate_market_review(
        mode=payload.mode, force=bool(payload.force)
    )
    return result
