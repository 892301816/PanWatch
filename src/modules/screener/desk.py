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
GROUPS = ("yijiner", "erjinsan", "weak_to_strong")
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
        if g["theme_code"] and g["mode"] != "weak_to_strong":
            peers.update(s for s, item in listing.items() if item["limit_up_days"] == g["level"]
                         and any(c.get("code") == g["theme_code"] for c in concept_map.get(s, [])))
        for symbol in sorted(peers):
            row = listing.get(symbol) or next((r for r in baseline["weak_to_strong"] if r["symbol"] == symbol), {})
            g["members"].append({"symbol": symbol, "name": row.get("name") or symbol})
    return list(grouped.values())


def freeze(day):
    from src.modules.screener import candidates, concepts, sentiment
    from src.modules.screener.desk_rounds import closing_themes
    with freeze_lock:
        existing = records(day, "pool")
        if existing:
            return existing[0]["data"]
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
