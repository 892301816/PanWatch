"""机会中心的 HTTP 接口。

只暴露「读观察单 / 读运行账 / 手动跑一次」三类能力；
选股与策略中心仍是它们自己的接口，这里不越界。
"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query

from src.modules.opportunity import pipeline, watches
from src.platform.persistence.database import SessionLocal

router = APIRouter()


@router.get("/summary")
def opportunity_summary(
    date: str | None = Query(None, description="交易日 YYYY-MM-DD，默认今天"),
    limit: int = Query(10, ge=1, le=50),
) -> dict:
    """首页用：待观察 / 已触发计数与前几条，附最近一次收盘运行账。"""
    with SessionLocal() as db:
        return watches.summary(db, day=date, limit=limit)


@router.get("/watches")
def opportunity_watches(
    date: str | None = Query(None),
    status: str | None = Query(None),
    source: str | None = Query(None),
    limit: int = Query(50, ge=1, le=200),
) -> dict:
    with SessionLocal() as db:
        items = watches.list_watches(
            db, trade_date=date, status=status, source=source, limit=limit
        )
        return {"items": items, "total": len(items)}


@router.get("/watches/{watch_id}")
def opportunity_watch_detail(watch_id: int) -> dict:
    with SessionLocal() as db:
        row = (
            db.query(watches.OpportunityWatch)
            .filter(watches.OpportunityWatch.id == int(watch_id))
            .first()
        )
        if row is None:
            raise HTTPException(status_code=404, detail="观察单不存在")
        return {**watches.to_dict(row), "events": watches.events(db, watch_id)}


@router.post("/watches/{watch_id}/close")
def opportunity_watch_close(watch_id: int, reason: str = "") -> dict:
    with SessionLocal() as db:
        row = watches.close_watch(db, watch_id, reason=reason)
        if row is None:
            raise HTTPException(status_code=404, detail="观察单不存在")
        db.commit()
        return {"ok": True, "item": watches.to_dict(row)}


@router.get("/runs")
def opportunity_runs(
    date: str | None = Query(None),
    limit: int = Query(20, ge=1, le=100),
) -> dict:
    with SessionLocal() as db:
        items = watches.list_runs(db, trade_date=date, limit=limit)
        return {"items": items, "total": len(items)}


@router.get("/rejections")
def opportunity_rejections(
    date: str | None = Query(None),
    kind: str | None = Query(None, description="not_matched / below_quota / no_data / no_strategy / emotion_gate"),
    limit: int = Query(200, ge=1, le=500),
) -> dict:
    """为什么没选它：未满足的条件、名额之外的命中、缺数据、情绪门控。

    不传 date 时默认「最近交易日」，避免把多天的落选堆在一起（数量会超过当日候选数）。
    """
    with SessionLocal() as db:
        day = date or watches.default_day()
        items = watches.rejections(db, trade_date=day, kind=kind, limit=limit)
        counts: dict[str, int] = {}
        for item in items:
            counts[item["kind"]] = counts.get(item["kind"], 0) + 1
        return {"trade_date": day, "items": items, "total": len(items), "counts": counts}


@router.get("/review")
def opportunity_review(
    days: int = Query(10, ge=1, le=60),
) -> dict:
    """复盘：每天建了几单、触发几单、名额之外还命中几单。"""
    with SessionLocal() as db:
        return pipeline.review(days=days, db=db)


@router.post("/triggers/evaluate")
def opportunity_trigger_evaluate(
    date: str | None = None,
    kind: str = Query("close", description="close / intraday"),
) -> dict:
    """手动跑一次触发判定；盘中模式没有报价时只判已收盘数据。"""
    from src.modules.opportunity import quotes, triggers, watches as watch_store

    day = date or watch_store.today()
    snapshot = None
    if kind == "intraday":
        with SessionLocal() as db:
            symbols = [
                row.symbol
                for row in db.query(watch_store.OpportunityWatch)
                .filter(watch_store.OpportunityWatch.status == watch_store.PENDING)
                .all()
            ]
        snapshot = quotes.fetch(symbols) or None
    return triggers.evaluate(day, quotes=snapshot, kind=kind)


@router.post("/runs/close")
def opportunity_run_close(date: str | None = None) -> dict:
    """手动跑一次收盘选股。幂等：已有观察单不会重复建、不会重复推送。"""
    return pipeline.run_close(as_of=date)
