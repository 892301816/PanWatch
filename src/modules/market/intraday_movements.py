"""全市场盘中异动：确定性规则扫描 + 分钟 K 确认 + 事件化持久化。

只负责“发现和提醒”，不做大模型分析。完整分析仍由 intraday_monitor 对
选中的个股执行；本模块提供一键转交分析的入口。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import statistics
import threading
import time
from collections import deque
from datetime import datetime, time as dtime, timedelta, timezone
from typing import Any, Callable
from zoneinfo import ZoneInfo

from sqlalchemy import func, text, update

from src.platform.persistence.database import SessionLocal
from src.platform.persistence.models import (
    AppSettings,
    IntradayMovementEvent,
    NotifyChannel,
    StockName,
)

logger = logging.getLogger(__name__)
TZ = ZoneInfo("Asia/Shanghai")
SETTINGS_KEY = "intraday_movement_settings"
MAX_EVENTS_PER_DAY = 5000

EVENT_TYPES: dict[str, dict[str, str]] = {
    "straight_surge": {"label": "直线拉升", "direction": "opportunity"},
    "weak_to_strong": {"label": "弱转强", "direction": "opportunity"},
    "volume_breakout": {"label": "放量突破", "direction": "opportunity"},
    "sector_resonance": {"label": "板块共振", "direction": "opportunity"},
    "high_dive": {"label": "高台跳水", "direction": "risk"},
}

DEFAULT_SETTINGS: dict[str, Any] = {
    "enabled": True,
    "notify": True,
    "notify_event_types": list(EVENT_TYPES.keys()),
    "include_risk": True,
    "exclude_st": False,
    "exclude_chinext": False,
    "exclude_star": True,
    "cooldown_minutes": 20,
    "notify_min_score": 60,
    "max_alerts_per_scan": 3,
    "min_amount_yi": 0.5,
    "surge_3m_pct": 3.0,
    "surge_5m_pct": 4.0,
    "dive_3m_pct": -2.5,
    "weak_recover_pct": 3.0,
    "weak_min_change_pct": 1.0,
    "breakout_min_change_pct": 2.0,
    "breakout_min_vol_ratio": 1.3,
    "resonance_min_count": 3,
}

_INT_FIELDS = {"cooldown_minutes", "notify_min_score", "max_alerts_per_scan", "resonance_min_count"}
_BOOL_FIELDS = {
    "enabled",
    "notify",
    "include_risk",
    "exclude_st",
    "exclude_chinext",
    "exclude_star",
}

_SAMPLES: dict[str, deque[tuple[float, float, float, float]]] = {}
_SCAN_IN_FLIGHT = False
_CONTEXT_CACHE: dict[str, Any] = {"day": "", "loaded_at": 0.0, "data": None}
_STATUS: dict[str, Any] = {
    "last_checked_at": "",
    "last_scan_at": "",
    "last_event_at": "",
    "last_error": "",
    "last_summary": "",
    "last_scanned": 0,
    "last_candidates": 0,
    "last_created": 0,
    "last_pushed": 0,
}
_CONTEXT_LOCK = threading.RLock()


def _is_st_name(name: str | None) -> bool:
    """名称含 ST（*ST、S*ST 等）即按风险警示股处理。"""
    return "ST" in str(name or "").upper().replace(" ", "").replace("　", "")


def _board_of_symbol(symbol: str | None) -> str:
    code = str(symbol or "").strip()
    if code.startswith(("300", "301")):
        return "创业板"
    if code.startswith(("688", "689")):
        return "科创板"
    if code.startswith(("4", "8", "92")):
        return "北交所"
    return "主板"


def _now() -> datetime:
    return datetime.now(TZ)


def _iso(dt: datetime | None = None) -> str:
    return (dt or _now()).isoformat(timespec="seconds")


def reset_runtime_state() -> None:
    """测试/重载用：清空内存采样、缓存与状态（不影响数据库）。"""
    with _CONTEXT_LOCK:
        _SAMPLES.clear()
        _CONTEXT_CACHE.update({"day": "", "loaded_at": 0.0, "data": None})
        _STATUS.update(
            {
                "last_checked_at": "",
                "last_scan_at": "",
                "last_event_at": "",
                "last_error": "",
                "last_summary": "",
                "last_scanned": 0,
                "last_candidates": 0,
                "last_created": 0,
                "last_pushed": 0,
            }
        )


def _read_setting(db, key: str, default: str = "") -> str:
    row = db.query(AppSettings).filter(AppSettings.key == key).first()
    return str(row.value) if row is not None and row.value is not None else default


def _write_setting(db, key: str, value: str, description: str = "") -> None:
    row = db.query(AppSettings).filter(AppSettings.key == key).first()
    if row is None:
        db.add(AppSettings(key=key, value=value, description=description))
    else:
        row.value = value
        if description:
            row.description = description


def get_settings() -> dict[str, Any]:
    settings = dict(DEFAULT_SETTINGS)
    db = SessionLocal()
    try:
        raw = _read_setting(db, SETTINGS_KEY, "")
        if raw:
            try:
                saved = json.loads(raw)
                if isinstance(saved, dict):
                    for key in DEFAULT_SETTINGS:
                        if key in saved:
                            settings[key] = saved[key]
            except Exception:  # noqa: BLE001
                pass
    except Exception:  # noqa: BLE001
        pass
    finally:
        db.close()
    return _normalize_settings(settings)


def _normalize_settings(settings: dict[str, Any]) -> dict[str, Any]:
    out = dict(DEFAULT_SETTINGS)
    out.update({k: v for k, v in settings.items() if k in DEFAULT_SETTINGS})
    for key in _BOOL_FIELDS:
        if isinstance(out[key], str):
            out[key] = out[key].strip().lower() in {"1", "true", "yes", "on"}
        else:
            out[key] = bool(out[key])
    out["cooldown_minutes"] = max(5, min(120, int(out["cooldown_minutes"])))
    out["notify_min_score"] = max(30, min(95, int(out["notify_min_score"])))
    out["max_alerts_per_scan"] = max(1, min(10, int(out["max_alerts_per_scan"])))
    out["resonance_min_count"] = max(2, min(12, int(out["resonance_min_count"])))
    out["min_amount_yi"] = max(0.0, min(100.0, float(out["min_amount_yi"])))
    out["surge_3m_pct"] = max(0.5, min(15.0, float(out["surge_3m_pct"])))
    out["surge_5m_pct"] = max(0.5, min(20.0, float(out["surge_5m_pct"])))
    out["dive_3m_pct"] = max(-15.0, min(-0.5, float(out["dive_3m_pct"])))
    out["weak_recover_pct"] = max(0.5, min(20.0, float(out["weak_recover_pct"])))
    out["weak_min_change_pct"] = max(0.0, min(10.0, float(out["weak_min_change_pct"])))
    out["breakout_min_change_pct"] = max(0.5, min(15.0, float(out["breakout_min_change_pct"])))
    out["breakout_min_vol_ratio"] = max(0.5, min(10.0, float(out["breakout_min_vol_ratio"])))
    out["notify_event_types"] = _normalize_notify_event_types(out.get("notify_event_types"))
    return out


def _normalize_notify_event_types(value: Any) -> list[str]:
    """通知类型只接受已知事件；缺失/非法时保持旧版全选行为，显式 [] 表示不推送。"""
    valid = list(EVENT_TYPES)
    if value is None:
        return valid
    if isinstance(value, str):
        items = [part.strip() for part in value.split(",") if part.strip()]
    elif isinstance(value, (list, tuple, set)):
        items = list(value)
    else:
        return valid
    selected = {str(item).strip() for item in items}
    return [key for key in valid if key in selected]


def update_settings(patch: dict[str, Any]) -> dict[str, Any]:
    current = get_settings()
    for key, value in (patch or {}).items():
        if key in DEFAULT_SETTINGS and value is not None:
            current[key] = value
    current = _normalize_settings(current)
    db = SessionLocal()
    try:
        _write_setting(
            db,
            SETTINGS_KEY,
            json.dumps(current, ensure_ascii=False),
            "全市场盘中异动扫描与提醒设置",
        )
        db.commit()
    finally:
        db.close()
    return current


def is_trading_session(now: datetime | None = None) -> bool:
    now = now or _now()
    if now.tzinfo is None:
        now = now.replace(tzinfo=TZ)
    now = now.astimezone(TZ)
    try:
        from src.platform.scheduling.trading_calendar import is_trading_day

        if not is_trading_day("CN", now.date()):
            return False
    except Exception:  # noqa: BLE001
        if now.weekday() >= 5:
            return False
    hm = now.time().replace(second=0, microsecond=0)
    return (dtime(9, 30) <= hm <= dtime(11, 30)) or (dtime(13, 0) <= hm <= dtime(15, 0))


def fetch_snapshot_rows() -> list[dict[str, Any]]:
    """全市场快照。拆成独立函数，便于测试替换。"""
    from src.modules.screener import snapshot as screener_snapshot

    return screener_snapshot.fetch_full_market()


def fetch_minute_bars(symbol: str) -> list[dict[str, Any]]:
    """拉取单只股票最近的 1 分钟 K；失败返回空列表。"""
    try:
        from src.platform.marketdata.marketdata_client import get_market_data

        bars = get_market_data().minute_klines(symbol, market="CN", period="m1", count=30)
    except Exception as exc:  # noqa: BLE001
        logger.debug("[盘中异动] 分钟K确认失败 %s: %s", symbol, exc)
        return []
    out: list[dict[str, Any]] = []
    for bar in bars or []:
        if isinstance(bar, dict):
            getter = bar.get
        else:
            getter = lambda key, b=bar: getattr(b, key, None)
        try:
            close = float(getter("close"))
            if close <= 0:
                continue
            out.append(
                {
                    "date": str(getter("date") or getter("datetime") or ""),
                    "open": _safe_float(getter("open")),
                    "high": _safe_float(getter("high")),
                    "low": _safe_float(getter("low")),
                    "close": close,
                    "volume": _safe_float(getter("volume")) or 0.0,
                }
            )
        except (TypeError, ValueError):
            continue
    out.sort(key=lambda item: str(item.get("date") or ""))
    return out


def _safe_float(value: Any) -> float | None:
    try:
        out = float(value)
        return out if out == out else None
    except (TypeError, ValueError):
        return None


def _row_get(row: dict[str, Any], key: str, default: Any = None) -> Any:
    value = row.get(key, default)
    return default if value is None else value


def _load_precontext(day: str) -> dict[str, Any]:
    """名字、昨日涨停、题材成分；本地缓存 10 分钟，避免每 15 秒扫 43k 行。"""
    now_mono = time.monotonic()
    with _CONTEXT_LOCK:
        if (
            _CONTEXT_CACHE.get("day") == day
            and _CONTEXT_CACHE.get("data") is not None
            and now_mono - float(_CONTEXT_CACHE.get("loaded_at") or 0) < 600
        ):
            return _CONTEXT_CACHE["data"]
    db = SessionLocal()
    names: dict[str, str] = {}
    prev_limit: dict[str, int] = {}
    concept_map: dict[str, list[str]] = {}
    concept_sizes: dict[str, int] = {}
    try:
        try:
            for symbol, name in db.query(StockName.symbol, StockName.name).all():
                if symbol and name:
                    names[str(symbol)] = str(name)
        except Exception:  # noqa: BLE001
            pass
        try:
            prev_day = db.execute(
                text("SELECT MAX(trade_date) FROM limit_up_pool WHERE trade_date < :day"),
                {"day": day},
            ).scalar()
            if prev_day:
                for symbol, days in db.execute(
                    text(
                        "SELECT symbol, limit_up_days FROM limit_up_pool WHERE trade_date = :day"
                    ),
                    {"day": prev_day},
                ):
                    prev_limit[str(symbol)] = int(days or 0)
        except Exception:  # noqa: BLE001
            pass
        try:
            concept_day = db.execute(
                text(
                    "SELECT MAX(trade_date) FROM screener_concept_members WHERE trade_date <= :day"
                ),
                {"day": day},
            ).scalar()
            if concept_day:
                rows = db.execute(
                    text(
                        "SELECT symbol, concept_name FROM screener_concept_members "
                        "WHERE trade_date = :day"
                    ),
                    {"day": str(concept_day)},
                ).fetchall()
                for symbol, concept_name in rows:
                    name = str(concept_name or "").strip()
                    if not name:
                        continue
                    concept_sizes[name] = concept_sizes.get(name, 0) + 1
                    concept_map.setdefault(str(symbol), []).append(name)
        except Exception:  # noqa: BLE001
            pass
    finally:
        db.close()
    data = {
        "names": names,
        "prev_limit": prev_limit,
        "concept_map": concept_map,
        "concept_sizes": concept_sizes,
    }
    with _CONTEXT_LOCK:
        _CONTEXT_CACHE.update({"day": day, "loaded_at": now_mono, "data": data})
    return data


def _window_sample(
    samples: list[tuple[float, float, float, float]],
    now_ts: float,
    target_seconds: float,
    tolerance: float,
) -> tuple[float, float] | None:
    """在历史采样中找最接近 target_seconds 前的一笔，返回 (age, price)。"""
    best: tuple[float, float] | None = None
    best_diff = tolerance + 1.0
    for ts, price, _volume, _amount in samples:
        age = now_ts - ts
        if age <= 0:
            continue
        diff = abs(age - target_seconds)
        if diff < best_diff:
            best_diff = diff
            best = (age, price)
    if best is not None and best_diff <= tolerance and best[1] > 0:
        return best
    return None


def _window_change(
    samples: list[tuple[float, float, float, float]],
    price: float,
    now_ts: float,
    seconds: float,
) -> float | None:
    tol = max(20.0, seconds * 0.2)
    found = _window_sample(samples, now_ts, seconds, tol)
    if not found or price <= 0:
        return None
    return round((price / found[1] - 1.0) * 100.0, 2)


def _window_volume_ratio(
    samples: list[tuple[float, float, float, float]],
    current_volume: float,
    now_ts: float,
) -> float | None:
    """最近 3 分钟成交量 / 之前 3 分钟成交量；历史不足返回 None。"""
    old3 = _window_sample(samples, now_ts, 180.0, 36.0)
    old6 = _window_sample(samples, now_ts, 360.0, 50.0)
    if not old3 or not old6 or current_volume <= 0:
        return None
    vol3 = _volume_at_age(samples, now_ts, 180.0, 36.0)
    vol6 = _volume_at_age(samples, now_ts, 360.0, 50.0)
    if vol3 is None or vol6 is None:
        return None
    recent = current_volume - vol3
    prior = vol3 - vol6
    if prior <= 0 or recent <= 0:
        return None
    return round(recent / prior, 2)


def _volume_at_age(
    samples: list[tuple[float, float, float, float]],
    now_ts: float,
    target_seconds: float,
    tolerance: float,
) -> float | None:
    best: tuple[float, float] | None = None
    best_diff = tolerance + 1.0
    for ts, _price, volume, _amount in samples:
        age = now_ts - ts
        diff = abs(age - target_seconds)
        if age > 0 and diff < best_diff:
            best_diff = diff
            best = (age, volume)
    return best[1] if best is not None and best_diff <= tolerance else None


def _candidate(
    *,
    event_type: str,
    symbol: str,
    name: str,
    price: float,
    change_pct: float,
    amount: float,
    move_pct: float | None,
    sector: str,
    title: str,
    summary: str,
    metrics: dict[str, Any],
) -> dict[str, Any]:
    meta = EVENT_TYPES[event_type]
    return {
        "event_type": event_type,
        "label": meta["label"],
        "direction": meta["direction"],
        "symbol": symbol,
        "name": name or symbol,
        "sector": sector,
        "price": round(price, 3),
        "change_pct": round(change_pct, 2),
        "move_pct": move_pct,
        "amount": amount,
        "title": title,
        "summary": summary,
        "metrics": metrics,
        "confirmed": False,
        "kline_note": "",
        "score": 0,
    }


def detect_events(
    rows: list[dict[str, Any]],
    history: dict[str, deque[tuple[float, float, float, float]]],
    now: datetime,
    settings: dict[str, Any],
    *,
    names: dict[str, str] | None = None,
    prev_limit: dict[str, int] | None = None,
    concept_map: dict[str, list[str]] | None = None,
    concept_sizes: dict[str, int] | None = None,
) -> list[dict[str, Any]]:
    """纯规则检测（不访问数据库、不发通知），便于测试和复用。"""
    now_ts = now.timestamp()
    names = names or {}
    prev_limit = prev_limit or {}
    concept_map = concept_map or {}
    concept_sizes = concept_sizes or {}
    min_amount = float(settings.get("min_amount_yi") or 0.0) * 1e8
    events: list[dict[str, Any]] = []
    positives: list[dict[str, Any]] = []

    for row in rows:
        symbol = str(row.get("symbol") or "").strip()
        if not symbol:
            continue
        price = _safe_float(row.get("price"))
        prev_close = _safe_float(row.get("prev_close"))
        high = _safe_float(row.get("high_price"))
        low = _safe_float(row.get("low_price"))
        amount = _safe_float(row.get("amount")) or 0.0
        change_pct = _safe_float(row.get("change_pct"))
        name = str(row.get("name") or names.get(symbol) or symbol).strip()
        if (
            not price
            or price <= 0
            or not prev_close
            or prev_close <= 0
            or change_pct is None
            or amount < min_amount
            or row.get("is_suspended")
            or row.get("is_st")
            or _is_st_name(name)
        ):
            continue
        samples = list(history.get(symbol) or [])
        chg3 = _window_change(samples, price, now_ts, 180.0)
        chg5 = _window_change(samples, price, now_ts, 300.0)
        vol_ratio = _window_volume_ratio(samples, _safe_float(row.get("volume")) or 0.0, now_ts)
        low_pct = (low / prev_close - 1.0) * 100.0 if low and low > 0 else None
        recover_from_low = (price / low - 1.0) * 100.0 if low and low > 0 else None
        drop_from_high = (price / high - 1.0) * 100.0 if high and high > 0 else None
        sector = str(row.get("industry") or "").strip()

        # 先判断风险异动，避免下跌中的反抽被当成机会。
        if (
            settings.get("include_risk", True)
            and chg3 is not None
            and chg3 <= float(settings["dive_3m_pct"])
            and drop_from_high is not None
            and drop_from_high <= -2.0
        ):
            summary = (
                f"3分钟下跌 {chg3:+.2f}%，距日内高点 {drop_from_high:.2f}%；"
                f"现价 {price:.2f}，当日 {change_pct:+.2f}%。"
            )
            events.append(
                _candidate(
                    event_type="high_dive",
                    symbol=symbol,
                    name=name,
                    price=price,
                    change_pct=change_pct,
                    amount=amount,
                    move_pct=chg3,
                    sector=sector,
                    title=f"高台跳水 {chg3:+.2f}%",
                    summary=summary,
                    metrics={
                        "change_3m_pct": chg3,
                        "change_5m_pct": chg5,
                        "drop_from_high_pct": round(drop_from_high, 2),
                        "volume_ratio_window": vol_ratio,
                    },
                )
            )
            continue

        # 弱转强：先深水/低开，再收复昨收，且从日内低点明显回升。
        if (
            low_pct is not None
            and recover_from_low is not None
            and low_pct <= -1.0
            and change_pct >= float(settings["weak_min_change_pct"])
            and recover_from_low >= float(settings["weak_recover_pct"])
            and price > prev_close
        ):
            metrics = {
                "day_low_pct": round(low_pct, 2),
                "recover_from_low_pct": round(recover_from_low, 2),
                "change_3m_pct": chg3,
                "change_5m_pct": chg5,
                "volume_ratio_window": vol_ratio,
                "prev_limit_up_days": prev_limit.get(symbol, 0),
            }
            cand = _candidate(
                event_type="weak_to_strong",
                symbol=symbol,
                name=name,
                price=price,
                change_pct=change_pct,
                amount=amount,
                move_pct=recover_from_low,
                sector=sector,
                title="弱转强 · 收复昨收",
                summary=(
                    f"盘中最低 {low_pct:+.2f}% 后回升至 {change_pct:+.2f}%，"
                    f"较低点反弹 {recover_from_low:.2f}%，收复昨收；现价 {price:.2f}，成交额 {amount / 1e8:.2f} 亿。"
                ),
                metrics=metrics,
            )
            events.append(cand)
            positives.append(cand)
            continue

        surge3 = chg3 is not None and chg3 >= float(settings["surge_3m_pct"])
        surge5 = chg5 is not None and chg5 >= float(settings["surge_5m_pct"])
        if (surge3 or surge5) and change_pct >= 0 and price > prev_close:
            metrics = {
                "change_3m_pct": chg3,
                "change_5m_pct": chg5,
                "volume_ratio_window": vol_ratio,
                "drop_from_high_pct": round(drop_from_high, 2) if drop_from_high is not None else None,
            }
            label_move = chg3 if surge3 else chg5
            cand = _candidate(
                event_type="straight_surge",
                symbol=symbol,
                name=name,
                price=price,
                change_pct=change_pct,
                amount=amount,
                move_pct=label_move,
                sector=sector,
                title=f"直线拉升 {label_move:+.2f}%",
                summary=(
                    f"短时{'3分钟' if surge3 else '5分钟'}拉升 {label_move:+.2f}%，"
                    f"现价 {price:.2f}，当日 {change_pct:+.2f}%，成交额 {amount / 1e8:.2f} 亿。"
                ),
                metrics=metrics,
            )
            events.append(cand)
            positives.append(cand)
            continue

        if (
            change_pct >= float(settings["breakout_min_change_pct"])
            and high
            and price >= high * 0.995
            and price > prev_close
            and chg3 is not None
            and chg3 >= 0.6
            and (vol_ratio is None or vol_ratio >= float(settings["breakout_min_vol_ratio"]) * 0.7)
        ):
            metrics = {
                "change_3m_pct": chg3,
                "change_5m_pct": chg5,
                "volume_ratio_window": vol_ratio,
                "drop_from_high_pct": round(drop_from_high, 2) if drop_from_high is not None else 0.0,
            }
            cand = _candidate(
                event_type="volume_breakout",
                symbol=symbol,
                name=name,
                price=price,
                change_pct=change_pct,
                amount=amount,
                move_pct=chg3,
                sector=sector,
                title="放量突破 · 逼近日内高点",
                summary=(
                    f"当日 {change_pct:+.2f}%，距日内高点仅 {abs(drop_from_high or 0):.2f}%，"
                    f"3分钟变化 {chg3:+.2f}%{'' if vol_ratio is None else f'，短窗量比 {vol_ratio:.2f}'}；"
                    f"成交额 {amount / 1e8:.2f} 亿。"
                ),
                metrics=metrics,
            )
            events.append(cand)
            positives.append(cand)

    for cand in events:
        cand["score"] = _score_candidate(cand, settings, confirmed=False)

    # 板块/题材共振：同一题材内 >= 3 只候选同步异动，选其中最强的一只作为代表。
    resonance_events: list[dict[str, Any]] = []
    if concept_map and positives:
        groups: dict[str, list[dict[str, Any]]] = {}
        for cand in positives:
            for concept in concept_map.get(cand["symbol"], []):
                groups.setdefault(concept, []).append(cand)
        min_count = int(settings.get("resonance_min_count") or 3)
        ranked_groups: list[tuple[float, int, str, list[dict[str, Any]]]] = []
        for concept, members in groups.items():
            unique: dict[str, dict[str, Any]] = {}
            for member in members:
                unique[member["symbol"]] = member
            if len(unique) < min_count:
                continue
            size = max(len(unique), int(concept_sizes.get(concept) or len(unique)))
            ratio = len(unique) / size if size else 0.0
            if ratio < 0.02:
                continue
            ranked_groups.append((ratio, len(unique), concept, list(unique.values())))
        ranked_groups.sort(key=lambda item: (-item[1], -item[0], item[2]))
        used_symbols: set[str] = set()
        for ratio, count, concept, members in ranked_groups:
            members.sort(key=lambda item: item.get("score") or 0, reverse=True)
            leader = next((m for m in members if m["symbol"] not in used_symbols), None)
            if leader is None:
                continue
            used_symbols.add(leader["symbol"])
            metrics = {
                "concept": concept,
                "member_count": count,
                "concept_size": int(concept_sizes.get(concept) or count),
                "member_ratio_pct": round(ratio * 100, 2),
                "members": [m["name"] for m in members[:6]],
                "original_event": leader["event_type"],
            }
            cand = _candidate(
                event_type="sector_resonance",
                symbol=leader["symbol"],
                name=leader["name"],
                price=float(leader["price"]),
                change_pct=float(leader["change_pct"]),
                amount=float(leader["amount"]),
                move_pct=float(leader.get("move_pct") or 0.0),
                sector=concept,
                title=f"板块共振 · {concept} {count}只",
                summary=(
                    f"同一题材「{concept}」有 {count} 只同步异动（成分占比 {ratio * 100:.1f}%），"
                    f"代表：{'、'.join(m['name'] for m in members[:4])}。"
                ),
                metrics=metrics,
            )
            resonance_events.append(cand)
            if len(resonance_events) >= 3:
                break
    events.extend(resonance_events)

    for cand in events:
        cand["score"] = _score_candidate(cand, settings, confirmed=False)
    events.sort(key=lambda item: (item.get("direction") == "risk", -(item.get("score") or 0)))
    return events


def _score_candidate(cand: dict[str, Any], settings: dict[str, Any], *, confirmed: bool) -> int:
    kind = cand.get("event_type") or ""
    m = cand.get("metrics") or {}
    base = 50.0
    if kind == "straight_surge":
        base += abs(float(cand.get("move_pct") or 0.0)) * 5.0
        base += 5 if (cand.get("change_pct") or 0) > 0 else 0
        base += min(10.0, max(0.0, float(m.get("volume_ratio_window") or 0.0)) * 5.0)
    elif kind == "weak_to_strong":
        base += float(m.get("recover_from_low_pct") or 0.0) * 4.0
        base += 5 + (5 if int(m.get("prev_limit_up_days") or 0) > 0 else 0)
    elif kind == "volume_breakout":
        base += float(cand.get("change_pct") or 0.0) * 2.0
        base += min(12.0, max(0.0, float(m.get("volume_ratio_window") or 0.0)) * 5.0)
    elif kind == "sector_resonance":
        base = 55.0 + int(m.get("member_count") or 0) * 4.0 + min(8.0, float(m.get("member_ratio_pct") or 0.0) * 1.2)
    elif kind == "high_dive":
        base += abs(float(cand.get("move_pct") or 0.0)) * 5.0
        base += abs(float(m.get("drop_from_high_pct") or 0.0)) * 2.0
    if confirmed:
        base += 8.0
    return max(1, min(100, int(round(base))))


def confirm_with_minute(
    event_type: str,
    bars: list[dict[str, Any]],
    settings: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """用 1 分钟 K 确认：短期方向、量能放大、是否突破前高。"""
    settings = settings or DEFAULT_SETTINGS
    clean = [b for b in (bars or []) if _safe_float(b.get("close"))]
    if len(clean) < 4:
        return {
            "confirmed": False,
            "kline_note": "分钟K样本不足",
            "kline_metrics": {},
        }
    clean = clean[-30:]
    closes = [float(b["close"]) for b in clean]
    highs = [_safe_float(b.get("high")) or c for b, c in zip(clean, closes)]
    lows = [_safe_float(b.get("low")) or c for b, c in zip(clean, closes)]
    volumes = [_safe_float(b.get("volume")) or 0.0 for b in clean]
    chg3 = round((closes[-1] / closes[-4] - 1.0) * 100.0, 2)
    recent_vol = statistics.fmean(volumes[-3:]) if volumes[-3:] else 0.0
    prior = volumes[:-3][-10:]
    prior_vol = statistics.fmean(prior) if prior else 0.0
    vol_ratio = round(recent_vol / prior_vol, 2) if prior_vol > 0 else None
    prior_highs = highs[:-3][-10:] if len(highs) > 3 else highs[:-1]
    prior_high = max(prior_highs) if prior_highs else max(highs)
    last_low = min(lows[-3:]) if lows else closes[-1]
    metrics = {
        "kline_change_3m_pct": chg3,
        "kline_volume_ratio": vol_ratio,
        "kline_last_price": closes[-1],
        "kline_prior_high": prior_high,
        "kline_prior_low": last_low,
        "kline_bars": len(clean),
    }
    if event_type == "straight_surge":
        ok = chg3 >= 0.8 and (vol_ratio is None or vol_ratio >= 1.1)
        note = "分钟K确认：近3分钟继续上行且量能配合" if ok else "分钟K未确认：短线涨幅或量能不足"
    elif event_type == "weak_to_strong":
        ok = chg3 >= 0.3 and (vol_ratio is None or vol_ratio >= 1.0)
        note = "分钟K确认：收复后继续走强且量能配合" if ok else "分钟K未确认：回升后量价转弱"
    elif event_type == "volume_breakout":
        min_ratio = float(settings.get("breakout_min_vol_ratio") or 1.3)
        ok = (
            chg3 >= 0.3
            and (vol_ratio is None or vol_ratio >= min_ratio)
            and closes[-1] >= prior_high * 0.999
        )
        note = "分钟K确认：放量突破近期分钟高点" if ok else "分钟K未确认：未形成放量突破"
    elif event_type == "high_dive":
        ok = chg3 <= -0.8 and (vol_ratio is None or vol_ratio >= 1.0)
        note = "分钟K确认：短线继续走弱" if ok else "分钟K未确认：跌势暂缓"
    else:
        ok = True
        note = "题材成分共振（快照/成分确认）"
    return {
        "confirmed": bool(ok),
        "kline_note": note,
        "kline_metrics": metrics,
    }


def _update_samples(
    rows: list[dict[str, Any]],
    now: datetime,
    history: dict[str, deque[tuple[float, float, float, float]]],
) -> None:
    now_ts = now.timestamp()
    for row in rows:
        symbol = str(row.get("symbol") or "").strip()
        price = _safe_float(row.get("price"))
        if not symbol or not price or price <= 0:
            continue
        dq = history.get(symbol)
        if dq is None:
            dq = deque(maxlen=80)
            history[symbol] = dq
        dq.append(
            (
                now_ts,
                price,
                _safe_float(row.get("volume")) or 0.0,
                _safe_float(row.get("amount")) or 0.0,
            )
        )
    cutoff = now_ts - 15 * 60
    for symbol in list(history):
        dq = history[symbol]
        while dq and dq[0][0] < cutoff:
            dq.popleft()
        if not dq:
            history.pop(symbol, None)


def _recent_event(
    db,
    symbol: str,
    event_type: str,
    now_utc: datetime,
    cooldown_minutes: int,
):
    since = now_utc - timedelta(minutes=max(1, cooldown_minutes))
    return (
        db.query(IntradayMovementEvent)
        .filter(
            IntradayMovementEvent.symbol == symbol,
            IntradayMovementEvent.event_type == event_type,
            IntradayMovementEvent.created_at >= since,
        )
        .order_by(IntradayMovementEvent.id.desc())
        .first()
    )


def _persist_events(
    candidates: list[dict[str, Any]],
    now: datetime,
    settings: dict[str, Any],
) -> list[dict[str, Any]]:
    now_utc = now.astimezone(timezone.utc).replace(tzinfo=None)
    trade_date = now.date().isoformat()
    cooldown = int(settings.get("cooldown_minutes") or 20)
    bucket = int(now.timestamp() // max(60, cooldown * 60))
    created: list[dict[str, Any]] = []
    db = SessionLocal()
    try:
        day_count = (
            db.query(func.count(IntradayMovementEvent.id))
            .filter(IntradayMovementEvent.trade_date == trade_date)
            .scalar()
            or 0
        )
        for cand in candidates:
            if day_count >= MAX_EVENTS_PER_DAY:
                logger.warning("[盘中异动] 当日事件达到上限 %s，停止写入", MAX_EVENTS_PER_DAY)
                break
            if _recent_event(db, cand["symbol"], cand["event_type"], now_utc, cooldown):
                continue
            key = hashlib.sha1(
                f"{trade_date}|{cand['symbol']}|{cand['event_type']}|{bucket}".encode()
            ).hexdigest()[:48]
            if (
                db.query(IntradayMovementEvent.id)
                .filter(IntradayMovementEvent.event_key == key)
                .first()
            ):
                continue
            row = IntradayMovementEvent(
                event_key=key,
                trade_date=trade_date,
                symbol=cand["symbol"],
                name=cand.get("name") or cand["symbol"],
                sector=cand.get("sector") or "",
                event_type=cand["event_type"],
                direction=EVENT_TYPES.get(cand["event_type"], {}).get("direction", "opportunity"),
                level="risk" if cand.get("direction") == "risk" else "normal",
                title=(cand.get("title") or "")[:160],
                summary=cand.get("summary") or "",
                price=_safe_float(cand.get("price")),
                change_pct=_safe_float(cand.get("change_pct")),
                move_pct=_safe_float(cand.get("move_pct")),
                amount=_safe_float(cand.get("amount")),
                score=int(cand.get("score") or 0),
                confirmed=bool(cand.get("confirmed")),
                kline_note=(cand.get("kline_note") or "")[:160],
                metrics=dict(cand.get("metrics") or {}),
                notified=False,
                notify_error="",
                is_read=False,
                is_muted=False,
                created_at=now_utc,
            )
            db.add(row)
            try:
                db.commit()
            except Exception:  # noqa: BLE001
                db.rollback()
                continue
            db.refresh(row)
            day_count += 1
            created.append(serialize_event(row))
            _STATUS["last_event_at"] = _iso(now)
    finally:
        db.close()
    return created


def _weak_quote_is_valid(quote: dict[str, Any] | None, settings: dict[str, Any]) -> bool:
    """弱转强事件是否仍成立：现价在昨收上方且涨幅不低于规则阈值。"""
    if not quote:
        return True
    price = _safe_float(quote.get("price"))
    prev_close = _safe_float(quote.get("prev_close"))
    change_pct = _safe_float(quote.get("change_pct"))
    if not price or price <= 0 or not prev_close or prev_close <= 0:
        return True
    if change_pct is None:
        change_pct = (price / prev_close - 1.0) * 100.0
    return price > prev_close and change_pct >= float(settings.get("weak_min_change_pct") or 0.0)


def prune_invalid_weak_events(day: str, rows: list[dict[str, Any]], settings: dict[str, Any]) -> int:
    """实时扫描时移除已经走弱的弱转强事件。"""
    current = {
        str(row.get("symbol") or "").strip(): row
        for row in rows
        if row.get("symbol")
    }
    db = SessionLocal()
    try:
        events = (
            db.query(IntradayMovementEvent)
            .filter(
                IntradayMovementEvent.trade_date == day,
                IntradayMovementEvent.event_type == "weak_to_strong",
            )
            .all()
        )
        removed = 0
        for event in events:
            if not _weak_quote_is_valid(current.get(event.symbol), settings):
                db.delete(event)
                removed += 1
        if removed:
            db.commit()
        return removed
    finally:
        db.close()


def _weak_invalid_symbols_from_daily(
    db, day: str, prev_closes: dict[str, float], settings: dict[str, Any]
) -> set[str]:
    """收盘后用本地日线收盘价复核已有的弱转强事件，避免旧事件一直留在列表里。"""
    if not prev_closes:
        return set()
    now = _now()
    now = now.replace(tzinfo=TZ) if now.tzinfo is None else now.astimezone(TZ)
    today = now.date().isoformat()
    if day > today or (day == today and now.time() < dtime(15, 5)):
        return set()
    try:
        prev_day = db.execute(
            text("SELECT MAX(trade_date) FROM daily_bars WHERE trade_date < :day"),
            {"day": day},
        ).scalar()
        if not prev_day:
            return set()
        min_change = float(settings.get("weak_min_change_pct") or 0.0)
        invalid: set[str] = set()
        values = sorted(prev_closes)
        for start in range(0, len(values), 500):
            chunk = values[start:start + 500]
            params: dict[str, Any] = {"day": day, "prev": prev_day}
            placeholders: list[str] = []
            for index, symbol in enumerate(chunk):
                key = f"s{index}"
                params[key] = symbol
                placeholders.append(f":{key}")
            rows = db.execute(
                text(
                    "SELECT b.symbol AS symbol, b.close AS close, p.close AS prev_close "
                    "FROM daily_bars b LEFT JOIN daily_bars p "
                    "ON p.symbol = b.symbol AND p.trade_date = :prev "
                    f"WHERE b.trade_date = :day AND b.symbol IN ({','.join(placeholders)})"
                ),
                params,
            ).mappings().all()
            for row in rows:
                close = _safe_float(row["close"])
                prev_close = _safe_float(row["prev_close"])
                override = prev_closes.get(str(row["symbol"]))
                if override and override > 0:
                    prev_close = override
                if not close or close <= 0 or not prev_close or prev_close <= 0:
                    continue
                change_pct = (close / prev_close - 1.0) * 100.0
                if close <= prev_close or change_pct < min_change:
                    invalid.add(str(row["symbol"]))
        return invalid
    except Exception:  # noqa: BLE001
        logger.debug("[盘中异动] 日线复核弱转强事件失败", exc_info=True)
        return set()


def serialize_event(row: IntradayMovementEvent, watch: set[str] | None = None, positions: set[str] | None = None) -> dict[str, Any]:
    meta = EVENT_TYPES.get(row.event_type or "", {"label": row.event_type or "", "direction": "opportunity"})
    name = row.name or row.symbol
    metrics = row.metrics if isinstance(row.metrics, dict) else {}
    is_st = _is_st_name(name) or bool(metrics.get("is_st"))
    created = row.created_at
    local_time = ""
    created_iso = ""
    if created is not None:
        if created.tzinfo is None:
            created_utc = created.replace(tzinfo=timezone.utc)
        else:
            created_utc = created.astimezone(timezone.utc)
        local_time = created_utc.astimezone(TZ).strftime("%H:%M:%S")
        created_iso = created_utc.isoformat(timespec="seconds")
    return {
        "id": row.id,
        "event_type": row.event_type,
        "event_label": meta.get("label") or row.event_type or "",
        "direction": row.direction or meta.get("direction") or "opportunity",
        "symbol": row.symbol,
        "name": name,
        "board": _board_of_symbol(row.symbol),
        "is_st": is_st,
        "sector": row.sector or "",
        "price": row.price,
        "change_pct": row.change_pct,
        "move_pct": row.move_pct,
        "amount": row.amount,
        "amount_yi": round(float(row.amount or 0) / 1e8, 2) if row.amount else None,
        "score": row.score or 0,
        "confirmed": bool(row.confirmed),
        "kline_note": row.kline_note or "",
        "title": row.title or "",
        "summary": row.summary or "",
        "metrics": metrics,
        "notified": bool(row.notified),
        "notify_error": row.notify_error or "",
        "is_read": bool(row.is_read),
        "is_muted": bool(row.is_muted),
        "time": local_time,
        "created_at": created_iso,
        "trade_date": row.trade_date,
        "in_watchlist": bool(watch and row.symbol in watch),
        "in_position": bool(positions and row.symbol in positions),
    }


def _format_push(event: dict[str, Any]) -> tuple[str, str]:
    name = event.get("name") or event.get("symbol") or ""
    symbol = event.get("symbol") or ""
    label = event.get("event_label") or ""
    title = f"【盘中异动·{label}】{name}（{symbol}）"
    lines = [
        f"{event.get('title') or label}",
        f"现价 {float(event.get('price') or 0):.2f}　涨跌 {float(event.get('change_pct') or 0):+.2f}%",
        event.get("summary") or "",
    ]
    if event.get("kline_note"):
        lines.append(f"确认：{event['kline_note']}")
    if event.get("sector"):
        lines.append(f"板块：{event['sector']}")
    lines.append(f"时间：{event.get('time') or ''}　类型：{label}")
    lines.append("— PanWatch 全市场盘中异动（规则提醒，仅供研究参考）")
    return title, "\n".join(line for line in lines if line)


async def _send_movement_pushes(events: list[dict[str, Any]], settings: dict[str, Any]) -> tuple[int, int]:
    """返回 (pushed_count, attempted_count)。仅推送已确认且评分达标的事件。"""
    if not settings.get("notify", True) or not events:
        return 0, 0
    eligible = _eligible_push_events(events, settings)
    if not eligible:
        return 0, 0
    db = SessionLocal()
    try:
        channels = (
            db.query(NotifyChannel)
            .filter(NotifyChannel.enabled == True, NotifyChannel.is_default == True)  # noqa: E712
            .all()
        )
        configs = [(row.type, dict(row.config or {})) for row in channels if row.type]
    finally:
        db.close()
    if not configs:
        db = SessionLocal()
        try:
            for event in eligible:
                row = db.get(IntradayMovementEvent, event["id"])
                if row is not None:
                    row.notified = False
                    row.notify_error = "未配置已启用的默认通知渠道"
            db.commit()
        finally:
            db.close()
        return 0, len(eligible)
    from src.platform.notifications.notifier import NotifierManager

    notifier = NotifierManager()
    for channel_type, config in configs:
        try:
            notifier.add_channel(channel_type, config)
        except Exception:  # noqa: BLE001
            continue
    pushed = 0
    db = SessionLocal()
    try:
        for event in eligible:
            title, content = _format_push(event)
            row = db.get(IntradayMovementEvent, event["id"])
            ok = False
            err = ""
            try:
                result = await notifier.notify_with_result(title, content)
                ok = bool(result.get("success"))
                err = str(result.get("error") or result.get("skipped") or "")[:190]
            except Exception as exc:  # noqa: BLE001
                err = str(exc)[:190]
            if row is not None:
                row.notified = ok
                row.notify_error = err
            event["notified"] = ok
            event["notify_error"] = err
            if ok:
                pushed += 1
        db.commit()
    finally:
        db.close()
    return pushed, len(eligible)


def _eligible_push_events(events: list[dict[str, Any]], settings: dict[str, Any]) -> list[dict[str, Any]]:
    """按通知类型、板块排除、确认状态、评分与静音状态筛出本轮要推送的事件。"""
    if not settings.get("notify", True) or not events:
        return []
    # 旧调用方可能没有该字段：保持全部类型；显式空列表表示全部关闭。
    allowed = set(_normalize_notify_event_types(settings.get("notify_event_types")))
    if not allowed:
        return []
    minimum_score = int(settings.get("notify_min_score") or 60)
    eligible = [
        event
        for event in events
        if event.get("confirmed")
        and str(event.get("event_type") or "") in allowed
        and not _excluded_by_board(event, settings)
        and int(event.get("score") or 0) >= minimum_score
        and not event.get("is_muted")
    ]
    return eligible[: max(1, int(settings.get("max_alerts_per_scan") or 3))]


def _excluded_by_board(event: dict[str, Any], settings: dict[str, Any]) -> bool:
    """排除项和列表筛选一致：ST、创业板（300/301）、科创板（688/689）。"""
    if settings.get("exclude_st") and (
        event.get("is_st") or _is_st_name(event.get("name"))
    ):
        return True
    board = event.get("board") or _board_of_symbol(event.get("symbol"))
    if settings.get("exclude_chinext") and board == "创业板":
        return True
    if settings.get("exclude_star") and board == "科创板":
        return True
    return False


async def scan_once(
    now: datetime | None = None,
    *,
    rows: list[dict[str, Any]] | None = None,
    minute_fetcher: Callable[[str], list[dict[str, Any]]] | None = None,
    force: bool = False,
    history: dict[str, deque[tuple[float, float, float, float]]] | None = None,
) -> dict[str, Any]:
    """执行一次全市场扫描。调度器每 15 秒调用；非交易时段直接跳过。"""
    global _SCAN_IN_FLIGHT, _SAMPLES
    settings = get_settings()
    now = now or _now()
    if now.tzinfo is None:
        now = now.replace(tzinfo=TZ)
    now = now.astimezone(TZ)
    _STATUS["last_checked_at"] = _iso(now)
    if not settings.get("enabled") and not force:
        return {"ok": True, "skipped": "disabled", "settings": settings}
    if not force and not is_trading_session(now):
        return {"ok": True, "skipped": "non_trading", "settings": settings}
    if _SCAN_IN_FLIGHT:
        return {"ok": True, "skipped": "busy"}
    _SCAN_IN_FLIGHT = True
    try:
        if rows is None:
            rows = await asyncio.to_thread(fetch_snapshot_rows)
        rows = list(rows or [])
        hist = history if history is not None else _SAMPLES
        ctx = await asyncio.to_thread(_load_precontext, now.date().isoformat())
        candidates = detect_events(
            rows,
            hist,
            now,
            settings,
            names=ctx.get("names"),
            prev_limit=ctx.get("prev_limit"),
            concept_map=ctx.get("concept_map"),
            concept_sizes=ctx.get("concept_sizes"),
        )
        _STATUS.update(
            {
                "last_scan_at": _iso(now),
                "last_scanned": len(rows),
                "last_candidates": len(candidates),
                "last_error": "",
            }
        )
        # 控制分钟 K 请求数量：优先确认高分/机会类事件；其它仍记录为“未确认”。
        to_confirm = sorted(
            candidates,
            key=lambda c: (c.get("event_type") == "sector_resonance", -(c.get("score") or 0)),
        )[:10]
        confirm_ids = {id(c) for c in to_confirm}
        for cand in candidates:
            if id(cand) not in confirm_ids:
                cand["kline_note"] = cand.get("kline_note") or "分钟K未确认（本轮确认额度已满）"
                continue
            if cand["event_type"] == "sector_resonance":
                cand["confirmed"] = True
                cand["kline_note"] = "题材成分共振（快照确认，未逐只拉分钟K）"
                continue
            try:
                if minute_fetcher is not None:
                    bars = minute_fetcher(cand["symbol"])
                    if asyncio.iscoroutine(bars):
                        bars = await bars
                else:
                    bars = await asyncio.to_thread(fetch_minute_bars, cand["symbol"])
            except Exception as exc:  # noqa: BLE001
                logger.debug("[盘中异动] 分钟K异常 %s: %s", cand["symbol"], exc)
                bars = []
            result = confirm_with_minute(cand["event_type"], bars or [], settings)
            cand["confirmed"] = result["confirmed"]
            cand["kline_note"] = result["kline_note"]
            cand["metrics"] = {**cand.get("metrics", {}), **result.get("kline_metrics", {})}
        for cand in candidates:
            cand["score"] = _score_candidate(cand, settings, confirmed=bool(cand.get("confirmed")))
        candidates.sort(key=lambda item: -(item.get("score") or 0))
        await asyncio.to_thread(_update_samples, rows, now, hist)
        confirmed_candidates = [c for c in candidates if c.get("confirmed")]
        created = await asyncio.to_thread(_persist_events, confirmed_candidates, now, settings)
        pruned = await asyncio.to_thread(
            prune_invalid_weak_events, now.date().isoformat(), rows, settings
        )
        pushed, attempted = await _send_movement_pushes(created, settings)
        _STATUS.update(
            {
                "last_created": len(created),
                "last_pushed": pushed,
                "last_summary": (
                    f"扫描 {len(rows)} 只，触发候选 {len(candidates)} 条，"
                    f"分钟确认 {len(confirmed_candidates)} 条，新增事件 {len(created)} 条，"
                    + (f"失效移除 {pruned} 条，" if pruned else "")
                    + f"推送成功 {pushed}/{attempted}"
                ),
            }
        )
        return {
            "ok": True,
            "scanned": len(rows),
            "candidates": len(candidates),
            "created": len(created),
            "pruned": pruned,
            "pushed": pushed,
            "attempted": attempted,
            "events": created,
            "status": get_status(settings),
        }
    except Exception as exc:  # noqa: BLE001
        _STATUS["last_error"] = str(exc)[:200]
        logger.exception("[盘中异动] 扫描失败: %s", exc)
        return {"ok": False, "error": str(exc)[:200], "status": get_status(settings)}
    finally:
        _SCAN_IN_FLIGHT = False


def get_status(settings: dict[str, Any] | None = None) -> dict[str, Any]:
    settings = settings or get_settings()
    now = _now()
    return {
        **{key: _STATUS.get(key, "") for key in (
            "last_checked_at", "last_scan_at", "last_event_at", "last_error", "last_summary",
            "last_scanned", "last_candidates", "last_created", "last_pushed",
        )},
        "enabled": bool(settings.get("enabled")),
        "is_trading": is_trading_session(now),
        "last_error": _STATUS.get("last_error") or "",
        "sample_symbols": len(_SAMPLES),
    }


def list_events(
    date: str | None = None,
    *,
    scope: str = "all",
    event_type: str | None = None,
    limit: int = 100,
    unread_only: bool = False,
    exclude_st: bool = False,
    exclude_chinext: bool = False,
    exclude_star: bool = False,
) -> dict[str, Any]:
    db = SessionLocal()
    try:
        if date:
            day = date
        else:
            try:
                from src.modules.screener import snapshot as screener_snapshot

                day = screener_snapshot.latest_trade_date().isoformat()
            except Exception:  # noqa: BLE001
                latest_day = db.query(func.max(IntradayMovementEvent.trade_date)).scalar()
                day = str(latest_day) if latest_day else _now().date().isoformat()
        query = db.query(IntradayMovementEvent).filter(IntradayMovementEvent.trade_date == day)
        if unread_only:
            query = query.filter(IntradayMovementEvent.is_read == False)  # noqa: E712
        rows = query.order_by(IntradayMovementEvent.created_at.desc(), IntradayMovementEvent.id.desc()).all()
        settings = get_settings()
        weak_prev_closes: dict[str, float] = {}
        for row in rows:
            if row.event_type != "weak_to_strong" or not row.symbol:
                continue
            price = _safe_float(row.price)
            change_pct = _safe_float(row.change_pct)
            if price and price > 0 and change_pct is not None and change_pct > -99:
                prev = price / (1 + change_pct / 100.0)
                if prev > 0:
                    weak_prev_closes[str(row.symbol)] = prev
        invalid_weak = _weak_invalid_symbols_from_daily(db, day, weak_prev_closes, settings)
        if invalid_weak:
            rows = [
                row
                for row in rows
                if not (row.event_type == "weak_to_strong" and str(row.symbol) in invalid_weak)
            ]
        try:
            from src.modules.market import message_service

            watch, positions = message_service._load_tracked_symbols()
        except Exception:  # noqa: BLE001
            watch, positions = set(), set()
        events = [serialize_event(row, watch, positions) for row in rows]
        if scope == "watchlist":
            events = [e for e in events if e["in_watchlist"]]
        elif scope == "position":
            events = [e for e in events if e["in_position"]]
        if exclude_st:
            events = [e for e in events if not e.get("is_st")]
        if exclude_chinext:
            events = [e for e in events if e.get("board") != "创业板"]
        if exclude_star:
            events = [e for e in events if e.get("board") != "科创板"]
        # 类型计数按当前口径（范围/排除/未读）统计，但不被已选类型本身收窄。
        counts: dict[str, int] = {}
        for event in events:
            key = str(event.get("event_type") or "")
            counts[key] = counts.get(key, 0) + 1
        if event_type:
            types = {part for part in str(event_type).split(",") if part}
            events = [e for e in events if e.get("event_type") in types]
        events = events[: max(1, min(int(limit), 300))]
        dates = [
            str(row[0])
            for row in db.query(IntradayMovementEvent.trade_date)
            .distinct()
            .order_by(IntradayMovementEvent.trade_date.desc())
            .limit(12)
            .all()
            if row[0]
        ]
        if day and day not in dates:
            dates.insert(0, day)
        return {
            "trade_date": day,
            "events": events,
            "count": len(events),
            "counts": counts,
            "available_dates": dates,
            "settings": settings,
            "status": get_status(settings),
        }
    finally:
        db.close()


def get_event_row(event_id: int) -> IntradayMovementEvent | None:
    db = SessionLocal()
    try:
        return db.get(IntradayMovementEvent, int(event_id))
    finally:
        db.close()


def update_event_flags(
    event_id: int,
    *,
    is_read: bool | None = None,
    is_muted: bool | None = None,
) -> dict[str, Any] | None:
    db = SessionLocal()
    try:
        row = db.get(IntradayMovementEvent, int(event_id))
        if row is None:
            return None
        if is_read is not None:
            row.is_read = bool(is_read)
        if is_muted is not None:
            row.is_muted = bool(is_muted)
        db.commit()
        db.refresh(row)
        return serialize_event(row)
    finally:
        db.close()


def mark_all_read(day: str | None = None) -> int:
    db = SessionLocal()
    try:
        query = db.query(IntradayMovementEvent).filter(IntradayMovementEvent.is_read == False)  # noqa: E712
        if day:
            query = query.filter(IntradayMovementEvent.trade_date == day)
        count = query.update({IntradayMovementEvent.is_read: True}, synchronize_session=False)
        db.commit()
        return int(count or 0)
    finally:
        db.close()


def track_event(event_id: int) -> dict[str, Any] | None:
    """将异动事件写入候选跟踪表（source=intraday），复用 existing watchtrack。"""
    row = get_event_row(event_id)
    if row is None:
        return None
    from src.modules.screener import watchtrack

    return watchtrack.add(
        row.trade_date,
        row.symbol,
        row.name or row.symbol,
        source="intraday",
        score=int(row.score or 0),
        group_key=f"intraday:{row.event_type}",
    )
