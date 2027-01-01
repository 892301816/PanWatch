"""超短分时承接强弱评分。

用当日 1 分钟 K（缺失时回退到分时点）计算一个 0–100 的可解释分数：
- 价格相对分时均价的位置（权重 22）
- 近 15 分钟价格方向（18）
- 距日内高点的回撤（18）
- 近 20 分钟量价方向 / 下跌量占比（24）
- 开盘价和近 20 分钟低点是否守住（18）

评分只做规则化的承接强弱提示，不预测涨跌、不构成投资建议、不自动交易。
"""

from __future__ import annotations

import logging
import math
import re
import threading
import time as time_module
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Iterable

logger = logging.getLogger(__name__)

MIN_BARS = 5
CACHE_TTL_SECONDS = 20.0
WEIGHTS = {
    "vwap": 0.22,
    "trend": 0.18,
    "drawdown": 0.18,
    "volume_price": 0.24,
    "levels": 0.18,
}
LEVELS = (
    (70, "strong", "强承接", "up"),
    (55, "neutral", "承接一般", "neutral"),
    (40, "weak", "承接偏弱", "warn"),
    (0, "poor", "承接差", "down"),
)

_CACHE: dict[tuple[str, str], tuple[float, dict[str, Any] | None]] = {}
_CACHE_LOCK = threading.Lock()


def _num(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if math.isnan(number) or math.isinf(number):
        return None
    return number


def _clamp(value: float, lower: float = 0.0, upper: float = 100.0) -> float:
    return max(lower, min(upper, value))


def _scale(value: float | None, low: float, high: float) -> float:
    """把 value 从 [low, high] 线性映射到 0–100；缺数据返回中性 50。"""
    if value is None:
        return 50.0
    if high <= low:
        return 50.0
    return _clamp((value - low) / (high - low) * 100.0)


def _hhmm(value: Any) -> str:
    raw = str(value or "").strip()
    match = re.search(r"(\d{1,2})[:：](\d{2})", raw)
    if match:
        hour, minute = int(match.group(1)), int(match.group(2))
    else:
        digits = re.sub(r"\D", "", raw)
        if len(digits) < 4:
            return ""
        # 兼容 "20261231093000" 这类带日期的紧凑时间串。
        if len(digits) >= 14 and digits[:8].isdigit():
            digits = digits[8:]
        elif len(digits) >= 12 and digits[:8].isdigit():
            digits = digits[8:]
        hour, minute = int(digits[:2]), int(digits[2:4])
    if 0 <= hour <= 23 and 0 <= minute <= 59:
        return f"{hour:02d}:{minute:02d}"
    return ""


def _in_session(clock: str) -> bool:
    return ("09:30" <= clock <= "11:30") or ("13:00" <= clock <= "15:00")


def _bar_day(stamp: str) -> str:
    match = re.match(r"\s*(\d{4})[-/]?(\d{2})[-/]?(\d{2})", stamp)
    if not match:
        return ""
    return f"{match.group(1)}-{match.group(2)}-{match.group(3)}"


def _normalize_kline_bars(raw_bars: Iterable[Any], day: str | None = None) -> list[dict[str, Any]]:
    """把 1 分钟 K（date/open/high/low/close/volume）标准化并按时间排序。"""
    rows: list[dict[str, Any]] = []
    for raw in raw_bars or []:
        stamp = str(getattr(raw, "date", "") or "").strip()
        if not stamp and isinstance(raw, dict):
            stamp = str(raw.get("date") or "")
        if not stamp:
            continue
        bar_day = _bar_day(stamp)
        if day and bar_day and bar_day != day:
            continue
        clock = _hhmm(stamp[10:] if len(stamp) > 10 else stamp)
        if not clock or not _in_session(clock):
            continue
        close = _num(getattr(raw, "close", None))
        if close is None and isinstance(raw, dict):
            close = _num(raw.get("close"))
        if close is None or close <= 0:
            continue
        open_price = _num(getattr(raw, "open", None))
        if open_price is None and isinstance(raw, dict):
            open_price = _num(raw.get("open"))
        open_price = open_price if open_price and open_price > 0 else close
        high = _num(getattr(raw, "high", None))
        if high is None and isinstance(raw, dict):
            high = _num(raw.get("high"))
        low = _num(getattr(raw, "low", None))
        if low is None and isinstance(raw, dict):
            low = _num(raw.get("low"))
        volume = _num(getattr(raw, "volume", None))
        if volume is None and isinstance(raw, dict):
            volume = _num(raw.get("volume"))
        rows.append(
            {
                "day": bar_day,
                "time": clock,
                "open": open_price,
                "high": max(high or close, close, open_price),
                "low": min(low or close, close, open_price),
                "close": close,
                "volume": max(0.0, volume or 0.0),
            }
        )
    if day:
        rows = [row for row in rows if not row["day"] or row["day"] == day]
    # 同一分钟重复时保留后到的数据，避免重复累计量。
    dedup: dict[str, dict[str, Any]] = {}
    for row in rows:
        dedup[row["time"]] = row
    return [dedup[key] for key in sorted(dedup)]


def _normalize_intraday_points(points: Iterable[Any], day: str | None = None) -> list[dict[str, Any]]:
    """分时点只有分钟价格 + 累计量额；这里转成逐分钟增量后参与评分。"""
    selected: list[tuple[str, str, Any]] = []
    for point in points or []:
        raw = point if isinstance(point, dict) else {}
        clock = _hhmm(raw.get("time") if raw else getattr(point, "time", ""))
        if not clock or not _in_session(clock):
            continue
        price = _num(raw.get("price") if raw else getattr(point, "price", None))
        if price is None or price <= 0:
            continue
        raw_date = str(raw.get("trade_date") if raw else getattr(point, "trade_date", "") or "")
        point_day = _bar_day(raw_date)
        if day and point_day and point_day != day:
            continue
        cumulative_volume = _num(raw.get("volume") if raw else getattr(point, "volume", None))
        selected.append((clock, point_day, point, cumulative_volume))
    selected.sort(key=lambda item: item[0])
    previous_volume = 0.0
    rows: list[dict[str, Any]] = []
    for clock, point_day, point, cumulative_volume in selected:
        raw = point if isinstance(point, dict) else {}
        price = _num(raw.get("price") if raw else getattr(point, "price", None)) or 0.0
        cumulative = cumulative_volume if cumulative_volume is not None else 0.0
        # 原始分时点是全天累计量；跨交易日时重新开始累计。
        if rows and point_day != rows[-1]["day"]:
            previous_volume = 0.0
        delta = cumulative - previous_volume if cumulative >= previous_volume else cumulative
        previous_volume = cumulative
        rows.append(
            {
                "day": point_day,
                "time": clock,
                "open": price,
                "high": price,
                "low": price,
                "close": price,
                "volume": max(0.0, delta or 0.0),
            }
        )
    return rows


def _load_symbol_bars(symbol: str, day: str) -> tuple[list[dict[str, Any]], str]:
    """优先 1 分钟 K，缺失时回退分时点；只返回目标交易日的数据。"""
    from src.platform.marketdata.marketdata_client import get_market_data

    market_data = get_market_data()
    try:
        raw_bars = market_data.minute_klines(symbol, market="CN", period="m1", count=320) or []
        rows = _normalize_kline_bars(raw_bars, day)
        if len(rows) >= MIN_BARS:
            return rows, "minute_kline"
    except Exception as exc:  # noqa: BLE001
        logger.debug("[分时承接] %s 分钟 K 不可用: %s", symbol, exc)

    try:
        points, _ = market_data.intraday(symbol, market="CN")
        rows = _normalize_intraday_points(points, day)
        if len(rows) >= MIN_BARS:
            return rows, "intraday"
    except Exception as exc:  # noqa: BLE001
        logger.debug("[分时承接] %s 分时点不可用: %s", symbol, exc)
    return [], ""


def _window_signed_volume(closes: list[float], volumes: list[float], opens: list[float]) -> tuple[float, float, float, int]:
    """返回 (sign*volume / 总量, 下跌量占比, 近5分钟量能 / 前段量能, 窗口长度)。"""
    count = len(closes)
    if count == 0:
        return 0.0, 0.0, 0.0, 0
    start = max(0, count - 20)
    up_volume = down_volume = total_volume = 0.0
    for index in range(start, count):
        volume = max(0.0, volumes[index] or 0.0)
        reference = closes[index - 1] if index > 0 else opens[index]
        delta = closes[index] - reference
        total_volume += volume
        if delta > 0:
            up_volume += volume
        elif delta < 0:
            down_volume += volume
    signed_ratio = (up_volume - down_volume) / total_volume if total_volume > 0 else 0.0
    down_ratio = down_volume / total_volume if total_volume > 0 else 0.0
    window = count - start
    recent_start = max(start, count - 5)
    prior_end = recent_start
    prior_start = max(start, prior_end - 10)
    recent_avg = sum(volumes[recent_start:]) / max(1, len(volumes[recent_start:]))
    prior = volumes[prior_start:prior_end]
    prior_avg = sum(prior) / len(prior) if prior else 0.0
    volume_ratio = recent_avg / prior_avg if prior_avg > 0 else 0.0
    return signed_ratio, down_ratio, volume_ratio, window


def score_support(
    bars: Iterable[dict[str, Any]],
    *,
    source: str = "",
    trade_date: str = "",
    prev_close: float | None = None,
) -> dict[str, Any] | None:
    """计算承接分数。bars 需为时间升序的逐分钟数据（open/high/low/close/volume）。"""
    normalized: list[dict[str, Any]] = []
    for bar in bars or []:
        clock = _hhmm(bar.get("time"))
        close = _num(bar.get("close"))
        if not clock or not _in_session(clock) or close is None or close <= 0:
            continue
        open_price = _num(bar.get("open")) or close
        high = _num(bar.get("high")) or max(open_price, close)
        low = _num(bar.get("low")) or min(open_price, close)
        volume = max(0.0, _num(bar.get("volume")) or 0.0)
        normalized.append(
            {
                "time": clock,
                "open": open_price,
                "high": max(high, close, open_price),
                "low": min(low, close, open_price),
                "close": close,
                "volume": volume,
            }
        )
    normalized.sort(key=lambda item: item["time"])
    # 同一分钟只保留最后一条，防止数据源重复点放大成交量。
    dedup: dict[str, dict[str, Any]] = {}
    for row in normalized:
        dedup[row["time"]] = row
    bars_list = [dedup[key] for key in sorted(dedup)]
    if len(bars_list) < MIN_BARS:
        return None

    closes = [row["close"] for row in bars_list]
    opens = [row["open"] for row in bars_list]
    highs = [row["high"] for row in bars_list]
    lows = [row["low"] for row in bars_list]
    volumes = [row["volume"] for row in bars_list]
    last = closes[-1]
    day_open = opens[0]
    day_high = max(highs)
    day_low = min(lows)
    total_volume = sum(volumes)
    if total_volume > 0:
        vwap = sum(close * volume for close, volume in zip(closes, volumes)) / total_volume
    else:
        vwap = sum(closes) / len(closes)

    vwap_gap_pct = (last / vwap - 1.0) * 100.0
    lookback = min(15, len(closes) - 1)
    trend_pct = (last / closes[-1 - lookback] - 1.0) * 100.0 if lookback > 0 else 0.0
    drawdown_pct = (last / day_high - 1.0) * 100.0 if day_high > 0 else 0.0
    signed_ratio, down_ratio, volume_ratio, window_n = _window_signed_volume(closes, volumes, opens)

    recent_count = min(20, len(bars_list))
    recent_low = min(lows[-recent_count:])
    recent_5_low = min(lows[-min(5, len(bars_list)):])
    prior_end = len(bars_list) - 5
    prior_start = max(0, prior_end - 15)
    prior_lows = lows[prior_start:prior_end]
    prior_low = min(prior_lows) if prior_lows else None
    new_low_recent = bool(
        prior_low is not None
        and prior_low > 0
        and recent_5_low < prior_low * 0.998
        and last <= prior_low * 1.001
    )
    below_vwap = last < vwap * 0.999
    below_open = last < day_open * 0.999
    deep_pullback = drawdown_pct <= -2.5
    heavy_sell_volume = signed_ratio <= -0.30 and (volume_ratio >= 1.2 or down_ratio >= 0.62)

    vwap_score = _scale(vwap_gap_pct, -1.5, 1.5)
    trend_score = _scale(trend_pct, -1.5, 1.5)
    drawdown_score = _scale(drawdown_pct, -4.5, 0.0)
    volume_price_score = _clamp(50.0 + signed_ratio * 50.0)
    day_pct = (
        (last / float(prev_close) - 1.0) * 100.0
        if prev_close is not None and float(prev_close) > 0
        else None
    )

    levels_score = 45.0
    if last >= day_open * 0.999:
        levels_score += 18
    else:
        levels_score -= 18
    if last >= recent_low * 0.999:
        levels_score += 12
    else:
        levels_score -= 12
    if day_low < day_open * 0.997 and last >= day_open * 0.999:
        levels_score += 8
    if new_low_recent:
        levels_score -= 12
    levels_score = _clamp(levels_score)

    factors_score = {
        "vwap": vwap_score,
        "trend": trend_score,
        "drawdown": drawdown_score,
        "volume_price": volume_price_score,
        "levels": levels_score,
    }
    raw_score = round(
        sum(factors_score[key] * weight for key, weight in WEIGHTS.items())
    )
    raw_score = int(max(0, min(100, raw_score)))
    score = raw_score
    score_cap: int | None = None
    # 分时形态可能“横住不动”，但大幅低开或封死跌停不能算好承接。
    if day_pct is not None:
        if day_pct <= -5:
            score_cap = 35
        elif day_pct <= -3:
            score_cap = 50
        if score_cap is not None:
            score = min(score, score_cap)
    for threshold, level, label, tone in LEVELS:
        if score >= threshold:
            break

    risk_flags: list[str] = []
    if below_vwap:
        risk_flags.append("below_vwap")
    if below_open:
        risk_flags.append("below_open")
    if deep_pullback:
        risk_flags.append("deep_pullback")
    if heavy_sell_volume:
        risk_flags.append("heavy_sell_volume")
    if new_low_recent:
        risk_flags.append("new_low_recent")
    if day_pct is not None and day_pct <= -3:
        risk_flags.append("weak_day")
    if day_pct is not None and day_pct <= -5:
        risk_flags.append("deep_loss")
    if (below_vwap or below_open) and trend_pct <= -0.4:
        risk_flags.append("turning_weak")

    if level == "strong":
        summary = "价格运行在分时均价上方，回撤受控，量价结构偏强。"
        hint = "持有观察：不放量跌破分时均价不主动下车；跌破后反抽收不回，再按纪律处理。"
    elif level == "neutral":
        summary = "分时均价附近有争夺，承接一般，尚未给出明确走弱信号。"
        hint = "不追加：盯住分时均价和开盘价，放量跌破或反抽无力时先降风险。"
    elif level == "weak":
        if day_pct is not None and day_pct <= -3:
            summary = f"日内相对昨收 {day_pct:+.1f}%，分时承接不足，继续走弱风险上升。"
        elif below_vwap or below_open:
            summary = "价格位于分时均价下方，反抽承接不足，走弱风险上升。"
        else:
            summary = "分时承接偏弱，价格在关键位附近反复，走弱风险上升。"
        hint = "走弱预警：反抽分时均价不过、跌破近 20 分钟低点，按超短纪律减仓或离场。"
    else:
        summary = "放量回落并失守关键位，分时承接差，继续走弱风险较高。"
        if day_pct is not None and day_pct <= -5:
            summary = "日内跌幅较大，分时承接差，继续走弱风险较高。"
        hint = "承接差：已有仓位按纪律优先处理，未入场不接飞刀；重新站稳分时均价前不参与。"

    trend_word = "抬升" if trend_pct > 0.05 else "回落" if trend_pct < -0.05 else "走平"
    if total_volume > 0:
        volume_reason = (
            f"近 {window_n} 分钟下跌量占 {down_ratio:.0%}"
            + (f"，短线量能约前段 {volume_ratio:.1f} 倍" if volume_ratio >= 1.2 else "")
        )
    else:
        volume_reason = "分钟量能不足，量价信号中性"
    level_reason = (
        f"跌破开盘价 {day_open:.2f}"
        if below_open
        else f"守住开盘价 {day_open:.2f}"
    )
    if new_low_recent and prior_low is not None:
        level_reason = f"跌破此前低点 {prior_low:.2f} 并创近 5 分钟新低"
    elif last >= recent_low * 0.999:
        level_reason += f"，近 {recent_count} 分钟低点 {recent_low:.2f} 未失守"
    else:
        level_reason += f"，跌破近 {recent_count} 分钟低点 {recent_low:.2f}"

    reasons = [
        (
            f"现价贴近分时均价 {vwap:.2f}"
            if abs(vwap_gap_pct) < 0.08
            else f"现价{'高于' if vwap_gap_pct > 0 else '低于'}分时均价 {abs(vwap_gap_pct):.2f}%"
        ),
        f"近 {lookback} 分钟{trend_word} {abs(trend_pct):.2f}%",
        (
            "贴近日内高点"
            if drawdown_pct > -0.2
            else f"距日内高点回撤 {abs(drawdown_pct):.2f}%"
        ),
        volume_reason,
        level_reason,
    ]
    if day_pct is not None:
        reasons.insert(0, f"相对昨收 {day_pct:+.2f}%")

    factors = [
        {
            "key": "vwap",
            "label": "均价位置",
            "score": round(vwap_score),
            "detail": f"现价 {last:.2f} / 分时均价 {vwap:.2f}（{vwap_gap_pct:+.2f}%）",
        },
        {
            "key": "trend",
            "label": "短线方向",
            "score": round(trend_score),
            "detail": f"近 {lookback} 分钟 {trend_pct:+.2f}%",
        },
        {
            "key": "drawdown",
            "label": "高点回撤",
            "score": round(drawdown_score),
            "detail": f"距日内最高 {day_high:.2f} 回撤 {drawdown_pct:.2f}%",
        },
        {
            "key": "volume_price",
            "label": "量价方向",
            "score": round(volume_price_score),
            "detail": f"近 {window_n} 分钟量差 {signed_ratio:+.0%}，下跌量占 {down_ratio:.0%}",
        },
        {
            "key": "levels",
            "label": "关键位防守",
            "score": round(levels_score),
            "detail": f"开盘 {day_open:.2f} / 近 {recent_count} 分钟低点 {recent_low:.2f}",
        },
    ]

    return {
        "score": score,
        "raw_score": raw_score,
        "score_cap": score_cap,
        "level": level,
        "label": label,
        "tone": tone,
        "summary": summary,
        "hint": hint,
        "reasons": reasons,
        "risk_flags": risk_flags,
        "factors": factors,
        "levels": {
            "vwap": round(vwap, 3),
            "open": round(day_open, 3),
            "high": round(day_high, 3),
            "low": round(day_low, 3),
            "recent_low": round(recent_low, 3),
            "prior_low": round(prior_low, 3) if prior_low is not None else None,
        },
        "metrics": {
            "price": round(last, 3),
            "vwap_gap_pct": round(vwap_gap_pct, 2),
            "trend_15m_pct": round(trend_pct, 2),
            "drawdown_pct": round(drawdown_pct, 2),
            "signed_volume_ratio_20m": round(signed_ratio, 3),
            "down_volume_ratio_20m": round(down_ratio, 3),
            "volume_ratio": round(volume_ratio, 2),
            "day_pct": round(day_pct, 2) if day_pct is not None else None,
            "bars": len(bars_list),
        },
        "sealed": False,
        "as_of": bars_list[-1]["time"],
        "trade_date": trade_date,
        "source": source or "minute_kline",
        "bars": len(bars_list),
    }


def as_sealed(support: dict[str, Any] | None) -> dict[str, Any] | None:
    """涨停封板时对承接结果加封板状态，避免低量一字板被误判为一般。"""
    if not support:
        return support
    updated = dict(support)
    updated["score"] = max(int(updated.get("score") or 0), 85)
    updated["level"] = "strong"
    updated["label"] = "强承接"
    updated["tone"] = "up"
    updated["sealed"] = True
    updated["summary"] = "封住涨停，盘中承接强，重点观察封单稳定性和是否开板。"
    updated["hint"] = "持有观察：以封单稳定和是否炸板为准；开板后回封无力，再按纪律处理。"
    flags = list(updated.get("risk_flags") or [])
    if "limit_sealed" not in flags:
        flags.append("limit_sealed")
    updated["risk_flags"] = flags
    return updated


def _fetch_prev_closes(symbols: Iterable[str]) -> dict[str, float]:
    """批量报价取昨收；仅用于把日跌幅纳入承接判断，报价失败不影响评分。"""
    codes = [str(symbol) for symbol in dict.fromkeys(symbols) if str(symbol)]
    if not codes:
        return {}
    try:
        from src.platform.marketdata.marketdata_client import md_quote_rows

        rows = md_quote_rows(codes, "CN") or []
    except Exception as exc:  # noqa: BLE001
        logger.debug("[分时承接] 批量昨收不可用: %s", exc)
        return {}
    values: dict[str, float] = {}
    for row in rows:
        value = _num(row.get("prev_close"))
        if value is not None and value > 0:
            values[str(row.get("symbol") or "")] = value
    return values


def support_for_symbol(symbol: str, day: str, *, prev_close: float | None = None) -> dict[str, Any] | None:
    """读取单个标的的当日分钟数据并评分；异常返回 None，不阻塞跟踪接口。"""
    rows, source = _load_symbol_bars(symbol, day)
    if not rows:
        return None
    if prev_close is None:
        prev_close = _fetch_prev_closes([symbol]).get(symbol)
    result = score_support(rows, source=source, trade_date=day, prev_close=prev_close)
    return result


def support_for_symbols(
    symbols: Iterable[str],
    day: str,
    *,
    prev_close_map: dict[str, float | None] | None = None,
) -> dict[str, dict[str, Any]]:
    """并发评分多个标的并做短 TTL 缓存（跟踪页和看板轮询会重复请求）。"""
    unique = [str(symbol) for symbol in dict.fromkeys(symbols) if str(symbol)]
    now_monotonic = time_module.monotonic()
    result: dict[str, dict[str, Any]] = {}
    pending: list[str] = []
    with _CACHE_LOCK:
        for symbol in unique:
            cached = _CACHE.get((symbol, day))
            if cached is not None and now_monotonic - cached[0] < CACHE_TTL_SECONDS:
                if cached[1] is not None:
                    result[symbol] = cached[1]
            else:
                pending.append(symbol)
    if not pending:
        return result

    known_prev = dict(prev_close_map or {})
    missing_prev = [symbol for symbol in pending if not known_prev.get(symbol)]
    if missing_prev:
        known_prev.update(_fetch_prev_closes(missing_prev))

    def _score(symbol: str) -> tuple[str, dict[str, Any] | None]:
        try:
            return symbol, support_for_symbol(symbol, day, prev_close=known_prev.get(symbol))
        except Exception as exc:  # noqa: BLE001
            logger.debug("[分时承接] %s 评分失败: %s", symbol, exc)
            return symbol, None

    workers = min(4, max(1, len(pending)))
    with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="intraday-support") as pool:
        computed = list(pool.map(_score, pending))
    now_monotonic = time_module.monotonic()
    with _CACHE_LOCK:
        for symbol, item in computed:
            _CACHE[(symbol, day)] = (now_monotonic, item)
            if item is not None:
                result[symbol] = item
    return result


def clear_cache() -> None:
    with _CACHE_LOCK:
        _CACHE.clear()
