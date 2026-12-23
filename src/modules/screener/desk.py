"""Immutable closing cohorts and point-in-time candidate evidence, stored in the local SQLite DB."""
from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, timedelta
from threading import Lock
from zoneinfo import ZoneInfo

from sqlalchemy import Column, Integer, JSON, String, UniqueConstraint, select, text
from sqlalchemy.dialects.sqlite import insert

from src.platform.persistence.database import SessionLocal
from src.platform.persistence.models import Base
from src.platform.scheduling.trading_calendar import next_trading_day

VERSION = "relay-v2.1"
GROUPS = ("yijiner", "erjinsan", "weak_to_strong", "weak_pullback")

_CHANGES_CACHE: dict[str, tuple[float, dict]] = {}


def _day_changes(day: str) -> dict[str, float]:
    """当日涨跌幅（相对上一交易日收盘），用于「同题材较强」对照。"""
    import time as _time

    cached = _CHANGES_CACHE.get(day)
    if cached and _time.time() - cached[0] < 600:
        return cached[1]
    sql = text(
        """
SELECT a.symbol, (a.close / b.close - 1) * 100
FROM daily_bars a
JOIN daily_bars b ON a.symbol = b.symbol
WHERE a.trade_date = :day AND b.trade_date = (
  SELECT MAX(trade_date) FROM daily_bars WHERE trade_date < :day
) AND b.close > 0 AND a.close > 0
"""
    )
    try:
        with SessionLocal() as db:
            data = {str(symbol): float(pct) for symbol, pct in db.execute(sql, {"day": day}).fetchall()}
    except Exception:  # noqa: BLE001
        data = {}
    if len(_CHANGES_CACHE) >= 15:
        _CHANGES_CACHE.pop(next(iter(_CHANGES_CACHE)))
    _CHANGES_CACHE[day] = (_time.time(), data)
    return data


def _names_of(symbols: list[str]) -> dict[str, str]:
    """股票名优先查本地清单缓存，再退回 stocks 表。"""
    if not symbols:
        return {}
    wanted = set(symbols)
    names: dict[str, str] = {}
    try:
        from src.platform.marketdata.stock_list import get_stock_list

        for row in get_stock_list() or []:
            symbol = str(row.get("symbol") or "")
            if symbol in wanted and row.get("name"):
                names[symbol] = str(row["name"])
    except Exception:  # noqa: BLE001
        pass
    missing = [symbol for symbol in symbols if symbol not in names]
    if not missing:
        return names
    from sqlalchemy import bindparam

    sql = text("SELECT symbol, name FROM stocks WHERE symbol IN :symbols").bindparams(
        bindparam("symbols", expanding=True)
    )
    try:
        with SessionLocal() as db:
            for symbol, name in db.execute(sql, {"symbols": missing}):
                if name:
                    names[str(symbol)] = str(name)
    except Exception:  # noqa: BLE001
        pass
    return names


def _peer_quotes(day: str, observe: str | None, symbols: list[str]) -> dict[str, dict]:
    """同题材对照需要的两日行情：入池日与观察日的涨跌与成交额。"""
    if not symbols:
        return {}
    from sqlalchemy import bindparam

    days = [str(day)]
    if observe:
        days.append(str(observe))
    sql = text(
        "SELECT symbol, trade_date, close, amount FROM daily_bars "
        "WHERE trade_date IN :days AND symbol IN :symbols"
    ).bindparams(bindparam("days", expanding=True), bindparam("symbols", expanding=True))
    out: dict[str, dict] = {}
    try:
        with SessionLocal() as db:
            for symbol, trade_date, close, amount in db.execute(
                sql, {"days": days, "symbols": symbols}
            ):
                out.setdefault(str(symbol), {})[str(trade_date)] = {
                    "close": float(close) if close else None,
                    "amount": float(amount) if amount else None,
                }
    except Exception:  # noqa: BLE001
        return {}
    return out


def strong_peers(
    day: str,
    theme_code: str,
    exclude: list[str] | None = None,
    *,
    limit: int = 8,
    observe: str | None = None,
) -> list[dict]:
    """同题材里「比较强、但不是今天涨停」的票，用来给同身位对照做参照。"""
    if not day or not theme_code:
        return []
    from src.modules.screener import concepts

    mapping = concepts.get_concept_map(day)
    members = [
        symbol
        for symbol, themes in (mapping or {}).items()
        if any(str((item or {}).get("code") or "") == str(theme_code) for item in (themes or []))
    ]
    if not members:
        return []
    excluded = set(exclude or [])
    # 今天涨停的票属于「涨停板同身位」，不再混进「非涨停较强」对照
    try:
        from src.modules.screener.engine import get_zt_pool

        excluded |= {str(item.get("symbol")) for item in get_zt_pool(day)}
    except Exception:  # noqa: BLE001
        pass
    changes = _day_changes(day)
    picked = [
        (symbol, changes[symbol])
        for symbol in members
        if symbol not in excluded and changes.get(symbol) is not None and changes[symbol] > 0
    ]
    picked.sort(key=lambda pair: -pair[1])
    picked = picked[: max(1, int(limit))]
    symbols = [symbol for symbol, _ in picked]
    names = _names_of(symbols)
    quotes = _peer_quotes(day, observe, symbols)
    out = []
    for symbol, pct in picked:
        rows = quotes.get(symbol) or {}
        entry = rows.get(str(day)) or {}
        observed = (rows.get(str(observe)) or {}) if observe else {}
        obs_pct = None
        if observe and entry.get("close") and observed.get("close"):
            obs_pct = round((observed["close"] / entry["close"] - 1) * 100, 2)
        out.append(
            {
                "symbol": symbol,
                "name": names.get(symbol) or symbol,
                "change_pct": round(pct, 2),
                "amount": entry.get("amount"),
                "observe_pct": obs_pct,
                "observe_amount": observed.get("amount") if observed else None,
            }
        )
    return out
freeze_lock = Lock()


class DeskArchive(Base):
    __tablename__ = "screener_desk_archive"
    id = Column(Integer, primary_key=True)
    version = Column(String, nullable=False, default=VERSION)
    day = Column(String, nullable=False, index=True)
    kind = Column(String, nullable=False)
    key = Column(String, nullable=False)
    observed = Column(String, nullable=False)
    visible = Column(String, nullable=False)
    data = Column(JSON, nullable=False)
    __table_args__ = (UniqueConstraint("version", "day", "kind", "key", "observed"),)


class DeskCadence(Base):
    __tablename__ = "screener_desk_cadence"
    key = Column(String, primary_key=True)
    minutes = Column(Integer, nullable=False)


def local_now():
    return datetime.now(ZoneInfo("Asia/Shanghai"))


def following(day):
    return next_trading_day("CN", date.fromisoformat(day), include_self=False).isoformat()


def latest_completed(now=None):
    now = now or local_now()
    cutoff = now.date() if now.hour >= 16 else now.date() - timedelta(days=1)
    with SessionLocal() as db:
        day = db.scalar(text("""SELECT MAX(day) FROM (
            SELECT MAX(trade_date) day FROM limit_up_pool WHERE trade_date<=:cut
            UNION ALL SELECT MAX(trade_date) FROM daily_bars WHERE trade_date<=:cut
            UNION ALL SELECT MAX(day) FROM screener_desk_archive WHERE kind='pool' AND day<=:cut
        )"""), {"cut": cutoff.isoformat()})
    return day or cutoff.isoformat()


def save(day, kind, key, observed, data, visible=None):
    with SessionLocal.begin() as db:
        stmt = insert(DeskArchive).values(version=VERSION, day=day, kind=kind, key=key,
            observed=observed, visible=visible or local_now().isoformat(timespec="seconds"), data=data)
        return db.execute(stmt.on_conflict_do_nothing()).rowcount == 1


def records(day, kind, key=None):
    stmt = select(DeskArchive).where(DeskArchive.version == VERSION, DeskArchive.day == day,
                                     DeskArchive.kind == kind)
    if key is not None:
        stmt = stmt.where(DeskArchive.key == key)
    with SessionLocal() as db:
        return [{"key": r.key, "observed": r.observed, "visible": r.visible, "data": r.data}
                for r in db.scalars(stmt.order_by(DeskArchive.observed, DeskArchive.id))]


def frozen_symbols(day):
    pools = records(day, "pool")
    if not pools:
        return []
    data = pools[0]["data"]
    return sorted({m["symbol"] for group in data["groups"] for m in group["members"]})


def cohort_groups(pool, baseline, concept_map):
    from src.modules.screener.concepts import theme_first

    listing = {r["symbol"]: r for r in pool}
    grouped = {}
    for mode in GROUPS:
        for row in baseline.get(mode, []):
            symbol = row["symbol"]
            level = row.get("limit_up_days") or row.get("broken_from") or 0
            topics = theme_first(concept_map.get(symbol) or [])
            theme = topics[0] if topics else {}
            code = theme.get("code") or ("unknown-" + symbol)
            identity = f"{code}/{mode}/{level}"
            group = grouped.setdefault(identity, {"key": identity, "theme": theme.get("name") or "题材待补",
                "theme_code": theme.get("code"), "level": level, "mode": mode, "candidates": [], "members": []})
            group["candidates"].append(symbol)
    for g in grouped.values():
        peers = set(g["candidates"])
        if g["theme_code"] and g["mode"] not in ("weak_to_strong", "weak_pullback"):
            peers.update(s for s, item in listing.items() if item["limit_up_days"] == g["level"]
                         and any(c.get("code") == g["theme_code"] for c in concept_map.get(s, [])))
        for symbol in sorted(peers):
            row = listing.get(symbol) or next((r for r in baseline.get("weak_to_strong", []) if r["symbol"] == symbol), None) \
                or next((r for r in baseline.get("weak_pullback", []) if r["symbol"] == symbol), {})
            g["members"].append({"symbol": symbol, "name": row.get("name") or symbol})
    return list(grouped.values())


def _attach_weak_pullback(day, data):
    """给已冻结的候选池补上「回调弱转强」模式（老版本冻结数据没有这一组）。"""
    from src.modules.screener import candidates, concepts
    from src.modules.screener.desk_rounds import closing_themes

    baseline = candidates.build(day)
    pool = candidates._pool_for(day)
    mapping = concepts.get_concept_map(day) if pool else {}
    fresh_groups = [g for g in cohort_groups(pool, baseline, mapping) if g["mode"] == "weak_pullback"]
    cycles = closing_themes(day, fresh_groups) if fresh_groups else {}
    for g in fresh_groups:
        g["cycle"] = cycles.get(g["theme_code"], "历史不足")
    active = {g["theme_code"] for g in fresh_groups if g["theme_code"]}
    companions = {k: list(v) for k, v in (data.get("companions") or {}).items()}
    for symbol, themes in mapping.items():
        for item in themes:
            if item.get("code") in active:
                companions.setdefault(item["code"], []).append(symbol)
    companions = {k: list(dict.fromkeys(v)) for k, v in companions.items()}
    merged = {**data, "weak_pullback": baseline.get("weak_pullback") or [],
              "groups": [*data.get("groups", []), *fresh_groups], "companions": companions}
    return merged


def _persist_pool(day, data):
    with SessionLocal.begin() as db:
        row = db.query(DeskArchive).filter_by(version=VERSION, day=day, kind="pool", key="base", observed="close").first()
        if row:
            row.data = data


def _fill_pool_names(data):
    """冻结池里缺失的股票名称用名称缓存补齐（行情快照不全时兜底）。"""
    from src.modules.screener.theme_strength import _names_for

    missing: set[str] = set()
    for mode in GROUPS:
        for item in data.get(mode) or []:
            if not str(item.get("name") or "").strip():
                missing.add(str(item.get("symbol") or ""))
    for group in data.get("groups") or []:
        for member in group.get("members") or []:
            if not str(member.get("name") or "").strip():
                missing.add(str(member.get("symbol") or ""))
    missing.discard("")
    if not missing:
        return data, False
    try:
        filled = _names_for(sorted(missing))
    except Exception:  # noqa: BLE001
        logger.warning("[候选池] 冻结池补名称失败", exc_info=True)
        return data, False
    if not filled:
        return data, False
    changed = False
    for mode in GROUPS:
        for item in data.get(mode) or []:
            name = filled.get(str(item.get("symbol") or ""))
            if name and not str(item.get("name") or "").strip():
                item["name"] = name
                changed = True
    for group in data.get("groups") or []:
        for member in group.get("members") or []:
            name = filled.get(str(member.get("symbol") or ""))
            if name and not str(member.get("name") or "").strip():
                member["name"] = name
                changed = True
    return data, changed


def freeze(day):
    from src.modules.screener import candidates, concepts, sentiment
    from src.modules.screener.desk_rounds import closing_themes
    with freeze_lock:
        existing = records(day, "pool")
        if existing:
            data = existing[0]["data"]
            dirty = False
            if "weak_pullback" not in data:
                data = _attach_weak_pullback(day, data)
                dirty = True
            data, renamed = _fill_pool_names(data)
            if dirty or renamed:
                _persist_pool(day, data)
            return data
        baseline = candidates.build(day)
        pool = candidates._pool_for(day)
        mapping = concepts.get_concept_map(day) if pool else {}
        source_day = concepts.latest_index_date(day) if mapping else None
        groups = cohort_groups(pool, baseline, mapping)
        cycles = closing_themes(day, groups)
        for g in groups:
            g["cycle"] = cycles.get(g["theme_code"], "历史不足")
        active = {g["theme_code"] for g in groups if g["theme_code"]}
        companions = defaultdict(list)
        for symbol, themes in mapping.items():
            for item in themes:
                if item.get("code") in active:
                    companions[item["code"]].append(symbol)
        market = sentiment.compute_sentiment(day) if pool else {}
        result = {k: baseline.get(k, []) for k in GROUPS}
        result.update(trade_date=day, observation_date=following(day), version=VERSION, groups=groups,
                      market_stage=market.get("stage") or "未知", concept_date=source_day,
                      companions=dict(companions), reconstructed=local_now().date().isoformat() != day)
        if pool:
            save(day, "pool", "base", "close", result)
        return result


def cadence(key):
    with SessionLocal() as db:
        row = db.get(DeskCadence, key) or db.get(DeskCadence, "*")
        return row.minutes if row else 30


def set_cadence(key, minutes):
    with SessionLocal.begin() as db:
        stmt = insert(DeskCadence).values(key=key, minutes=minutes)
        db.execute(stmt.on_conflict_do_update(index_elements=["key"], set_={"minutes": minutes}))


def group_result(members, quotes, close):
    if len(members) < 2:
        return "缺同身位对手"
    if not close:
        return "同身位观察"
    if any(s["symbol"] not in quotes for s in members):
        return "证据不足"
    winners = [s for s in members if quotes[s["symbol"]]["at_limit"]]
    if len(winners) == 1:
        return (winners[0]["name"] or winners[0]["symbol"]) + " · 本组唯一晋级"
    return "仍并列" if winners else "本组淘汰"
