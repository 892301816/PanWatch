"""候选池关注与策略胜率跟踪。

用户在候选池挑票后「关注」：
1. 加入自选股（理财关注列表）
2. 写入 candidate_track 表，记录当时的分数/来源/收盘价
3. 可对关注的票做 AI 研判并记录，便于日后复盘胜率
4. 每日收盘后回填结果（次日涨跌幅、是否连板），统计策略胜率
"""

from __future__ import annotations

import logging
from datetime import datetime

from sqlalchemy import Column, Float, Index, Integer, String, Text, UniqueConstraint, bindparam, text

from src.platform.persistence.database import SessionLocal
from src.platform.persistence.models import Base

logger = logging.getLogger(__name__)

SOURCE_LABELS = {"yijiner": "一进二", "erjinsan": "二进三", "weak": "弱转强", "weak_pullback": "回调弱转强", "intraday": "盘中异动"}


class CandidateTrack(Base):
    """候选池关注记录（一条 = 一次关注动作）。"""

    __tablename__ = "candidate_track"
    __table_args__ = (
        UniqueConstraint("trade_date", "symbol", name="uq_track_day_symbol"),
        Index("ix_track_date", "trade_date"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    trade_date = Column(String, nullable=False)  # 发现日（收盘后）
    symbol = Column(String, nullable=False)
    name = Column(String, default="")
    source = Column(String, default="yijiner")  # yijiner/erjinsan/weak
    score = Column(Integer, nullable=True)
    set_price = Column(Float, nullable=True)  # 发现日收盘价
    added_at = Column(String, default="")
    group_key = Column(String, default="")
    archived = Column(Integer, nullable=False, default=0)
    ai_view = Column(Text, default="")  # AI 研判结论
    ai_at = Column(String, default="")
    # 信号质量（T+1 涨跌幅/是否连板，用于评估打分）
    next_limit_up = Column(Integer, nullable=True)  # 1/0
    next_pct = Column(Float, nullable=True)  # T+1 涨跌幅
    # T+1 规则下的真实交易结果：T+1 买入，最早 T+2 卖出
    entry_date = Column(String, default="")  # 买入日（=T+1）
    entry_price = Column(Float, nullable=True)  # 买入价（涨停价 or 开盘价）
    entry_mode = Column(String, default="")  # limit_up（打板成交）/ open（竞价买入）
    exit_date = Column(String, default="")  # 卖出日（最早 T+2）
    exit_price = Column(Float, nullable=True)
    pnl_pct = Column(Float, nullable=True)  # (exit/entry-1)*100
    settled = Column(Integer, default=0)  # 1 = 已完成买卖闭环


def _db():
    return SessionLocal()


def ensure_table() -> None:
    from sqlalchemy import text as _text

    from src.platform.persistence.database import engine

    CandidateTrack.__table__.create(bind=engine, checkfirst=True)
    # 老库补列（SQLite 不支持 IF NOT EXISTS 的 ADD COLUMN，逐列尝试）
    extra = {
        "group_key": "TEXT DEFAULT ''",
        "archived": "INTEGER NOT NULL DEFAULT 0",
        "entry_date": "TEXT DEFAULT ''",
        "entry_price": "REAL",
        "entry_mode": "TEXT DEFAULT ''",
        "exit_date": "TEXT DEFAULT ''",
        "exit_price": "REAL",
        "pnl_pct": "REAL",
    }
    with engine.begin() as conn:
        existing = {
            row[1]
            for row in conn.execute(_text("PRAGMA table_info(candidate_track)")).fetchall()
        }
        for column, ddl in extra.items():
            if column not in existing:
                try:
                    conn.execute(_text(f"ALTER TABLE candidate_track ADD COLUMN {column} {ddl}"))
                except Exception:  # noqa: BLE001
                    pass


def _close_of(symbol: str, day: str) -> float | None:
    db = _db()
    try:
        row = db.execute(
            text("SELECT close FROM daily_bars WHERE symbol = :s AND trade_date = :d"),
            {"s": symbol, "d": day},
        ).fetchone()
        return float(row[0]) if row and row[0] is not None else None
    finally:
        db.close()


def add(
    trade_date: str,
    symbol: str,
    name: str,
    *,
    source: str = "yijiner",
    score: int | None = None,
    group_key: str = "",
) -> dict:
    """关注一只候选票；重复关注返回已有记录。"""
    ensure_table()
    db = _db()
    try:
        existing = (
            db.query(CandidateTrack)
            .filter(CandidateTrack.trade_date == trade_date, CandidateTrack.symbol == symbol)
            .first()
        )
        if existing:
            if existing.archived:
                existing.archived = 0
                if group_key:
                    existing.group_key = group_key
                db.commit()
            elif group_key and not existing.group_key:
                existing.group_key = group_key
                db.commit()
            return _to_dict(existing, duplicated=True)
        row = CandidateTrack(
            trade_date=trade_date,
            symbol=symbol,
            name=name,
            source=source,
            score=score,
            group_key=group_key,
            set_price=_close_of(symbol, trade_date),
            added_at=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            settled=0,
        )
        db.add(row)
        db.commit()
        db.refresh(row)
        return _to_dict(row)
    finally:
        db.close()


def remove(track_id: int) -> bool:
    db = _db()
    try:
        row = db.query(CandidateTrack).filter(CandidateTrack.id == track_id).first()
        if not row:
            return False
        db.delete(row)
        db.commit()
        return True
    finally:
        db.close()


def archive(track_id: int) -> dict | None:
    ensure_table()
    with _db() as db:
        row = db.get(CandidateTrack, track_id)
        if row is None:
            return None
        row.archived = 1
        db.commit()
        return _to_dict(row)


def _to_dict(row: CandidateTrack, **extra) -> dict:
    return {
        "id": row.id,
        "trade_date": row.trade_date,
        "symbol": row.symbol,
        "name": row.name,
        "group_key": row.group_key or "",
        "archived": bool(row.archived),
        "source": row.source,
        "rules_version": "relay-v2" if (row.entry_mode or "").startswith("v2_") else "旧版" if row.settled else "待结算",
        "source_label": SOURCE_LABELS.get(row.source or "", row.source or ""),
        "score": row.score,
        "set_price": row.set_price,
        "added_at": row.added_at,
        "ai_view": row.ai_view or "",
        "ai_at": row.ai_at or "",
        "next_limit_up": row.next_limit_up,
        "next_pct": row.next_pct,
        "entry_date": row.entry_date or "",
        "entry_price": row.entry_price,
        "entry_mode": row.entry_mode or "",
        "exit_date": row.exit_date or "",
        "exit_price": row.exit_price,
        "pnl_pct": row.pnl_pct,
        "settled": bool(row.settled),
        **extra,
    }


def listing(trade_date: str | None = None, days: int = 10) -> dict:
    """关注列表：默认最近 10 个交易日。"""
    ensure_table()
    db = _db()
    try:
        query = db.query(CandidateTrack)
        if trade_date:
            query = query.filter(CandidateTrack.trade_date == trade_date)
        rows = query.order_by(CandidateTrack.trade_date.desc(), CandidateTrack.score.desc()).all()
        if not trade_date:
            cutoff = sorted({row.trade_date for row in rows}, reverse=True)[:days]
            keep = set(cutoff)
            rows = [row for row in rows if row.trade_date in keep]
        return {"items": [_to_dict(row) for row in rows], "count": len(rows)}
    finally:
        db.close()


def with_desk_context(items: list[dict]) -> list[dict]:
    """Resolve saved candidates against their original dated cohort and observations."""
    from src.modules.screener import auction, desk
    from src.modules.screener import intraday_support
    from src.modules.screener.engine import _is_limit_up

    now = desk.local_now()
    today = now.date().isoformat()
    by_date = {}
    for day in {item["trade_date"] for item in items}:
        pools = desk.records(day, "pool")
        pool = pools[0]["data"] if pools else {}
        observation = pool.get("observation_date") or desk.following(day)
        rounds = {}
        for row in [*desk.records(day, "eod"), *desk.records(day, "round")]:
            for symbol, quote in row["data"].get("quotes", {}).items():
                identity = row["key"], symbol
                if row["observed"] >= rounds.get(identity, ("", {}))[0]:
                    rounds[identity] = row["observed"], quote
        closes = {}
        if observation < now.date().isoformat() or (observation == now.date().isoformat() and now.hour >= 15):
            stmt = text("""SELECT a.symbol, a.close, b.close FROM daily_bars a
                           JOIN daily_bars b ON a.symbol=b.symbol AND b.trade_date=:day
                           WHERE a.trade_date=:obs AND a.volume>0 AND a.symbol IN :symbols""")
            symbols = [i["symbol"] for i in items if i["trade_date"] == day]
            with _db() as db:
                for symbol, current, prev in db.execute(stmt.bindparams(bindparam("symbols", expanding=True)),
                        {"day": day, "obs": observation, "symbols": symbols}):
                    if current and prev:
                        closes[symbol] = {"at_limit": _is_limit_up(symbol,current,prev),
                                          "pct":round((current / prev - 1) * 100,2)}
                missing = [symbol for symbol in symbols if symbol not in closes]
                if missing:
                    qfq_stmt = text("""SELECT a.symbol, a.close, b.close FROM daily_bars_qfq a
                                      JOIN daily_bars_qfq b ON a.symbol=b.symbol AND b.trade_date=:day
                                      WHERE a.trade_date=:obs AND a.volume>0 AND a.symbol IN :symbols""")
                    for symbol, current, prev in db.execute(qfq_stmt.bindparams(bindparam("symbols", expanding=True)),
                            {"day": day, "obs": observation, "symbols": missing}):
                        if current and prev:
                            closes[symbol] = {"at_limit": _is_limit_up(symbol,current,prev),
                                              "pct":round((current / prev - 1) * 100,2)}
        by_date[day] = pool.get("groups", []), observation, rounds, auction.snapshot_map(observation), closes

    for item in items:
        groups, observation, rounds, snaps, closes = by_date[item["trade_date"]]
        groups = [g for g in groups if item["symbol"] in g["candidates"]]
        mode = "weak_to_strong" if item["source"] == "weak" else item["source"]
        group = next((g for g in groups if g["key"] == item["group_key"]), None)
        if group is None:
            group = next((g for g in groups if g["mode"] == mode), None)
        item.update(observation_date=observation, theme=(group or {}).get("theme"),
                    level=(group or {}).get("level"), group_key=(group or {}).get("key", item["group_key"]),
                    has_candidate=bool(group))
        at, quote = rounds.get((item["group_key"], item["symbol"]), ("", {}))
        snap = snaps.get(item["symbol"], {})
        if at != "15:00" and item["symbol"] in closes:
            at, quote = "15:00", closes[item["symbol"]]
        if at == "15:00" or item["next_limit_up"] is not None:
            won = quote["at_limit"] if at == "15:00" else bool(item["next_limit_up"])
            detail = ("收盘涨停" if won else "收盘未涨停") if mode in ("weak_to_strong", "weak_pullback") else ("收盘晋级" if won else "收盘未晋级")
            state, pct, at = "result", quote.get("pct") if at == "15:00" else item["next_pct"], "15:00"
        elif quote:
            state, pct = "live", quote.get("pct")
            events = [*quote.get("events", []), *quote.get("seal_events", [])]
            event = max(events, key=lambda e: (e["at"].replace(":", "") + "00")[:6], default=None)
            detail = event["event"] if event else ("位于涨停价" if quote["at_limit"] else "最新盘中行情")
            if event:
                at = event["at"]
        elif snap:
            state, detail, pct, at = "live", "集合竞价涨幅", snap.get("pct"), "09:25"
        elif observation > now.date().isoformat() or (observation == now.date().isoformat() and now.hour < 15):
            state, detail, pct = "waiting", "待采集观察日行情", None
        else:
            state, detail, pct = "waiting", "暂无观察日记录", None
        item.update(status="archived" if item["archived"] else state,
                    latest={"label": detail, "pct": pct, "time": at})

    # 只评估最近一个观察日，避免为了几十条历史记录反复请求分钟行情。
    support_day = max(
        (
            item.get("observation_date") or ""
            for item in items
            if not item.get("archived")
            and item.get("observation_date")
            and (item.get("observation_date") or "") <= today
            and (now.date() - datetime.fromisoformat(item["observation_date"]).date()).days <= 7
        ),
        default="",
    )
    support_symbols = [
        item["symbol"]
        for item in items
        if not item.get("archived")
        and support_day
        and item.get("observation_date") == support_day
    ]
    supports = intraday_support.support_for_symbols(support_symbols, support_day) if support_day else {}
    sealed_labels = {"位于涨停价", "分钟价触及涨停", "收盘涨停", "收盘晋级", "触及涨停价"}
    for item in items:
        support = supports.get(item["symbol"])
        if support is None:
            continue
        if (item.get("latest") or {}).get("label") in sealed_labels:
            support = intraday_support.as_sealed(support)
        item["support"] = support
    return items


def settle_pending(end_date: str | None = None) -> int:
    """回填结果：对每个未结算记录，找它的下一个交易日，算涨跌幅与是否涨停。"""
    from src.modules.screener.desk import local_now
    from src.modules.screener.desk_outcomes import outcome

    ensure_table()
    count = 0
    with _db() as db:
        dates = list(db.scalars(text("SELECT DISTINCT trade_date FROM daily_bars WHERE trade_date <= :end ORDER BY trade_date"),
                                {"end": end_date or local_now().date().isoformat()}))
        for row in db.query(CandidateTrack).filter(CandidateTrack.settled == 0):
            result = outcome(db, row.symbol, row.trade_date, dates)
            for key, value in result.items():
                setattr(row, key, value)
            if result.get("exit_date") or result.get("entry_mode") == "v2_no_fill":
                row.settled = 1
                count += 1
        db.commit()
    return count


def stats() -> dict:
    """策略胜率统计：按来源分组。"""
    ensure_table()
    db = _db()
    try:
        rows = db.query(CandidateTrack).filter(CandidateTrack.settled == 1).all()
        groups: dict[str, dict] = {}
        total = {"n": 0, "win": 0, "pct_sum": 0.0}
        for row in rows:
            key = row.source or "yijiner"
            bucket = groups.setdefault(key, {"n": 0, "win": 0, "pct_sum": 0.0})
            bucket["n"] += 1
            bucket["win"] += 1 if row.next_limit_up else 0
            bucket["pct_sum"] += row.next_pct or 0.0
            total["n"] += 1
            total["win"] += 1 if row.next_limit_up else 0
            total["pct_sum"] += row.next_pct or 0.0
        items = []
        for key, bucket in groups.items():
            items.append(
                {
                    "source": key,
                    "source_label": SOURCE_LABELS.get(key, key),
                    "samples": bucket["n"],
                    "limit_up": bucket["win"],
                    "win_rate": round(bucket["win"] / bucket["n"] * 100, 2) if bucket["n"] else 0.0,
                    "avg_next_pct": round(bucket["pct_sum"] / bucket["n"], 2) if bucket["n"] else 0.0,
                }
            )
        items.sort(key=lambda item: -item["samples"])
        return {
            "total": {
                "samples": total["n"],
                "limit_up": total["win"],
                "win_rate": round(total["win"] / total["n"] * 100, 2) if total["n"] else 0.0,
                "avg_next_pct": round(total["pct_sum"] / total["n"], 2) if total["n"] else 0.0,
            },
            "groups": items,
        }
    finally:
        db.close()
