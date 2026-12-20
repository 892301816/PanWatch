"""打板情绪温度计。

用本地日K推算市场情绪，回答两个问题：
1) 今天是退潮还是强分歧？
2) 龙一断板是「情绪断板」还是「异动停板 + 小弟接力」？

口径约定（与产品确认）：
- 龙一 = 最高连板（并列时取所属概念涨停家数更多的）
- 异动断板 = 该股昨日「距监管异动」≤ 5% 或已触发
- 不做 20cm 折算（使用者不参与创业板接力）
"""

from __future__ import annotations

import logging
import time
from datetime import date

from sqlalchemy import text

from src.modules.screener.engine import _board_limit_pct, _is_limit_up, _limit_price
from src.platform.persistence.database import SessionLocal

logger = logging.getLogger(__name__)

WINDOW_DAYS = 12
PREMIUM_STRONG = 0.0
ZHABAN_HOT = 32.0
ZHABAN_COLD = 35.0
BROKEN_HARD = -3.0
RELAY_PROMOTION_MIN = 45.0
ABNORMAL_ROOM = 5.0

_cache: dict[str, dict] = {}


def _limit_price_of(symbol: str, prev_close: float) -> float:
    return _limit_price(prev_close, _board_limit_pct(symbol))


def _load_window(trade_date: str, days: int = WINDOW_DAYS + 2, *, include_previous: bool = False) -> tuple[list[str], dict[str, list[tuple[str, float, float, float]]]]:
    db = SessionLocal()
    try:
        dates = [
            str(row[0])
            for row in db.execute(
                text(
                    "SELECT DISTINCT trade_date FROM daily_bars "
                    "WHERE trade_date <= :day ORDER BY trade_date DESC LIMIT :n"
                ),
                {"day": trade_date, "n": max(3, int(days))},
            )
        ]
        if not dates or trade_date not in dates and not include_previous:
            return [], {}
        rows = db.execute(
            text(
                "SELECT symbol, trade_date, close, high FROM daily_bars "
                "WHERE trade_date >= :since AND trade_date <= :day"
            ),
            {"since": min(dates), "day": trade_date},
        ).fetchall()
    finally:
        db.close()
    series: dict[str, list[tuple[str, float, float, float]]] = {}
    for symbol, day, close, high in rows:
        if close is None:
            continue
        series.setdefault(str(symbol), []).append(
            (str(day), float(close), float(high or close), 0.0)
        )
    for values in series.values():
        values.sort()
    return sorted(dates), series


def _day_states(trade_date: str | None, dates: list[str], series: dict[str, list[tuple[str, float, float, float]]]) -> dict:
    """统计某日的涨停/炸板/跌停，以及每只股票的连板数。"""
    index = {day: pos for pos, day in enumerate(dates)}
    if trade_date not in index:
        return {"zt": set(), "zb": set(), "dt": set(), "streak": {}}
    pos = index[trade_date]
    prev_day = dates[pos - 1] if pos > 0 else None
    zt: set[str] = set()
    zb: set[str] = set()
    dt: set[str] = set()
    streak: dict[str, int] = {}
    for symbol, values in series.items():
        by_day = {day: (close, high) for day, close, high, _ in values}
        current = by_day.get(trade_date)
        if not current:
            continue
        close, high = current
        prev_close = None
        if prev_day:
            previous = by_day.get(prev_day)
            if previous:
                prev_close = previous[0]
        if prev_close and prev_close > 0:
            limit_price = _limit_price_of(symbol, prev_close)
            lower = round(prev_close * (1 - _board_limit_pct(symbol)), 2)
            if _is_limit_up(symbol, close, prev_close):
                zt.add(symbol)
            elif high >= limit_price - 1e-6:
                zb.add(symbol)
            if close <= lower + 1e-6:
                dt.add(symbol)
        if symbol in zt:
            count = 1
            cursor = pos - 1
            while cursor >= 0:
                day = dates[cursor]
                daily = by_day.get(day)
                if not daily:
                    break
                day_close = daily[0]
                before = dates[cursor - 1] if cursor > 0 else None
                previous = by_day.get(before)[0] if before and by_day.get(before) else None
                if previous and _is_limit_up(symbol, day_close, previous):
                    count += 1
                    cursor -= 1
                else:
                    break
            streak[symbol] = count
    return {"zt": zt, "zb": zb, "dt": dt, "streak": streak}


def _avg_change(symbols: list[str], trade_date: str, dates: list[str], series) -> tuple[float | None, int]:
    if not symbols:
        return None, 0
    index = {day: pos for pos, day in enumerate(dates)}
    pos = index.get(trade_date)
    if pos is None or pos == 0:
        return None, 0
    prev_day = dates[pos - 1]
    changes = []
    limit_down = 0
    for symbol in symbols:
        by_day = {day: (close, high) for day, close, high, _ in series.get(symbol, [])}
        current = by_day.get(trade_date)
        previous = by_day.get(prev_day)
        if not current or not previous or previous[0] <= 0:
            continue
        pct = (current[0] / previous[0] - 1) * 100
        changes.append(pct)
        if pct <= -9.5:
            limit_down += 1
    if not changes:
        return None, limit_down
    return sum(changes) / len(changes), limit_down


def _promotion(prev_state: dict, today_state: dict) -> dict:
    prev_streak = prev_state.get("streak") or {}
    streak = today_state.get("streak") or {}
    buckets_prev: dict[int, int] = {}
    buckets_now: dict[int, int] = {}
    for value in prev_streak.values():
        buckets_prev[value] = buckets_prev.get(value, 0) + 1
    for value in streak.values():
        buckets_now[value] = buckets_now.get(value, 0) + 1
    def rate(now_level: int, prev_level: int | None = None) -> float | None:
        if prev_level is None:
            base = sum(count for level, count in buckets_prev.items() if level >= 1)
        else:
            base = buckets_prev.get(prev_level, 0)
        if not base:
            return None
        now = buckets_now.get(now_level, 0) if now_level < 9 else sum(
            count for level, count in buckets_now.items() if level >= 9
        )
        return round(now / base * 100, 1)
    return {
        "1->2": rate(2, 1),
        "2->3": rate(3, 2),
        "3->4": rate(4, 3),
        "first_board": buckets_now.get(1, 0),
        "two_board": buckets_now.get(2, 0),
        "three_plus": sum(count for level, count in buckets_now.items() if level >= 3),
    }


def _concept_zt_counts(trade_date: str, symbols: set[str]) -> dict[str, int]:
    from src.modules.screener import concepts as concept_index

    try:
        concept_map = concept_index.get_concept_map(trade_date) or {}
    except Exception:  # noqa: BLE001
        return {}
    counts: dict[str, int] = {}
    for symbol in symbols:
        for item in concept_map.get(symbol) or []:
            name = item.get("name") if isinstance(item, dict) else None
            if name:
                counts[name] = counts.get(name, 0) + 1
    return counts


def _leader_of(today_state: dict, series, trade_date: str) -> dict | None:
    streak = today_state.get("streak") or {}
    if not streak:
        return None
    top = max(streak.values())
    candidates = [symbol for symbol, level in streak.items() if level == top]
    if len(candidates) == 1:
        return {"symbol": candidates[0], "height": top}
    counts = _concept_zt_counts(trade_date, set(streak))
    best, best_score = candidates[0], -1
    for symbol in candidates:
        by_day = {day: close for day, close, high, _ in series.get(symbol, [])}
        name = ""
        try:
            from src.modules.screener import concepts as concept_index

            for item in concept_index.get_concept_map(trade_date).get(symbol) or []:
                name = (item or {}).get("name") or name
                if name:
                    break
        except Exception:  # noqa: BLE001
            pass
        score = counts.get(name, 0)
        if score > best_score:
            best, best_score = symbol, score
    return {"symbol": best, "height": top}


def _abnormal_room(prev_day: str, symbol: str) -> float | None:
    """昨日「距监管异动」剩余空间，用于判断断板是否由监管引发。"""
    try:
        from src.modules.screener.engine import abnormal_metrics

        return abnormal_metrics(prev_day, [symbol]).get(symbol, {}).get("abnormal_room")
    except Exception:  # noqa: BLE001
        return None


def _leader_transition(today: dict, previous: dict, prev_day: str | None) -> tuple[list[str], str | None, float | None]:
    streak = previous.get("streak") or {}
    top = max(streak.values(), default=0)
    front = [symbol for symbol, level in streak.items() if level == top]
    if not front or any(symbol in today["zt"] for symbol in front):
        return sorted(front), None, None
    symbol = front[0]
    return sorted(front), symbol, _abnormal_room(prev_day, symbol) if prev_day else None


def _snapshot_rows(trade_date: str) -> dict[str, dict]:
    """读指定交易日的快照，避免把其他日期的分时行情混入。"""
    try:
        from src.modules.screener import snapshot as snapshot_mod

        rows = snapshot_mod._load_from_db(trade_date)
    except Exception:  # noqa: BLE001
        return {}
    out: dict[str, dict] = {}
    for row in rows:
        symbol = str(row.get("symbol") or "")
        if symbol and row.get("market", "CN") == "CN":
            out[symbol] = row
    return out


def _intraday_state(trade_date: str, prev_day: str, series: dict, prev_state: dict) -> dict | None:
    """盘中（当日日K还没落库）时，用涨停池 + 实时快照构造当日状态。"""
    try:
        from src.modules.screener import limit_up_service

        pool_meta = limit_up_service.get_pool(trade_date)
        pool = pool_meta.get("items") or []
    except Exception:  # noqa: BLE001
        pool = []
    snaps = _snapshot_rows(trade_date)
    if not pool and not snaps:
        return None

    zt: set[str] = set()
    streak: dict[str, int] = {}
    for item in pool:
        symbol = str(item.get("symbol") or "")
        if not symbol:
            continue
        zt.add(symbol)
        streak[symbol] = int(item.get("limit_up_days") or 0) or 1

    zb: set[str] = set()
    dt: set[str] = set()
    for symbol, row in snaps.items():
        if symbol in zt:
            continue
        change = row.get("change_pct")
        high = row.get("high_price")
        previous = None
        for day, close, _high, _v in series.get(symbol, []):
            if day == prev_day:
                previous = close
                break
        if previous and previous > 0:
            limit_price = _limit_price_of(symbol, previous)
            if high is not None and float(high) >= limit_price - 1e-6:
                zb.add(symbol)
        if change is not None and float(change) <= -9.5:
            dt.add(symbol)
    return {"zt": zt, "zb": zb, "dt": dt, "streak": streak, "snaps": snaps}


def compute_sentiment(trade_date: str | None = None) -> dict:
    from src.modules.screener import snapshot

    latest_trade_day = snapshot.latest_trade_date().isoformat()
    if trade_date and str(trade_date) > latest_trade_day:
        # 周末/节假日/未来日期没有交易数据，不能当成盘中交易日生成快照
        trade_date = None
    if trade_date:
        key = trade_date
    else:
        cutoff = latest_trade_day
        with SessionLocal() as db:
            latest = db.scalar(text("""
                SELECT MAX(day) FROM (
                    SELECT MAX(trade_date) AS day FROM daily_bars WHERE trade_date <= :cutoff
                    UNION ALL SELECT MAX(trade_date) FROM screener_snapshots WHERE trade_date <= :cutoff AND market = 'CN'
                    UNION ALL SELECT MAX(trade_date) FROM limit_up_pool WHERE trade_date <= :cutoff
                )
            """), {"cutoff": cutoff})
        if not latest:
            return {"trade_date": cutoff, "available": False}
        key = str(latest)
    cached = _cache.get(key)
    if cached and time.time() - cached["_ts"] < 60:
        return {k: v for k, v in cached.items() if not k.startswith("_")}

    dates, series = _load_window(key, include_previous=True)
    if not dates:
        return {"trade_date": key, "available": False}

    intraday = key not in dates
    if intraday:
        prev_day = max(d for d in dates if d < key)
        prev = _day_states(prev_day, dates, series)
        today = _intraday_state(key, prev_day, series, prev)
        if today is None:
            return {"trade_date": key, "available": False}
    else:
        today = _day_states(key, dates, series)
        pos = dates.index(key)
        prev_day = dates[pos - 1] if pos > 0 else None
        prev = _day_states(prev_day, dates, series) if prev_day else {"zt": set(), "zb": set(), "dt": set(), "streak": {}}

    zt_n, zb_n, dt_n = len(today["zt"]), len(today["zb"]), len(today["dt"])
    zhaban_rate = round(zb_n / (zt_n + zb_n) * 100, 1) if (zt_n + zb_n) else 0.0
    if intraday:
        snaps = today.get("snaps") or {}
        def _snap_avg(symbols: list[str]) -> tuple[float | None, int]:
            values = []
            limit_down = 0
            for symbol in symbols:
                row = snaps.get(symbol)
                if not row or row.get("change_pct") is None:
                    continue
                pct = float(row["change_pct"])
                values.append(pct)
                if pct <= -9.5:
                    limit_down += 1
            if not values:
                return None, limit_down
            return sum(values) / len(values), limit_down

        premium, _ = _snap_avg(sorted(prev["zt"]))
        broken = sorted(prev["zt"] - today["zt"])
        broken_avg, broken_ld = _snap_avg(broken)
    else:
        premium, _ = _avg_change(sorted(prev["zt"]), key, dates, series)
        broken = sorted(prev["zt"] - today["zt"])
        broken_avg, broken_ld = _avg_change(broken, key, dates, series)
    promotion = _promotion(prev, today)

    leader = _leader_of(today, series, key)
    leader_info: dict = {"symbol": None, "name": "", "height": 0, "status": "unknown", "reason": ""}
    old_front, broken_leader, room = _leader_transition(today, prev, prev_day)
    if broken_leader:
        leader_info.update({
            "symbol": broken_leader, "height": prev["streak"][broken_leader], "status": "broken",
            "reason": "abnormal" if room is not None and room <= ABNORMAL_ROOM else "emotion",
            "abnormal_room": room,
        })
    elif leader:
        leader_info.update({"symbol": leader["symbol"], "height": leader["height"], "status": "limit_up"})
    name = ""
    try:
        db = SessionLocal()
        try:
            row = db.execute(
                text("SELECT name FROM screener_snapshots WHERE symbol = :s ORDER BY trade_date DESC LIMIT 1"),
                {"s": leader_info.get("symbol") or ""},
            ).fetchone()
            name = str(row[0]) if row and row[0] else ""
        finally:
            db.close()
    except Exception:  # noqa: BLE001
        name = ""
    leader_info["name"] = name

    relay = {"concept": "", "today_zt": 0, "prev_zt": 0, "new_two_board": promotion.get("two_board") or 0}
    if leader_info.get("symbol"):
        try:
            from src.modules.screener import concepts as concept_index

            concept_map = concept_index.get_concept_map(key) or {}
            names = [item.get("name") for item in (concept_map.get(leader_info["symbol"]) or []) if isinstance(item, dict)]
            concept = next((item for item in names if item), "")
            if concept:
                prev_concepts = _concept_zt_counts(key, prev["zt"])
                now_concepts = _concept_zt_counts(key, today["zt"])
                relay = {
                    "concept": concept,
                    "today_zt": now_concepts.get(concept, 0),
                    "prev_zt": prev_concepts.get(concept, 0),
                    "new_two_board": promotion.get("two_board") or 0,
                }
        except Exception:  # noqa: BLE001
            pass

    score_value, stage, verdict = _score_and_stage(
        zt_count=zt_n,
        max_height=(leader or {}).get("height", 0),
        zhaban_rate=zhaban_rate,
        premium=premium,
        promotion=promotion,
        leader_status=leader_info["status"],
        leader_reason=leader_info.get("reason") or "",
        broken_avg=broken_avg,
        dt_count=dt_n,
    )

    reasons: list[str] = []
    if premium is not None:
        reasons.append(f"昨日涨停今日溢价 {premium:+.2f}%")
    if promotion.get("2->3") is not None:
        reasons.append(f"2→3 晋级率 {promotion['2->3']}%")
    if promotion.get("1->2") is not None:
        reasons.append(f"1→2 晋级率 {promotion['1->2']}%")
    reasons.append(f"炸板率 {zhaban_rate}%")
    if broken_avg is not None:
        reasons.append(f"断板 {len(broken)} 只，均跌 {broken_avg:+.2f}%")
    if relay.get("concept"):
        delta = relay["today_zt"] - relay["prev_zt"]
        reasons.append(f"{relay['concept']} 涨停 {relay['today_zt']} 家（昨日 {relay['prev_zt']}，{delta:+d}）")
    if leader_info.get("reason") == "abnormal":
        reasons.append(f"龙一昨日距异动 {leader_info.get('abnormal_room'):.1f}%")

    result = {
        "trade_date": key,
        "available": True,
        "zt_count": zt_n,
        "zb_count": zb_n,
        "dt_count": dt_n,
        "max_height": (leader or {}).get("height", 0),
        "zhaban_rate": zhaban_rate,
        "prev_zt_premium": None if premium is None else round(premium, 2),
        "promotion": promotion,
        "broken": {
            "count": len(broken),
            "avg_pct": None if broken_avg is None else round(broken_avg, 2),
            "limit_down": broken_ld,
        },
        "leader": leader_info,
        "previous_front": [{"symbol": code, "continued": code in today["zt"]} for code in old_front],
        "today_front": sorted(code for code, height in today["streak"].items() if height == (leader or {}).get("height")),
        "relay": relay,
        "score": score_value,
        "stage": stage,
        "verdict": verdict,
        "breakdown": _score_breakdown(
            zt_count=zt_n,
            max_height=(leader or {}).get("height", 0),
            zhaban_rate=zhaban_rate,
            premium=premium,
            promotion=promotion,
            dt_count=dt_n,
        ),
        "board_env": _board_environment(
            zt_count=zt_n,
            zhaban_rate=zhaban_rate,
            broken_count=len(broken),
            promotion=promotion,
        ),
        "reasons": reasons,
    }
    result["_intraday"] = intraday
    result["_ts"] = time.time()
    _cache[key] = result
    payload = {k: v for k, v in result.items() if not k.startswith("_")}
    if payload.get("available"):
        _store_snapshot(payload)
    return payload


def _store_snapshot(payload: dict) -> None:
    """把当日情绪快照落库；页面之后直接读库，不再每次现算。"""
    try:
        from src.platform.persistence.database import SessionLocal
        from src.platform.persistence.models import BoardSentimentSnapshot

        day = str(payload.get("trade_date") or "")
        if not day:
            return
        with SessionLocal() as db:
            row = (
                db.query(BoardSentimentSnapshot)
                .filter(BoardSentimentSnapshot.trade_date == day)
                .one_or_none()
            )
            if row is None:
                row = BoardSentimentSnapshot(trade_date=day)
                db.add(row)
            row.score = payload.get("score")
            row.stage = str(payload.get("stage") or "")
            row.verdict = str(payload.get("verdict") or "")
            row.payload = {k: v for k, v in payload.items() if not k.startswith("_")}
            db.commit()
    except Exception:  # noqa: BLE001
        logger.exception("[情绪] 快照落库失败")


def _store_points(points: list[dict]) -> None:
    """历史点只补缺，不覆盖已有（避免用精简字段冲掉完整快照）。"""
    try:
        from src.platform.persistence.database import SessionLocal
        from src.platform.persistence.models import BoardSentimentSnapshot

        if not points:
            return
        with SessionLocal() as db:
            days = {str(row[0]) for row in db.query(BoardSentimentSnapshot.trade_date).all()}
            added = 0
            for point in points:
                day = str(point.get("trade_date") or "")
                if not day or day in days:
                    continue
                db.add(
                    BoardSentimentSnapshot(
                        trade_date=day,
                        score=point.get("score"),
                        stage=str(point.get("stage") or ""),
                        verdict="",
                        payload=point,
                    )
                )
                added += 1
            if added:
                db.commit()
    except Exception:  # noqa: BLE001
        logger.exception("[情绪] 历史点落库失败")


def stored_snapshot(day: str | None = None) -> dict | None:
    """读最近一条落库快照（不传 day 取最新）。"""
    try:
        from src.platform.persistence.database import SessionLocal
        from src.platform.persistence.models import BoardSentimentSnapshot

        with SessionLocal() as db:
            query = db.query(BoardSentimentSnapshot)
            if day:
                query = query.filter(BoardSentimentSnapshot.trade_date == str(day))
            row = query.order_by(BoardSentimentSnapshot.trade_date.desc()).first()
            if row is None:
                return None
            payload = dict(row.payload or {})
            payload.setdefault("trade_date", row.trade_date)
            payload.setdefault("score", row.score)
            payload.setdefault("stage", row.stage)
            payload.setdefault("verdict", row.verdict)
            payload["available"] = True
            return payload
    except Exception:  # noqa: BLE001
        logger.exception("[情绪] 快照读取失败")
        return None


def stored_points(days: int, end: str | None = None) -> list[dict]:
    """按天读已落库的历史点，升序返回。"""
    try:
        from src.platform.persistence.database import SessionLocal
        from src.platform.persistence.models import BoardSentimentSnapshot

        with SessionLocal() as db:
            query = db.query(BoardSentimentSnapshot)
            if end:
                query = query.filter(BoardSentimentSnapshot.trade_date <= str(end))
            rows = query.order_by(BoardSentimentSnapshot.trade_date.desc()).limit(max(1, int(days))).all()
        out = []
        for row in reversed(rows):
            payload = dict(row.payload or {})
            payload.setdefault("trade_date", row.trade_date)
            payload.setdefault("score", row.score)
            payload.setdefault("stage", row.stage)
            out.append(payload)
        return out
    except Exception:  # noqa: BLE001
        logger.exception("[情绪] 历史快照读取失败")
        return []


SENTIMENT_JOB_ID = "board_sentiment_precompute"


def register_sentiment_jobs(scheduler) -> None:
    """收盘后把当日情绪与近 20 日历史算好落库，页面打开直接读库。"""
    from apscheduler.triggers.cron import CronTrigger

    def _job() -> None:
        try:
            compute_sentiment(None)
            history(20, None)
        except Exception:  # noqa: BLE001
            logger.exception("[情绪] 定时预计算失败")

    if scheduler.get_job(SENTIMENT_JOB_ID):
        scheduler.remove_job(SENTIMENT_JOB_ID)
    scheduler.add_job(
        _job,
        trigger=CronTrigger(day_of_week="mon-fri", hour=15, minute=40, timezone="Asia/Shanghai"),
        id=SENTIMENT_JOB_ID,
        replace_existing=True,
        misfire_grace_time=3600,
    )
    logger.info("[情绪] 收盘预计算任务已注册 15:40")


def _relay_strong(premium, promotion, zhaban_rate) -> bool:
    return bool(
        (premium is not None and premium >= PREMIUM_STRONG)
        and ((promotion.get("2->3") or 0) >= RELAY_PROMOTION_MIN or (promotion.get("1->2") or 0) >= RELAY_PROMOTION_MIN)
        and zhaban_rate < ABNORMAL_ROOM * 7
    )


def _fade_signal(premium, zhaban_rate, broken_avg) -> bool:
    return bool(
        (premium is not None and premium < -1)
        and zhaban_rate > ZHABAN_COLD
        and (broken_avg is not None and broken_avg < BROKEN_HARD)
    )


def _board_environment(*, zt_count: int, zhaban_rate: float, broken_count: int, promotion: dict) -> dict:
    """把现有情绪指标派生为「打板环境」结论，不新增评分。"""
    promo_1_2 = promotion.get("1->2")
    if zhaban_rate < 30 and broken_count < 20 and promo_1_2 is not None and promo_1_2 > 30:
        level, label, hint = "normal", "可追", "炸板率与断板都低，晋级率健康，可按规则打板"
    elif zhaban_rate > 40 or broken_count > 30 or (promo_1_2 is not None and promo_1_2 < 25):
        level, label, hint = "avoid", "空仓/观察", "炸板率高或断板多，放弃追高，只记录最强票"
    else:
        level, label, hint = "strong_only", "只做最强", "环境一般，只打最早封板、板块最强的 1 只"
    return {
        "level": level,
        "label": label,
        "hint": hint,
        "zhaban_rate": zhaban_rate,
        "broken_count": broken_count,
        "promotion_1_to_2": promo_1_2,
        "detail": f"炸板率 {zhaban_rate:.1f}%、断板 {broken_count} 只、1→2 {promo_1_2 if promo_1_2 is not None else '--'}%",
    }


def _score_and_stage(
    *, zt_count, max_height, zhaban_rate, premium, promotion,
    leader_status, leader_reason, broken_avg, dt_count=0,
) -> tuple[int, str, str]:
    relay_strong = _relay_strong(premium, promotion, zhaban_rate)
    stage = "震荡"
    verdict = ""
    if leader_status == "limit_up":
        promo_1_2 = promotion.get("1->2")
        # 发酵必须同时满足：涨停量、高度、炸板率、溢价、晋级率全部健康；
        # 否则「涨停数+高度」达标但情绪转弱的假发酵会误导决策
        if zt_count >= 80 and max_height >= 6 and zhaban_rate < 30 and (premium is not None and premium > 2):
            stage, verdict = "高潮", "高度与涨停数同步走高，注意次日不接力"
        elif (
            zt_count >= 50
            and max_height >= 4
            and zhaban_rate < 32
            and (premium is None or premium >= 0)
            and (promo_1_2 is None or promo_1_2 >= 20)
        ):
            stage, verdict = "发酵", "涨停、高度、炸板率、晋级率全面健康，主线明确"
        elif max_height <= 2 and zt_count < 40:
            stage, verdict = "冰点", "高度被压到 2 板以内，等待修复"
        elif zhaban_rate > 35 or (promo_1_2 is not None and promo_1_2 < 15):
            stage, verdict = "分歧", "涨停面尚可但炸板率高、晋级率低，情绪实质转弱"
        else:
            stage, verdict = "修复", "赚钱效应回暖，可轻仓试错"
    else:
        if leader_reason == "abnormal" and relay_strong:
            stage, verdict = "分歧", "强分歧：龙一异动停板，小弟接力仍在"
        elif leader_reason == "abnormal":
            stage, verdict = "退潮初期", "龙一异动停板，但接力已明显转弱"
        elif relay_strong:
            stage, verdict = "高低切换", "龙一情绪断板，资金转向低位"
        else:
            stage, verdict = "退潮", "龙一断板且接力转弱，降低仓位"
    if _fade_signal(premium, zhaban_rate, broken_avg):
        stage = "退潮"
        verdict = "退潮确认：溢价为负、炸板率高、断板股杀跌"

    score = 50.0
    if premium is not None:
        score += max(-20, min(20, premium * 4))
    if promotion.get("2->3") is not None:
        score += (promotion["2->3"] - 45) * 0.4
    if promotion.get("1->2") is not None:
        score += (promotion["1->2"] - 35) * 0.25
    score -= max(0, zhaban_rate - 25) * 0.6
    score += min(10, zt_count / 10)
    score += min(8, (max_height or 0) * 1.2)
    dt_penalty = min(12.0, max(0, dt_count) * 0.6)
    if dt_count >= 20:
        dt_penalty += 4.0
    score -= dt_penalty
    if dt_count >= 20 and zt_count < 40:
        stage = "退潮"
        verdict = "跌停明显放大、亏钱效应扩散，降低仓位"
    elif dt_count >= 10 and dt_count * 2 >= zt_count and stage in ("高潮", "发酵", "修复"):
        stage = "分歧"
        verdict = "跌停家数与涨停数接近，情绪实质转弱，注意分歧"
    return max(0, min(100, round(score))), stage, verdict


def _score_breakdown(*, zt_count, max_height, zhaban_rate, premium, promotion, dt_count=0) -> list[dict]:
    """把温度分拆成可解释的加减项（与 _score_and_stage 的权重一一对应）。"""
    parts: list[dict] = [{"label": "基础分", "value": 50.0, "detail": "所有市场从 50 分起算"}]
    score = 50.0
    if premium is not None:
        delta = max(-20, min(20, premium * 4))
        score += delta
        parts.append({"label": "昨日涨停溢价", "value": round(delta, 1), "detail": f"{premium:+.2f}% × 4（上限 ±20）"})
    if promotion.get("2->3") is not None:
        delta = (promotion["2->3"] - 45) * 0.4
        score += delta
        parts.append({"label": "2→3 晋级率", "value": round(delta, 1), "detail": f"{promotion['2->3']}% − 45%，× 0.4"})
    if promotion.get("1->2") is not None:
        delta = (promotion["1->2"] - 35) * 0.25
        score += delta
        parts.append({"label": "1→2 晋级率", "value": round(delta, 1), "detail": f"{promotion['1->2']}% − 35%，× 0.25"})
    delta = -max(0, zhaban_rate - 25) * 0.6
    score += delta
    parts.append({"label": "炸板率", "value": round(delta, 1), "detail": f"{zhaban_rate}% 超过 25% 部分 × 0.6 扣分"})
    delta = min(10, zt_count / 10)
    score += delta
    parts.append({"label": "涨停家数", "value": round(delta, 1), "detail": f"{zt_count} 家 ÷ 10（上限 10）"})
    delta = min(8, (max_height or 0) * 1.2)
    score += delta
    parts.append({"label": "最高连板", "value": round(delta, 1), "detail": f"{max_height} 板 × 1.2（上限 8）"})
    dt_delta = -min(12.0, max(0, dt_count) * 0.6)
    detail = f"{dt_count} 家，每 1 家 −0.6（上限 −12）"
    if dt_count >= 20:
        dt_delta -= 4.0
        detail += "；≥20 家再 −4"
    score += dt_delta
    parts.append({"label": "跌停家数", "value": round(dt_delta, 1), "detail": detail})
    parts.append({"label": "合计", "value": round(max(0, min(100, score)), 1), "detail": "最终温度（0–100）"})
    return parts


def _metrics_for(trade_date: str, dates: list, series: dict, prev_state: dict, today: dict) -> dict:
    zt_n, zb_n, dt_n = len(today["zt"]), len(today["zb"]), len(today["dt"])
    zhaban_rate = round(zb_n / (zt_n + zb_n) * 100, 1) if (zt_n + zb_n) else 0.0
    premium, _ = _avg_change(sorted(prev_state["zt"]), trade_date, dates, series)
    broken = sorted(prev_state["zt"] - today["zt"])
    broken_avg, _broken_ld = _avg_change(broken, trade_date, dates, series)
    promotion = _promotion(prev_state, today)
    streak = today["streak"] or {}
    max_height = max(streak.values()) if streak else 0
    return {
        "trade_date": trade_date,
        "zt_count": zt_n,
        "zb_count": zb_n,
        "dt_count": dt_n,
        "max_height": max_height,
        "zhaban_rate": zhaban_rate,
        "prev_zt_premium": premium,
        "promotion": promotion,
        "broken": {
            "count": len(broken),
            "avg_pct": broken_avg,
        },
    }


def history(days: int = 20, end_date: str | None = None) -> dict:
    """最近 N 个交易日的情绪序列（用于判断趋势，比单日更可靠）。

    ``end_date`` 可传当日（盘中）：此时末尾会追加一个实时点。
    """
    days = max(5, min(60, int(days)))
    db = SessionLocal()
    try:
        row = db.execute(text("SELECT MAX(trade_date) FROM daily_bars")).fetchone()
        bar_end = str(row[0]) if row and row[0] else str(date.today())
    finally:
        db.close()
    end = (end_date or bar_end).strip() or bar_end
    cache_key = f"history:{end}:{days}"
    cached = _cache.get(cache_key)
    if cached and time.time() - cached["_ts"] < 60:
        return {k: v for k, v in cached.items() if not k.startswith("_")}

    dates, series = _load_window(end, days + WINDOW_DAYS + 1, include_previous=True)
    if not dates:
        return {"trade_date": end, "days": days, "points": []}
    span = dates[-days:]
    prev_day = dates[-days - 1] if len(dates) > days else None
    prev_state = _day_states(prev_day, dates, series)
    points = []
    for day in span:
        today = _day_states(day, dates, series)
        metrics = _metrics_for(day, dates, series, prev_state, today)
        _, broken_leader, room = _leader_transition(today, prev_state, prev_day)
        score, stage, _verdict = _score_and_stage(
            zt_count=metrics["zt_count"],
            max_height=metrics["max_height"],
            zhaban_rate=metrics["zhaban_rate"],
            premium=metrics["prev_zt_premium"],
            promotion=metrics["promotion"],
            leader_status="broken" if broken_leader else "limit_up" if metrics["max_height"] else "unknown",
            leader_reason="abnormal" if room is not None and room <= ABNORMAL_ROOM else "",
            broken_avg=metrics["broken"]["avg_pct"],
            dt_count=metrics["dt_count"],
        )
        points.append({
            "trade_date": day,
            "score": score,
            "stage": stage,
            "zt_count": metrics["zt_count"],
            "dt_count": metrics["dt_count"],
            "max_height": metrics["max_height"],
            "zhaban_rate": metrics["zhaban_rate"],
            "premium": None if metrics["prev_zt_premium"] is None else round(metrics["prev_zt_premium"], 2),
            "broken_count": metrics["broken"]["count"],
            "promotion_1_2": metrics["promotion"].get("1->2"),
            "promotion_2_3": metrics["promotion"].get("2->3"),
        })
        prev_day, prev_state = day, today
    from src.modules.screener import snapshot

    if end > bar_end and end == snapshot.latest_trade_date().isoformat():
        try:
            live = compute_sentiment(end)
        except Exception:  # noqa: BLE001
            live = None
        if live and live.get("available"):
            points = points[-(days - 1):] + [
                {
                    "trade_date": end,
                    "score": live.get("score"),
                    "stage": live.get("stage"),
                    "zt_count": live.get("zt_count"),
                    "dt_count": live.get("dt_count"),
                    "max_height": live.get("max_height"),
                    "zhaban_rate": live.get("zhaban_rate"),
                    "premium": live.get("prev_zt_premium"),
                    "broken_count": (live.get("broken") or {}).get("count"),
                    "promotion_1_2": (live.get("promotion") or {}).get("1->2"),
                    "promotion_2_3": (live.get("promotion") or {}).get("2->3"),
                }
            ]
    result = {"trade_date": end, "days": days, "points": points}
    _cache[cache_key] = {**result, "_ts": time.time()}
    _store_points(points)
    return result
