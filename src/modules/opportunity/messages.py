"""收盘名单与提醒的文案与发送。

同步上下文（APScheduler 任务）里用 ``asyncio.run`` 桥接，与
``portfolio/wealth_scheduler.py`` 的既有做法保持一致；单测里
``NotifierManager.notify`` 被 conftest 替换为 AsyncMock，不会真发。
"""

from __future__ import annotations

import asyncio
import logging

logger = logging.getLogger(__name__)


def build_close_text(trade_date: str, run: dict | None, items: list[dict]) -> tuple[str, str]:
    """生成一条汇总消息的标题与正文。零命中时也要说清楚。"""
    run = run or {}
    title = f"收盘选股｜{trade_date}"
    lines: list[str] = []
    lines.append(
        "扫描 {u} 只，检查 {c} 只，缺数据 {m} 只".format(
            u=run.get("universe_size", 0),
            c=run.get("checked", 0),
            m=run.get("missing_data", 0),
        )
    )
    if not items:
        lines.append("今日零命中：符合策略的票为 0 只，不凑名额。")
    else:
        for item in items:
            head = item.get("name") or item.get("symbol")
            code = item.get("symbol") or ""
            rank = item.get("rank_in_strategy")
            rank_text = f"策略内第 {rank}" if rank else "观察"
            lines.append(
                f"{head}（{code}）· {rank_text}｜{item.get('enter_reason') or ''}"
                f"｜等：{item.get('trigger_desc') or '次日确认'}"
            )
    lines.append("说明：后台盯全部命中票，首页只放前几只；落选原因可在机会发现页查看。")
    return title, "\n".join(lines)


def _build_notifier():
    from src.platform.notifications.notifier import NotifierManager
    from src.platform.persistence.database import SessionLocal
    from src.platform.persistence.models import NotifyChannel

    db = SessionLocal()
    try:
        channels = (
            db.query(NotifyChannel)
            .filter(NotifyChannel.enabled.is_(True), NotifyChannel.is_default.is_(True))
            .all()
        )
        if not channels:
            return None
        manager = NotifierManager()
        for channel in channels:
            manager.add_channel(channel.type, channel.config or {})
        return manager
    finally:
        db.close()


def send(title: str, content: str) -> int:
    """发送一条通知，返回 1/0。失败只记日志，绝不打断选股任务。"""
    manager = _build_notifier()
    if manager is None:
        logger.info("[机会中心] 未配置默认通知渠道，跳过推送")
        return 0
    try:
        asyncio.run(manager.notify(title, content))
        return 1
    except Exception:  # noqa: BLE001
        logger.exception("[机会中心] 推送失败")
        return 0


def send_close_summary(trade_date: str, run: dict | None, items: list[dict]) -> int:
    title, content = build_close_text(trade_date, run, items)
    return send(title, content)


def build_trigger_text(trade_date: str, items: list[dict]) -> tuple[str, str]:
    """触发提醒：说清哪只票、哪条规矩、什么价、什么时候。"""
    title = f"触发提醒｜{trade_date}"
    lines: list[str] = []
    for item in items:
        name = item.get("name") or item.get("symbol")
        code = item.get("symbol") or ""
        strategy = item.get("strategy_name") or "我的策略"
        actual = item.get("trigger_actual")
        target = item.get("trigger_price")
        price_text = f"实际 {actual:.2f}" if isinstance(actual, (int, float)) else "已触发"
        target_text = f"（阈值 {target:.2f}）" if isinstance(target, (int, float)) else ""
        at = item.get("triggered_at") or ""
        lines.append(f"{name}（{code}）· {strategy}｜{price_text}{target_text}｜{at}")
    lines.append("同一次触发只提醒一次；点开机会发现可看当时的证据。")
    return title, "\n".join(lines)


def send_trigger_summary(trade_date: str, items: list[dict]) -> int:
    title, content = build_trigger_text(trade_date, items)
    return send(title, content)
