"""盘后候选池：一进二 / 二进三 / 弱转强观察。

每天收盘后根据当日涨停池打分生成次日候选：
- yijiner（一进二）：今日首板，分数不低于阈值
- erjinsan（二进三）：今日 2 板
- weak_to_strong（弱转强观察）：昨日涨停今日断板，但今日收红/跌幅浅 + 竞价高开

候选在次日 9:25 后自动附带竞价数据。
"""

from __future__ import annotations

import logging
import time

from sqlalchemy import bindparam, text

from src.platform.persistence.database import SessionLocal
from src.modules.screener import limit_up_service

logger = logging.getLogger(__name__)

_cache: dict[str, dict] = {}
_CACHE_TTL = 300  # 盘中 5 分钟；收盘后结果不再变

YIJINER_MIN_SCORE = 55
ERJINSAN_MIN_SCORE = 50


def _pool_for(trade_date: str) -> list[dict]:
    from src.modules.screener import limit_up_service

    try:
        meta = limit_up_service.get_pool(trade_date)
        return meta.get("items") or []
    except Exception:  # noqa: BLE001
        return []


def _broken_for(trade_date: str) -> list[dict]:
    from src.modules.screener.engine import broken_items

    try:
        from src.modules.screener.engine import _previous_trade_date

        today_symbols = {str(item.get("symbol")) for item in _pool_for(trade_date)}
        return broken_items(trade_date, today_symbols)
    except Exception:  # noqa: BLE001
        return []


def build(today: str | None = None, *, force: bool = False) -> dict:
    """构建候选池并缓存。"""
    from src.modules.screener import limitup_score
    from src.modules.screener.snapshot import latest_trade_date

    trade_date = limit_up_service.resolve_trade_date(today or latest_trade_date().isoformat())
    key = trade_date
    cached = _cache.get(key)
    if cached and not force and time.time() - float(cached.get("_ts") or 0) < _CACHE_TTL:
        return cached

    pool = _pool_for(trade_date)
    scores = limitup_score.score_pool(trade_date, pool) if pool else {}
    by_symbol = {str(item.get("symbol")): item for item in pool if item.get("symbol")}

    def rows(level: int, min_score: float) -> list[dict]:
        out = []
        for item in pool:
            if int(item.get("limit_up_days") or 0) != level:
                continue
            symbol = str(item.get("symbol"))
            entry = scores.get(symbol) or {}
            score = limitup_score.normalize_score(entry) if entry else None
            if score is None or score < min_score:
                continue
            out.append(
                {
                    "symbol": symbol,
                    "name": item.get("name") or "",
                    "score": score,
                    "raw_score": entry.get("score"), "usable": entry.get("usable"),
                    "limit_up_days": level,
                    "first_seal_time": item.get("first_seal_time") or "",
                    "turnover_rate": item.get("turnover_rate"),
                    "concept": item.get("industry") or "",
                    "factors": entry.get("factors") or [],
                }
            )
        out.sort(key=lambda row: -(row["score"] or 0))
        return out

    # 弱转强观察：断板但今日跌幅浅（或收红），等待次日竞价高开确认
    weak: list[dict] = []
    broken = _broken_for(trade_date) if pool else []
    from datetime import date, timedelta
    from src.platform.scheduling.trading_calendar import is_trading_day
    from src.modules.screener.desk import local_now
    previous = date.fromisoformat(trade_date) - timedelta(days=1)
    while not is_trading_day("CN", previous):
        previous -= timedelta(days=1)
    if pool and not broken:
        today_symbols = set(by_symbol)
        broken = [{**r, "broken_from":r["limit_up_days"]} for r in _pool_for(previous.isoformat())
                  if r["symbol"] not in today_symbols]
    stmt = text("""SELECT a.symbol, (a.close / b.close - 1) * 100
                   FROM daily_bars a JOIN daily_bars b ON a.symbol=b.symbol
                   WHERE a.trade_date=:day AND b.trade_date=:prev AND b.close>0
                     AND a.volume>0 AND a.symbol IN :symbols""").bindparams(bindparam("symbols", expanding=True))
    with SessionLocal() as db:
        changes = dict(db.execute(stmt, {"day": trade_date, "prev": previous.isoformat(),
                       "symbols": [r["symbol"] for r in broken]}).all()) if broken else {}
    if trade_date == local_now().date().isoformat() and local_now().hour >= 15:
        from src.modules.screener.auction import fetch_symbols
        missing = [r["symbol"] for r in broken if r["symbol"] not in changes]
        for quote in fetch_symbols(missing):
            if (quote["quote_time"] >= trade_date.replace("-","")+"150000" and
                quote["quote_time"].startswith(trade_date.replace("-","")) and quote.get("volume") and
                quote.get("last") and quote.get("prev_close")):
                changes[quote["symbol"]] = round((quote["last"]/quote["prev_close"]-1)*100, 2)
    for row in broken:
        change = changes.get(row["symbol"])
        if change is None or float(change) < -5:
            continue
        weak.append(
            {
                "symbol": str(row.get("symbol") or ""),
                "name": row.get("name") or "",
                "broken_from": int(row.get("broken_from") or 0),
                "broken_reason": row.get("broken_reason") or "",
                "change_pct": change,
                "score": None,
            }
        )
    weak.sort(key=lambda row: -row["change_pct"])

    result = {
        "trade_date": trade_date,
        "yijiner": rows(1, YIJINER_MIN_SCORE),
        "erjinsan": rows(2, ERJINSAN_MIN_SCORE),
        "weak_to_strong": weak[:30],
        "_ts": time.time(),
    }
    _cache[key] = result
    return result


def with_auction(candidate: dict, trade_date: str, auction_map: dict) -> dict:
    symbol = candidate.get("symbol")
    snap = auction_map.get(symbol)
    if not snap:
        return candidate
    return {
        **candidate,
        "auction_pct": snap.get("pct"),
        "auction_volume": snap.get("volume"),
        "auction_fetched_at": snap.get("fetched_at"),
    }


def weak_to_strong_confirmed(trade_date: str) -> list[dict]:
    """弱转强确认：断板次日竞价高开 ≥2%。"""
    from src.modules.screener.auction import snapshot_map

    from datetime import date
    from src.platform.scheduling.trading_calendar import next_trading_day
    snaps = snapshot_map(next_trading_day("CN", date.fromisoformat(trade_date), include_self=False).isoformat())
    data = build(trade_date)
    confirmed = []
    for row in data.get("weak_to_strong") or []:
        snap = snaps.get(str(row.get("symbol")))
        if snap and (snap.get("pct") or 0) >= 2:
            confirmed.append(with_auction(row, trade_date, snaps))
    return confirmed


def available_days(limit: int = 10) -> list[str]:
    db = SessionLocal()
    try:
        rows = db.execute(
            text("SELECT DISTINCT trade_date FROM limit_up_pool ORDER BY trade_date DESC LIMIT :n"),
            {"n": limit},
        ).fetchall()
        return [str(row[0]) for row in rows]
    finally:
        db.close()
