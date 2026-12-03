"""连板打分的历史回测：分层统计次日连板率，用于校准权重。

历史数据只有日K可算的 5 个因子（量比/联动/身位/异动/高位），
封单/首封时间/开板次数/换手缺失计 0 分并归一化，保证与实盘
可比。输出各分数段的样本数、次日连板数、连板率，以及全样本基线。
"""

from __future__ import annotations

import logging

from sqlalchemy import text

from src.platform.persistence.database import SessionLocal

logger = logging.getLogger(__name__)

_cache: dict = {}


def _trading_days(end: str, days: int) -> list[str]:
    db = SessionLocal()
    try:
        rows = db.execute(
            text(
                "SELECT DISTINCT trade_date FROM daily_bars WHERE trade_date <= :end "
                "ORDER BY trade_date DESC LIMIT :n"
            ),
            {"end": end, "n": days + 2},
        ).fetchall()
        return [str(row[0]) for row in rows][::-1]
    finally:
        db.close()


def _precompute(dates: list[str], series: dict) -> tuple[dict[str, set[str]], dict[str, dict[str, int]]]:
    """一次遍历：每个交易日的涨停集合与连板数。

    ``_day_states`` 对每只股票回扫连板，120 天 × 每天 2 次调用 =
    上万次全市场回扫；这里改成每只股票沿时间轴扫一遍，总复杂度
    O(总K线行数)。
    """
    from src.modules.screener.engine import _is_limit_up

    zt_by_day: dict[str, set[str]] = {day: set() for day in dates}
    streak_by_day: dict[str, dict[str, int]] = {day: {} for day in dates}
    for symbol, values in series.items():
        by_day = {day: close for day, close, _high, _v in values}
        prev_close: float | None = None
        streak = 0
        for day in dates:
            close = by_day.get(day)
            if close is None:
                continue
            if prev_close is not None and _is_limit_up(symbol, close, prev_close):
                streak += 1
                zt_by_day[day].add(symbol)
                streak_by_day[day][symbol] = streak
            else:
                streak = 0
            prev_close = close
    return zt_by_day, streak_by_day


def _day_pool(trade_date: str, streak_by_day: dict[str, dict[str, int]]) -> list[dict]:
    """从预计算表取当日涨停池。"""
    out = []
    for symbol, level in (streak_by_day.get(trade_date) or {}).items():
        if level >= 1:
            out.append({"symbol": symbol, "limit_up_days": level})
    return out


def _symbol_names(symbols: set[str]) -> dict[str, str]:
    db = SessionLocal()
    try:
        rows = db.execute(
            text("SELECT symbol, name FROM screener_snapshots ORDER BY trade_date DESC")
        ).fetchall()
        out = {}
        for symbol, name in rows:
            if str(symbol) in symbols and str(symbol) not in out:
                out[str(symbol)] = str(name or "")
        return out
    finally:
        db.close()


def run_backtest(days: int = 250, *, min_samples: int = 5) -> dict:
    """回测主入口。"""
    from src.modules.screener import limitup_score
    from src.modules.screener import sentiment

    days = max(10, min(500, int(days)))
    if days in _cache:
        return _cache[days]

    db = SessionLocal()
    try:
        row = db.execute(text("SELECT MAX(trade_date) FROM daily_bars")).fetchone()
        end = str(row[0]) if row and row[0] else ""
    finally:
        db.close()
    dates = _trading_days(end, days)
    all_dates, series = sentiment._load_window(end, days + 4)
    if not dates or not all_dates:
        return {"available": False}

    zt_sets, streak_by_day = _precompute(all_dates, series)
    zt_sets = {day: zt_sets.get(day) or set() for day in dates}

    buckets = [(0, 45, "<45"), (45, 55, "45-55"), (55, 65, "55-65"), (65, 75, "65-75"), (75, 101, "≥75")]
    stats = {label: {"samples": 0, "wins": 0} for _, _, label in buckets}
    total_samples = 0
    total_wins = 0
    daily_rows: list[dict] = []

    for index, day in enumerate(dates[:-1]):
        next_day = dates[index + 1]
        pool = _day_pool(day, streak_by_day)
        if not pool:
            continue
        names = _symbol_names({str(item["symbol"]) for item in pool})
        for item in pool:
            item["name"] = names.get(str(item["symbol"]), "")
        try:
            scores = limitup_score.score_pool(day, pool, backtest=True)
        except Exception:  # noqa: BLE001
            continue
        next_zt = zt_sets.get(next_day) or set()
        for item in pool:
            symbol = str(item["symbol"])
            entry = scores.get(symbol)
            if not entry:
                continue
            score = limitup_score.normalize_score(entry)
            if score is None:
                continue
            win = 1 if symbol in next_zt else 0
            total_samples += 1
            total_wins += win
            for low, high, label in buckets:
                if low <= score < high:
                    stats[label]["samples"] += 1
                    stats[label]["wins"] += win
                    break
            daily_rows.append(
                {
                    "trade_date": day,
                    "symbol": symbol,
                    "name": item.get("name") or "",
                    "limit_up_days": int(item.get("limit_up_days") or 0),
                    "score": score,
                    "next_limit_up": bool(win),
                }
            )

    baseline = round(total_wins / total_samples * 100, 2) if total_samples else 0.0
    layers = []
    for _low, _high, label in buckets:
        entry = stats[label]
        if entry["samples"] < min_samples:
            continue
        rate = entry["wins"] / entry["samples"] * 100
        layers.append(
            {
                "label": label,
                "samples": entry["samples"],
                "wins": entry["wins"],
                "rate": round(rate, 2),
                "lift": round(rate - baseline, 2),
            }
        )

    # 按板位分层：首板/2板/3板/4+板 的晋级率基线差异巨大（混杂变量），
    # 必须分板位统计，否则「高位惩罚」会把高位票打进低分桶，反而显得低分连板率高。
    level_groups: dict[int, dict] = {}
    for row in daily_rows:
        level = int(row.get("limit_up_days") or 0)
        group = level_groups.setdefault(level, {"samples": 0, "wins": 0, "buckets": {label: {"samples": 0, "wins": 0} for _, _, label in buckets}})
        group["samples"] += 1
        group["wins"] += int(row["next_limit_up"])
        score = int(row["score"])
        for low, high, label in buckets:
            if low <= score < high:
                group["buckets"][label]["samples"] += 1
                group["buckets"][label]["wins"] += int(row["next_limit_up"])
                break
    level_layers = []
    for level in sorted(level_groups):
        group = level_groups[level]
        base = group["wins"] / group["samples"] * 100 if group["samples"] else 0.0
        buckets_out = []
        for _low, _high, label in buckets:
            entry = group["buckets"][label]
            if entry["samples"] < max(3, min_samples // 2):
                continue
            rate = entry["wins"] / entry["samples"] * 100
            buckets_out.append(
                {
                    "label": label,
                    "samples": entry["samples"],
                    "wins": entry["wins"],
                    "rate": round(rate, 2),
                    "lift": round(rate - base, 2),
                }
            )
        level_layers.append(
            {
                "level": level,
                "level_label": "首板" if level == 1 else f"{level} 板",
                "samples": group["samples"],
                "baseline_rate": round(base, 2),
                "buckets": buckets_out,
            }
        )

    result = {
        "trade_date": end,
        "days": len(dates) - 1,
        "baseline": baseline,
        "total_samples": total_samples,
        "layers": layers,
        "level_layers": level_layers,
        "factors_available": sorted(limitup_score.BACKTEST_FACTORS),
        "note": "历史仅 5/9 因子可算（量比/联动/身位/异动/位置），缺失因子计 0 分并归一化；晋级率需分板位看",
        "samples": daily_rows,
    }
    _cache[days] = result
    return result
