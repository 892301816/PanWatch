"""首页市场脉搏：个股异动池、主力资金分时与宽基 ETF 申赎汇总。"""

from __future__ import annotations

import logging
import threading
import time
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any
from zoneinfo import ZoneInfo

logger = logging.getLogger(__name__)
TZ = ZoneInfo("Asia/Shanghai")

_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0 Safari/537.36"
)
_FFLOW_URL = "https://push2.eastmoney.com/api/qt/stock/fflow/kline/get"
_FFLOW_DELAY_URL = "https://push2delay.eastmoney.com/api/qt/stock/fflow/kline/get"
_FFLOW_HEADERS = {"User-Agent": _UA, "Referer": "https://quote.eastmoney.com/"}
_FFLOW_FIELDS = "f51,f52,f53,f54,f55,f56"
_FFLOW_INDEXES = (("1.000001", "sh", "上证"), ("0.399001", "sz", "深证"))

_MOVERS_CACHE: tuple[float, dict[str, Any]] | None = None
_MAIN_CACHE: tuple[float, dict[str, Any]] | None = None
_LOCK = threading.Lock()
MOVERS_CACHE_TTL_S = 15
MAIN_FLOW_CACHE_TTL_S = 15


def _now() -> datetime:
    return datetime.now(TZ)


def _round(value: float | None, digits: int = 2) -> float | None:
    return round(float(value), digits) if value is not None else None


def clear_caches() -> None:
    global _MOVERS_CACHE, _MAIN_CACHE
    with _LOCK:
        _MOVERS_CACHE = None
        _MAIN_CACHE = None


def _value(item: Any, key: str, default: Any = None) -> Any:
    if isinstance(item, dict):
        return item.get(key, default)
    return getattr(item, key, default)


def _mover_row(item: Any, kind: str) -> dict[str, Any]:
    code = str(_value(item, "code", "") or "").strip()
    name = str(_value(item, "name", "") or "").strip()
    days = int(_value(item, "limit_up_days", 0) or 0)
    pct = _value(item, "change_pct", None)
    if kind == "limit_up":
        tag = "涨停"
        board = "首板" if days <= 1 else f"{days}连板"
    elif kind == "limit_down":
        tag = "跌停"
        board = "跌停" if days <= 1 else f"{days}连跌"
    else:
        tag = "炸板"
        board = f"{days}连板" if days > 1 else "首板"
    return {
        "symbol": code,
        "name": name or code,
        "change_pct": _round(float(pct)) if pct is not None else None,
        "tag": tag,
        "board": board,
        "industry": str(_value(item, "industry", "") or "").strip(),
        "first_seal_time": str(_value(item, "first_seal_time", "") or "").strip(),
        "break_count": int(_value(item, "break_count", 0) or 0),
        "limit_up_days": days,
    }


def _sort_movers(rows: list[dict[str, Any]], kind: str) -> list[dict[str, Any]]:
    if kind == "limit_down":
        ordered = sorted(
            rows,
            key=lambda row: (-row["limit_up_days"], row["change_pct"] if row["change_pct"] is not None else 0, row["symbol"]),
        )
    elif kind == "broken":
        ordered = sorted(
            rows,
            key=lambda row: (-row["limit_up_days"], -row["break_count"], row["first_seal_time"] or "99:99:99", row["symbol"]),
        )
    else:
        ordered = sorted(
            rows,
            key=lambda row: (-row["limit_up_days"], row["first_seal_time"] or "99:99:99", row["symbol"]),
        )
    return ordered[:20]


def build_movers_payload(
    day: str,
    zt: list[Any],
    zb: list[Any],
    dt: list[Any],
    *,
    source: str = "eastmoney",
    warnings: list[str] | None = None,
    updated_at: str | None = None,
) -> dict[str, Any]:
    limit_up = _sort_movers([_mover_row(row, "limit_up") for row in zt], "limit_up")
    limit_down = _sort_movers([_mover_row(row, "limit_down") for row in dt], "limit_down")
    broken = _sort_movers([_mover_row(row, "broken") for row in zb], "broken")
    return {
        "available": bool(limit_up or limit_down or broken),
        "trade_date": day,
        "source": source,
        "updated_at": updated_at or _now().isoformat(timespec="seconds"),
        "counts": {
            "limit_up": len(zt),
            "limit_down": len(dt),
            "broken": len(zb),
        },
        "limit_up": limit_up,
        "limit_down": limit_down,
        "broken": broken,
        "warnings": list(warnings or []),
    }


def _fetch_live_movers() -> dict[str, Any] | None:
    from src.platform.marketdata.marketdata_client import get_market_data

    md = get_market_data()
    today = _now().date()
    for offset in range(0, 20):
        day = today - timedelta(days=offset)
        if day.weekday() >= 5:
            continue
        try:
            zt = md.zt_pool(date=day.strftime("%Y%m%d"), limit=200)
        except Exception as exc:  # noqa: BLE001
            logger.warning("[首页脉搏] 涨停池获取失败: %s", exc)
            return None
        if not zt:
            continue
        warnings: list[str] = []
        try:
            zb = md.zb_pool(date=day.strftime("%Y%m%d"), limit=200)
        except Exception as exc:  # noqa: BLE001
            zb = []
            warnings.append(f"炸板池暂不可用: {str(exc)[:80]}")
        try:
            dt = md.dt_pool(date=day.strftime("%Y%m%d"), limit=200)
        except Exception as exc:  # noqa: BLE001
            dt = []
            warnings.append(f"跌停池暂不可用: {str(exc)[:80]}")
        return build_movers_payload(day.isoformat(), zt, zb, dt, warnings=warnings)
    return None


def _db_limit_up_movers() -> dict[str, Any] | None:
    try:
        from sqlalchemy import text

        from src.platform.persistence.database import SessionLocal

        with SessionLocal() as db:
            day = db.execute(text("SELECT MAX(trade_date) FROM limit_up_pool")).scalar()
            if not day:
                return None
            rows = db.execute(
                text(
                    "SELECT symbol, name, change_pct, limit_up_days, first_seal_time, "
                    "break_count, industry FROM limit_up_pool WHERE trade_date = :day "
                    "ORDER BY limit_up_days DESC, first_seal_time ASC"
                ),
                {"day": day},
            ).fetchall()
        items = [
            SimpleNamespace(
                code=row[0],
                name=row[1],
                change_pct=row[2],
                limit_up_days=row[3],
                first_seal_time=row[4],
                break_count=row[5],
                industry=row[6],
            )
            for row in rows
        ]
        if not items:
            return None
        payload = build_movers_payload(
            str(day),
            items,
            [],
            [],
            source="limit_up_pool",
            warnings=["实时个股异动接口暂不可用，已回退本地涨停池（仅含涨停）"],
        )
        payload["partial"] = True
        return payload
    except Exception as exc:  # noqa: BLE001
        logger.warning("[首页脉搏] 本地涨停池回退失败: %s", exc)
        return None


def get_movers(*, force: bool = False) -> dict[str, Any]:
    global _MOVERS_CACHE
    now = time.monotonic()
    with _LOCK:
        if not force and _MOVERS_CACHE and now - _MOVERS_CACHE[0] < MOVERS_CACHE_TTL_S:
            return _MOVERS_CACHE[1]
    payload = _fetch_live_movers()
    if payload is None:
        payload = _db_limit_up_movers()
    if payload is None:
        payload = {
            "available": False,
            "trade_date": "",
            "source": "",
            "updated_at": _now().isoformat(timespec="seconds"),
            "counts": {"limit_up": 0, "limit_down": 0, "broken": 0},
            "limit_up": [],
            "limit_down": [],
            "broken": [],
            "warnings": ["个股异动池暂不可用，请稍后重试"],
        }
    with _LOCK:
        _MOVERS_CACHE = (time.monotonic(), payload)
    return payload


def parse_fflow_payload(payload: Any) -> tuple[str | None, dict[str, float]]:
    """Parse Eastmoney minute fund-flow klines into latest-day time→main(亿元)."""
    if not isinstance(payload, dict):
        return None, {}
    lines = ((payload.get("data") or {}).get("klines")) or []
    by_day: dict[str, dict[str, float]] = {}
    for line in lines:
        parts = str(line).split(",")
        if len(parts) < 2:
            continue
        stamp = parts[0].strip()
        day, _, clock = stamp.partition(" ")
        if len(day) != 10 or len(clock) < 4:
            continue
        try:
            value = float(parts[1]) / 1e8
        except (TypeError, ValueError):
            continue
        by_day.setdefault(day, {})[clock[:5]] = round(value, 2)
    if not by_day:
        return None, {}
    latest = max(by_day)
    return latest, by_day[latest]


def _fetch_fflow(secid: str) -> tuple[str | None, dict[str, float], str | None]:
    from marketdata.http import market_get

    params = {
        "lmt": 0,
        "klt": 1,
        "secid": secid,
        "fields1": "f1,f2,f3,f7",
        "fields2": _FFLOW_FIELDS,
    }
    last_error: str | None = None
    for url, host_key in ((_FFLOW_URL, "push2.eastmoney.com"), (_FFLOW_DELAY_URL, "push2delay.eastmoney.com")):
        try:
            data = market_get(
                url,
                host_key=host_key,
                params=params,
                headers=_FFLOW_HEADERS,
                parse="json",
                timeout=8,
                retries=1,
                min_interval_s=0.1,
                log_label="东财指数资金流",
            )
        except Exception as exc:  # noqa: BLE001
            last_error = str(exc)
            continue
        if data:
            day, points = parse_fflow_payload(data)
            if day and points:
                return day, points, None
    return None, {}, last_error or "资金流数据为空"


def build_main_flow_payload(
    sh_day: str | None,
    sh_points: dict[str, float],
    sz_day: str | None,
    sz_points: dict[str, float],
    *,
    updated_at: str | None = None,
) -> dict[str, Any]:
    days = [day for day in (sh_day, sz_day) if day]
    if not days:
        return {
            "available": False,
            "trade_date": None,
            "updated_at": updated_at or _now().isoformat(timespec="seconds"),
            "series": [],
            "warnings": ["主力资金分时暂不可用"],
        }
    day = max(days)
    warnings: list[str] = []
    if sh_day != day:
        sh_points = {}
        warnings.append("上证资金流日期不一致")
    if sz_day != day:
        sz_points = {}
        warnings.append("深证资金流日期不一致")
    times = sorted(set(sh_points) | set(sz_points))
    series: list[dict[str, Any]] = []
    for clock in times:
        sh = sh_points.get(clock)
        sz = sz_points.get(clock)
        if sh is None and sz is None:
            continue
        total = round((sh or 0.0) + (sz or 0.0), 2)
        series.append({"time": clock, "sh": sh, "sz": sz, "total": total})
    last = series[-1] if series else None
    return {
        "available": bool(series),
        "trade_date": day,
        "updated_at": updated_at or _now().isoformat(timespec="seconds"),
        "sh_main_net_inflow": last["sh"] if last else None,
        "sz_main_net_inflow": last["sz"] if last else None,
        "main_net_inflow": last["total"] if last else None,
        "is_today": day == _now().date().isoformat(),
        "series": series,
        "warnings": warnings,
    }


def get_main_flow(*, force: bool = False) -> dict[str, Any]:
    global _MAIN_CACHE
    now = time.monotonic()
    with _LOCK:
        if not force and _MAIN_CACHE and now - _MAIN_CACHE[0] < MAIN_FLOW_CACHE_TTL_S:
            return _MAIN_CACHE[1]
    sh_day, sh_points, sh_error = _fetch_fflow(_FFLOW_INDEXES[0][0])
    sz_day, sz_points, sz_error = _fetch_fflow(_FFLOW_INDEXES[1][0])
    payload = build_main_flow_payload(sh_day, sh_points, sz_day, sz_points)
    if not payload["available"]:
        payload["warnings"].extend(
            [item for item in (sh_error, sz_error) if item]
        )
    with _LOCK:
        if not payload["available"] and _MAIN_CACHE:
            old = dict(_MAIN_CACHE[1])
            old["stale"] = True
            return old
        _MAIN_CACHE = (time.monotonic(), payload)
    return payload


def get_home_pulse() -> dict[str, Any]:
    """Homepage pulse: one call for the three compact market cards."""
    from src.modules.market import etf_flow

    movers = get_movers()
    main_flow = get_main_flow()
    etf = etf_flow.get_cached_payload()
    return {
        "as_of": _now().isoformat(timespec="seconds"),
        "movers": movers,
        "main_flow": main_flow,
        "etf_flow": etf,
    }
