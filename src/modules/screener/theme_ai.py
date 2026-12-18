"""题材强度 AI 分析：结合近 24 小时消息与当日题材快照，生成催化与风险摘要。"""

from __future__ import annotations

import json
import logging
from datetime import datetime
from zoneinfo import ZoneInfo

from sqlalchemy.orm import Session

from src.platform.persistence.database import SessionLocal
from src.platform.persistence.models import AppSettings

logger = logging.getLogger(__name__)
TZ = ZoneInfo("Asia/Shanghai")
CACHE_KEY = "theme_ai_analysis"


def _stored(db: Session) -> dict:
    row = db.query(AppSettings).filter(AppSettings.key == CACHE_KEY).first()
    if not row or not row.value:
        return {}
    try:
        return json.loads(row.value)
    except (TypeError, ValueError):
        return {}


def _save(db: Session, payload: dict) -> None:
    row = db.query(AppSettings).filter(AppSettings.key == CACHE_KEY).first()
    text = json.dumps(payload, ensure_ascii=False)
    if row:
        row.value = text
    else:
        db.add(AppSettings(key=CACHE_KEY, value=text, description="题材强度 AI 分析"))
    db.commit()


def get_theme_analysis(day: str | None = None) -> dict:
    db = SessionLocal()
    try:
        cached = _stored(db)
    finally:
        db.close()
    if not cached:
        return {"available": False}
    if day and cached.get("day") != day:
        return {"available": False, "cached_day": cached.get("day")}
    return {"available": True, **cached}


def _theme_lines(day: str | None) -> tuple[str, list[str], list[str]]:
    from src.modules.screener import theme_strength

    data = theme_strength.read_snapshot(day)
    items = data.get("items") or []
    day = data.get("trade_date") or day or ""
    lines = []
    names: list[str] = []
    for item in items[:12]:
        names.append(str(item.get("name") or ""))
        leaders = item.get("leaders") or []
        leader_text = "、".join(str(x.get("name") or x) if isinstance(x, dict) else str(x) for x in leaders[:2])
        lines.append(
            f"{item.get('name')} 强度{item.get('score')} 阶段{item.get('stage')} "
            f"涨停{item.get('zt_today')}家 最高{max(1, int(item.get('max_days') or 1))}板 "
            f"{'龙头 ' + leader_text if leader_text else ''}"
        )
    return day, lines, names


async def generate_theme_analysis(day: str | None = None, *, force: bool = True) -> dict:
    from src.modules.market import message_service
    from src.platform.ai.ai_failover import get_configured_failover_client

    day, theme_lines, theme_names = _theme_lines(day)
    if not theme_lines:
        return {"available": False, "error": "当日还没有题材强度快照"}

    db = SessionLocal()
    try:
        if not force:
            cached = _stored(db)
            if cached and cached.get("day") == day:
                return {"available": True, **cached}
        try:
            feed = await message_service.collect_messages(hours=24, limit=150, refresh=True)
            messages = feed.get("items") or []
        except Exception as exc:  # noqa: BLE001
            logger.warning("[题材AI] 读取消息失败: %s", exc)
            messages = []
        headlines = []
        keywords = [name for name in theme_names if name]
        for message in messages:
            title = str(message.get("title") or "")
            summary = str(message.get("summary") or "")
            text = f"{title} {summary}"
            if any(name and name in text for name in keywords):
                headlines.append(f"{title}｜{summary[:80]}")
            elif len(headlines) < 15:
                headlines.append(f"{title}｜{summary[:80]}")
            if len(headlines) >= 30:
                break
        context = "当日题材强度:\n" + "\n".join(theme_lines) + "\n\n近24小时相关消息:\n" + "\n".join(headlines or ["（暂无消息）"])
        system = (
            "你是 A 股题材研究员。基于给定的题材强度数据和消息，整理题材催化与风险。"
            "只输出 JSON：{\"summary\":\"两三句话总结当前主线\","
            "\"catalysts\":[{\"theme\":\"题材名\",\"news\":\"消息要点\",\"impact\":\"影响判断\"}],"
            "\"risks\":[\"风险点\"],\"focus\":[\"明日重点观察的题材\"]}。"
            "要求：只依据给定数据，不编造消息；消息不足时明确说明；聚焦最强的 3-5 个题材。"
        )
        client = get_configured_failover_client(db, None)
        content = await client.chat(system, context[:8000], temperature=0.3)
        raw = (content or "").strip()
        if raw.startswith("```"):
            raw = raw.split("\n", 1)[-1].rsplit("```", 1)[0].strip()
        start, end = raw.find("{"), raw.rfind("}")
        payload = json.loads(raw[start:end + 1]) if start >= 0 and end > start else {"summary": raw}
        result = {
            "day": day,
            "at": datetime.now(TZ).strftime("%Y-%m-%d %H:%M"),
            "summary": str(payload.get("summary") or "").strip()[:500],
            "catalysts": [
                {
                    "theme": str(item.get("theme") or "")[:40],
                    "news": str(item.get("news") or "")[:200],
                    "impact": str(item.get("impact") or "")[:200],
                }
                for item in (payload.get("catalysts") or [])[:6]
                if isinstance(item, dict)
            ],
            "risks": [str(item)[:160] for item in (payload.get("risks") or [])[:5]],
            "focus": [str(item)[:40] for item in (payload.get("focus") or [])[:6]],
            "message_count": len(headlines),
        }
        _save(db, result)
        return {"available": True, **result}
    except Exception as exc:  # noqa: BLE001
        logger.warning("[题材AI] 生成失败: %s", exc)
        return {"available": False, "error": str(exc)[:160]}
    finally:
        db.close()


def register_theme_ai_jobs(scheduler) -> None:
    import asyncio

    from apscheduler.triggers.cron import CronTrigger

    def _job() -> None:
        from src.platform.scheduling.trading_calendar import is_trading_day

        now = datetime.now(TZ)
        if not is_trading_day("CN", now.date()):
            return
        try:
            from src.platform.scheduling.job_gate import heavy_job

            with heavy_job("theme_ai", wait_dataset=True) as acquired:
                if not acquired:
                    return
                result = asyncio.run(generate_theme_analysis(force=True))
                logger.info("[题材AI] 定时分析完成: %s", result.get("available"))
        except Exception:  # noqa: BLE001
            logger.exception("[题材AI] 定时分析失败")

    for job_id, (hour, minute) in (("theme_ai_1645", (17, 10)), ("theme_ai_1945", (19, 45))):
        if scheduler.get_job(job_id):
            scheduler.remove_job(job_id)
        scheduler.add_job(
            _job,
            trigger=CronTrigger(day_of_week="mon-fri", hour=hour, minute=minute, timezone=TZ),
            id=job_id,
            replace_existing=True,
            misfire_grace_time=3600,
        )
    logger.info("[题材AI] 每日 17:10 / 19:45 分析任务已注册")
