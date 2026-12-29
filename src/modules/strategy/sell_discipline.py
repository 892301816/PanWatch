"""超短线卖出纪律：六条撤退信号的规则化检查。

规则来自用户转述的短线交易纪律（冲高回落、炸板未封、个股掉队、跌破前低、
板块退潮、高开低走），核心自问是「当初买入的理由现在还成立吗？」。

本模块只做基于公开行情的近似规则识别，给出触发/观察/数据不足及证据，
不构成投资建议，也不自动执行交易。
"""

from __future__ import annotations

import logging
import math
import re
import statistics
from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import text

from src.platform.persistence.database import SessionLocal

logger = logging.getLogger(__name__)
TZ = ZoneInfo("Asia/Shanghai")
GAP_UP_FADE_MIN_PCT = 4.0

RETREAT_RULES: tuple[dict[str, str], ...] = (
    {
        "code": "surge_fade",
        "label": "冲高回落",
        "rule": "第一次回落还有机会；第二次冲高连前高都没摸到就掉头，说明多头力竭。",
    },
    {
        "code": "limit_open_failed",
        "label": "炸板未封",
        "rule": "涨停打开后有资金再冲，却连涨停价都碰不到，回封无力，别等翻绿。",
    },
    {
        "code": "sector_laggard",
        "label": "个股掉队",
        "rule": "板块还在涨、甚至创新高，手里的票却越走越低。",
    },
    {
        "code": "break_prior_low",
        "label": "跌破前低",
        "rule": "跌破后反弹，刚碰到前低就被压回去，支撑变压力。",
    },
    {
        "code": "sector_ebb",
        "label": "板块退潮",
        "rule": "龙头率先跳水、其他领涨股接连回落，跟风股还在撑也别恋战。",
    },
    {
        "code": "gap_up_fade",
        "label": "高开低走",
        "rule": "高开四个多点后一路下行，反弹连开盘价都收不回，预期落空。",
    },
)
RULES_BY_CODE = {item["code"]: item for item in RETREAT_RULES}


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


def _round(value: Any, digits: int = 2) -> float | None:
    number = _num(value)
    return round(number, digits) if number is not None else None


def _raw_value(obj: Any, key: str) -> Any:
    if isinstance(obj, dict):
        return obj.get(key)
    return getattr(obj, key, None)


def _is_st(name: str, is_st_flag: Any = False) -> bool:
    return bool(is_st_flag) or "ST" in str(name or "").upper().replace(" ", "")


def _limit_ratio(symbol: str, name: str, is_st_flag: Any = False) -> float:
    code = str(symbol or "").strip()
    if code.startswith(("300", "301", "688", "689")):
        return 0.20
    if code.startswith(("4", "8", "92")):
        return 0.30
    if _is_st(name, is_st_flag):
        return 0.05
    return 0.10


def _limit_price(prev_close: float, ratio: float) -> float:
    value = Decimal(str(prev_close)) * (Decimal("1") + Decimal(str(ratio)))
    return float(value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def _hhmm(value: Any) -> str:
    raw = str(value or "").strip()
    match = re.search(r"(\d{1,2}):(\d{2})", raw)
    if match:
        hour, minute = int(match.group(1)), int(match.group(2))
    else:
        digits = re.sub(r"\D", "", raw)
        if len(digits) < 4:
            return ""
        hour, minute = int(digits[:2]), int(digits[2:4])
    if 0 <= hour <= 23 and 0 <= minute <= 59:
        return f"{hour:02d}:{minute:02d}"
    return ""


def _in_session(time_text: str) -> bool:
    return ("09:30" <= time_text <= "11:30") or ("13:00" <= time_text <= "15:00")


def _load_minute_bars(symbol: str) -> list[Any]:
    from src.platform.marketdata.marketdata_client import get_market_data

    return get_market_data().minute_klines(
        symbol, market="CN", period="m1", count=320
    )


def _load_intraday_points(symbol: str) -> tuple[list[Any], float | None]:
    from src.platform.marketdata.marketdata_client import get_market_data

    points, prev_close = get_market_data().intraday(symbol, market="CN")
    return list(points or []), _num(prev_close)


def _load_full_market_rows() -> list[dict[str, Any]]:
    from src.modules.market.intraday_movements import fetch_snapshot_rows

    return fetch_snapshot_rows()


def _load_quote_rows(symbol: str) -> list[dict[str, Any]]:
    from src.platform.marketdata.marketdata_client import md_quote_rows

    return md_quote_rows([symbol], "CN")


def _normalize_minute_bars(raw_bars: list[Any]) -> tuple[str, list[dict[str, Any]]]:
    rows: list[dict[str, Any]] = []
    for raw in raw_bars or []:
        stamp = str(_raw_value(raw, "date") or "").strip()
        date_text = ""
        if len(stamp) >= 10 and stamp[4] == "-" and stamp[7] == "-":
            date_text = stamp[:10]
            rest = stamp[11:] if len(stamp) >= 16 else ""
        else:
            rest = stamp
        time_text = _hhmm(rest)
        if not time_text or not _in_session(time_text):
            continue
        close = _num(_raw_value(raw, "close"))
        if close is None or close <= 0:
            continue
        open_price = _num(_raw_value(raw, "open")) or close
        high = _num(_raw_value(raw, "high")) or max(open_price, close)
        low = _num(_raw_value(raw, "low")) or min(open_price, close)
        rows.append(
            {
                "date": date_text,
                "time": time_text,
                "open": open_price,
                "high": max(high, close, open_price),
                "low": min(low, close, open_price),
                "close": close,
                "volume": _num(_raw_value(raw, "volume")) or 0.0,
            }
        )
    dates = sorted({row["date"] for row in rows if row["date"]})
    if dates:
        latest = dates[-1]
        return latest, [row for row in rows if row["date"] == latest]
    rows.sort(key=lambda item: item["time"])
    return "", rows


def _bars_from_intraday_points(points: list[Any]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for point in points or []:
        time_text = _hhmm(_raw_value(point, "time"))
        if not time_text or not _in_session(time_text):
            continue
        price = _num(_raw_value(point, "price"))
        if price is None or price <= 0:
            continue
        raw_date = str(_raw_value(point, "trade_date") or "")
        date_text = (
            f"{raw_date[:4]}-{raw_date[4:6]}-{raw_date[6:8]}"
            if len(raw_date) >= 8 and raw_date[:8].isdigit()
            else ""
        )
        rows.append(
            {
                "date": date_text,
                "time": time_text,
                "open": price,
                "high": price,
                "low": price,
                "close": price,
                "volume": _num(_raw_value(point, "volume")) or 0.0,
            }
        )
    rows.sort(key=lambda item: (item["date"], item["time"]))
    if rows:
        dates = sorted({row["date"] for row in rows if row["date"]})
        if dates:
            rows = [row for row in rows if row["date"] == dates[-1]]
    return rows


def _signal(code: str, status: str, evidence: str, metrics: dict[str, Any] | None = None) -> dict[str, Any]:
    rule = RULES_BY_CODE[code]
    return {
        "code": code,
        "label": rule["label"],
        "rule": rule["rule"],
        "status": status,
        "triggered": status == "triggered",
        "evidence": evidence,
        "metrics": metrics or {},
    }


def _surge_fade_signal(bars: list[dict[str, Any]]) -> dict[str, Any]:
    n = len(bars)
    if n < 20:
        return _signal("surge_fade", "unavailable", "分时数据不足 20 个分钟点，无法判断双峰结构。")
    highs = [max(bar["high"], bar["close"]) for bar in bars]
    lows = [bar["low"] for bar in bars]
    closes = [bar["close"] for bar in bars]
    start = 0
    while start <= n - 8:
        # 先找当前段的高点：从该高点回落至少 0.8% 视为第一次回落开始。
        peak1_idx = start
        peak1 = highs[start]
        pullback_start: int | None = None
        for index in range(start + 1, n):
            if highs[index] > peak1:
                peak1 = highs[index]
                peak1_idx = index
            elif peak1 > 0 and (peak1 - lows[index]) / peak1 * 100.0 >= 0.8:
                pullback_start = index
                break
        if peak1 <= 0:
            return _signal("surge_fade", "unavailable", "分时价格无效。")
        if pullback_start is None:
            return _signal(
                "surge_fade",
                "none",
                f"尚未出现自前高 {peak1:.2f} 回撤 0.8% 以上的走势，暂无冲高回落结构。",
                {"first_high": _round(peak1), "first_high_time": bars[peak1_idx]["time"]},
            )
        # 找第一次回落的低点：从低点反弹至少 0.5% 视为二次冲高开始。
        trough_idx = pullback_start
        trough = lows[pullback_start]
        rebound_start: int | None = None
        for index in range(pullback_start, n):
            if lows[index] < trough:
                trough = lows[index]
                trough_idx = index
            if trough > 0 and (highs[index] - trough) / trough * 100.0 >= 0.5:
                rebound_start = index
                break
        pullback_pct = (peak1 - trough) / peak1 * 100.0
        if rebound_start is None:
            return _signal(
                "surge_fade",
                "watch",
                f"前高 {peak1:.2f}（{bars[peak1_idx]['time']}）后回落至 {trough:.2f}（{bars[trough_idx]['time']}，"
                f"回撤 {pullback_pct:.2f}%），尚无 0.5% 以上反抽。",
                {
                    "first_high": _round(peak1),
                    "first_high_time": bars[peak1_idx]["time"],
                    "pullback_low": _round(trough),
                    "first_pullback_pct": _round(pullback_pct),
                },
            )
        # 跟踪二次冲高及其后的掉头；若后面又创出新高并越过前高，旧形态失效，重新以新高为起点寻找。
        peak2_idx = rebound_start
        peak2 = highs[rebound_start]
        turned_down = False
        breakout_idx: int | None = None
        for index in range(rebound_start + 1, n):
            if highs[index] > peak1 + max(peak1 * 0.001, 0.01):
                breakout_idx = index
                break
            if highs[index] > peak2:
                peak2 = highs[index]
                peak2_idx = index
                turned_down = False
            elif peak2 > 0 and (peak2 - lows[index]) / peak2 * 100.0 >= 0.3:
                turned_down = True
        rebound_pct = (peak2 - trough) / trough * 100.0 if trough > 0 else 0.0
        metrics = {
            "first_high": _round(peak1),
            "first_high_time": bars[peak1_idx]["time"],
            "pullback_low": _round(trough),
            "first_pullback_pct": _round(pullback_pct),
            "second_high": _round(peak2),
            "second_high_time": bars[peak2_idx]["time"],
            "rebound_pct": _round(rebound_pct),
            "latest_price": _round(closes[-1]),
        }
        if breakout_idx is not None:
            start = breakout_idx
            continue
        if peak2 >= peak1 - max(peak1 * 0.001, 0.01):
            # 二次冲高已经回到前高附近；把这次冲高视为新的起点继续观察。
            if peak2_idx > start:
                start = peak2_idx
                continue
            return _signal(
                "surge_fade",
                "none",
                f"前高 {peak1:.2f} 后回落 {pullback_pct:.2f}%，二次冲高至 {peak2:.2f}，已触及/突破前高，不属于前高未触及便掉头。",
                metrics,
            )
        missed_pct = (peak1 - peak2) / peak1 * 100.0
        metrics["second_high_shortfall_pct"] = _round(missed_pct)
        last = closes[-1]
        if turned_down:
            return _signal(
                "surge_fade",
                "triggered",
                (
                    f"前高 {peak1:.2f}（{bars[peak1_idx]['time']}）→ 首次回落至 {trough:.2f}（{bars[trough_idx]['time']}，"
                    f"回撤 {pullback_pct:.2f}%）→ 二次冲高仅 {peak2:.2f}（{bars[peak2_idx]['time']}，未及前高 {missed_pct:.2f}%）"
                    f"后掉头，现价 {last:.2f}。"
                ),
                metrics,
            )
        return _signal(
            "surge_fade",
            "watch",
            f"二次冲高 {peak2:.2f}（{bars[peak2_idx]['time']}）未及前高 {peak1:.2f}（差 {missed_pct:.2f}%），当前 {last:.2f}，尚未确认掉头。",
            metrics,
        )
    return _signal(
        "surge_fade",
        "none",
        "当前分时未形成符合条件、且未被后续新高破坏的冲高回落结构。",
    )


def _limit_open_failed_signal(
    bars: list[dict[str, Any]],
    quote: dict[str, Any],
    symbol: str,
    name: str,
) -> dict[str, Any]:
    prev_close = _num(quote.get("prev_close"))
    if not prev_close or prev_close <= 0:
        return _signal("limit_open_failed", "unavailable", "缺少昨收价，无法计算涨停价。")
    ratio = _limit_ratio(symbol, name, quote.get("is_st"))
    limit_price = _limit_price(prev_close, ratio)
    eps = 0.005
    current = _num(quote.get("price")) or (bars[-1]["close"] if bars else None)
    if not current:
        return _signal("limit_open_failed", "unavailable", "缺少最新价，无法判断封板状态。")
    n = len(bars)
    if n < 3:
        return _signal("limit_open_failed", "unavailable", "分时数据不足，无法判断炸板后的回封走势。")
    highs = [bar["high"] for bar in bars]
    touched_idx = next((i for i, high in enumerate(highs) if high >= limit_price - eps), None)
    if touched_idx is None:
        if (_num(quote.get("high")) or 0) >= limit_price - eps:
            return _signal(
                "limit_open_failed",
                "unavailable",
                f"盘中最高价曾触及涨停价 {limit_price:.2f}，但缺少分钟高点明细，无法确认回封反抽。",
                {"limit_price": _round(limit_price)},
            )
        return _signal(
            "limit_open_failed",
            "none",
            f"盘中最高 {max(highs):.2f}，未触及涨停价 {limit_price:.2f}，不是炸板未封形态。",
            {"limit_price": _round(limit_price), "day_high": _round(max(highs))},
        )
    if current >= limit_price - eps:
        return _signal(
            "limit_open_failed",
            "none",
            f"当前价格 {current:.2f} 仍在涨停价 {limit_price:.2f} 附近，封板尚未打开。",
            {"limit_price": _round(limit_price), "latest_price": _round(current)},
        )
    break_idx = next(
        (
            i
            for i in range(touched_idx, n)
            if bars[i]["close"] < limit_price - eps
            or bars[i]["low"] < limit_price - eps
        ),
        None,
    )
    if break_idx is None:
        return _signal(
            "limit_open_failed",
            "watch",
            f"盘中触及涨停价 {limit_price:.2f} 后出现开板迹象，但分时收盘仍在涨停价附近，需确认是否回封。",
            {"limit_price": _round(limit_price), "latest_price": _round(current)},
        )
    low_idx = break_idx
    low_price = bars[break_idx]["low"]
    rebound_idx: int | None = None
    rebound_high = 0.0
    for index in range(break_idx + 1, n):
        if bars[index]["low"] < low_price:
            low_price = bars[index]["low"]
            low_idx = index
            rebound_high = 0.0
            rebound_idx = None
        if bars[index]["high"] > rebound_high:
            rebound_high = bars[index]["high"]
            rebound_idx = index
        if (
            rebound_idx is not None
            and low_price > 0
            and (rebound_high - low_price) / low_price * 100.0 >= 0.3
        ):
            break
    if rebound_idx is None:
        if current <= limit_price * (1 - 0.015):
            return _signal(
                "limit_open_failed",
                "triggered",
                (
                    f"盘中触及涨停价 {limit_price:.2f}（{bars[touched_idx]['time']}）后开板并持续走弱，"
                    f"反抽不足 0.3% 且未能回封，现价 {current:.2f} 已较涨停价回落 "
                    f"{(1 - current / limit_price) * 100:.2f}%。"
                ),
                {
                    "limit_price": _round(limit_price),
                    "touched_time": bars[touched_idx]["time"],
                    "break_time": bars[break_idx]["time"],
                    "latest_price": _round(current),
                },
            )
        return _signal(
            "limit_open_failed",
            "watch",
            f"盘中触及涨停价 {limit_price:.2f}（{bars[touched_idx]['time']}）后开板，反抽力度不足，尚未回封。",
            {"limit_price": _round(limit_price), "latest_price": _round(current)},
        )
    rebound_idx = max(range(low_idx + 1, n), key=lambda index: highs[index])
    rebound_high = highs[rebound_idx]
    low_price = bars[low_idx]["low"]
    if rebound_high >= limit_price - eps:
        if current >= limit_price - eps:
            return _signal(
                "limit_open_failed",
                "none",
                f"炸板后已重新回封涨停价 {limit_price:.2f}。",
                {"limit_price": _round(limit_price), "latest_price": _round(current)},
            )
        return _signal(
            "limit_open_failed",
            "watch",
            f"回封后再次开板，当前 {current:.2f} 低于涨停价 {limit_price:.2f}，观察能否再次回封。",
            {"limit_price": _round(limit_price), "latest_price": _round(current)},
        )
    rebound_pct = (rebound_high - low_price) / low_price * 100.0 if low_price > 0 else 0.0
    metrics = {
        "limit_price": _round(limit_price),
        "touched_time": bars[touched_idx]["time"],
        "break_time": bars[break_idx]["time"],
        "rebound_high": _round(rebound_high),
        "rebound_time": bars[rebound_idx]["time"],
        "rebound_from_low_pct": _round(rebound_pct),
        "latest_price": _round(current),
    }
    if rebound_pct >= 0.3:
        turned_down = (
            rebound_idx < n - 1
            and current <= rebound_high - max(rebound_high * 0.002, 0.005)
        )
        shortfall_pct = (limit_price - rebound_high) / limit_price * 100.0
        if turned_down:
            return _signal(
                "limit_open_failed",
                "triggered",
                (
                    f"盘中触及涨停价 {limit_price:.2f}（{bars[touched_idx]['time']}）后开板；"
                    f"反抽最高仅 {rebound_high:.2f}（{bars[rebound_idx]['time']}，距涨停价 {shortfall_pct:.2f}%）"
                    f"未能回封，现价 {current:.2f} 已重新回落。"
                ),
                metrics,
            )
        return _signal(
            "limit_open_failed",
            "watch",
            f"炸板后反抽最高 {rebound_high:.2f}（距涨停价 {shortfall_pct:.2f}%），当前 {current:.2f}，观察是否继续走弱。",
            metrics,
        )
    if current <= limit_price * (1 - 0.015):
        return _signal(
            "limit_open_failed",
            "triggered",
            (
                f"盘中触及涨停价 {limit_price:.2f}（{bars[touched_idx]['time']}）后开板，"
                f"反抽未回到涨停价，现价 {current:.2f} 已较涨停价回落 {(1 - current / limit_price) * 100:.2f}%。"
            ),
            metrics,
        )
    return _signal(
        "limit_open_failed",
        "watch",
        f"盘中触及涨停价 {limit_price:.2f} 后开板，当前 {current:.2f} 尚未回封，反抽力度有限。",
        metrics,
    )


def _break_prior_low_signal(bars: list[dict[str, Any]]) -> dict[str, Any]:
    n = len(bars)
    if n < 20:
        return _signal("break_prior_low", "unavailable", "分时数据不足 20 个分钟点，无法识别前低与反抽。")
    lows = [bar["low"] for bar in bars]
    highs = [bar["high"] for bar in bars]
    closes = [bar["close"] for bar in bars]
    prior_low = lows[0]
    prior_idx = 0
    break_idx: int | None = None
    for index in range(1, n):
        break_tolerance = max(prior_low * 0.002, 0.01)
        if index - prior_idx >= 3 and lows[index] < prior_low - break_tolerance:
            break_idx = index
            break
        if lows[index] < prior_low:
            prior_low = lows[index]
            prior_idx = index
    if break_idx is None:
        return _signal("break_prior_low", "none", "当前未跌破此前的分时低点。")
    if break_idx >= n - 1:
        return _signal(
            "break_prior_low",
            "watch",
            f"刚跌破前低 {prior_low:.2f}（{bars[prior_idx]['time']}），尚无后续反抽确认。",
            {"prior_low": _round(prior_low)},
        )
    rebound_idx = max(range(break_idx + 1, n), key=lambda index: highs[index])
    rebound_high = highs[rebound_idx]
    last = closes[-1]
    touch_tolerance = max(prior_low * 0.003, 0.01)
    reclaim_tolerance = max(prior_low * 0.008, 0.02)
    metrics = {
        "prior_low": _round(prior_low),
        "prior_low_time": bars[prior_idx]["time"],
        "break_time": bars[break_idx]["time"],
        "break_low": _round(lows[min(range(break_idx, n), key=lambda i: lows[i])]),
        "rebound_high": _round(rebound_high),
        "rebound_time": bars[rebound_idx]["time"],
        "latest_price": _round(last),
    }
    if rebound_high > prior_low + reclaim_tolerance:
        return _signal(
            "break_prior_low",
            "none",
            f"虽跌破前低 {prior_low:.2f}，但随后反抽最高 {rebound_high:.2f} 已重新站回，不构成支撑转压力。",
            metrics,
        )
    if rebound_high >= prior_low - touch_tolerance:
        if (
            rebound_idx < n - 1
            and last <= prior_low - max(prior_low * 0.002, 0.01)
            and last <= rebound_high - max(rebound_high * 0.002, 0.005)
        ):
            return _signal(
                "break_prior_low",
                "triggered",
                (
                    f"前低 {prior_low:.2f}（{bars[prior_idx]['time']}）在 {bars[break_idx]['time']} 被跌破，"
                    f"随后反抽至 {rebound_high:.2f}（{bars[rebound_idx]['time']}）触及前低附近即被压回，"
                    f"现价 {last:.2f}，支撑转为压力。"
                ),
                metrics,
            )
        return _signal(
            "break_prior_low",
            "watch",
            f"跌破前低 {prior_low:.2f} 后反抽至 {rebound_high:.2f}，当前 {last:.2f}，尚未确认被压回。",
            metrics,
        )
    return _signal(
        "break_prior_low",
        "watch",
        f"已跌破前低 {prior_low:.2f}（{bars[break_idx]['time']}），反抽最高 {rebound_high:.2f} 尚未触及前低。",
        metrics,
    )


def _gap_up_fade_signal(bars: list[dict[str, Any]], quote: dict[str, Any]) -> dict[str, Any]:
    prev_close = _num(quote.get("prev_close"))
    open_price = _num(quote.get("open")) or (bars[0]["open"] if bars else None)
    current = _num(quote.get("price")) or (bars[-1]["close"] if bars else None)
    if not prev_close or prev_close <= 0 or not open_price or open_price <= 0 or not current:
        return _signal("gap_up_fade", "unavailable", "缺少开盘价、昨收或最新价，无法判断高开低走。")
    gap_pct = (open_price / prev_close - 1.0) * 100.0
    metrics: dict[str, Any] = {
        "prev_close": _round(prev_close),
        "open_price": _round(open_price),
        "gap_pct": _round(gap_pct),
        "latest_price": _round(current),
    }
    if gap_pct < GAP_UP_FADE_MIN_PCT:
        return _signal(
            "gap_up_fade",
            "none",
            f"开盘高开 {gap_pct:.2f}%，未达到 4% 以上的高开标准。",
            metrics,
        )
    highs = [bar["high"] for bar in bars]
    later_highs = highs[1:] if len(highs) > 1 else highs
    rebound_high = max(later_highs) if later_highs else open_price
    metrics["rebound_high"] = _round(rebound_high)
    if current >= open_price * (1 - 0.001):
        return _signal(
            "gap_up_fade",
            "none",
            f"高开 {gap_pct:.2f}%（开盘 {open_price:.2f}）后现价 {current:.2f} 仍在开盘价附近或上方，未形成持续回落。",
            metrics,
        )
    if rebound_high >= open_price - max(open_price * 0.001, 0.01):
        return _signal(
            "gap_up_fade",
            "none",
            f"高开 {gap_pct:.2f}% 后虽有回落，但盘中反弹已回到开盘价 {open_price:.2f} 附近，不属于反弹始终收不回开盘价。",
            metrics,
        )
    drop_from_open_pct = (current / open_price - 1.0) * 100.0
    if current <= open_price - max(0.01, open_price * 0.005):
        return _signal(
            "gap_up_fade",
            "triggered",
            (
                f"高开 {gap_pct:.2f}%（开盘 {open_price:.2f}）后一路下行，盘中反弹最高仅 {rebound_high:.2f}，"
                f"始终未收回开盘价；现价 {current:.2f}，较开盘价 {drop_from_open_pct:.2f}%。"
            ),
            metrics,
        )
    return _signal(
        "gap_up_fade",
        "watch",
        f"高开 {gap_pct:.2f}% 后跌破开盘价 {open_price:.2f} 至 {current:.2f}，反弹最高 {rebound_high:.2f} 未收回开盘价，跌幅尚小。",
        metrics,
    )


def _stock_intraday_metrics(bars: list[dict[str, Any]], quote: dict[str, Any]) -> dict[str, Any]:
    closes = [bar["close"] for bar in bars]
    highs = [bar["high"] for bar in bars]
    lows = [bar["low"] for bar in bars]
    current = _num(quote.get("price")) or (closes[-1] if closes else None)
    day_high = _num(quote.get("high")) or (max(highs) if highs else None)
    day_low = _num(quote.get("low")) or (min(lows) if lows else None)
    recent_15 = (
        (closes[-1] / closes[-16] - 1.0) * 100.0
        if len(closes) >= 16 and closes[-16] > 0
        else None
    )
    fade_from_high = (
        (current / day_high - 1.0) * 100.0
        if current and day_high and day_high > 0
        else None
    )
    vwap = None
    if bars and any(bar["volume"] > 0 for bar in bars):
        total_volume = sum(bar["volume"] or 0.0 for bar in bars)
        if total_volume > 0:
            total_amount = sum(
                (bar["close"] * (bar["volume"] or 0.0)) for bar in bars
            )
            vwap = total_amount / total_volume
    below_vwap = bool(current and vwap and current < vwap * 0.999)
    return {
        "price": _round(current),
        "day_high": _round(day_high),
        "day_low": _round(day_low),
        "fade_from_high_pct": _round(fade_from_high),
        "recent_15m_change_pct": _round(recent_15),
        "vwap": _round(vwap, 3),
        "below_vwap": below_vwap,
    }


def _build_concept_contexts(
    stock_symbol: str,
    stock_change_pct: float | None,
    stock_metrics: dict[str, Any],
    concept_members: dict[str, set[str]],
    rows_by_symbol: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    contexts: list[dict[str, Any]] = []
    for concept, members in concept_members.items():
        peers: list[dict[str, Any]] = []
        for symbol in members:
            raw = rows_by_symbol.get(symbol)
            if not raw:
                continue
            price = _num(raw.get("price") or raw.get("current_price"))
            prev_close = _num(raw.get("prev_close"))
            change = _num(raw.get("change_pct"))
            if price is None or price <= 0 or not prev_close or prev_close <= 0:
                continue
            if change is None:
                change = (price / prev_close - 1.0) * 100.0
            high = _num(raw.get("high_price")) or price
            fade = (price / high - 1.0) * 100.0 if high and high > 0 else None
            high_pct = (high / prev_close - 1.0) * 100.0 if high and prev_close > 0 else None
            peers.append(
                {
                    "symbol": symbol,
                    "name": str(raw.get("name") or symbol),
                    "price": price,
                    "prev_close": prev_close,
                    "change_pct": change,
                    "high": high,
                    "high_pct": high_pct,
                    "fade_from_high_pct": fade,
                    "is_st": bool(raw.get("is_st")),
                }
            )
        # 板块整体强度用「除本股外的同业」比较，避免弱势个股稀释板块表现。
        other_peers = [
            item
            for item in peers
            if item["symbol"] != stock_symbol
            and not item["is_st"]
            and not _is_st(item["name"])
        ]
        valid_peers = [item for item in other_peers if item["change_pct"] is not None]
        if len(valid_peers) < 3:
            contexts.append(
                {
                    "concept": concept,
                    "peer_count": len(valid_peers),
                    "insufficient": True,
                }
            )
            continue
        changes = [item["change_pct"] for item in valid_peers]
        avg_change = sum(changes) / len(changes)
        median_change = statistics.median(changes)
        up_ratio = sum(1 for value in changes if value > 0) / len(changes)
        leaders = sorted(
            peers,
            key=lambda item: item["high_pct"] if item["high_pct"] is not None else -999.0,
            reverse=True,
        )[:3]
        faded_leaders = [
            item
            for item in leaders
            if item["high_pct"] is not None
            and item["high_pct"] >= 2.0
            and item["fade_from_high_pct"] is not None
            and item["fade_from_high_pct"] <= -2.5
        ]
        faded_peers = sum(
            1
            for item in valid_peers
            if item["fade_from_high_pct"] is not None
            and item["fade_from_high_pct"] <= -2.0
        )
        contexts.append(
            {
                "concept": concept,
                "peer_count": len(valid_peers),
                "avg_change_pct": round(avg_change, 2),
                "median_change_pct": round(median_change, 2),
                "up_ratio": round(up_ratio, 3),
                "stock_change_pct": _round(stock_change_pct),
                "leaders": [
                    {
                        "symbol": item["symbol"],
                        "name": item["name"],
                        "change_pct": _round(item["change_pct"]),
                        "high_pct": _round(item["high_pct"]),
                        "fade_from_high_pct": _round(item["fade_from_high_pct"]),
                    }
                    for item in leaders
                ],
                "leader_fade_count": len(faded_leaders),
                "faded_peer_ratio": round(faded_peers / len(valid_peers), 3),
                "insufficient": False,
            }
        )
    return contexts


def _sector_laggard_signal(
    contexts: list[dict[str, Any]],
    stock_metrics: dict[str, Any],
) -> dict[str, Any]:
    usable = [ctx for ctx in contexts if not ctx.get("insufficient") and ctx.get("avg_change_pct") is not None]
    if not usable:
        return _signal(
            "sector_laggard",
            "unavailable",
            "未获取到所属题材的有效实时成分数据（至少 3 只可比较成分股），无法判断是否个股掉队。",
        )
    stock_change = stock_metrics.get("change_pct")
    if stock_change is None:
        return _signal("sector_laggard", "unavailable", "缺少个股当前涨跌幅，无法比较板块相对强弱。")
    fade_from_high = stock_metrics.get("fade_from_high_pct")
    recent_15 = stock_metrics.get("recent_15m_change_pct")
    weak_evidence = (
        (fade_from_high is not None and fade_from_high <= -1.0)
        or (recent_15 is not None and recent_15 <= -0.4)
        or bool(stock_metrics.get("below_vwap"))
    )
    candidates: list[tuple[str, dict[str, Any], float]] = []
    for ctx in usable:
        avg_change = float(ctx["avg_change_pct"])
        up_ratio = float(ctx.get("up_ratio") or 0.0)
        lag = avg_change - float(stock_change)
        sector_strong = avg_change >= 0.8 and up_ratio >= 0.55
        if sector_strong and lag >= 1.5 and weak_evidence:
            candidates.append(("triggered", ctx, lag))
        elif sector_strong and lag >= 1.0:
            candidates.append(("watch", ctx, lag))
    if not candidates:
        strongest = max(usable, key=lambda ctx: float(ctx["avg_change_pct"]))
        return _signal(
            "sector_laggard",
            "none",
            (
                f"所属题材（{strongest['concept']}）平均 {strongest['avg_change_pct']:+.2f}%、"
                f"上涨占比 {strongest['up_ratio'] * 100:.0f}%，个股 {stock_change:+.2f}%，未同时满足板块走强与个股走弱。"
            ),
            {"concept": strongest["concept"], "sector_avg_change_pct": strongest["avg_change_pct"], "stock_change_pct": _round(stock_change)},
        )
    candidates.sort(key=lambda item: (item[0] == "triggered", item[2]), reverse=True)
    status, ctx, lag = candidates[0]
    metrics = {
        "concept": ctx["concept"],
        "sector_avg_change_pct": ctx["avg_change_pct"],
        "sector_up_ratio_pct": round(float(ctx["up_ratio"]) * 100, 1),
        "stock_change_pct": _round(stock_change),
        "underperform_pct_points": _round(lag),
        "stock_fade_from_high_pct": _round(fade_from_high),
        "stock_recent_15m_pct": _round(recent_15),
        "below_vwap": bool(stock_metrics.get("below_vwap")),
    }
    if status == "triggered":
        return _signal(
            "sector_laggard",
            "triggered",
            (
                f"所属题材「{ctx['concept']}」当前等权平均 {ctx['avg_change_pct']:+.2f}%、"
                f"上涨占比 {ctx['up_ratio'] * 100:.0f}%，板块仍强；个股仅 {stock_change:+.2f}%，"
                f"相对落后 {lag:.1f} 个百分点，且较日内高点回落 {fade_from_high or 0:+.2f}%、近15分钟 {recent_15 if recent_15 is not None else '--'}%。"
            ),
            metrics,
        )
    return _signal(
        "sector_laggard",
        "watch",
        (
            f"所属题材「{ctx['concept']}」平均 {ctx['avg_change_pct']:+.2f}%、上涨占比 {ctx['up_ratio'] * 100:.0f}%，"
            f"个股 {stock_change:+.2f}% 相对落后 {lag:.1f} 个百分点，但尚未确认继续走弱。"
        ),
        metrics,
    )


def _sector_ebb_signal(contexts: list[dict[str, Any]]) -> dict[str, Any]:
    usable = [ctx for ctx in contexts if not ctx.get("insufficient") and ctx.get("leaders")]
    if not usable:
        return _signal(
            "sector_ebb",
            "unavailable",
            "未获取到所属题材的实时成分股数据，无法判断龙头与领涨股是否退潮。",
        )
    best: tuple[str, dict[str, Any]] | None = None
    for ctx in usable:
        leaders = ctx.get("leaders") or []
        fade_count = int(ctx.get("leader_fade_count") or 0)
        if fade_count >= 2:
            candidate = ("triggered", ctx)
        elif fade_count == 1:
            candidate = ("watch", ctx)
        else:
            candidate = ("none", ctx)
        if best is None or (candidate[0] == "triggered" and best[0] != "triggered") or (
            candidate[0] == best[0]
            and fade_count > int(best[1].get("leader_fade_count") or 0)
        ):
            best = candidate
        if best[0] == "triggered" and fade_count >= 2:
            # 找到触发题材后仍继续比较，优先回撤更广的题材。
            continue
    if best is None:
        return _signal("sector_ebb", "unavailable", "板块数据不足，无法判断是否退潮。")
    status, ctx = best
    leaders = ctx.get("leaders") or []
    leader_text = "、".join(
        f"{item['name']}（日内最高 {item['high_pct']:+.2f}% → 现 {item['change_pct']:+.2f}%，自高点 {item['fade_from_high_pct']:+.2f}%）"
        for item in leaders
        if item.get("high_pct") is not None
        and item.get("fade_from_high_pct") is not None
        and item["high_pct"] >= 2.0
        and item["fade_from_high_pct"] <= -2.5
    )
    metrics = {
        "concept": ctx["concept"],
        "sector_avg_change_pct": ctx.get("avg_change_pct"),
        "leaders": leaders,
        "leader_fade_count": ctx.get("leader_fade_count"),
        "faded_peer_ratio": ctx.get("faded_peer_ratio"),
    }
    if status == "triggered":
        return _signal(
            "sector_ebb",
            "triggered",
            (
                f"所属题材「{ctx['concept']}」的领涨股（按日内最高涨幅识别）中至少 2 只自高点明显回落："
                f"{leader_text}；板块平均 {ctx.get('avg_change_pct'):+.2f}%，"
                f"已有 {ctx.get('leader_fade_count')}/3 只领涨股回撤超过 2.5%。"
            ),
            metrics,
        )
    if status == "watch":
        return _signal(
            "sector_ebb",
            "watch",
            f"所属题材「{ctx['concept']}」已有 1 只领涨股自高点回落超过 2.5%，其余领涨股尚未明显退潮。",
            metrics,
        )
    return _signal(
        "sector_ebb",
        "none",
        f"所属题材「{ctx['concept']}」的领涨股尚未出现 2 只以上自高点回撤超过 2.5% 的退潮形态。",
        metrics,
    )


def _lookup_name(db, symbol: str) -> str:
    try:
        from src.platform.persistence.models import Stock, StockName

        row = db.query(Stock.name).filter(Stock.symbol == symbol).first()
        if row and row[0]:
            return str(row[0])
        row = db.query(StockName.name).filter(StockName.symbol == symbol).first()
        if row and row[0]:
            return str(row[0])
    except Exception:  # noqa: BLE001
        pass
    return ""


def _daily_prev_close(db, symbol: str, trade_date: str) -> float | None:
    if not trade_date:
        return None
    try:
        value = db.execute(
            text(
                "SELECT close FROM daily_bars WHERE symbol=:symbol AND trade_date < :day "
                "ORDER BY trade_date DESC LIMIT 1"
            ),
            {"symbol": symbol, "day": trade_date},
        ).scalar()
        return _num(value)
    except Exception:  # noqa: BLE001
        return None


def _load_stock_concepts(
    db,
    symbol: str,
    trade_date: str,
    sector_name: str | None,
) -> tuple[str, list[str], dict[str, set[str]]]:
    try:
        day = None
        if trade_date:
            day = db.execute(
                text(
                    "SELECT MAX(trade_date) FROM screener_concept_members "
                    "WHERE trade_date <= :day"
                ),
                {"day": trade_date},
            ).scalar()
        if not day:
            day = db.execute(
                text("SELECT MAX(trade_date) FROM screener_concept_members")
            ).scalar()
        if not day:
            return "", [], {}
        day_text = str(day)
        names: list[str] = []
        if sector_name:
            like = f"%{sector_name.strip()}%"
            names = [
                str(row[0])
                for row in db.execute(
                    text(
                        "SELECT DISTINCT concept_name FROM screener_concept_members "
                        "WHERE trade_date=:day AND concept_name LIKE :hint "
                        "ORDER BY concept_name LIMIT 2"
                    ),
                    {"day": day_text, "hint": like},
                ).all()
                if row[0]
            ]
        if not names:
            names = [
                str(row[0])
                for row in db.execute(
                    text(
                        "SELECT concept_name FROM screener_concept_members "
                        "WHERE trade_date=:day AND symbol=:symbol "
                        "ORDER BY concept_rank ASC, concept_name ASC LIMIT 3"
                    ),
                    {"day": day_text, "symbol": symbol},
                ).all()
                if row[0]
            ]
        members: dict[str, set[str]] = {}
        for name in names:
            members[name] = {
                str(row[0])
                for row in db.execute(
                    text(
                        "SELECT symbol FROM screener_concept_members "
                        "WHERE trade_date=:day AND concept_name=:name"
                    ),
                    {"day": day_text, "name": name},
                ).all()
                if row[0]
            }
        return day_text, names, members
    except Exception:  # noqa: BLE001
        logger.debug("[卖出纪律] 读取题材成分失败", exc_info=True)
        return "", [], {}


def _quote_context(
    row: dict[str, Any] | None,
    *,
    bars: list[dict[str, Any]],
    prev_close_fallback: float | None,
    name_fallback: str,
    symbol: str,
) -> dict[str, Any]:
    row = row or {}
    price = _num(row.get("price") if row.get("price") is not None else row.get("current_price"))
    if price is None and bars:
        price = _num(bars[-1]["close"])
    prev_close = _num(row.get("prev_close")) or prev_close_fallback
    open_price = _num(row.get("open_price") if row.get("open_price") is not None else row.get("open"))
    if open_price is None and bars:
        open_price = _num(bars[0]["open"])
    high = _num(row.get("high_price") if row.get("high_price") is not None else row.get("high"))
    if high is None and bars:
        high = max(bar["high"] for bar in bars)
    low = _num(row.get("low_price") if row.get("low_price") is not None else row.get("low"))
    if low is None and bars:
        low = min(bar["low"] for bar in bars)
    change_pct = _num(row.get("change_pct"))
    if change_pct is None and price and prev_close:
        change_pct = (price / prev_close - 1.0) * 100.0
    return {
        "symbol": symbol,
        "name": str(row.get("name") or name_fallback or symbol),
        "price": price,
        "prev_close": prev_close,
        "open": open_price,
        "high": high,
        "low": low,
        "change_pct": change_pct,
        "is_st": bool(row.get("is_st")) or _is_st(str(row.get("name") or name_fallback)),
    }


def _build_result(
    *,
    symbol: str,
    name: str,
    trade_date: str,
    now: datetime,
    quote: dict[str, Any],
    bars: list[dict[str, Any]],
    bars_source: str,
    signals: list[dict[str, Any]],
    concepts: list[str],
    concept_day: str,
    sector_contexts: list[dict[str, Any]],
    market_rows_source: str | None,
    missing_data: list[str],
    data_notes: list[str],
) -> dict[str, Any]:
    triggered = [item for item in signals if item["status"] == "triggered"]
    watches = [item for item in signals if item["status"] == "watch"]
    unavailable = [item for item in signals if item["status"] == "unavailable"]
    if triggered:
        verdict = "触发撤退信号"
    elif len(unavailable) >= 4:
        verdict = "数据不足"
    elif watches:
        verdict = "暂未触发，需观察"
    else:
        verdict = "未触发明显撤退信号"
    headline = f"{name}（{symbol}）六条撤退信号：触发 {len(triggered)} 条、观察 {len(watches)} 条、数据不足 {len(unavailable)} 条"
    if triggered:
        headline += "；触发：" + "、".join(item["label"] for item in triggered)
    return {
        "symbol": symbol,
        "name": name,
        "market": "CN",
        "trade_date": trade_date or None,
        "as_of": now.isoformat(timespec="seconds"),
        "ready": bool(bars),
        "quote": {
            key: (_round(value) if isinstance(value, float) else value)
            for key, value in quote.items()
            if key in {"symbol", "name", "price", "prev_close", "open", "high", "low", "change_pct"}
        },
        "signals": signals,
        "triggered": [
            {"code": item["code"], "label": item["label"], "evidence": item["evidence"]}
            for item in triggered
        ],
        "triggered_count": len(triggered),
        "watch_count": len(watches),
        "unavailable_count": len(unavailable),
        "verdict": verdict,
        "headline": headline,
        "discipline_question": "当初买入的理由现在还成立吗？",
        "risk_note": "仅为超短线卖出纪律的规则化检查，基于公开行情近似识别，不构成投资建议；学纪律，不跟票。",
        "discipline_note": "纪律来自用户转述的短线交易观点（冲高回落、炸板未封、个股掉队、跌破前低、板块退潮、高开低走）。",
        "data_source": {
            "quote": "全市场实时快照" if market_rows_source == "live" else ("单股实时行情" if quote else "无"),
            "intraday": bars_source,
            "sector": market_rows_source if market_rows_source else None,
            "concept_day": concept_day or None,
            "concepts_checked": concepts,
        },
        "sector_contexts": sector_contexts,
        "missing_data": missing_data,
        "data_notes": data_notes,
    }


def evaluate_sell_discipline(
    symbol: str,
    *,
    market: str = "CN",
    sector_name: str | None = None,
    db=None,
) -> dict[str, Any]:
    """Evaluate the six retreat rules for one A-share symbol."""
    code = str(symbol or "").strip().upper()
    if not code:
        raise ValueError("symbol is required")
    if str(market or "CN").strip().upper() != "CN":
        raise ValueError("sell discipline currently supports CN A-shares only")
    own_db = db is None
    session = db if db is not None else SessionLocal()
    try:
        now = datetime.now(TZ)
        missing_data: list[str] = []
        notes: list[str] = [
            "个股掉队/板块退潮按所属题材（概念）成分股的实时快照近似计算；领涨股按日内最高涨幅识别，并非官方龙头名单。"
        ]
        name = _lookup_name(session, code)

        raw_bars = []
        try:
            raw_bars = _load_minute_bars(code)
        except Exception:  # noqa: BLE001
            logger.warning("[卖出纪律] 分钟K获取失败 symbol=%s", code, exc_info=True)
        trade_date, bars = _normalize_minute_bars(raw_bars)
        bars_source = "1分钟K线"
        intraday_prev_close = None
        if not bars:
            try:
                points, intraday_prev_close = _load_intraday_points(code)
                bars = _bars_from_intraday_points(points)
                if bars:
                    bars_source = "当日分时点（缺少分钟高低明细）"
                    trade_date = bars[0].get("date") or trade_date
                else:
                    bars_source = "无可用分时"
            except Exception:  # noqa: BLE001
                logger.warning("[卖出纪律] 分时点获取失败 symbol=%s", code, exc_info=True)
                bars_source = "无可用分时"
        if not bars:
            missing_data.append("分钟 K 与分时接口均未返回可用数据。")
        if not trade_date:
            try:
                from src.modules.screener.snapshot import latest_trade_date

                trade_date = latest_trade_date().isoformat()
            except Exception:  # noqa: BLE001
                trade_date = now.date().isoformat()

        concept_day, concepts, concept_members = _load_stock_concepts(
            session, code, trade_date, sector_name
        )
        if sector_name and not concepts:
            missing_data.append(f"未找到与「{sector_name}」匹配的题材成分。")
        elif not concepts:
            missing_data.append("未找到该股所属题材/板块成分，无法确认个股掉队与板块退潮。")

        rows_by_symbol: dict[str, dict[str, Any]] = {}
        market_rows_source: str | None = None
        if concept_members:
            try:
                full_rows = _load_full_market_rows()
                rows_by_symbol = {
                    str(row.get("symbol") or ""): row
                    for row in full_rows or []
                    if row.get("symbol")
                }
                if rows_by_symbol:
                    market_rows_source = "全市场实时快照"
                else:
                    missing_data.append("全市场实时快照为空。")
            except Exception:  # noqa: BLE001
                logger.warning("[卖出纪律] 全市场快照获取失败", exc_info=True)
                missing_data.append("全市场实时快照不可用，板块信号无法计算。")
        quote_row = rows_by_symbol.get(code)
        if quote_row is None:
            try:
                quote_rows = _load_quote_rows(code)
                quote_row = next(
                    (row for row in quote_rows if str(row.get("symbol") or "") == code),
                    quote_rows[0] if quote_rows else None,
                )
            except Exception:  # noqa: BLE001
                logger.warning("[卖出纪律] 单股行情获取失败 symbol=%s", code, exc_info=True)
        prev_fallback = intraday_prev_close or _daily_prev_close(session, code, trade_date)
        quote = _quote_context(
            quote_row,
            bars=bars,
            prev_close_fallback=prev_fallback,
            name_fallback=name,
            symbol=code,
        )
        name = quote.get("name") or name or code
        if not quote_row and bars:
            missing_data.append("实时快照不可用，价格来自分钟线/分时序列。")

        stock_metrics = _stock_intraday_metrics(bars, quote) if bars else {}
        stock_metrics["change_pct"] = quote.get("change_pct")
        sector_contexts: list[dict[str, Any]] = []
        if bars and rows_by_symbol and concept_members:
            sector_contexts = _build_concept_contexts(
                code,
                quote.get("change_pct"),
                stock_metrics,
                concept_members,
                rows_by_symbol,
            )
        signals: list[dict[str, Any]] = []
        if not bars:
            for item in RETREAT_RULES:
                signals.append(
                    _signal(item["code"], "unavailable", "分时数据不可用，无法检查该信号。")
                )
        else:
            signals.append(_surge_fade_signal(bars))
            signals.append(_limit_open_failed_signal(bars, quote, code, name))
            signals.append(_sector_laggard_signal(sector_contexts, stock_metrics))
            signals.append(_break_prior_low_signal(bars))
            signals.append(_sector_ebb_signal(sector_contexts))
            signals.append(_gap_up_fade_signal(bars, quote))

        if concept_members and not any(
            not ctx.get("insufficient") for ctx in sector_contexts
        ):
            missing_data.append("所属题材有效成分股不足 3 只，板块相关信号数据不足。")
        if bars and bars_source != "1分钟K线":
            notes.append("当前只有分时价格点，缺少分钟高低明细，炸板回封等需要高低点的判断会降级。")

        return _build_result(
            symbol=code,
            name=name,
            trade_date=trade_date,
            now=now,
            quote=quote,
            bars=bars,
            bars_source=bars_source,
            signals=signals,
            concepts=concepts,
            concept_day=concept_day,
            sector_contexts=sector_contexts,
            market_rows_source="live" if rows_by_symbol and market_rows_source else None,
            missing_data=missing_data,
            data_notes=notes,
        )
    finally:
        if own_db:
            session.close()
