"""市场全景 AI 复盘。

把指数、市场宽度、情绪周期、题材强度、风格轮动、新闻和持仓暴露整理成
证据包，交给当前配置的 AI 模型生成结构化市场复盘，并保存历史。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import statistics
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from sqlalchemy import text
from sqlalchemy.orm import Session

from src.platform.persistence.database import SessionLocal
from src.platform.persistence.models import MarketReviewReport, NewsCache

logger = logging.getLogger(__name__)
TZ = ZoneInfo("Asia/Shanghai")
PROMPT_VERSION = "market_review_v2_maps"

_INDEX_NAMES = {
    "000001": "上证指数",
    "399001": "深证成指",
    "399006": "创业板指",
    "000688": "科创50",
    "000300": "沪深300",
    "000905": "中证500",
    "000852": "中证1000",
    "000002": "上证A指",
    "399107": "深证A指",
    "399102": "创业板综",
    "HSI": "恒生指数",
    "N225": "日经225",
    "KS11": "韩国综合",
    "IXIC": "纳斯达克",
    "DJI": "道琼斯",
}


def _now() -> datetime:
    return datetime.now(TZ)


def _num(value, digits: int = 2):
    if value is None:
        return None
    try:
        return round(float(value), digits)
    except (TypeError, ValueError):
        return None


def _text(value, limit: int = 800) -> str:
    text = str(value or "").strip()
    return text[:limit]


def _str_list(value, limit: int = 8, item_limit: int = 200) -> list[str]:
    if not isinstance(value, (list, tuple)):
        return []
    out: list[str] = []
    for item in value:
        text = _text(item, item_limit)
        if text and text not in out:
            out.append(text)
        if len(out) >= limit:
            break
    return out


def _safe_json_loads(value: str, default):
    try:
        return json.loads(value or "")
    except Exception:  # noqa: BLE001
        return default


def _latest_trade_date(db: Session) -> str:
    for table in ("daily_bars", "daily_bars_qfq"):
        try:
            value = db.execute(text(f"SELECT MAX(trade_date) FROM {table}")).scalar()
            if value:
                return str(value)
        except Exception:  # noqa: BLE001
            continue
    return _now().date().isoformat()


def _resolve_mode(mode: str, now: datetime | None = None) -> str:
    if mode in ("daily", "weekend"):
        return mode
    now = now or _now()
    try:
        from src.platform.scheduling.trading_calendar import is_trading_day

        trading = bool(is_trading_day("CN", now.date()))
    except Exception:  # noqa: BLE001
        trading = now.weekday() < 5
    if not trading:
        return "weekend"
    # 交易日开盘前，最新完整行情仍是上一交易日，按周末特别版处理消息面
    if (now.hour, now.minute) < (9, 15):
        return "weekend"
    return "daily"


def _pct_change(values: list[float], back: int):
    if len(values) <= back and back > 0:
        return None
    if back == 0:
        return None
    base = values[-1 - back]
    if not base:
        return None
    return round((values[-1] / base - 1) * 100, 2)


def _index_evidence(trade_date: str, gaps: list[str]) -> list[dict]:
    try:
        from src.platform.marketdata import index_store

        closes = index_store.load_closes() or {}
    except Exception as exc:  # noqa: BLE001
        gaps.append(f"指数收盘序列读取失败: {str(exc)[:80]}")
        return []
    out: list[dict] = []
    for code, name in _INDEX_NAMES.items():
        rows = closes.get(code) or []
        pairs: list[tuple[str, float]] = []
        for row in rows:
            try:
                if isinstance(row, (list, tuple)) and len(row) >= 2 and float(row[1]) > 0:
                    pairs.append((str(row[0])[:10], float(row[1])))
            except (TypeError, ValueError):
                continue
        if len(pairs) < 2:
            continue
        pairs.sort(key=lambda item: item[0])
        last_day, last_close = pairs[-1]
        values = [close for _, close in pairs]
        out.append(
            {
                "code": code,
                "name": name,
                "date": last_day,
                "close": _num(last_close, 2),
                "change_1d": _pct_change(values, 1),
                "change_5d": _pct_change(values, 5),
                "change_20d": _pct_change(values, 20),
                "stale": last_day < trade_date,
            }
        )
        if last_day < trade_date:
            gaps.append(f"{name}日线停在{last_day}，行情截止日{last_day}")
    if not out:
        gaps.append("未取得指数收盘序列")
    return out


def _breadth_evidence(db: Session, trade_date: str, gaps: list[str]) -> dict:
    try:
        prev_day = db.execute(
            text(
                "SELECT MAX(trade_date) FROM daily_bars "
                "WHERE trade_date < :day"
            ),
            {"day": trade_date},
        ).scalar()
        if not prev_day:
            gaps.append("缺少上一交易日日线，市场宽度无法完整计算")
            return {}
        rows = db.execute(
            text(
                "SELECT symbol, close, amount, volume FROM daily_bars "
                "WHERE trade_date = :day"
            ),
            {"day": trade_date},
        ).fetchall()
        prev_rows = db.execute(
            text("SELECT symbol, close FROM daily_bars WHERE trade_date = :day"),
            {"day": str(prev_day)},
        ).fetchall()
        prev = {
            str(symbol): float(close)
            for symbol, close in prev_rows
            if close is not None and float(close) > 0
        }
        prev_amount = db.execute(
            text("SELECT COALESCE(SUM(amount), 0) FROM daily_bars WHERE trade_date = :day"),
            {"day": str(prev_day)},
        ).scalar()
        changes: list[float] = []
        up = down = flat = 0
        total_amount = 0.0
        for symbol, close, amount, volume in rows:
            try:
                total_amount += float(amount or 0.0)
                if close is None or float(volume or 0) <= 0:
                    continue
                before = prev.get(str(symbol))
                if not before:
                    continue
                pct = (float(close) / before - 1) * 100
                changes.append(pct)
                if pct > 0:
                    up += 1
                elif pct < 0:
                    down += 1
                else:
                    flat += 1
            except (TypeError, ValueError):
                continue
        return {
            "date": trade_date,
            "prev_date": str(prev_day),
            "up": up,
            "down": down,
            "flat": flat,
            "total": len(changes),
            "advance_ratio": _num(up / len(changes) * 100) if changes else None,
            "median_change_pct": _num(statistics.median(changes)) if changes else None,
            "mean_change_pct": _num(statistics.fmean(changes)) if changes else None,
            "total_amount": _num(total_amount / 1e8, 1),
            "prev_amount": _num(float(prev_amount or 0) / 1e8, 1),
            "amount_change_pct": (
                _num((total_amount / float(prev_amount) - 1) * 100)
                if prev_amount and float(prev_amount) > 0
                else None
            ),
        }
    except Exception as exc:  # noqa: BLE001
        logger.warning("[市场复盘] 市场宽度计算失败: %s", exc)
        gaps.append(f"市场宽度计算失败: {str(exc)[:80]}")
        return {}


def _limit_up_evidence(db: Session, trade_date: str, gaps: list[str]) -> dict:
    try:
        rows = db.execute(
            text(
                "SELECT limit_up_days, first_seal_time, break_count "
                "FROM limit_up_pool WHERE trade_date = :day"
            ),
            {"day": trade_date},
        ).fetchall()
    except Exception as exc:  # noqa: BLE001
        gaps.append(f"涨停池读取失败: {str(exc)[:80]}")
        rows = []
    if not rows:
        gaps.append("涨停池数据缺失，涨停结构只能参考情绪快照")
        return {}
    days = [int(row[0] or 0) for row in rows]
    seals = sorted(
        str(row[1]) for row in rows if row[1] and str(row[1]).strip()
    )
    breaks = sum(1 for row in rows if int(row[2] or 0) > 0)
    return {
        "date": trade_date,
        "count": len(rows),
        "max_days": max(days) if days else 0,
        "multi_board_count": sum(1 for value in days if value >= 2),
        "first_seal_earliest": seals[0] if seals else "",
        "opened_limit_up_count": breaks,
    }


def _sentiment_evidence(
    db: Session, trade_date: str, gaps: list[str]
) -> tuple[dict, dict]:
    """读取当前页面使用的打板情绪温度（0–100），而不是旧的情绪周期表。"""
    try:
        from src.modules.screener import sentiment as board_sentiment

        today = board_sentiment.stored_snapshot(trade_date)
        if not today:
            today = board_sentiment.compute_sentiment(trade_date)
        points = board_sentiment.stored_points(20, trade_date)
    except Exception as exc:  # noqa: BLE001
        gaps.append(f"情绪温度读取失败: {str(exc)[:80]}")
        return {}, {}
    if not today or not today.get("available"):
        gaps.append("尚无情绪温度快照")
        today = {}
    elif str(today.get("trade_date") or today.get("date") or "") != trade_date:
        gaps.append(
            f"情绪温度快照日期{today.get('trade_date') or today.get('date')}早于行情截止日{trade_date}"
        )
    compact_today = {
        key: today.get(key)
        for key in (
            "trade_date",
            "score",
            "stage",
            "verdict",
            "zt_count",
            "dt_count",
            "max_height",
            "zhaban_rate",
            "prev_zt_premium",
            "promotion",
            "broken",
            "leader",
            "relay",
            "board_env",
            "reasons",
        )
        if key in today
    }
    trend = [
        {
            key: point.get(key)
            for key in ("trade_date", "score", "stage", "zt_count", "dt_count", "zhaban_rate")
            if key in point
        }
        for point in points[-10:]
    ]
    return compact_today, {
        "today": compact_today,
        "trend": trend,
        "stale": False,
        "source": "screener_sentiment",
        "latest_bar_date": trade_date,
    }


def _theme_evidence(trade_date: str, gaps: list[str]) -> list[dict]:
    try:
        from src.modules.screener import theme_strength

        data = theme_strength.read_snapshot(trade_date, limit=20)
        items = data.get("items") or []
        dates = data.get("dates") or []
    except Exception as exc:  # noqa: BLE001
        gaps.append(f"题材强度读取失败: {str(exc)[:80]}")
        return []
    if not items:
        # 定时任务可能因服务器故障/非交易日尚未落库；退到最近一日快照并明确标注。
        fallback_dates = sorted(
            [str(d) for d in dates if d and str(d) <= trade_date], reverse=True
        )
        if fallback_dates:
            fallback_day = fallback_dates[0]
            try:
                old_data = theme_strength.read_snapshot(fallback_day, limit=20)
                items = old_data.get("items") or []
                dates = old_data.get("dates") or dates
                if items:
                    gaps.append(
                        f"题材强度快照停在{fallback_day}（行情截止日{trade_date}）"
                    )
            except Exception:  # noqa: BLE001
                items = []
    if not items:
        gaps.append("当日题材强度快照缺失")
        return []
    # 最近第 5 个交易日的排名，用于看题材排名变化
    old_rank: dict[str, int] = {}
    try:
        if len(dates) > 5 and dates[5] != trade_date:
            old_items = theme_strength.read_snapshot(dates[5], limit=100).get("items") or []
            old_rank = {
                str(item.get("code")): idx + 1
                for idx, item in enumerate(old_items)
                if item.get("code")
            }
    except Exception:  # noqa: BLE001
        old_rank = {}
    out: list[dict] = []
    for idx, item in enumerate(items[:12]):
        code = str(item.get("code") or "")
        leaders = item.get("leaders") or []
        leader_names = [
            str(leader.get("name") or leader.get("symbol") or "")
            if isinstance(leader, dict)
            else str(leader)
            for leader in leaders[:3]
        ]
        prior = old_rank.get(code)
        out.append(
            {
                "id": f"theme:{code}",
                "name": _text(item.get("name"), 40),
                "score": _num(item.get("score"), 1),
                "stage": _text(item.get("stage"), 20),
                "action": _text(item.get("action"), 80),
                "zt_today": item.get("zt_today"),
                "zt_prev": item.get("zt_prev"),
                "max_days": item.get("max_days"),
                "breadth": _num(item.get("breadth"), 1),
                "amount_share": _num(item.get("amount_share"), 1),
                "change_pct": _num(item.get("change_pct"), 2),
                "rank": idx + 1,
                "rank_5d_ago": prior,
                "rank_change_5d": (prior - (idx + 1)) if prior else None,
                "risks": _str_list(item.get("risks"), 3, 120),
                "tips": _str_list(item.get("tips"), 3, 120),
                "leaders": [name for name in leader_names if name],
            }
        )
    return out


def _style_evidence(db: Session, trade_date: str, gaps: list[str]) -> dict:
    out: dict = {}
    try:
        for code, label in (("510880", "红利ETF510880"), ("159915", "创业板ETF159915")):
            rows = db.execute(
                text(
                    "SELECT trade_date, close FROM daily_bars_qfq "
                    "WHERE symbol = :symbol ORDER BY trade_date DESC LIMIT 25"
                ),
                {"symbol": code},
            ).fetchall()
            rows = sorted(rows, key=lambda item: str(item[0]))
            if len(rows) >= 21:
                values = [float(row[1]) for row in rows if row[1] and float(row[1]) > 0]
                ret = (
                    round((values[-1] / values[-21] - 1) * 100, 2)
                    if len(values) >= 21
                    else None
                )
                out[code] = {
                    "label": label,
                    "date": str(rows[-1][0]),
                    "return_20d": ret,
                    "stale": str(rows[-1][0]) < trade_date,
                }
    except Exception as exc:  # noqa: BLE001
        gaps.append(f"风格轮动数据读取失败: {str(exc)[:80]}")
    if "510880" in out and "159915" in out:
        a = out["510880"].get("return_20d")
        b = out["159915"].get("return_20d")
        out["relative_20d"] = round(a - b, 2) if a is not None and b is not None else None
        out["summary"] = (
            f"近20日红利ETF {a:+.2f}% vs 创业板ETF {b:+.2f}%，"
            f"相对差 {out['relative_20d']:+.2f}%（正值偏红利/价值，负值偏成长）"
            if a is not None and b is not None
            else "风格数据不足"
        )
    else:
        gaps.append("ETF风格数据不足（510880 / 159915 不足21根K线）")
    return out


def _portfolio_evidence(db: Session, trade_date: str, gaps: list[str]) -> dict:
    try:
        rows = db.execute(
            text(
                "SELECT s.symbol, s.name, p.quantity, p.cost_price, p.invested_amount "
                "FROM positions p JOIN stocks s ON s.id = p.stock_id "
                "JOIN accounts a ON a.id = p.account_id WHERE a.enabled = 1"
            )
        ).fetchall()
        holdings: list[dict] = []
        priced = 0
        for row in rows[:20]:
            symbol = str(row[0])
            quantity = _num(row[2], 2)
            cost_price = _num(row[3], 3)
            last_price = None
            try:
                last_price = _num(
                    db.execute(
                        text(
                            "SELECT close FROM daily_bars WHERE symbol = :symbol "
                            "AND trade_date = :day"
                        ),
                        {"symbol": symbol, "day": trade_date},
                    ).scalar(),
                    3,
                )
            except Exception:  # noqa: BLE001
                last_price = None
            market_value = (
                round(float(quantity) * float(last_price), 2)
                if quantity is not None and last_price is not None
                else None
            )
            pnl_pct = (
                round((float(last_price) / float(cost_price) - 1) * 100, 2)
                if last_price is not None and cost_price
                else None
            )
            if last_price is not None:
                priced += 1
            holdings.append(
                {
                    "symbol": symbol,
                    "name": str(row[1] or symbol),
                    "quantity": quantity,
                    "cost_price": cost_price,
                    "invested_amount": _num(row[4], 2),
                    "last_price": last_price,
                    "market_value": market_value,
                    "pnl_pct": pnl_pct,
                }
            )
        if holdings and priced < len(holdings):
            gaps.append(f"持仓中有 {len(holdings) - priced} 只缺少 {trade_date} 收盘价")
        try:
            watch_count = int(
                db.execute(text("SELECT COUNT(*) FROM stocks")).scalar() or 0
            )
        except Exception:  # noqa: BLE001
            watch_count = len(holdings)
        return {
            "holdings": holdings,
            "holding_count": len(holdings),
            "priced_count": priced,
            "total_market_value": _num(
                sum((item.get("market_value") or 0) for item in holdings), 2
            ),
            "watch_count": watch_count,
            "price_date": trade_date,
        }
    except Exception as exc:  # noqa: BLE001
        gaps.append(f"持仓/自选读取失败: {str(exc)[:80]}")
        return {}


async def _news_evidence(
    db: Session, mode: str, gaps: list[str]
) -> tuple[list[dict], list[dict], list[dict]]:
    from src.modules.market import message_service

    hours = 72 if mode == "weekend" else 36
    feed: dict = {}
    try:
        await message_service.collect_messages(
            hours=hours, limit=5, refresh=True
        )
        task = getattr(message_service, "_RAW_CACHE", {}).get("task")
        if task is not None and not task.done():
            try:
                await asyncio.wait_for(asyncio.shield(task), timeout=35)
            except Exception:  # noqa: BLE001
                gaps.append("新闻源刷新超过35秒，使用已缓存消息")
        feed = await message_service.collect_messages(
            hours=hours, limit=80, refresh=False
        )
        if feed.get("refresh_error"):
            gaps.append(f"新闻刷新提示: {str(feed['refresh_error'])[:100]}")
    except Exception as exc:  # noqa: BLE001
        logger.warning("[市场复盘] 新闻读取失败: %s", exc)
        gaps.append(f"新闻读取失败: {str(exc)[:100]}")

    raw_items = feed.get("items") or []
    ordered = sorted(
        raw_items,
        key=lambda x: (int(x.get("importance") or 0), str(x.get("time") or "")),
        reverse=True,
    )
    picked: list[dict] = []
    seen_titles: set[str] = set()

    def _add(item: dict) -> None:
        title = _text(item.get("title"), 120)
        if not title:
            return
        norm = re.sub(r"[\s\W_]+", "", title, flags=re.UNICODE)[:48]
        if not norm or norm in seen_titles:
            return
        seen_titles.add(norm)
        picked.append(
            {
                "ref": f"news:{item.get('id') or ''}",
                "time": _text(item.get("time"), 20),
                "source": _text(item.get("source"), 20),
                "category": _text(item.get("category"), 20),
                "importance": int(item.get("importance") or 0),
                "title": title,
                "summary": _text(item.get("content") or item.get("summary"), 120),
                "url": _text(item.get("url"), 300),
                "symbols": [str(s) for s in (item.get("symbols") or [])[:4]],
            }
        )

    for item in ordered:
        _add(item)
        if len(picked) >= 32:
            break
    # 保证最新消息也进入证据包
    for item in raw_items[:12]:
        if len(picked) >= 42:
            break
        _add(item)
    if not picked:
        gaps.append("本次未取得可用的近期新闻")

    # 7 天 / 30 天新闻主题快照（长期记忆）
    topics: list[dict] = []
    try:
        from src.modules.research import context_store

        for days in (7, 30):
            snapshot = context_store.get_latest_news_topic_snapshot(window_days=days)
            if snapshot is None:
                continue
            topic_list = snapshot.topics or []
            short_topics = []
            for topic in topic_list[:8]:
                if isinstance(topic, dict):
                    short_topics.append(_text(json.dumps(topic, ensure_ascii=False), 180))
                else:
                    short_topics.append(_text(topic, 180))
            topics.append(
                {
                    "ref": f"news_topics:{days}d",
                    "snapshot_date": snapshot.snapshot_date,
                    "window_days": days,
                    "summary": _text(snapshot.summary, 500),
                    "topics": short_topics,
                }
            )
        if not topics:
            gaps.append("尚无7天/30天新闻主题快照")
    except Exception as exc:  # noqa: BLE001
        gaps.append(f"历史新闻主题读取失败: {str(exc)[:80]}")

    # 7 天以前的新闻缓存（如果仍保留）
    old_news: list[dict] = []
    try:
        now_utc = datetime.now(timezone.utc).replace(tzinfo=None)
        old_rows = (
            db.query(NewsCache)
            .filter(
                NewsCache.publish_time >= now_utc - timedelta(days=30),
                NewsCache.publish_time < now_utc - timedelta(days=7),
            )
            .order_by(NewsCache.publish_time.desc())
            .limit(300)
            .all()
        )
        old_rows.sort(key=lambda row: (row.importance or 0, row.publish_time or datetime.min), reverse=True)
        for row in old_rows[:12]:
            when = row.publish_time
            if when is not None:
                when = when.replace(tzinfo=timezone.utc).astimezone(TZ)
            old_news.append(
                {
                    "ref": f"news:{row.source}:{row.external_id}",
                    "time": when.strftime("%m-%d %H:%M") if when else "",
                    "source": _text(row.source, 20),
                    "title": _text(row.title, 120),
                    "summary": _text(row.content, 100),
                }
            )
    except Exception:  # noqa: BLE001
        old_news = []
    return picked, old_news, topics


def _allowed_refs(evidence: dict) -> list[str]:
    refs: list[str] = []
    trade_date = str((evidence.get("meta") or {}).get("trade_date") or "")
    if trade_date:
        refs.extend(
            [
                f"sentiment:{trade_date}",
                f"breadth:{trade_date}",
                f"limit_up:{trade_date}",
                f"themes:{trade_date}",
            ]
        )
    for item in evidence.get("themes") or []:
        if item.get("id"):
            refs.append(str(item["id"]))
    if evidence.get("style"):
        refs.append("style:rotation")
    if evidence.get("portfolio"):
        refs.append("portfolio:holdings")
    for item in evidence.get("news") or []:
        if item.get("ref"):
            refs.append(str(item["ref"]))
    for item in evidence.get("news_topics") or []:
        if item.get("ref"):
            refs.append(str(item["ref"]))
    if evidence.get("maps"):
        refs.extend(
            [f"maps:{key}" for key in ("sentiment", "capital", "risk", "action")]
        )
    for item in evidence.get("indices") or []:
        if item.get("code"):
            refs.append(f"index:{item['code']}")
    return refs


async def build_evidence(mode: str = "auto") -> dict:
    """构建报告所需的证据包（只读本地数据库/缓存，失败项写入 data_gaps）。"""
    now = _now()
    resolved = _resolve_mode(mode, now)
    gaps: list[str] = []
    db = SessionLocal()
    try:
        trade_date = _latest_trade_date(db)
        session_note = ""
        if trade_date != now.date().isoformat():
            session_note = (
                f"行情截止日 {trade_date}（周末/非交易日），价格数据为最近交易日收盘，"
                "新闻为最新消息；并非行情缺失"
            )
        indices = _index_evidence(trade_date, gaps)
        breadth = _breadth_evidence(db, trade_date, gaps)
        limit_up = _limit_up_evidence(db, trade_date, gaps)
        sentiment_today, sentiment = _sentiment_evidence(db, trade_date, gaps)
        themes = _theme_evidence(trade_date, gaps)
        style = _style_evidence(db, trade_date, gaps)
        portfolio = _portfolio_evidence(db, trade_date, gaps)
    finally:
        db.close()

    db = SessionLocal()
    try:
        news, old_news, topics = await _news_evidence(db, resolved, gaps)
    finally:
        db.close()

    raw_maps = get_market_maps(trade_date)
    evidence = {
        "meta": {
            "requested_mode": mode,
            "mode": resolved,
            "trade_date": trade_date,
            "news_cutoff": now.isoformat(timespec="seconds"),
            "generated_at": now.isoformat(timespec="seconds"),
            "weekday": now.weekday(),
            "session_note": session_note,
            "data_source_note": "行情来自本地落库；新闻来自当前配置的新闻源缓存",
        },
        "maps": raw_maps,
        "indices": indices,
        "breadth": breadth,
        "limit_up": limit_up,
        "sentiment": sentiment,
        "themes": themes,
        "style": style,
        "portfolio": portfolio,
        "news": news,
        "old_news": old_news,
        "news_topics": topics,
        "data_gaps": list(dict.fromkeys(gaps)),
    }
    evidence["data_gaps"] = list(
        dict.fromkeys(
            list(evidence.get("data_gaps") or [])
            + list((raw_maps or {}).get("data_gaps") or [])
        )
    )
    evidence["meta"]["allowed_refs"] = _allowed_refs(evidence)
    return evidence


def _prompt_text() -> str:
    path = Path(__file__).resolve().parents[3] / "prompts" / "market_review.txt"
    try:
        return path.read_text(encoding="utf-8")
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(f"市场复盘提示词读取失败: {exc}") from exc


def _build_user_prompt(evidence: dict) -> str:
    work = json.loads(json.dumps(evidence, ensure_ascii=False))
    refs = work.get("meta", {}).get("allowed_refs") or []
    refs_text = "、".join(refs[:80])
    base = (
        "证据包如下（只能使用这里出现的事实和 ID）：\n"
        f"可用证据 ID：{refs_text}\n\n"
    )
    max_chars = 30000
    while True:
        payload = json.dumps(work, ensure_ascii=False, separators=(",", ":"))
        text = base + payload
        if len(text) <= max_chars:
            return text
        news = work.get("news") or []
        if len(news) > 16:
            work["news"] = news[:16]
            continue
        if work.get("old_news") and len(work["old_news"]) > 6:
            work["old_news"] = work["old_news"][:6]
            continue
        if work.get("news_topics") and len(work["news_topics"]) > 1:
            work["news_topics"] = work["news_topics"][:1]
            continue
        if work.get("themes") and len(work["themes"]) > 8:
            work["themes"] = work["themes"][:8]
            continue
        return text[: max_chars - 200] + "\n（证据包过长已截断）"


def _extract_json(content: str) -> dict:
    raw = (content or "").strip()
    if raw.startswith("```"):
        raw = raw.split("\n", 1)[-1]
        if raw.rstrip().endswith("```"):
            raw = raw.rsplit("```", 1)[0]
        raw = raw.strip()
    start, end = raw.find("{"), raw.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("模型输出不是 JSON 对象")
    payload = json.loads(raw[start : end + 1])
    if not isinstance(payload, dict):
        raise ValueError("模型输出 JSON 顶层不是对象")
    return payload


def _normalize_report(raw: dict, evidence: dict) -> dict:
    valid_refs = set(evidence.get("meta", {}).get("allowed_refs") or [])

    def pick_refs(value) -> list[str]:
        return [
            str(ref)
            for ref in (value if isinstance(value, (list, tuple)) else [])
            if str(ref) in valid_refs
        ][:12]

    news_review: list[dict] = []
    for item in raw.get("news_review") or []:
        if not isinstance(item, dict):
            continue
        news_review.append(
            {
                "title": _text(item.get("title"), 100),
                "status": _text(item.get("status"), 40),
                "direction": _text(item.get("direction"), 20),
                "horizon": _text(item.get("horizon"), 20),
                "summary": _text(item.get("summary"), 300),
                "evidence_refs": pick_refs(item.get("evidence_refs")),
            }
        )
        if len(news_review) >= 10:
            break
    scenarios: list[dict] = []
    for item in raw.get("scenarios") or []:
        if not isinstance(item, dict):
            continue
        scenarios.append(
            {
                "name": _text(item.get("name"), 30),
                "direction": _text(item.get("direction"), 30),
                "summary": _text(item.get("summary"), 300),
                "triggers": _str_list(item.get("triggers"), 4, 160),
                "invalidations": _str_list(item.get("invalidations"), 4, 160),
                "sectors": _str_list(item.get("sectors"), 5, 60),
            }
        )
        if len(scenarios) >= 4:
            break
    style = raw.get("style_and_sectors") if isinstance(raw.get("style_and_sectors"), dict) else {}
    watch_next: list[dict] = []
    for item in raw.get("watch_next") or []:
        if isinstance(item, dict):
            watch_next.append(
                {
                    "indicator": _text(item.get("indicator"), 80),
                    "condition": _text(item.get("condition"), 160),
                    "meaning": _text(item.get("meaning"), 160),
                }
            )
        elif isinstance(item, str):
            watch_next.append({"indicator": _text(item, 100), "condition": "", "meaning": ""})
        if len(watch_next) >= 8:
            break
    merged_gaps = list(dict.fromkeys(
        _str_list(raw.get("data_gaps"), 10, 160) + list(evidence.get("data_gaps") or [])
    ))[:12]
    return {
        "one_line": _text(raw.get("one_line"), 200),
        "regime": _text(raw.get("regime"), 80),
        "market_review": _text(raw.get("market_review"), 1600),
        "week_review": _str_list(raw.get("week_review"), 6, 260),
        "news_review": news_review,
        "scenarios": scenarios,
        "style_and_sectors": {
            "strong": _str_list(style.get("strong"), 6, 120),
            "weak": _str_list(style.get("weak"), 6, 120),
            "rotation": _text(style.get("rotation"), 300),
        },
        "portfolio_view": _text(raw.get("portfolio_view"), 600),
        "watch_next": watch_next,
        "risks": _str_list(raw.get("risks"), 8, 200),
        "data_gaps": merged_gaps,
        "evidence_refs": pick_refs(raw.get("evidence_refs"))[:24],
    }


def _title(mode: str, trade_date: str) -> str:
    kind = "周末特别版" if mode == "weekend" else "盘后版"
    return f"市场全景 AI 复盘 · {kind} · 行情截至 {trade_date}"


def _serialize(row: MarketReviewReport, *, include_evidence: bool = True) -> dict:
    report = _safe_json_loads(row.report_json, {})
    evidence = _safe_json_loads(row.evidence_json, {}) if include_evidence else {}
    created = ""
    if row.created_at is not None:
        created = row.created_at.strftime("%Y-%m-%d %H:%M")
    return {
        "available": True,
        "id": row.id,
        "mode": row.mode,
        "title": row.title,
        "trade_date": row.trade_date,
        "news_cutoff": row.news_cutoff,
        "created_at": created,
        "one_line": row.one_line,
        "report": report,
        "evidence": evidence if include_evidence else {},
        "model": row.model,
        "prompt_version": row.prompt_version,
        "source_count": row.source_count,
        "evidence_hash": row.evidence_hash,
    }


def _latest_row(db: Session, mode: str | None = None) -> MarketReviewReport | None:
    query = db.query(MarketReviewReport)
    if mode:
        query = query.filter(MarketReviewReport.mode == mode)
    return query.order_by(MarketReviewReport.created_at.desc(), MarketReviewReport.id.desc()).first()


def get_latest_market_review(mode: str | None = None) -> dict:
    db = SessionLocal()
    try:
        row = _latest_row(db, mode)
        if row is None:
            return {"available": False, "report": None, "evidence": {}}
        return _serialize(row)
    finally:
        db.close()


def get_market_maps(trade_date: str | None = None) -> dict:
    """按交易日计算三张地图与明日行动板；不依赖 AI，也不修改数据。"""
    from src.modules.market.review_maps import build_market_maps

    db = SessionLocal()
    try:
        return build_market_maps(db, trade_date)
    except Exception as exc:  # noqa: BLE001
        logger.exception("[市场复盘] 三张地图计算失败")
        return {
            "meta": {
                "trade_date": str(trade_date or ""),
                "version": "review_maps_v1",
                "generated_at": _now().isoformat(timespec="seconds"),
            },
            "data_gaps": [f"三张地图计算失败: {str(exc)[:160]}"],
        }
    finally:
        db.close()


def get_market_review(report_id: int) -> dict | None:
    db = SessionLocal()
    try:
        row = db.get(MarketReviewReport, int(report_id))
        return _serialize(row) if row else None
    finally:
        db.close()


def list_market_reviews(limit: int = 20) -> list[dict]:
    db = SessionLocal()
    try:
        rows = (
            db.query(MarketReviewReport)
            .order_by(MarketReviewReport.created_at.desc(), MarketReviewReport.id.desc())
            .limit(max(1, min(int(limit), 60)))
            .all()
        )
        return [
            {
                "id": row.id,
                "mode": row.mode,
                "title": row.title,
                "trade_date": row.trade_date,
                "created_at": row.created_at.strftime("%Y-%m-%d %H:%M") if row.created_at else "",
                "one_line": row.one_line,
                "source_count": row.source_count,
                "model": row.model,
            }
            for row in rows
        ]
    finally:
        db.close()


async def generate_market_review(mode: str = "auto", force: bool = False) -> dict:
    """生成并保存一份市场复盘；证据未变化且非强制时复用最近报告。"""
    try:
        evidence = await build_evidence(mode)
        resolved = str(evidence.get("meta", {}).get("mode") or "daily")
        hash_payload = json.loads(json.dumps(evidence, ensure_ascii=False))
        hash_meta = hash_payload.get("meta") or {}
        for volatile_key in ("generated_at", "news_cutoff", "requested_mode"):
            hash_meta.pop(volatile_key, None)
        evidence_hash = hashlib.sha1(
            json.dumps(hash_payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
        ).hexdigest()
        db = SessionLocal()
        try:
            latest = _latest_row(db, resolved)
            if (
                not force
                and latest is not None
                and latest.evidence_hash == evidence_hash
            ):
                result = _serialize(latest)
                result["cached"] = True
                return result
            from src.platform.ai.ai_failover import get_configured_failover_client

            client = get_configured_failover_client(db, None)
            system_prompt = _prompt_text()
            user_prompt = _build_user_prompt(evidence)
            content = ""
            last_error: Exception | None = None
            raw_report: dict | None = None
            for attempt in range(2):
                prompt = user_prompt
                if attempt == 1:
                    prompt = user_prompt + (
                        "\n\n上一次输出不是合法 JSON。请只输出一个合法 JSON 对象，"
                        "以 { 开头、} 结尾，不要代码围栏和说明文字。"
                    )
                content = await client.chat(
                    system_prompt, prompt, temperature=0.35 if attempt == 0 else 0.2
                )
                try:
                    raw_report = _extract_json(content)
                    break
                except Exception as exc:  # noqa: BLE001
                    last_error = exc
            if raw_report is None:
                return {
                    "available": False,
                    "error": f"模型输出无法解析为 JSON: {str(last_error)[:120]}",
                }
            report = _normalize_report(raw_report, evidence)
            if not report.get("one_line"):
                report["one_line"] = report.get("regime") or "市场全景复盘已生成，请查看详细分析"
            now = _now()
            trade_date = str(evidence.get("meta", {}).get("trade_date") or "")
            row = MarketReviewReport(
                mode=resolved,
                trade_date=trade_date,
                news_cutoff=str(evidence.get("meta", {}).get("news_cutoff") or ""),
                title=_title(resolved, trade_date),
                one_line=report["one_line"],
                report_json=json.dumps(report, ensure_ascii=False),
                evidence_json=json.dumps(evidence, ensure_ascii=False),
                evidence_hash=evidence_hash,
                model=_text(getattr(client, "model", "") or getattr(client, "model_name", ""), 100),
                prompt_version=PROMPT_VERSION,
                source_count=len(evidence.get("news") or []) + len(evidence.get("news_topics") or []) + len(evidence.get("old_news") or []),
                created_at=now.replace(tzinfo=None),
            )
            db.add(row)
            db.commit()
            db.refresh(row)
            result = _serialize(row)
            result["cached"] = False
            return result
        finally:
            db.close()
    except Exception as exc:  # noqa: BLE001
        logger.exception("[市场复盘] 生成失败")
        return {"available": False, "error": str(exc)[:200]}


def register_market_review_jobs(scheduler) -> None:
    """盘后 17:25 生成、19:55 重试；周末/假期最后一天 18:00 生成周末版。"""
    from datetime import timedelta

    from apscheduler.triggers.cron import CronTrigger

    def _run(mode: str) -> None:
        from src.platform.scheduling.job_gate import heavy_job

        with heavy_job("market_review", wait_dataset=True) as acquired:
            if not acquired:
                return
            result = asyncio.run(generate_market_review(mode=mode, force=True))
            if result.get("available"):
                logger.info(
                    "[市场复盘] 生成完成 id=%s mode=%s trade_date=%s",
                    result.get("id"),
                    result.get("mode"),
                    result.get("trade_date"),
                )
            else:
                logger.warning("[市场复盘] 生成失败: %s", result.get("error"))

    def _daily_job() -> None:
        from src.platform.scheduling.trading_calendar import is_trading_day

        if not is_trading_day("CN", _now().date()):
            return
        _run("daily")

    def _retry_job() -> None:
        from src.platform.scheduling.trading_calendar import is_trading_day

        if not is_trading_day("CN", _now().date()):
            return
        _run("daily")

    def _weekend_job() -> None:
        from src.platform.scheduling.trading_calendar import (
            is_trading_day,
            next_trading_day,
        )

        today = _now().date()
        if is_trading_day("CN", today):
            return
        try:
            nxt = next_trading_day("CN", today, include_self=False)
        except Exception:  # noqa: BLE001
            return
        # 只在假期/周末的最后一天（次日就是交易日）生成，避免周六重复
        if nxt == today + timedelta(days=1):
            _run("weekend")

    specs = (
        ("market_review_daily", _daily_job, {"day_of_week": "mon-fri", "hour": 17, "minute": 25}),
        ("market_review_retry", _retry_job, {"day_of_week": "mon-fri", "hour": 19, "minute": 55}),
        ("market_review_weekend", _weekend_job, {"hour": 18, "minute": 0}),
    )
    for job_id, fn, cron in specs:
        if scheduler.get_job(job_id):
            scheduler.remove_job(job_id)
        scheduler.add_job(
            fn,
            trigger=CronTrigger(timezone=TZ, **cron),
            id=job_id,
            replace_existing=True,
            misfire_grace_time=3600,
        )
    logger.info("[市场复盘] 任务已注册：17:25 / 19:55 重试；周末/假期最后一天 18:00")
