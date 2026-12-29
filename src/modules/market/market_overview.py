"""A 股大盘概览：主要指数、涨跌家数、涨跌停和成交额。

供助手工具和其他 Agent 复用；实时全市场快照不可用时回退本地快照，
并在结果中标明来源与缺口，不把缺失数据伪装成 0。
"""

from __future__ import annotations

import logging
from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP
from typing import Any
from zoneinfo import ZoneInfo

logger = logging.getLogger(__name__)
TZ = ZoneInfo("Asia/Shanghai")
MIN_COMPLETE_MARKET_ROWS = 4500

CN_INDICES = (
    ("sh000001", "000001", "上证指数"),
    ("sz399001", "399001", "深证成指"),
    ("sz399006", "399006", "创业板指"),
)


def _num(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number or number in (float("inf"), float("-inf")):
        return None
    return number


def _round(value: Any, digits: int = 2) -> float | None:
    number = _num(value)
    return round(number, digits) if number is not None else None


def _index_quotes() -> list[dict[str, Any]]:
    from src.platform.marketdata.marketdata_client import get_market_data

    return get_market_data().index_quotes([item[0] for item in CN_INDICES]) or []


def _live_market_rows() -> list[dict[str, Any]]:
    from src.modules.market.intraday_movements import fetch_snapshot_rows

    return fetch_snapshot_rows()


def _local_market_rows() -> tuple[str, list[dict[str, Any]]]:
    from sqlalchemy import func

    from src.platform.persistence.database import SessionLocal
    from src.platform.persistence.models import ScreenerSnapshot

    db = SessionLocal()
    try:
        day = db.query(func.max(ScreenerSnapshot.trade_date)).scalar()
        if not day:
            return "", []
        rows = (
            db.query(ScreenerSnapshot)
            .filter(ScreenerSnapshot.trade_date == day)
            .all()
        )
        return str(day), [
            {
                "symbol": row.symbol,
                "name": row.name or row.symbol,
                "price": row.price,
                "prev_close": row.prev_close,
                "change_pct": row.change_pct,
                "amount": row.amount,
                "is_st": bool(row.is_st),
                "is_suspended": bool(row.is_suspended),
                "high_price": row.high_price,
                "low_price": row.low_price,
                "open_price": row.open_price,
            }
            for row in rows
            if (row.market or "CN") == "CN"
        ]
    finally:
        db.close()


def _limit_ratio(symbol: str, name: str, is_st: bool = False) -> float:
    code = str(symbol or "").strip()
    if code.startswith(("300", "301", "688", "689")):
        return 0.20
    if code.startswith(("4", "8", "92")):
        return 0.30
    if is_st or "ST" in str(name or "").upper().replace(" ", ""):
        return 0.05
    return 0.10


def _limit_price(price: float, ratio: float) -> float:
    value = Decimal(str(price)) * (Decimal("1") + Decimal(str(ratio)))
    return float(value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def _build_breadth(rows: list[dict[str, Any]]) -> dict[str, Any] | None:
    valid: list[dict[str, Any]] = []
    for row in rows:
        change = _num(row.get("change_pct"))
        price = _num(row.get("price"))
        if change is None or price is None or price <= 0:
            continue
        valid.append(row)
    if not valid:
        return None

    up = down = flat = 0
    limit_up = limit_down = 0
    total_amount = 0.0
    for row in valid:
        change = _num(row.get("change_pct")) or 0.0
        if change > 0:
            up += 1
        elif change < 0:
            down += 1
        else:
            flat += 1
        total_amount += _num(row.get("amount")) or 0.0
        price = _num(row.get("price"))
        prev_close = _num(row.get("prev_close"))
        if price and prev_close and prev_close > 0:
            ratio = _limit_ratio(
                str(row.get("symbol") or ""),
                str(row.get("name") or ""),
                bool(row.get("is_st")),
            )
            up_limit = _limit_price(prev_close, ratio)
            down_limit = _limit_price(prev_close, -ratio)
            if price >= up_limit - 0.005:
                limit_up += 1
            elif price <= down_limit + 0.005:
                limit_down += 1

    def _brief(row: dict[str, Any]) -> dict[str, Any]:
        return {
            "symbol": str(row.get("symbol") or ""),
            "name": str(row.get("name") or row.get("symbol") or ""),
            "price": _round(row.get("price")),
            "change_pct": _round(row.get("change_pct")),
        }

    gainers = sorted(valid, key=lambda item: _num(item.get("change_pct")) or -999.0, reverse=True)
    decliners = sorted(valid, key=lambda item: _num(item.get("change_pct")) or 999.0)
    total = len(valid)
    return {
        "total": total,
        "up": up,
        "down": down,
        "flat": flat,
        "up_ratio_pct": round(up / total * 100, 1) if total else None,
        "limit_up": limit_up,
        "limit_down": limit_down,
        "total_amount_yi": round(total_amount / 1e8, 1) if total_amount else None,
        "top_gainers": [_brief(item) for item in gainers[:5]],
        "top_decliners": [_brief(item) for item in decliners[:5]],
        "limit_count_note": "涨跌停家数按昨收与板块涨跌幅限制近似统计，未剔除新股/特殊无涨跌幅限制情形。",
    }


def _resolve_indices(raw_quotes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    by_symbol = {
        str(item.get("symbol") or "").strip(): item for item in raw_quotes
    }
    result: list[dict[str, Any]] = []
    for _tencent_symbol, symbol, name in CN_INDICES:
        quote = by_symbol.get(symbol) or {}
        result.append(
            {
                "symbol": symbol,
                "name": str(quote.get("name") or name),
                "current_price": _round(quote.get("current_price")),
                "change_pct": _round(quote.get("change_pct")),
                "change_amount": _round(quote.get("change_amount")),
                "prev_close": _round(quote.get("prev_close")),
                "available": bool(quote),
            }
        )
    return result


def build_market_overview() -> dict[str, Any]:
    """Build a compact A-share market overview from live sources with fallbacks."""
    now = datetime.now(TZ)
    issues: list[str] = []
    sources: list[str] = []

    try:
        raw_indices = _index_quotes()
    except Exception:  # noqa: BLE001
        logger.warning("[大盘概览] 指数行情获取失败", exc_info=True)
        raw_indices = []
    indices = _resolve_indices(raw_indices)
    if any(item["available"] for item in indices):
        sources.append("腾讯指数行情")
    else:
        issues.append("主要指数行情暂时不可用。")

    rows: list[dict[str, Any]] = []
    breadth_source = ""
    trade_date = ""
    try:
        rows = _live_market_rows()
        if rows:
            breadth_source = "全市场实时快照"
            sources.append("新浪全市场快照")
            try:
                from src.modules.screener.snapshot import latest_trade_date

                trade_date = latest_trade_date().isoformat()
            except Exception:  # noqa: BLE001
                trade_date = now.date().isoformat()
    except Exception:  # noqa: BLE001
        logger.warning("[大盘概览] 实时全市场快照获取失败", exc_info=True)
        rows = []
    if not rows:
        try:
            day, rows = _local_market_rows()
            if rows:
                trade_date = day
                breadth_source = "本地全市场快照（可能非实时）"
                sources.append("PanWatch 本地快照")
                issues.append("实时全市场快照不可用，涨跌家数采用本地最近快照。")
        except Exception:  # noqa: BLE001
            logger.warning("[大盘概览] 本地快照读取失败", exc_info=True)
            rows = []
    breadth = _build_breadth(rows) if rows else None
    if breadth is None:
        issues.append("全市场涨跌家数不可用。")
    elif breadth["total"] < MIN_COMPLETE_MARKET_ROWS:
        issues.append(
            f"全市场快照仅返回 {breadth['total']} 只股票，可能不完整，涨跌家数/成交额仅供参考。"
        )

    return {
        "market": "CN",
        "as_of": now.isoformat(timespec="seconds"),
        "trade_date": trade_date or None,
        "indices": indices,
        "breadth": breadth,
        "breadth_source": breadth_source or None,
        "sources": sources,
        "data_issues": issues,
    }
