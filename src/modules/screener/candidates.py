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
    missing_names = [row["symbol"] for row in weak if not row.get("name")]
    if missing_names:
        try:
            from src.modules.screener.theme_strength import _names_for

            filled = _names_for(missing_names)
            for row in weak:
                if not row.get("name") and filled.get(row["symbol"]):
                    row["name"] = filled[row["symbol"]]
        except Exception:  # noqa: BLE001
            logger.warning("[候选池] 弱转强候选补充股票名称失败", exc_info=True)

    # 回调弱转强：涨停（1–2板）→ 回调 1–3 天 → 次日竞价/盘中分时转强。
    # 作为候选池的新模式，与一进二/二进三/弱转强共用分组、详情和跟踪逻辑。
    weak_pullback: list[dict] = []
    try:
        from src.modules.screener import pullback_reversal

        pull = pullback_reversal.scan(trade_date)
    except Exception:  # noqa: BLE001
        logger.exception("[候选池] 回调弱转强扫描失败")
        pull = {}
    pull_market = pull.get("market") or {}
    for row in pull.get("items") or []:
        parts = row.get("parts") or {}
        factors = [
            {"key": "gene", "label": "涨停基因", "points": parts.get("gene", 0),
             "detail": f"{row.get('board_label')} · 涨停日 {row.get('zt_date')}"},
            {"key": "pullback", "label": "回调质量", "points": parts.get("pullback", 0),
             "detail": f"回调 {row.get('pullback_days')} 天 {row.get('pullback_pct'):+.1f}% · 缩量比 {row.get('vol_ratio')} · 守住涨停日低点与 MA10"},
            {"key": "stabilize", "label": "止跌蓄势", "points": parts.get("stabilize", 0),
             "detail": "T 日 K 线、量能与均线位置"},
            {"key": "theme", "label": "题材", "points": parts.get("theme", 0),
             "detail": (row.get("theme_name") or "—") + (f" · 强度第 {row.get('theme_rank')}" if row.get("theme_rank") else "")},
            {"key": "market", "label": "市场环境", "points": parts.get("market", 0),
             "detail": f"情绪 {pull_market.get('score')} · {pull_market.get('stage') or '未知'}"},
        ]
        weak_pullback.append(
            {
                "symbol": row["symbol"],
                "name": row["name"],
                "score": row["score"],
                "limit_up_days": row["zt_days"],
                "broken_from": row["zt_days"],
                "change_pct": row["t_change"],
                "first_seal_time": row["first_seal_time"],
                "turnover_rate": row["turnover_rate"],
                "concept": row.get("theme_name") or row.get("industry") or "",
                "factors": factors,
                "pullback": {
                    "zt_date": row["zt_date"],
                    "zt_days": row["zt_days"],
                    "board_label": row["board_label"],
                    "days": row["pullback_days"],
                    "pct": row["pullback_pct"],
                    "vol_ratio": row["vol_ratio"],
                    "support_price": row["support_price"],
                    "zt_low": row["zt_low"],
                    "ma5": row["ma5"],
                    "ma10": row["ma10"],
                    "t_close": row["t_close"],
                    "t_change": row["t_change"],
                    "t_vol_ratio5": row["t_vol_ratio5"],
                    "theme_name": row.get("theme_name") or "",
                    "theme_rank": row.get("theme_rank"),
                    "reasons": row.get("reasons") or [],
                    "actionable": bool(row.get("actionable")),
                    "next_pct": row.get("next_pct"),
                    "next_open_pct": row.get("next_open_pct"),
                    "next_limit_up": row.get("next_limit_up"),
                },
            }
        )

    result = {
        "trade_date": trade_date,
        "yijiner": rows(1, YIJINER_MIN_SCORE),
        "erjinsan": rows(2, ERJINSAN_MIN_SCORE),
        "weak_to_strong": weak[:30],
        "weak_pullback": weak_pullback,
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
