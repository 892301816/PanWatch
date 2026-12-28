"""全市场盘中异动扫描调度器：交易时段每 15 秒扫描一次。"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta

from apscheduler.schedulers.asyncio import AsyncIOScheduler

from src.modules.market import intraday_movements

logger = logging.getLogger(__name__)


class IntradayMovementScheduler:
    def __init__(self, timezone: str = "Asia/Shanghai", interval_seconds: int = 15):
        self.scheduler = AsyncIOScheduler(timezone=timezone)
        self.timezone_name = timezone
        self.interval_seconds = max(10, int(interval_seconds))
        self._running = False

    def _now(self) -> datetime:
        from zoneinfo import ZoneInfo

        try:
            return datetime.now(ZoneInfo(self.timezone_name))
        except Exception:  # noqa: BLE001
            return datetime.now()

    async def _job(self):
        if self._running:
            logger.debug("[盘中异动] 上一轮仍在执行，跳过本轮")
            return
        self._running = True
        try:
            result = await intraday_movements.scan_once()
            if result.get("skipped"):
                logger.debug("[盘中异动] 跳过: %s", result.get("skipped"))
            elif result.get("ok") and (result.get("created") or result.get("pushed")):
                logger.info(
                    "[盘中异动] 扫描 %s 只，候选 %s，新增事件 %s，推送 %s",
                    result.get("scanned"),
                    result.get("candidates"),
                    result.get("created"),
                    result.get("pushed"),
                )
        except asyncio.CancelledError:
            logger.info("[盘中异动] 后台扫描在关闭时取消")
        except Exception as exc:  # noqa: BLE001
            logger.exception("[盘中异动] 后台扫描异常: %s", exc)
        finally:
            self._running = False

    def start(self):
        self.scheduler.add_job(
            self._job,
            "interval",
            seconds=self.interval_seconds,
            jitter=2,
            next_run_time=self._now() + timedelta(seconds=5),
            id="intraday_movement_scan",
            replace_existing=True,
            coalesce=True,
            max_instances=1,
        )
        self.scheduler.start()
        try:
            from src.platform.scheduling.scheduler_registry import register

            register("intraday_movements", self.scheduler)
        except Exception:  # noqa: BLE001
            pass
        logger.info(
            "[盘中异动] 调度已启动: 每 %s 秒检查一次，仅交易时段拉取行情 (%s)",
            self.interval_seconds,
            self.timezone_name,
        )

    async def trigger_once(self) -> dict:
        return await intraday_movements.scan_once()

    def shutdown(self):
        try:
            self.scheduler.shutdown(wait=False)
        except Exception:  # noqa: BLE001
            pass
