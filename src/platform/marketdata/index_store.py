"""指数收盘价本地留存。

异常波动的「涨跌幅偏离值」要按监管口径扣掉**对应分类指数**：

- 沪市主板 → 上证A股指数 000002
- 深市主板 → 深证A股指数 399107
- 创业板   → 创业板综合指数 399102
- 科创板   → 科创50 000688

``data/index_closes.json`` 之前只靠首页看到指数时逐日积累，日期会停更
（实测停在两周前），偏离值就退化成「个股三日涨幅」。这里补一个主动刷新：
收盘后按需拉取指数日K并合并写入，失败只记日志、绝不清空既有数据。
"""

from __future__ import annotations

import json
import logging
import os
import tempfile
from datetime import datetime
from pathlib import Path

logger = logging.getLogger(__name__)

# 偏离值计算需要的最小集合（前四个是监管口径，后三个是历史兼容/兜底代理）
REQUIRED_CODES: tuple[str, ...] = (
    "000002",
    "399107",
    "399102",
    "000688",
    "000001",
    "399001",
    "399006",
)

MAX_POINTS = 60


def closes_path() -> Path:
    base = os.environ.get("DATA_DIR", "").strip()
    root = Path(base) if base else Path.cwd() / "data"
    return root / "index_closes.json"


def load_closes() -> dict[str, list[list]]:
    try:
        data = json.loads(closes_path().read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}
    return data if isinstance(data, dict) else {}


def _save(data: dict[str, list[list]]) -> None:
    path = closes_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = tempfile.NamedTemporaryFile(
        "w", encoding="utf-8", dir=str(path.parent), delete=False, suffix=".tmp"
    )
    try:
        with tmp as handle:
            json.dump(data, handle, ensure_ascii=False)
        os.replace(tmp.name, path)
    except Exception:  # noqa: BLE001
        try:
            os.unlink(tmp.name)
        except OSError:
            pass
        raise


def refresh(codes: tuple[str, ...] | None = None, *, days: int = MAX_POINTS) -> dict:
    """拉取指数日K并合并进本地文件。返回各代码最新日期，失败项值为空串。"""
    from src.platform.marketdata.collectors.kline_collector import get_index_klines
    from src.platform.marketdata.models import MarketCode

    wanted = codes or REQUIRED_CODES
    data = load_closes()
    result: dict[str, str] = {}
    changed = False
    for code in wanted:
        try:
            bars = get_index_klines(code, MarketCode.CN, days=days)
        except Exception:  # noqa: BLE001
            logger.warning("[指数留存] %s 拉取异常", code)
            bars = []
        if not bars:
            result[code] = ""
            continue
        merged = {
            str(row[0]): float(row[1])
            for row in data.get(code, [])
            if isinstance(row, (list, tuple)) and len(row) == 2
        }
        for bar in bars:
            try:
                day = str(bar.date)[:10]
                close = float(bar.close)
            except Exception:  # noqa: BLE001
                continue
            if day and close > 0:
                merged[day] = close
        rows = sorted(merged.items())[-MAX_POINTS:]
        data[code] = [[day, close] for day, close in rows]
        result[code] = rows[-1][0] if rows else ""
        changed = True
    if changed:
        try:
            _save(data)
            logger.info("[指数留存] 已刷新 %s", result)
        except Exception:  # noqa: BLE001
            logger.exception("[指数留存] 写入失败")
    return result


def refreshed_at() -> str:
    """文件最后修改时间，供接口显示数据新鲜度。"""
    try:
        return datetime.fromtimestamp(closes_path().stat().st_mtime).strftime("%Y-%m-%d %H:%M")
    except Exception:  # noqa: BLE001
        return ""


INDEX_JOB_ID = "index_closes_refresh"


def register_index_jobs(scheduler) -> None:
    """收盘后刷新指数收盘序列（异动偏离值依赖它，不能只靠首页访问被动积累）。"""
    from apscheduler.triggers.cron import CronTrigger

    def _job() -> None:
        try:
            refresh()
        except Exception:  # noqa: BLE001
            logger.exception("[指数留存] 定时刷新失败")

    if scheduler.get_job(INDEX_JOB_ID):
        scheduler.remove_job(INDEX_JOB_ID)
    scheduler.add_job(
        _job,
        trigger=CronTrigger(day_of_week="mon-fri", hour=15, minute=20, timezone="Asia/Shanghai"),
        id=INDEX_JOB_ID,
        replace_existing=True,
        misfire_grace_time=3600,
    )
    logger.info("[指数留存] 指数收盘刷新任务已注册 15:20")


def refresh_in_background() -> None:
    """启动时补一次，避免重启后到 15:20 之前都拿旧数据。"""
    import threading

    def _run() -> None:
        try:
            refresh()
        except Exception:  # noqa: BLE001
            logger.exception("[指数留存] 启动刷新失败")

    threading.Thread(target=_run, name="index-closes-refresh", daemon=True).start()
