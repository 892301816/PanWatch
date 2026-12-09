"""观察单与运行账：机会中心唯一持有状态的地方。

观察单只回答三件事：为什么进来、在等什么、什么时候失效。
运行账只回答一件事：这次跑完没有、覆盖多少、缺多少。

幂等的三条来源都在这里落地：
1. ``OpportunityWatch`` 的唯一键，重跑不重复建单；
2. ``push_state`` / ``push_key`` 落库，不依赖内存，服务重启不重推；
3. 每次运行冻结 ``revision_id`` + ``rules_hash``，策略改动只影响下一次运行。
"""

from __future__ import annotations

import logging
from datetime import date, datetime, timedelta

from sqlalchemy.orm import Session

from src.platform.persistence.database import SessionLocal
from src.platform.persistence.models import (
    OpportunityRun,
    OpportunityWatch,
    OpportunityWatchEvent,
)

logger = logging.getLogger(__name__)

PENDING = "pending"
TRIGGERED = "triggered"
INVALIDATED = "invalidated"
EXPIRED = "expired"
CLOSED = "closed"
LIVE_STATUSES = (PENDING, TRIGGERED)

STATUS_LABELS = {
    PENDING: "待观察",
    TRIGGERED: "已触发",
    INVALIDATED: "已失效",
    EXPIRED: "已到期",
    CLOSED: "已结束",
}


def now() -> datetime:
    return datetime.now()


def today() -> str:
    return date.today().isoformat()


def expire_date_for(enter_date: str, days: int) -> str:
    try:
        base = date.fromisoformat(str(enter_date))
    except ValueError:
        base = date.today()
    return (base + timedelta(days=max(0, int(days or 0)))).isoformat()


# ── 运行账 ────────────────────────────────────────────────────────────────


def create_run(db: Session, kind: str, trade_date: str) -> OpportunityRun:
    run = OpportunityRun(kind=kind, trade_date=trade_date, started_at=now(), status="running")
    db.add(run)
    db.flush()
    return run


def finish_run(
    db: Session,
    run: OpportunityRun,
    *,
    status: str = "ok",
    error: str = "",
    universe_size: int = 0,
    checked: int = 0,
    missing_data: int = 0,
    hit_count: int = 0,
    watch_created: int = 0,
    triggered: int = 0,
    pushed: int = 0,
) -> OpportunityRun:
    """落账。``status`` 只有 ok/partial/failed 三种，零命中也必须是 ok。"""
    run.status = status
    run.error = (error or "")[:2000]
    run.finished_at = now()
    run.universe_size = int(universe_size or 0)
    run.checked = int(checked or 0)
    run.missing_data = int(missing_data or 0)
    run.hit_count = int(hit_count or 0)
    run.watch_created = int(watch_created or 0)
    run.triggered = int(triggered or 0)
    run.pushed = int(pushed or 0)
    db.flush()
    return run


# ── 观察单 ────────────────────────────────────────────────────────────────


def find_watch(
    db: Session,
    *,
    market: str,
    symbol: str,
    strategy_id: int,
    revision_id: int,
    enter_date: str,
) -> OpportunityWatch | None:
    return (
        db.query(OpportunityWatch)
        .filter(
            OpportunityWatch.market == market,
            OpportunityWatch.symbol == symbol,
            OpportunityWatch.strategy_id == int(strategy_id or 0),
            OpportunityWatch.revision_id == int(revision_id or 0),
            OpportunityWatch.enter_date == enter_date,
        )
        .first()
    )


def upsert_watch(db: Session, **fields) -> tuple[OpportunityWatch, bool]:
    """建单。已存在（同一策略版本同一天）返回原记录，不覆盖既有状态。"""
    market = str(fields.get("market") or "CN")
    symbol = str(fields.get("symbol") or "")
    if not symbol:
        raise ValueError("观察单缺少 symbol")
    enter_date = str(fields.get("enter_date") or today())
    strategy_id = int(fields.get("strategy_id") or 0)
    revision_id = int(fields.get("revision_id") or 0)

    existing = find_watch(
        db,
        market=market,
        symbol=symbol,
        strategy_id=strategy_id,
        revision_id=revision_id,
        enter_date=enter_date,
    )
    if existing is not None:
        return existing, False

    watch = OpportunityWatch(
        market=market,
        symbol=symbol,
        name=str(fields.get("name") or ""),
        strategy_id=strategy_id,
        revision_id=revision_id,
        rules_hash=str(fields.get("rules_hash") or ""),
        strategy_name=str(fields.get("strategy_name") or ""),
        enter_date=enter_date,
        enter_source=str(fields.get("enter_source") or "screener_pool"),
        enter_reason=str(fields.get("enter_reason") or ""),
        candidate_score=fields.get("candidate_score"),
        candidate_evidence=fields.get("candidate_evidence") or {},
        rank_in_strategy=fields.get("rank_in_strategy"),
        trigger_desc=str(fields.get("trigger_desc") or ""),
        trigger_price=fields.get("trigger_price"),
        invalid_price=fields.get("invalid_price"),
        expire_date=fields.get("expire_date"),
        data_as_of=str(fields.get("data_as_of") or ""),
        status=PENDING,
        push_state="none",
        push_key="",
    )
    db.add(watch)
    db.flush()
    return watch, True


def add_event(
    db: Session,
    watch: OpportunityWatch,
    kind: str,
    *,
    price: float | None = None,
    payload: dict | None = None,
    data_lag_seconds: int | None = None,
) -> OpportunityWatchEvent:
    event = OpportunityWatchEvent(
        watch_id=watch.id,
        at=now(),
        kind=str(kind),
        price=price,
        payload=payload or {},
        data_lag_seconds=data_lag_seconds,
    )
    db.add(event)
    db.flush()
    return event


def to_dict(watch: OpportunityWatch) -> dict:
    return {
        "id": watch.id,
        "market": watch.market,
        "symbol": watch.symbol,
        "name": watch.name or "",
        "strategy_id": watch.strategy_id or 0,
        "revision_id": watch.revision_id or 0,
        "rules_hash": watch.rules_hash or "",
        "strategy_name": watch.strategy_name or "",
        "enter_date": watch.enter_date,
        "enter_source": watch.enter_source,
        "enter_reason": watch.enter_reason or "",
        "candidate_score": watch.candidate_score,
        "candidate_evidence": watch.candidate_evidence or {},
        "rank_in_strategy": watch.rank_in_strategy,
        "trigger_desc": watch.trigger_desc or "",
        "trigger_price": watch.trigger_price,
        "invalid_price": watch.invalid_price,
        "expire_date": watch.expire_date,
        "data_as_of": watch.data_as_of or "",
        "emotion_stage": watch.emotion_stage or "",
        "status": watch.status,
        "status_label": STATUS_LABELS.get(watch.status, watch.status),
        "triggered_at": watch.triggered_at.isoformat(sep=" ", timespec="seconds") if watch.triggered_at else None,
        "trigger_actual": watch.trigger_actual,
        "closed_reason": watch.closed_reason or "",
        "push_state": watch.push_state,
        "push_at": watch.push_at.isoformat(sep=" ", timespec="seconds") if watch.push_at else None,
    }


def list_watches(
    db: Session,
    *,
    trade_date: str | None = None,
    status: str | None = None,
    source: str | None = None,
    limit: int = 50,
) -> list[dict]:
    query = db.query(OpportunityWatch)
    if trade_date:
        query = query.filter(OpportunityWatch.enter_date == str(trade_date))
    if status:
        query = query.filter(OpportunityWatch.status == str(status))
    if source:
        query = query.filter(OpportunityWatch.enter_source.like(f"%{source}%"))
    rows = (
        query.order_by(
            OpportunityWatch.rank_in_strategy.is_(None),
            OpportunityWatch.rank_in_strategy.asc(),
            OpportunityWatch.candidate_score.desc(),
        )
        .limit(max(1, int(limit)))
        .all()
    )
    return [to_dict(row) for row in rows]


def events(db: Session, watch_id: int, limit: int = 100) -> list[dict]:
    rows = (
        db.query(OpportunityWatchEvent)
        .filter(OpportunityWatchEvent.watch_id == int(watch_id))
        .order_by(OpportunityWatchEvent.id.asc())
        .limit(max(1, int(limit)))
        .all()
    )
    return [
        {
            "id": row.id,
            "at": row.at.isoformat(sep=" ", timespec="seconds") if row.at else None,
            "kind": row.kind,
            "price": row.price,
            "payload": row.payload or {},
            "data_lag_seconds": row.data_lag_seconds,
        }
        for row in rows
    ]


def close_watch(db: Session, watch_id: int, *, reason: str = "") -> OpportunityWatch | None:
    watch = db.query(OpportunityWatch).filter(OpportunityWatch.id == int(watch_id)).first()
    if watch is None:
        return None
    watch.status = CLOSED
    watch.closed_reason = str(reason or "")[:500]
    db.flush()
    add_event(db, watch, "close", payload={"reason": watch.closed_reason})
    return watch


def expire_stale(db: Session, *, day: str | None = None) -> int:
    """把过了有效期仍未触发的观察单归位为已到期。返回受影响条数。"""
    day = str(day or today())
    rows = (
        db.query(OpportunityWatch)
        .filter(
            OpportunityWatch.status == PENDING,
            OpportunityWatch.expire_date.isnot(None),
            OpportunityWatch.expire_date < day,
        )
        .all()
    )
    for watch in rows:
        watch.status = EXPIRED
        watch.closed_reason = f"有效期至 {watch.expire_date}，未触发"
        add_event(db, watch, "expire", payload={"expire_date": watch.expire_date})
    db.flush()
    return len(rows)


# ── 首页与运行账读取 ──────────────────────────────────────────────────────


def default_day() -> str:
    """未开盘前仍显示上一个交易日的观察单（12 点后不会变成空）。"""
    try:
        from src.modules.screener.snapshot import latest_trade_date

        return latest_trade_date().isoformat()
    except Exception:  # noqa: BLE001
        return today()


def summary(db: Session, *, day: str | None = None, limit: int = 10) -> dict:
    day = str(day or default_day())
    rows = (
        db.query(OpportunityWatch)
        .filter(OpportunityWatch.enter_date == day)
        .order_by(
            OpportunityWatch.status,
            OpportunityWatch.rank_in_strategy.is_(None),
            OpportunityWatch.rank_in_strategy.asc(),
        )
        .all()
    )
    items = [to_dict(row) for row in rows]
    triggered = [item for item in items if item["status"] == TRIGGERED]
    pending = [item for item in items if item["status"] == PENDING]
    others = [item for item in items if item["status"] not in (TRIGGERED, PENDING)]
    run = latest_run(db, kind="close", trade_date=day)
    return {
        "trade_date": day,
        "counts": {
            "total": len(items),
            "triggered": len(triggered),
            "pending": len(pending),
            "closed": len(others),
        },
        "triggered": triggered[: max(1, int(limit))],
        "pending": pending[: max(1, int(limit))],
        "run": run,
    }


def latest_run(db: Session, *, kind: str | None = None, trade_date: str | None = None) -> dict | None:
    query = db.query(OpportunityRun)
    if kind:
        query = query.filter(OpportunityRun.kind == str(kind))
    if trade_date:
        query = query.filter(OpportunityRun.trade_date == str(trade_date))
    row = query.order_by(OpportunityRun.id.desc()).first()
    if row is None:
        return None
    return {
        "id": row.id,
        "kind": row.kind,
        "trade_date": row.trade_date,
        "status": row.status,
        "started_at": row.started_at.isoformat(sep=" ", timespec="seconds") if row.started_at else None,
        "finished_at": row.finished_at.isoformat(sep=" ", timespec="seconds") if row.finished_at else None,
        "universe_size": row.universe_size or 0,
        "checked": row.checked or 0,
        "missing_data": row.missing_data or 0,
        "hit_count": row.hit_count or 0,
        "watch_created": row.watch_created or 0,
        "triggered": row.triggered or 0,
        "pushed": row.pushed or 0,
        "quota": row.quota or 0,
        "emotion_stage": row.emotion_stage or "",
        "error": row.error or "",
    }


def list_runs(db: Session, *, trade_date: str | None = None, limit: int = 20) -> list[dict]:
    query = db.query(OpportunityRun)
    if trade_date:
        query = query.filter(OpportunityRun.trade_date == str(trade_date))
    rows = query.order_by(OpportunityRun.id.desc()).limit(max(1, int(limit))).all()
    out = []
    for row in rows:
        out.append(
            {
                "id": row.id,
                "kind": row.kind,
                "trade_date": row.trade_date,
                "status": row.status,
                "universe_size": row.universe_size or 0,
                "checked": row.checked or 0,
                "missing_data": row.missing_data or 0,
                "hit_count": row.hit_count or 0,
                "watch_created": row.watch_created or 0,
                "pushed": row.pushed or 0,
                "quota": row.quota or 0,
                "emotion_stage": row.emotion_stage or "",
                "error": row.error or "",
            }
        )
    return out


def rejections(
    db: Session,
    *,
    trade_date: str | None = None,
    kind: str | None = None,
    limit: int = 200,
) -> list[dict]:
    """落选记录：回答「为什么没选它」。"""
    from src.platform.persistence.models import OpportunityRejection

    query = db.query(OpportunityRejection)
    if trade_date:
        query = query.filter(OpportunityRejection.trade_date == str(trade_date))
    if kind:
        query = query.filter(OpportunityRejection.kind == str(kind))
    rows = (
        query.order_by(
            OpportunityRejection.kind.asc(),
            OpportunityRejection.candidate_score.desc(),
        )
        .limit(max(1, int(limit)))
        .all()
    )
    return [
        {
            "id": row.id,
            "trade_date": row.trade_date,
            "symbol": row.symbol,
            "name": row.name or "",
            "source": row.source or "",
            "strategy_name": row.strategy_name or "",
            "kind": row.kind,
            "reason": row.reason or "",
            "missing": row.missing or [],
            "candidate_score": row.candidate_score,
            "rank_in_strategy": row.rank_in_strategy,
        }
        for row in rows
    ]
