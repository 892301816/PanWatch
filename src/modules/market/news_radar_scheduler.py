"""重要消息雷达后台扫描调度器。每 3 分钟拉一次快讯并检查新增重要线索。"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta

from apscheduler.schedulers.asyncio import AsyncIOScheduler

from src.modules.market import news_radar

logger = logging.getLogger(__name__)


class NewsRadarScheduler:
    def __init__(self, timezone: str = "Asia/Shanghai", interval_seconds: int = 180):
        self.scheduler = AsyncIOScheduler(timezone=timezone)
        self.timezone_name = timezone
        self.interval_seconds = max(60, int(interval_seconds))
        self._running = False

    def _now(self) -> datetime:
        from zoneinfo import ZoneInfo

        try:
            return datetime.now(ZoneInfo(self.timezone_name))
        except Exception:  # noqa: BLE001
            return datetime.now()

    async def _job(self):
        if self._running:
            logger.debug("[消息雷达] 上一轮仍在执行，跳过本轮")
            return
        self._running = True
        try:
            result = await news_radar.scan_once()
            if not result.get("enabled", True):
                logger.debug("[消息雷达] 已关闭，跳过")
            elif result.get("bootstrap"):
                logger.info("[消息雷达] 已建立消息水位，后续新消息将自动监测")
            elif result.get("valuable"):
                logger.info(
                    "[消息雷达] 新增 %s 条消息，重要 %s 条，推送 %s 条，触发盘中分析 %s 只",
                    result.get("new"),
                    result.get("valuable"),
                    result.get("pushed"),
                    len(result.get("triggered") or []),
                )
        except asyncio.CancelledError:
            # 容器关闭/重启时取消在途扫描属于正常收尾，不记为调度异常。
            logger.info("[消息雷达] 后台扫描在关闭时取消")
        except Exception as e:  # noqa: BLE001
            logger.exception("[消息雷达] 后台扫描异常: %s", e)
        finally:
            self._running = False

    def start(self):
        # 启动后先快速建立一次水位，之后按固定间隔增量扫描。
        self.scheduler.add_job(
            self._job,
            "interval",
            seconds=self.interval_seconds,
            jitter=15,
            next_run_time=self._now() + timedelta(seconds=25),
            id="news_radar_scan",
            replace_existing=True,
            coalesce=True,
            max_instances=1,
        )
        self.scheduler.start()
        try:
            from src.platform.scheduling.scheduler_registry import register

            register("news_radar", self.scheduler)
        except Exception:  # noqa: BLE001
            pass
        logger.info("[消息雷达] 调度已启动: 每 %s 秒扫描一次 (%s)", self.interval_seconds, self.timezone_name)

    async def trigger_once(self) -> dict:
        return await news_radar.scan_once()

    def shutdown(self):
        try:
            self.scheduler.shutdown(wait=False)
        except Exception:  # noqa: BLE001
            pass
