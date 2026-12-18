"""盘后重任务串行闸门。

全市场同步、题材计算、机会中心选股和题材 AI 都会短时占用较多内存/CPU。
这些任务通过同一把进程内锁串行执行；等待数据同步的任务会先等同步结束。
等待超时则跳过本次，后续重试任务或手动刷新仍可补跑。
"""

from __future__ import annotations

import logging
import threading
import time
from contextlib import contextmanager

logger = logging.getLogger(__name__)

_HEAVY_LOCK = threading.Lock()


def _wait_dataset_idle(max_wait_s: int) -> None:
    deadline = time.time() + max_wait_s
    while time.time() < deadline:
        try:
            from src.platform.dataset import sync as sync_service

            if not sync_service.get_progress().get("running"):
                return
        except Exception:  # noqa: BLE001
            return
        time.sleep(3)
    logger.warning("[任务闸门] 等待数据集同步超过 %ss，继续尝试获取任务锁", max_wait_s)


@contextmanager
def heavy_job(name: str, *, wait_dataset: bool = False, wait_max_s: int = 1800):
    """获取盘后重任务锁；yield True 表示拿到锁，False 表示超时跳过。"""
    if wait_dataset:
        _wait_dataset_idle(wait_max_s)
    deadline = time.time() + wait_max_s
    last_log = 0.0
    acquired = False
    while time.time() < deadline:
        if _HEAVY_LOCK.acquire(timeout=1.0):
            acquired = True
            break
        now = time.time()
        if now - last_log >= 30:
            logger.info("[任务闸门] %s 等待其他盘后任务结束", name)
            last_log = now
    if not acquired:
        logger.warning("[任务闸门] %s 等待超过 %ss，跳过本次", name, wait_max_s)
        yield False
        return
    started = time.time()
    logger.info("[任务闸门] %s 开始", name)
    try:
        yield True
    finally:
        elapsed = time.time() - started
        logger.info("[任务闸门] %s 结束 %.1fs", name, elapsed)
        _HEAVY_LOCK.release()
