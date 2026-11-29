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
from datetime import date

from sqlalchemy import bindparam, text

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


def _load_window(trade_date: str, days: int = WINDOW_DAYS + 2) -> tuple[list[str], dict[str, list[tuple[str, float, float, float]]]]:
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
        if trade_date not in dates:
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


def _day_states(trade_date: str, dates: list[str], series: dict[str, list[tuple[str, float, float, float]]]) -> dict:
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
        concept_index.ensure_concept_index(trade_date)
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


def _abnormal_room(prev_state: dict) -> dict[str, float]:
    """昨日「距监管异动」剩余空间，用于判断断板是否由监管引发。"""
    try:
        from src.modules.screener.engine import abnormal_metrics

        return {
            symbol: info.get("abnormal_room") or 0.0
            for symbol, info in (abnormal_metrics(prev_date_holder["date"], list(prev_state["zt"])) or {}).items()
        }
    except Exception:  # noqa: BLE001
        return {}


prev_date_holder: dict[str, str] = {}


def compute_sentiment(trade_date: str | None = None) -> dict:
    if trade_date:
        key = trade_date
    else:
        db = SessionLocal()
        try:
            row = db.execute(text("SELECT MAX(trade_date) FROM daily_bars")).fetchone()
            key = str(row[0]) if row and row[0] else str(date.today())
        finally:
            db.close()
    if key in _cache:
        return _cache[key]

    dates, series = _load_window(key)
    if not dates or key not in dates:
        return {"trade_date": key, "available": False}

    today = _day_states(key, dates, series)
    pos = dates.index(key)
    prev_day = dates[pos - 1] if pos > 0 else None
    prev = _day_states(prev_day, dates, series) if prev_day else {"zt": set(), "zb": set(), "dt": set(), "streak": {}}

    zt_n, zb_n, dt_n = len(today["zt"]), len(today["zb"]), len(today["dt"])
    zhaban_rate = round(zb_n / (zt_n + zb_n) * 100, 1) if (zt_n + zb_n) else 0.0
    premium, _ = _avg_change(sorted(prev["zt"]), key, dates, series)
    broken = sorted(prev["zt"] - today["zt"])
    broken_avg, broken_ld = _avg_change(broken, key, dates, series)
    promotion = _promotion(prev, today)

    leader = _leader_of(today, series, key)
    leader_info: dict = {"symbol": None, "name": "", "height": 0, "status": "unknown", "reason": ""}
    prev_limit_symbols = set(prev["zt"])
    if leader:
        leader_info.update({"symbol": leader["symbol"], "height": leader["height"], "status": "limit_up"})
    else:
        # 龙一断板：取昨日最高板
        prev_streak = prev["streak"] or {}
        if prev_streak:
            top = max(prev_streak.values())
            symbol = next((s for s, level in prev_streak.items() if level == top), None)
            if symbol:
                prev_date_holder["date"] = prev_day or key
                rooms = _abnormal_room(prev)
                room = rooms.get(symbol)
                reason = "abnormal" if room is not None and room <= ABNORMAL_ROOM else "emotion"
                leader_info.update({
                    "symbol": symbol,
                    "height": top,
                    "status": "broken",
                    "reason": reason,
                    "abnormal_room": room,
                })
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

            concept_index.ensure_concept_index(key)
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

    relay_strong = _relay_strong(premium, promotion, zhaban_rate)
    fade = _fade_signal(premium, zhaban_rate, broken_avg)
    score_value, stage, verdict = _score_and_stage(
        zt_count=zt_n,
        max_height=leader_info.get("height") or 0,
        zhaban_rate=zhaban_rate,
        premium=premium,
        promotion=promotion,
        leader_status=leader_info["status"],
        leader_reason=leader_info.get("reason") or "",
        relay_strong=relay_strong,
        fade=bool(fade),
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

    score = 50.0
    if premium is not None:
        score += max(-20, min(20, premium * 4))
    if promotion.get("2->3") is not None:
        score += (promotion["2->3"] - 45) * 0.4
    if promotion.get("1->2") is not None:
        score += (promotion["1->2"] - 35) * 0.25
    score -= max(0, zhaban_rate - 25) * 0.6
    score += min(10, zt_n / 10)
    score += min(8, leader_info.get("height", 0) * 1.2)
    score = max(0, min(100, round(score)))

    result = {
        "trade_date": key,
        "available": True,
        "zt_count": zt_n,
        "zb_count": zb_n,
        "dt_count": dt_n,
        "max_height": leader_info.get("height") or 0,
        "zhaban_rate": zhaban_rate,
        "prev_zt_premium": None if premium is None else round(premium, 2),
        "promotion": promotion,
        "broken": {
            "count": len(broken),
            "avg_pct": None if broken_avg is None else round(broken_avg, 2),
            "limit_down": broken_ld,
        },
        "leader": leader_info,
        "relay": relay,
        "score": score_value,
        "stage": stage,
        "verdict": verdict,
        "reasons": reasons,
    }
    _cache[key] = result
    return result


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


def _score_and_stage(
    *, zt_count, max_height, zhaban_rate, premium, promotion,
    leader_status, leader_reason, relay_strong, fade,
) -> tuple[int, str, str]:
    stage = "震荡"
    verdict = ""
    if leader_status == "limit_up":
        if zt_count >= 80 and max_height >= 6:
            stage, verdict = "高潮", "高度与涨停数同步走高，注意次日不接力"
        elif zt_count >= 50 and max_height >= 4:
            stage, verdict = "发酵", "主线明确，梯队完整"
        elif max_height <= 2 and zt_count < 40:
            stage, verdict = "冰点", "高度被压到 2 板以内，等待修复"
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
    if fade:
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
    return max(0, min(100, round(score))), stage, verdict


def _metrics_for(trade_date: str, dates: list, series: dict, prev_state: dict) -> dict:
    today = _day_states(trade_date, dates, series)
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
        "prev_zt_premium": None if premium is None else round(premium, 2),
        "promotion": promotion,
        "broken": {
            "count": len(broken),
            "avg_pct": None if broken_avg is None else round(broken_avg, 2),
        },
    }


def history(days: int = 20) -> dict:
    """最近 N 个交易日的情绪序列（用于判断趋势，比单日更可靠）。"""
    days = max(5, min(60, int(days)))
    db = SessionLocal()
    try:
        row = db.execute(text("SELECT MAX(trade_date) FROM daily_bars")).fetchone()
        end = str(row[0]) if row and row[0] else str(date.today())
    finally:
        db.close()
    cache_key = f"history:{end}:{days}"
    if cache_key in _cache:
        return _cache[cache_key]

    dates, series = _load_window(end, days + 3)
    if not dates:
        return {"trade_date": end, "points": []}
    pos = dates.index(end)
    span = dates[max(0, pos - days - 1): pos + 1]
    points = []
    prev_state = {"zt": set(), "zb": set(), "dt": set(), "streak": {}}
    for day in span:
        metrics = _metrics_for(day, dates, series, prev_state)
        score, stage, _verdict = _score_and_stage(
            zt_count=metrics["zt_count"],
            max_height=metrics["max_height"],
            zhaban_rate=metrics["zhaban_rate"],
            premium=metrics["prev_zt_premium"],
            promotion=metrics["promotion"],
            leader_status="limit_up" if metrics["max_height"] else "unknown",
            leader_reason="",
            relay_strong=False,
            fade=False,
        )
        points.append({
            "trade_date": day,
            "score": score,
            "stage": stage,
            "zt_count": metrics["zt_count"],
            "dt_count": metrics["dt_count"],
            "max_height": metrics["max_height"],
            "zhaban_rate": metrics["zhaban_rate"],
            "premium": metrics["prev_zt_premium"],
            "broken_count": metrics["broken"]["count"],
            "promotion_1_2": metrics["promotion"].get("1->2"),
            "promotion_2_3": metrics["promotion"].get("2->3"),
        })
        prev_state = _day_states(day, dates, series)
    result = {"trade_date": end, "days": days, "points": points[-days:]}
    _cache[cache_key] = result
    return result
