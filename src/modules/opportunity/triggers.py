"""触发判定：收盘按日K、盘中按最新报价；同一触发只推一次。

- ``kind="close"``：用当日收盘价打，收盘任务里跑；
- ``kind="intraday"``：传 ``quotes``（symbol -> {last/quote_time}），盘中任务里跑。

只认建单时冻结的 ``trigger_price`` / ``invalid_price``，不现算，口径与建单一致。
"""

from __future__ import annotations

import logging

from sqlalchemy.orm import Session

from src.modules.opportunity import messages, watches
from src.platform.persistence.database import SessionLocal

logger = logging.getLogger(__name__)


def _pending(db: Session, day: str) -> list:
    """只判「入池日之后」的单：入池日当天收盘价等于最高价时不应该立刻触发。"""
    return (
        db.query(watches.OpportunityWatch)
        .filter(
            watches.OpportunityWatch.status == watches.PENDING,
            watches.OpportunityWatch.expire_date >= day,
            watches.OpportunityWatch.enter_date < day,
        )
        .all()
    )


def _price(watch, day: str, quotes: dict | None) -> tuple[float | None, str]:
    if quotes is not None:
        quote = quotes.get(watch.symbol) or {}
        last = quote.get("last") if quote.get("last") is not None else quote.get("price")
        if last:
            return float(last), "quote"
        return None, "quote-missing"
    from src.modules.opportunity import anchors

    return anchors.close_of(watch.symbol, day), "close"


def evaluate(
    day: str,
    *,
    quotes: dict | None = None,
    db: Session | None = None,
    notify: bool = True,
    kind: str = "intraday",
) -> dict:
    own = db is None
    db = db or SessionLocal()
    triggered: list = []
    invalidated: list = []
    checked = 0
    try:
        for watch in _pending(db, day):
            price, source = _price(watch, day, quotes)
            if price is None:
                continue
            checked += 1
            if watch.trigger_price is not None and price >= float(watch.trigger_price):
                watch.status = watches.TRIGGERED
                watch.triggered_at = watches.now()
                watch.trigger_actual = round(price, 2)
                watch.trigger_evidence = {
                    "kind": kind,
                    "price": round(price, 2),
                    "price_source": source,
                    "trigger_price": watch.trigger_price,
                }
                watches.add_event(
                    db,
                    watch,
                    "trigger",
                    price=round(price, 2),
                    payload={"kind": kind, "price_source": source, "trigger_price": watch.trigger_price},
                )
                triggered.append(watch)
            elif watch.invalid_price is not None and price <= float(watch.invalid_price):
                watch.status = watches.INVALIDATED
                watch.closed_reason = f"跌破失效价 {watch.invalid_price}"
                watches.add_event(
                    db,
                    watch,
                    "invalidate",
                    price=round(price, 2),
                    payload={"kind": kind, "invalid_price": watch.invalid_price},
                )
                invalidated.append(watch)

        pushed = 0
        targets = [watch for watch in triggered if (watch.push_state or "none") != "sent"]
        if notify and targets:
            pushed = messages.send_trigger_summary(day, [watches.to_dict(watch) for watch in targets])
            if pushed:
                for watch in targets:
                    watch.push_state = "sent"
                    watch.push_key = f"{kind}:{day}:{watch.id}"
                    watch.push_at = watches.now()
        db.flush()
        if own:
            db.commit()
        logger.info(
            "[机会中心] 触发判定 %s kind=%s 检查 %s 触发 %s 失效 %s 推送 %s",
            day,
            kind,
            checked,
            len(triggered),
            len(invalidated),
            pushed,
        )
        return {
            "day": day,
            "kind": kind,
            "checked": checked,
            "triggered": len(triggered),
            "invalidated": len(invalidated),
            "pushed": pushed,
            "items": [watches.to_dict(watch) for watch in triggered],
        }
    except Exception:  # noqa: BLE001
        logger.exception("[机会中心] 触发判定失败 day=%s kind=%s", day, kind)
        if own:
            db.rollback()
        raise
    finally:
        if own:
            db.close()
