"""候选池日内跟踪看板：9:15–15:00 跟踪竞价、承接与封板。"""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy.orm import Session

from src.platform.persistence.database import SessionLocal
from src.platform.persistence.models import AppSettings, LimitUpPool, NotifyChannel, StockSuggestion
from src.platform.scheduling.trading_calendar import is_trading_day
from src.platform.marketdata.marketdata_client import md_quote_rows
from src.platform.marketdata.models import MarketCode, MARKETS

logger = logging.getLogger(__name__)
TZ = ZoneInfo("Asia/Shanghai")
STATE_KEY = "candidate_decision_state"

ACTIONABLE = {"弱转强买点", "封板确认", "炸板"}
AI_NOTIFY = {"可打", "等回封", "等弱转强"}


def _limit_pct(symbol: str, name: str, pool_pct: float | None) -> float:
    if pool_pct and float(pool_pct) > 0:
        return float(pool_pct)
    if "ST" in (name or "").upper():
        return 5.0
    if symbol.startswith(("300", "301", "688", "689")):
        return 20.0
    if symbol.startswith(("4", "8")):
        return 30.0
    return 10.0


def _environment(db: Session) -> dict:
    """盘前用昨日收盘环境；9:25 后按昨日涨停股的竞价表现更新，避免拿昨日结论套今天。"""
    from src.modules.screener import sentiment
    from sqlalchemy import text as _text

    today = date.today().isoformat()
    now = datetime.now(TZ)

    stored = None
    try:
        stored = sentiment.stored_snapshot(today)
    except Exception:  # noqa: BLE001
        stored = None
    if stored and stored.get("trade_date") == today and stored.get("score") is not None:
        env = stored.get("board_env") or {}
        if env:
            return {**env, "source": "today", "gate": True, "detail": env.get("detail", "")}
    # 收盘后若当日快照未落库，直接补算当日环境（仅收盘后，避免盘中用半截数据）
    if now.time() >= time(15, 30):
        try:
            live = sentiment.compute_sentiment(today)
            env = live.get("board_env") or {}
            if env:
                return {**env, "source": "today", "gate": True, "detail": env.get("detail", "")}
        except Exception:  # noqa: BLE001
            pass

    # 昨日收盘环境（盘前参考，不直接压今天的决策）
    prev_row = db.execute(_text("SELECT MAX(trade_date) FROM limit_up_pool WHERE trade_date < :d"), {"d": today}).fetchone()
    prev_day = str(prev_row[0]) if prev_row and prev_row[0] else ""
    prev_env = None
    if prev_day:
        try:
            prev_payload = sentiment.stored_snapshot(prev_day)
            if not prev_payload or not prev_payload.get("board_env"):
                prev_payload = sentiment.compute_sentiment(prev_day)
            prev_env = prev_payload.get("board_env")
        except Exception:  # noqa: BLE001
            prev_env = None

    # 9:25 以后用昨日涨停池的竞价样本给今日环境；作为日内背景保留到收盘。
    # 开盘 10:00 后不再拿竞价环境硬性拦截盘中决策，个股分时承接接管。
    if prev_day and time(9, 25) <= now.time() <= time(15, 0):
        try:
            from src.modules.screener import auction

            symbols = [
                str(row[0])
                for row in db.execute(
                    _text("SELECT symbol FROM limit_up_pool WHERE trade_date=:d"), {"d": prev_day}
                ).fetchall()
            ]
            snaps = auction.snapshot_map(today)
            pcts = [float(item["pct"]) for symbol, item in snaps.items() if symbol in symbols and item.get("pct") is not None]
            if len(pcts) >= 10:
                avg = sum(pcts) / len(pcts)
                strong = sum(1 for value in pcts if value >= 2) / len(pcts)
                if avg >= 3 and strong >= 0.6:
                    level, label = "normal", "竞价偏强"
                elif avg <= 0 or strong < 0.3:
                    level, label = "avoid", "竞价偏弱"
                else:
                    level, label = "strong_only", "竞价中性"
                return {
                    "level": level,
                    "label": label,
                    "hint": "按昨日涨停股今日竞价溢价估算，作为日内背景；10:00 后以个股分时承接为准",
                    "detail": f"样本 {len(pcts)} 只 · 平均溢价 {avg:+.2f}% · 高开≥2% 占 {strong:.0%}",
                    "source": "auction",
                    "gate": now.time() <= time(10, 0),
                    "date": today,
                }
        except Exception:  # noqa: BLE001
            pass

    if prev_env:
        return {
            **prev_env,
            "label": f"昨日 {prev_env.get('label', '未知')}",
            "hint": f"{prev_env.get('hint', '')}；这是 {prev_day} 收盘结论，9:25 后按今日竞价更新",
            "source": "previous",
            "gate": False,
            "date": prev_day,
        }
    return {
        "level": "unknown",
        "label": "环境待更新",
        "hint": "9:25 竞价出来后按今日数据更新",
        "detail": "",
        "source": "pending",
        "gate": False,
    }


def _active_tracks(db: Session):
    from src.modules.screener import watchtrack

    cutoff = (date.today() - timedelta(days=7)).isoformat()
    return (
        db.query(watchtrack.CandidateTrack)
        .filter(
            watchtrack.CandidateTrack.archived == 0,
            watchtrack.CandidateTrack.trade_date >= cutoff,
        )
        .order_by(watchtrack.CandidateTrack.id.desc())
        .limit(80)
        .all()
    )


def _pool_row(db: Session, symbol: str, day: str):
    return (
        db.query(LimitUpPool)
        .filter(LimitUpPool.symbol == symbol, LimitUpPool.trade_date == day)
        .first()
    )


def _prev_stats(db: Session, symbol: str, day: str) -> dict:
    from sqlalchemy import text

    rows = db.execute(
        text(
            "SELECT trade_date, volume, amount FROM daily_bars WHERE symbol=:s AND trade_date<=:d "
            "AND volume>0 ORDER BY trade_date DESC LIMIT 6"
        ),
        {"s": symbol, "d": day},
    ).fetchall()
    if not rows:
        return {}
    today = rows[0] if rows[0][0] == day else None
    history = [row for row in rows if row[0] < day][:5]
    avg5 = sum(float(row[1]) for row in history) / len(history) if history else 0.0
    return {
        "amount": float(rows[0][2] or 0) if rows[0][0] == day else 0.0,
        "avg5_volume": avg5,
        "today_volume": float(today[1]) if today else 0.0,
    }


def _phase(now: datetime) -> str:
    clock = now.time()
    if clock < time(9, 15):
        return "等待竞价"
    if clock < time(9, 25):
        return "竞价中"
    if clock < time(9, 30):
        return "竞价结果"
    if clock < time(9, 35):
        return "开盘承接"
    if clock < time(10, 0):
        return "封板确认"
    if clock < time(11, 30):
        return "盘中跟踪"
    if clock < time(13, 0):
        return "午间休市"
    if clock < time(14, 30):
        return "午后跟踪"
    if clock < time(15, 0):
        return "尾盘确认"
    return "已收盘"


def _apply_support_verdict(item: dict, support: dict | None) -> None:
    """承接转弱时只下调买入/观察结论，不覆盖封板、排队、炸板等硬状态。"""
    if not support:
        return
    if item.get("verdict") in ("封板确认", "排队", "炸板") or support.get("sealed"):
        return
    if support.get("level") == "poor":
        if item.get("tone") != "sell":
            item["verdict"] = "承接差"
            item["tone"] = "sell"
            item["hint"] = support.get("hint") or "分时承接差，按纪律优先控制风险"
    elif support.get("level") == "weak" and item.get("tone") == "buy":
        item["verdict"] = "承接偏弱"
        item["tone"] = "watch"
        item["hint"] = support.get("hint") or "分时承接偏弱，先观察能否重新站稳均价"


def build_board(db: Session | None = None) -> dict:
    own = db is None
    db = db or SessionLocal()
    now = datetime.now(TZ)
    phase = _phase(now)
    env = _environment(db)
    try:
        tracks = _active_tracks(db)
        if not tracks:
            return {"environment": env, "items": [], "phase": phase, "updated_at": now.strftime("%H:%M:%S")}
        symbols = [track.symbol for track in tracks]
        quotes = {}
        try:
            quotes = {row["symbol"]: row for row in md_quote_rows(symbols, "CN")}
        except Exception as exc:  # noqa: BLE001
            logger.warning("[竞价决策] 取行情失败: %s", exc)
        from src.modules.screener import auction
        from src.modules.screener import desk, intraday_support

        day = now.date().isoformat()
        snaps = auction.snapshot_map(day)
        observation_cache: dict[str, str] = {}
        observations: list[str] = []
        for track in tracks:
            if track.trade_date not in observation_cache:
                try:
                    observation_cache[track.trade_date] = desk.following(track.trade_date)
                except Exception:  # noqa: BLE001
                    observation_cache[track.trade_date] = ""
            observed = observation_cache[track.trade_date]
            if observed and observed <= day and (now.date() - date.fromisoformat(observed)).days <= 7:
                observations.append(observed)
        # 与跟踪页一致：只评估活跃记录中最近一个观察日，避免为历史记录批量取分钟线。
        support_day = max(observations, default="")
        support_symbols = {
            track.symbol
            for track in tracks
            if support_day and observation_cache.get(track.trade_date) == support_day
        }
        prev_closes: dict[str, float | None] = {}
        for symbol in support_symbols:
            try:
                prev_closes[symbol] = float((quotes.get(symbol) or {}).get("prev_close"))
            except (TypeError, ValueError):
                prev_closes[symbol] = None
        supports = (
            intraday_support.support_for_symbols(
                sorted(support_symbols), support_day, prev_close_map=prev_closes
            )
            if support_symbols
            else {}
        )
        items = []
        for track in tracks:
            quote = quotes.get(track.symbol) or {}
            snap = snaps.get(track.symbol) or {}
            pool = _pool_row(db, track.symbol, track.trade_date)
            prev = _prev_stats(db, track.symbol, track.trade_date)
            prev_close = quote.get("prev_close") or snap.get("prev_close")
            auction_pct = snap.get("pct") if snap else quote.get("change_pct")
            open_price = snap.get("open_price") or quote.get("open_price")
            current = quote.get("current_price") or open_price
            high = quote.get("high_price")
            low = quote.get("low_price")
            volume = float(quote.get("volume") or 0)
            turnover = float(quote.get("turnover") or 0)
            vwap = turnover / (volume * 100) if volume > 0 and turnover > 0 else None
            limit_pct = _limit_pct(track.symbol, track.name, getattr(pool, "limit_pct", None))
            limit_price = round(float(prev_close) * (1 + limit_pct / 100), 2) if prev_close else None
            auction_pct = float(auction_pct) if auction_pct is not None else None
            pct = float(quote.get("change_pct")) if quote.get("change_pct") is not None else None
            high_pct = round((float(high) / float(prev_close) - 1) * 100, 2) if high and prev_close else None
            # 量能估算：当前成交量 / 过去 5 日均量，9:35 前 >6% 视为放量
            avg5 = float(prev.get("avg5_volume") or 0)
            volume_frac = round(volume / avg5, 3) if avg5 and volume else 0.0
            auction_amount = float(snap.get("amount") or 0)
            auction_ratio = round(auction_amount / prev["amount"] * 100, 1) if prev.get("amount") and auction_amount else None
            breaks = int(getattr(pool, "break_count", 0) or 0)
            seal_fund = getattr(pool, "seal_fund", None)
            first_seal = getattr(pool, "first_seal_time", "") or ""
            at_limit = bool(limit_price and high and float(high) >= limit_price - 1e-6)
            sealed = bool(limit_price and current and float(current) >= limit_price - 0.001)
            one_word = bool(limit_price and low and high and abs(float(low) - float(high)) < 1e-6 and float(high) >= limit_price - 1e-6)

            if one_word:
                verdict, tone, hint = "排队", "neutral", "一字板，只能竞价排队，盘中无法追"
            elif sealed:
                verdict, tone, hint = "封板确认", "buy", "已封板，看封单与换手，封单快速减少注意炸板"
            elif at_limit and not sealed:
                verdict, tone, hint = "炸板", "sell", "涨停打开，打板仓位止盈/止损"
            elif auction_pct is None:
                verdict, tone, hint = "等待竞价", "neutral", "9:25 后给出竞价定级"
            elif auction_pct >= 7:
                verdict, tone, hint = "等回封", "watch", "高开 >7%，一致加速；只等换手回封，盘中不追第一波"
            elif auction_pct >= 2:
                verdict, tone, hint = "可打，看承接", "buy", "健康溢价；回踩不破开盘价、分时放量再打板"
            elif auction_pct > -2:
                verdict, tone, hint = "等弱转强", "watch", "分歧；9:35 前翻红且量比放大才是买点"
            else:
                verdict, tone, hint = "放弃", "sell", "低开 >2%，转弱，不参与"

            if now.time() >= time(9, 35) and verdict not in ("封板确认", "炸板", "排队"):
                if current and open_price and float(current) < float(open_price) and (pct or 0) <= 0:
                    verdict, tone, hint = "放弃", "sell", "开盘后跌破开盘价且未收回，承接弱"
                elif phase == "开盘承接" and -2 <= (auction_pct if auction_pct is not None else 0) <= 2 and (pct or 0) > 0 and volume_frac >= 0.06:
                    verdict, tone, hint = "弱转强买点", "buy", f"9:35 前翻红，量能占 5 日均量 {volume_frac:.0%}"
                elif phase == "封板确认" and vwap and current and float(current) < vwap and (pct or 0) < 0:
                    verdict, tone, hint = "放弃", "sell", "跌破分时均价，冲高回落"

            action = verdict
            gate = env.get("gate", True)
            if gate and env.get("level") == "avoid" and verdict in ("可打，看承接", "等弱转强"):
                action = "只观察"
                hint = f"{hint}；但今日打板环境为「{env.get('label')}」，不建议新开仓"
            item = {
                "symbol": track.symbol,
                "name": track.name or track.symbol,
                "source": track.source,
                "trade_date": track.trade_date,
                "score": track.score,
                "auction_pct": auction_pct,
                "auction_amount": auction_amount or None,
                "auction_ratio": auction_ratio,
                "open_pct": round((float(open_price) / float(prev_close) - 1) * 100, 2) if open_price and prev_close else None,
                "pct": round(pct, 2) if pct is not None else None,
                "high_pct": high_pct,
                "vwap": round(vwap, 2) if vwap else None,
                "volume_frac": volume_frac,
                "first_seal": first_seal,
                "break_count": breaks,
                "seal_fund": seal_fund,
                "verdict": verdict,
                "action": action,
                "tone": tone,
                "hint": hint,
                "phase": phase,
            }
            support = supports.get(track.symbol)
            if support:
                if sealed:
                    support = intraday_support.as_sealed(support)
                item["support"] = support
                _apply_support_verdict(item, support)
                # 承接结论可能改写 verdict/hint，action 必须同步，否则 UI 会自相矛盾。
                if item["verdict"] != verdict:
                    item["action"] = item["verdict"]
            items.append(item)
        ai_state = _ai_state(db)
        for item in items:
            ai_item = (ai_state.get("items") or {}).get(item["symbol"])
            if ai_item:
                item["ai_verdict"] = ai_item.get("verdict")
                item["ai_action"] = ai_item.get("action")
                item["ai_reason"] = ai_item.get("reason")
                item["ai_at"] = ai_state.get("at")
        items.sort(key=lambda row: (row["tone"] != "buy", row["tone"] != "watch", row["tone"] != "neutral"))
        return {"environment": env, "items": items, "phase": phase, "updated_at": now.strftime("%H:%M:%S")}
    finally:
        if own:
            db.close()


def _load_state(db: Session) -> dict:
    row = db.query(AppSettings).filter(AppSettings.key == STATE_KEY).first()
    if not row or not row.value:
        return {}
    try:
        return json.loads(row.value)
    except (TypeError, ValueError):
        return {}


def _save_state(db: Session, states: dict) -> None:
    row = db.query(AppSettings).filter(AppSettings.key == STATE_KEY).first()
    payload = json.dumps({"day": date.today().isoformat(), "states": states}, ensure_ascii=False)
    if row:
        row.value = payload
    else:
        db.add(AppSettings(key=STATE_KEY, value=payload, description="竞价决策状态"))
    db.commit()


def _notifier(db: Session):
    from src.platform.notifications.notifier import NotifierManager

    channels = db.query(NotifyChannel).filter(NotifyChannel.enabled.is_(True)).all()
    manager = NotifierManager()
    for channel in channels:
        try:
            manager.add_channel(channel.type, channel.config or {})
        except Exception:  # noqa: BLE001
            continue
    return manager if channels else None


async def _push_channel(title: str, content: str, notifier) -> None:
    if notifier is None:
        return
    try:
        await notifier.notify(title, content)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[竞价决策] 渠道通知失败: %s", exc)


def scan_and_notify() -> dict:
    board = build_board()
    db = SessionLocal()
    fired = 0
    try:
        state = _load_state(db)
        today = date.today().isoformat()
        if state.get("day") != today:
            state = {"day": today, "states": {}}
        states = state.setdefault("states", {})
        notifier = _notifier(db)
        for item in board.get("items") or []:
            verdict = item.get("verdict") or ""
            if verdict not in ACTIONABLE:
                continue
            previous = states.get(item["symbol"], {}).get("verdict")
            if previous == verdict:
                continue
            states[item["symbol"]] = {"verdict": verdict, "at": datetime.now(TZ).strftime("%H:%M:%S")}
            _suggest(item, board.get("environment") or {})
            fired += 1
            title = f"竞价决策｜{item['name']} {verdict}"
            content = f"{item['name']}({item['symbol']}) {item['hint']}\n竞价 {item.get('auction_pct')}% · 现价 {item.get('pct')}% · 环境 {board.get('environment', {}).get('label', '')}"
            if notifier and item.get("tone") in ("buy", "sell"):
                try:
                    asyncio.run(_push_channel(title, content, notifier))
                except RuntimeError:
                    logger.warning("[竞价决策] 事件循环不可用，跳过渠道通知")
        _save_state(db, states)
        return {"fired": fired, "board": board}
    finally:
        db.close()


def _suggest(item: dict, env: dict, ai_verdict: str | None = None, ai_reason: str | None = None) -> None:
    from src.modules.automation.suggestion_pool import save_suggestion

    action = "buy" if item.get("tone") == "buy" else "sell" if item.get("tone") == "sell" else "watch"
    save_suggestion(
        stock_symbol=item["symbol"],
        stock_name=item["name"],
        action=action,
        action_label=ai_verdict or item["verdict"],
        agent_name="intraday_monitor",
        agent_label="AI盯盘" if ai_verdict else "竞价决策",
        signal=f"竞价 {item.get('auction_pct')}% · 现价 {item.get('pct')}%",
        reason=(ai_reason or item.get("hint", "")),
        expires_hours=2,
        meta={"strategy": "decision", "verdict": ai_verdict or item["verdict"], "phase": item.get("phase"), "env": env.get("level"), "ai": bool(ai_verdict)},
    )


def decision_window(now: datetime | None = None) -> bool:
    """日内跟踪窗口：竞价开始到收盘（不含午间 11:30–13:00）。"""
    now = now or datetime.now(TZ)
    if not is_trading_day("CN", now.date()):
        return False
    clock = now.time()
    return (time(9, 15) <= clock <= time(11, 30)) or (time(13, 0) <= clock <= time(15, 0))


def notify_window(now: datetime | None = None) -> bool:
    """竞价决策状态推送仍限早盘，避免与候选池盘中封板/炸板提醒重复。"""
    now = now or datetime.now(TZ)
    return is_trading_day("CN", now.date()) and time(9, 15) <= now.time() <= time(10, 0)


def register_decision_jobs(scheduler) -> None:
    from apscheduler.triggers.cron import CronTrigger
    from apscheduler.triggers.interval import IntervalTrigger

    def _job():
        if not notify_window():
            return
        try:
            result = scan_and_notify()
            if result.get("fired"):
                logger.info("[竞价决策] 状态变化并推送 %s 条", result["fired"])
        except Exception:  # noqa: BLE001
            logger.exception("[竞价决策] 扫描失败")

    scheduler.add_job(
        _job,
        IntervalTrigger(seconds=60, timezone=TZ),
        id="candidate_decision_scan",
        replace_existing=True,
        coalesce=True,
        max_instances=1,
    )

    def _ai_job():
        if not decision_window():
            return
        if datetime.now(TZ).time() < time(9, 25):
            return
        try:
            asyncio.run(ai_review())
        except Exception:  # noqa: BLE001
            logger.exception("[竞价决策] AI 盯盘任务失败")

    scheduler.add_job(
        _ai_job,
        CronTrigger(day_of_week="mon-fri", hour="9-11,13-14", minute="5,15,25,35,45,55", timezone=TZ),
        id="candidate_decision_ai",
        replace_existing=True,
        coalesce=True,
        max_instances=1,
    )

AI_KEY = "candidate_ai_review"
AI_ACTIONS = {"可打", "等回封", "等弱转强", "放弃", "观察"}


def _ai_state(db: Session) -> dict:
    row = db.query(AppSettings).filter(AppSettings.key == AI_KEY).first()
    if not row or not row.value:
        return {}
    try:
        return json.loads(row.value)
    except (TypeError, ValueError):
        return {}


def _save_ai_state(db: Session, state: dict) -> None:
    row = db.query(AppSettings).filter(AppSettings.key == AI_KEY).first()
    payload = json.dumps(state, ensure_ascii=False)
    if row:
        row.value = payload
    else:
        db.add(AppSettings(key=AI_KEY, value=payload, description="竞价决策 AI 盯盘结果"))
    db.commit()


def _ai_prompt(board: dict) -> str:
    lines = [
        f"环境：{board.get('environment', {}).get('label')}（{board.get('environment', {}).get('detail')}）",
        "代码|名称|竞价%|开盘%|现价%|最高%|量能占5日%|首封|开板|规则结论|承接分",
    ]
    for item in (board.get("items") or [])[:15]:
        support = item.get("support") or {}
        lines.append(
            f"{item['symbol']}|{item['name']}|{item.get('auction_pct')}|{item.get('open_pct')}|{item.get('pct')}|"
            f"{item.get('high_pct')}|{round((item.get('volume_frac') or 0) * 100)}|{item.get('first_seal') or '-'}|"
            f"{item.get('break_count')}|{item.get('verdict')}|{support.get('score', '-')}"
        )
    return "\n".join(lines)


async def ai_review() -> dict:
    """每 10 分钟让 AI 复核跟踪票，结论变化时推送。"""
    import asyncio
    import os

    from src.platform.ai.ai_failover import get_configured_failover_client

    board = build_board()
    if not board.get("items"):
        return {"ok": False, "reason": "no items"}
    db = SessionLocal()
    try:
        client = get_configured_failover_client(db, None)
        system = (
            "你是 A 股短线打板交易员。基于给定的候选池数据，判断每只票现在的操作结论。"
            "只输出 JSON：{\"items\":[{\"symbol\":\"代码\",\"verdict\":\"可打|等回封|等弱转强|放弃|观察\","
            "\"action\":\"buy|watch|avoid\",\"reason\":\"一句话依据\"}]}。"
            "要求：竞价>7% 不追只等回封；2-7% 看承接；-2~2% 等弱转强；低开>2% 放弃；"
            "给出承接分时，<40 不给可打、40-54 不给追高；环境差时只观察最强；不要编造未给出的数据。"
        )
        content = await asyncio.wait_for(
            client.chat(system, _ai_prompt(board), temperature=0.2),
            timeout=float(os.environ.get("AI_DECISION_TIMEOUT", "90")),
        )
        raw = (content or "").strip()
        if raw.startswith("```"):
            raw = raw.split("\n", 1)[-1].rsplit("```", 1)[0].strip()
        start, end = raw.find("{"), raw.rfind("}")
        payload = json.loads(raw[start:end + 1]) if start >= 0 and end > start else {}
    except Exception as exc:  # noqa: BLE001
        logger.warning("[竞价决策] AI 盯盘失败: %s", exc)
        return {"ok": False, "reason": str(exc)[:120]}
    finally:
        db.close()

    items = {}
    for row in payload.get("items") or []:
        symbol = str(row.get("symbol") or "").strip()
        verdict = str(row.get("verdict") or "").strip()
        if not symbol or verdict not in AI_ACTIONS:
            continue
        items[symbol] = {
            "verdict": verdict,
            "action": str(row.get("action") or "watch")[:12],
            "reason": str(row.get("reason") or "")[:160],
        }
    if not items:
        return {"ok": False, "reason": "empty ai result"}

    db = SessionLocal()
    fired = 0
    try:
        previous = _ai_state(db)
        old_items = previous.get("items") or {}
        notifier = _notifier(db)
        for symbol, row in items.items():
            old = (old_items.get(symbol) or {}).get("verdict")
            if old == row["verdict"]:
                continue
            board_item = next((item for item in board["items"] if item["symbol"] == symbol), None)
            if not board_item:
                continue
            # 只有偏买入的 AI 结论才推送；观察/放弃只更新看板，避免刷屏
            if row["verdict"] not in AI_NOTIFY:
                continue
            _suggest(board_item, board.get("environment") or {}, ai_verdict=row["verdict"], ai_reason=row["reason"])
            fired += 1
            if notifier:
                title = f"AI盯盘｜{board_item['name']} {row['verdict']}"
                content = f"{board_item['name']}({symbol}) {row['reason']}\n竞价 {board_item.get('auction_pct')}% · 现价 {board_item.get('pct')}%"
                try:
                    await _push_channel(title, content, notifier)
                except Exception:  # noqa: BLE001
                    pass
        _save_ai_state(db, {"day": date.today().isoformat(), "at": datetime.now(TZ).strftime("%H:%M"), "items": items})
        return {"ok": True, "reviewed": len(items), "fired": fired, "at": datetime.now(TZ).strftime("%H:%M")}
    finally:
        db.close()
