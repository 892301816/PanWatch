"""全市场股票名称缓存：每日收盘后把行情快照里的代码→名称批量刷进 ``stock_names``。

日线表只有价格/量/额，没有名称；这里维护一份本地名称表，
供题材强度、候选池等离线场景解析名称，避免回退成 6 位代码。
"""

from __future__ import annotations

import logging

from sqlalchemy import text

from src.platform.persistence.database import SessionLocal

logger = logging.getLogger(__name__)


def refresh() -> dict:
    """从当前行情快照刷新名称缓存，返回写入条数。"""
    from src.modules.screener import snapshot

    try:
        rows = snapshot.get_snapshot() or []
    except Exception:  # noqa: BLE001
        logger.exception("[名称缓存] 读取行情快照失败")
        return {"count": 0, "error": "snapshot unavailable"}

    pairs: dict[str, str] = {}
    for row in rows:
        symbol = str(row.get("symbol") or "").strip()
        name = str(row.get("name") or "").strip()
        if symbol and name:
            pairs[symbol] = name
    if not pairs:
        return {"count": 0}

    db = SessionLocal()
    try:
        db.execute(
            text(
                "INSERT INTO stock_names(symbol, name, market, updated_at) "
                "VALUES(:symbol, :name, 'CN', CURRENT_TIMESTAMP) "
                "ON CONFLICT(symbol) DO UPDATE SET name=excluded.name, updated_at=CURRENT_TIMESTAMP"
            ),
            [{"symbol": symbol, "name": name} for symbol, name in pairs.items()],
        )
        db.commit()
    except Exception:  # noqa: BLE001
        db.rollback()
        logger.exception("[名称缓存] 写入失败")
        return {"count": 0, "error": "write failed"}
    finally:
        db.close()
    return {"count": len(pairs)}


def register_stock_name_jobs(scheduler) -> None:
    """交易日 16:32 刷新全市场名称缓存（收盘行情已就绪）。"""
    from apscheduler.triggers.cron import CronTrigger

    from src.platform.scheduling.trading_calendar import is_trading_day

    def _run() -> None:
        try:
            from datetime import datetime
            from zoneinfo import ZoneInfo

            now = datetime.now(ZoneInfo("Asia/Shanghai"))
            if not is_trading_day("CN", now.date()):
                return
            result = refresh()
            logger.info("[名称缓存] 刷新完成 %s 只", result.get("count"))
        except Exception:  # noqa: BLE001
            logger.exception("[名称缓存] 刷新任务失败")

    job_id = "stock_names_refresh"
    if scheduler.get_job(job_id):
        scheduler.remove_job(job_id)
    scheduler.add_job(
        _run,
        trigger=CronTrigger(day_of_week="mon-fri", hour=16, minute=32, timezone="Asia/Shanghai"),
        id=job_id,
        replace_existing=True,
        misfire_grace_time=3600,
    )
    logger.info("[名称缓存] 每日 16:32 刷新任务已注册")
