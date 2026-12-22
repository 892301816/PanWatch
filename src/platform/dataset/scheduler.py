"""数据集每日同步调度(时间可在设置页修改)。"""

from __future__ import annotations

import json
import logging
from datetime import datetime

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger

from src.platform.persistence.database import SessionLocal
from src.platform.persistence.models import AppSettings
from src.platform.dataset import sync as sync_service

logger = logging.getLogger(__name__)

SETTING_KEY = "dataset_sync_schedule"
DEFAULT_SCHEDULE = {"enabled": True, "hour": 16, "minute": 20}
_JOB_ID = "dataset_daily_sync"
_RETRY_JOB_ID = "dataset_daily_retry"
_LATE_RETRY_JOB_ID = "dataset_daily_retry_late"
_scheduler: BackgroundScheduler | None = None


def get_schedule() -> dict:
    db = SessionLocal()
    try:
        row = db.query(AppSettings).filter(AppSettings.key == SETTING_KEY).first()
        if row and row.value:
            try:
                data = json.loads(row.value)
                return {**DEFAULT_SCHEDULE, **data}
            except json.JSONDecodeError:
                pass
        return dict(DEFAULT_SCHEDULE)
    finally:
        db.close()


def set_schedule(config: dict) -> dict:
    merged = {**DEFAULT_SCHEDULE, **{k: config[k] for k in config if k in DEFAULT_SCHEDULE}}
    merged["hour"] = max(0, min(23, int(merged.get("hour") or 0)))
    merged["minute"] = max(0, min(59, int(merged.get("minute") or 0)))
    merged["enabled"] = bool(merged.get("enabled"))

    db = SessionLocal()
    try:
        row = db.query(AppSettings).filter(AppSettings.key == SETTING_KEY).first()
        payload = json.dumps(merged, ensure_ascii=False)
        if row is None:
            db.add(AppSettings(key=SETTING_KEY, value=payload, description="日K自动同步时间"))
        else:
            row.value = payload
        db.commit()
    finally:
        db.close()

    _apply(merged)
    return merged


_QFQ_JOB_ID = "dataset-qfq-sync"


def _qfq_job() -> None:
    """收盘后补前复权日K(技术指标用),失败不影响主同步。

    要求：
    1. 必须等主同步落库完成（qfq 依赖 daily_bars 的最新数据）
    2. 必须用 only_missing=False —— 默认的 only_missing=True 只补"整只股票缺失"，
       已存在 qfq 数据的股票永远不会更新到最新交易日（曾导致 qfq 停在 3 周前）
    """
    import time

    from src.platform.dataset import qfq, sync as sync_service

    deadline = time.time() + 45 * 60
    while time.time() < deadline:
        try:
            if not sync_service.get_progress().get("running"):
                break
        except Exception:  # noqa: BLE001
            break
        time.sleep(15)
    try:
        # 智能增量：正常情况下每只股票只补最新几根，只有缺数据/除权才整段重算
        qfq.sync_incremental(history_days=1095, window_days=10)
    except Exception:  # noqa: BLE001
        logger.exception("[数据集] 前复权同步失败")


def _job() -> None:
    logger.info("[数据集] 定时同步开始")
    started = sync_service.start_sync_async(mode="incremental")
    if not started:
        logger.warning("[数据集] 定时同步跳过:已有任务在运行")


def _retry_job() -> None:
    """收盘后补跑：15:45 主同步常遇到数据源还没更新当日 K 线。"""
    from src.platform.dataset import store, sync as sync_service

    try:
        latest = store.latest_bar_date()
        target = sync_service._completed_trade_date().isoformat()
        if latest >= target:
            return
        logger.warning("[数据集] 最新日线 %s < 应收盘日 %s，补跑同步", latest, target)
        sync_service.start_sync_async(mode="incremental")
    except Exception:  # noqa: BLE001
        logger.exception("[数据集] 补跑同步失败")


def _apply(config: dict) -> None:
    if _scheduler is None:
        return
    existing = _scheduler.get_job(_JOB_ID)
    if existing:
        _scheduler.remove_job(_JOB_ID)
    if _scheduler.get_job(_QFQ_JOB_ID):
        _scheduler.remove_job(_QFQ_JOB_ID)
    if _scheduler.get_job(_RETRY_JOB_ID):
        _scheduler.remove_job(_RETRY_JOB_ID)
    if _scheduler.get_job(_LATE_RETRY_JOB_ID):
        _scheduler.remove_job(_LATE_RETRY_JOB_ID)
    if not config.get("enabled"):
        logger.info("[数据集] 定时同步已关闭")
        return
    _scheduler.add_job(
        _job,
        trigger=CronTrigger(
            day_of_week="mon-fri",
            hour=int(config.get("hour") or 15),
            minute=int(config.get("minute") or 45),
            timezone="Asia/Shanghai",
        ),
        id=_JOB_ID,
        replace_existing=True,
        misfire_grace_time=3600,
    )
    # 前复权数据在原始日K之后 5 分钟跑,给主同步留出落库时间
    _scheduler.add_job(
        _retry_job,
        trigger=CronTrigger(day_of_week="mon-fri", hour=19, minute=10, timezone="Asia/Shanghai"),
        id=_RETRY_JOB_ID,
        replace_existing=True,
        misfire_grace_time=3600,
    )
    # 数据源偶尔在 19:10 之后才发布当日 dump，晚些再补一次
    _scheduler.add_job(
        _retry_job,
        trigger=CronTrigger(day_of_week="mon-fri", hour=21, minute=10, timezone="Asia/Shanghai"),
        id=_LATE_RETRY_JOB_ID,
        replace_existing=True,
        misfire_grace_time=3600,
    )
    _scheduler.add_job(
        _qfq_job,
        trigger=CronTrigger(
            day_of_week="mon-fri",
            hour=int(config.get("hour") or 15),
            minute=min(59, int(config.get("minute") or 45) + 5),
            timezone="Asia/Shanghai",
        ),
        id=_QFQ_JOB_ID,
        replace_existing=True,
        misfire_grace_time=3600,
    )
    logger.info(
        "[数据集] 定时同步已设置: 工作日 %02d:%02d",
        int(config.get("hour") or 15),
        int(config.get("minute") or 45),
    )


def start() -> None:
    global _scheduler
    if _scheduler is not None:
        return
    _scheduler = BackgroundScheduler(timezone="Asia/Shanghai")
    _scheduler.start()
    _apply(get_schedule())


def shutdown() -> None:
    global _scheduler
    if _scheduler is not None:
        _scheduler.shutdown(wait=False)
        _scheduler = None


def next_run_at() -> str:
    if _scheduler is None:
        return ""
    job = _scheduler.get_job(_JOB_ID)
    if job is None or job.next_run_time is None:
        return ""
    return job.next_run_time.isoformat()
