"""机会中心的定时任务。

- 16:45 收盘选股：等日线落库（``check_symbol`` 在 ``completed_daily`` 下会剔除当日
  bar）与候选池 16:30 刷新之后再跑；
- 盘中每 10 分钟（9:30–14:57）：拉最新报价判触发，只在有票新触发时才推；
- 15:05 收盘判定 + 到期结算：用收盘价补判一次，再把过期未触发的单归位。

任务只做「调用 + 兜异常 + 记日志」，业务逻辑都在 pipeline / triggers。
"""

from __future__ import annotations

import logging
from datetime import datetime
from zoneinfo import ZoneInfo

from src.platform.scheduling.trading_calendar import is_trading_day

logger = logging.getLogger(__name__)

CLOSE_JOB_ID = "opportunity_close"
SETTLE_JOB_ID = "opportunity_settle"
INTRADAY_JOB_ID = "opportunity_intraday"
TIMEZONE = "Asia/Shanghai"


def _shanghai_now() -> datetime:
    return datetime.now(ZoneInfo(TIMEZONE))


def _close_job() -> None:
    if not is_trading_day("CN", _shanghai_now().date()):
        return
    from src.modules.opportunity import pipeline
    from src.platform.scheduling.job_gate import heavy_job

    with heavy_job("opportunity_close", wait_dataset=True) as acquired:
        if not acquired:
            return
        result = pipeline.run_close()
    logger.info(
        "[机会中心] 收盘选股 %s / status=%s / 扫描 %s 检查 %s 缺 %s 命中 %s 新建 %s 落选 %s 推送 %s",
        result.get("trade_date"),
        result.get("status"),
        result.get("universe_size"),
        result.get("checked"),
        result.get("missing_data"),
        result.get("hit_count"),
        result.get("watch_created"),
        result.get("rejected"),
        result.get("pushed"),
    )


def _intraday_job() -> None:
    now = _shanghai_now()
    if not is_trading_day("CN", now.date()):
        return
    from src.modules.opportunity import pipeline, quotes, triggers, watches
    from src.platform.persistence.database import SessionLocal

    day = now.date().isoformat()
    with SessionLocal() as db:
        symbols = [
            row.symbol
            for row in db.query(watches.OpportunityWatch)
            .filter(
                watches.OpportunityWatch.status == watches.PENDING,
                watches.OpportunityWatch.expire_date >= day,
            )
            .all()
        ]
    if not symbols:
        return
    snapshot = quotes.fetch(symbols)
    if not snapshot:
        logger.info("[机会中心] 盘中判定跳过：没有取到报价")
        return
    triggers.evaluate(day, quotes=snapshot, kind="intraday")


def _settle_job() -> None:
    now = _shanghai_now()
    if not is_trading_day("CN", now.date()):
        return
    from src.modules.opportunity import pipeline, triggers, watches

    day = now.date().isoformat()
    try:
        triggers.evaluate(day, kind="close")
    except Exception:  # noqa: BLE001
        logger.exception("[机会中心] 收盘触发判定失败")
    result = pipeline.run_settle()
    logger.info("[机会中心] 结算完成：到期 %s 条", result.get("expired"))


def register_opportunity_jobs(scheduler) -> None:
    """注册到 dataset_scheduler 的 APScheduler 实例（与候选池任务同源）。"""
    from apscheduler.triggers.cron import CronTrigger

    jobs = (
        (CLOSE_JOB_ID, _close_job, {"hour": 16, "minute": 52}),
        (SETTLE_JOB_ID, _settle_job, {"hour": 15, "minute": 5}),
    )
    for job_id, func, cron in jobs:
        if scheduler.get_job(job_id):
            scheduler.remove_job(job_id)
        scheduler.add_job(
            func,
            trigger=CronTrigger(day_of_week="mon-fri", timezone=TIMEZONE, **cron),
            id=job_id,
            replace_existing=True,
            misfire_grace_time=3600,
        )

    if scheduler.get_job(INTRADAY_JOB_ID):
        scheduler.remove_job(INTRADAY_JOB_ID)
    scheduler.add_job(
        _intraday_job,
        trigger=CronTrigger(
            day_of_week="mon-fri",
            hour="9-14",
            minute="0,10,20,30,40,50",
            timezone=TIMEZONE,
        ),
        id=INTRADAY_JOB_ID,
        replace_existing=True,
        misfire_grace_time=300,
    )
    logger.info("[机会中心] 收盘选股 16:45 / 盘中判定每 10 分钟 / 结算 15:05 任务已注册")
