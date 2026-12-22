"""候选池打板策略的竞价/盘中通知。

和「操作计划」不同：候选池是 T+1 打板/追涨逻辑，不依赖 AI 情景价位，
而是按竞价溢价、昨日封板质量、分时弱转强给分级提醒。
"""

from __future__ import annotations

import logging
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from sqlalchemy.orm import Session

from src.platform.persistence.database import SessionLocal
from src.platform.persistence.models import LimitUpPool, StockSuggestion
from src.platform.scheduling.trading_calendar import is_trading_day
from src.platform.marketdata.models import MarketCode, MARKETS

logger = logging.getLogger(__name__)
TZ = ZoneInfo("Asia/Shanghai")

CANDIDATE_RULES = [
    {
        "id": "auction_premium",
        "title": "高开 2–5%",
        "action": "正常溢价，开盘看承接",
        "detail": "回踩不破开盘价、分时放量，可考虑打板",
    },
    {
        "id": "auction_strong",
        "title": "高开 ≥5%",
        "action": "高度一致，防加速兑现",
        "detail": "等换手回封或封单确认，不追一字板",
    },
    {
        "id": "auction_flat",
        "title": "平开 / 低开 2% 内",
        "action": "分歧，等 9:35 前快速翻红放量",
        "detail": "弱转强买点：翻红且量比 ≥1.5",
    },
    {
        "id": "auction_weak",
        "title": "低开 >2%",
        "action": "转弱，放弃",
        "detail": "不参与，观察是否跌停",
    },
    {
        "id": "zhaban_weak2strong",
        "title": "昨日炸板/烂板 + 今日高开 ≥3%",
        "action": "弱转强经典信号",
        "detail": "优先观察回封，注意封单与换手",
    },
    {
        "id": "duanban_reversal",
        "title": "昨日断板 + 竞价高开 ≥2%",
        "action": "断板反包候选",
        "detail": "自动列出，看开盘承接",
    },
]


def _limit_pct(symbol: str, name: str, pool_pct: float | None) -> float:
    if pool_pct and float(pool_pct) > 0:
        return float(pool_pct)
    if "ST" in (name or "").upper():
        return 5.0
    if symbol.startswith(("300", "301", "688", "689")):
        return 20.0
    if symbol.startswith(("4", "8")):
        return 30.0
    return 10.0


def _recent_same_alert(db: Session, symbol: str, key: str, minutes: int = 20) -> bool:
    since = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(minutes=minutes)
    rows = (
        db.query(StockSuggestion)
        .filter(
            StockSuggestion.stock_symbol == symbol,
            StockSuggestion.agent_name == "intraday_monitor",
            StockSuggestion.created_at >= since,
        )
        .order_by(StockSuggestion.id.desc())
        .limit(10)
        .all()
    )
    return any((row.meta or {}).get("alert_key") == key for row in rows)


def _suggest(track, action: str, label: str, signal: str, reason: str, key: str, phase: str) -> None:
    from src.modules.automation.suggestion_pool import save_suggestion

    save_suggestion(
        stock_symbol=track.symbol,
        stock_name=track.name or track.symbol,
        action=action,
        action_label=label,
        agent_name="intraday_monitor",
        agent_label="候选池打板",
        signal=signal,
        reason=reason,
        expires_hours=2,
        meta={"alert_key": key, "phase": phase, "strategy": "candidate"},
    )


def _active_tracks(db: Session):
    from src.modules.screener import watchtrack

    cutoff = (date.today() - timedelta(days=5)).isoformat()
    return (
        db.query(watchtrack.CandidateTrack)
        .filter(
            watchtrack.CandidateTrack.archived == 0,
            watchtrack.CandidateTrack.trade_date >= cutoff,
        )
        .all()
    )


def _pool_row(db: Session, symbol: str, day: str):
    return (
        db.query(LimitUpPool)
        .filter(LimitUpPool.symbol == symbol, LimitUpPool.trade_date == day)
        .first()
    )


def _quote_map(symbols: list[str]) -> dict[str, dict]:
    from src.platform.marketdata.marketdata_client import md_quote_rows

    try:
        return {row["symbol"]: row for row in md_quote_rows(symbols, "CN")}
    except Exception as exc:  # noqa: BLE001
        logger.warning("[候选池提醒] 取行情失败: %s", exc)
        return {}


def _auction_map(day: str) -> dict[str, dict]:
    from src.modules.screener import auction

    return auction.snapshot_map(day)


def auction_check() -> int:
    now = datetime.now(TZ)
    if not is_trading_day("CN", now.date()) or not (now.hour == 9 and 24 <= now.minute <= 32):
        return 0
    db = SessionLocal()
    try:
        from src.modules.screener import watch_automation
        settings = watch_automation.get_automation(db)
        if not settings.get("intraday") or settings.get("plan_mode") != "candidate":
            return 0
        tracks = _active_tracks(db)
        if not tracks:
            return 0
        quotes = _auction_map(now.date().isoformat()) or _quote_map([t.symbol for t in tracks])
        fired = 0
        for track in tracks:
            quote = quotes.get(track.symbol) or {}
            pct = quote.get("pct") if "pct" in quote else quote.get("change_pct")
            price = quote.get("open_price") or quote.get("current_price")
            if pct is None or price is None:
                continue
            pct = float(pct)
            pool = _pool_row(db, track.symbol, track.trade_date)
            limit_pct = _limit_pct(track.symbol, track.name, getattr(pool, "limit_pct", None))
            breaks = int(getattr(pool, "break_count", 0) or 0)
            days = int(getattr(pool, "limit_up_days", 0) or 0)
            keys: list[tuple[str, str, str, str]] = []
            if pct >= 5:
                keys.append(("auction_strong", "watch", "竞价高开≥5%", "高度一致，等换手回封，不追一字"))
            elif pct >= 2:
                keys.append(("auction_premium", "watch", f"竞价高开 {pct:+.2f}%", "正常溢价，看开盘承接；回踩不破开盘价可考虑打板"))
            elif pct > -2:
                keys.append(("auction_flat", "watch", f"竞价平开/低开 {pct:+.2f}%", "分歧，等 9:35 前翻红且量比≥1.5 再参与"))
            else:
                keys.append(("auction_weak", "avoid", f"竞价低开 {pct:+.2f}%", "转弱，放弃参与，观察是否跌停"))
            if breaks > 0 and pct >= 3:
                keys.append(("zhaban_weak2strong", "watch", f"昨日炸板/烂板 {breaks} 次 + 今日高开 {pct:+.2f}%", "弱转强经典信号，优先看回封"))
            if track.source == "weak" and pct >= 2:
                keys.append(("duanban_reversal", "watch", f"断板反包：竞价高开 {pct:+.2f}%", "断板反包候选，自动列出"))
            if track.source == "weak_pullback" and pct >= 2:
                keys.append(("pullback_reversal_auction", "watch", f"回调弱转强：竞价高开 {pct:+.2f}%",
                             "回调结束后的转强确认，开盘看承接；回踩不破开盘价可试仓"))
            for key, action, signal, reason in keys:
                full_key = f"{track.id}-{key}"
                if _recent_same_alert(db, track.symbol, full_key):
                    continue
                _suggest(
                    track, action, "竞价提醒", signal,
                    f"{track.name}（{track.symbol}）{reason}；昨日封板天数 {days}，开板 {breaks} 次，涨停幅度 {limit_pct:g}%",
                    full_key, "auction",
                )
                fired += 1
        return fired
    finally:
        db.close()


def intraday_scan() -> int:
    now = datetime.now(TZ)
    market = MARKETS.get(MarketCode.CN)
    if not is_trading_day("CN", now.date()) or not market or not market.is_trading_time():
        return 0
    db = SessionLocal()
    try:
        from src.modules.screener import watch_automation
        settings = watch_automation.get_automation(db)
        if not settings.get("intraday") or settings.get("plan_mode") != "candidate":
            return 0
        tracks = _active_tracks(db)
        if not tracks:
            return 0
        quotes = _quote_map([t.symbol for t in tracks])
        fired = 0
        for track in tracks:
            quote = quotes.get(track.symbol) or {}
            price = quote.get("current_price")
            pct = quote.get("change_pct")
            prev_close = quote.get("prev_close")
            high = quote.get("high_price")
            volume_ratio = quote.get("volume_ratio")
            if price is None or prev_close is None:
                continue
            price, prev_close = float(price), float(prev_close)
            pct = float(pct or 0)
            pool = _pool_row(db, track.symbol, track.trade_date)
            limit_pct = _limit_pct(track.symbol, track.name, getattr(pool, "limit_pct", None))
            limit_price = round(prev_close * (1 + limit_pct / 100), 2)

            if time(9, 30) <= now.time() <= time(9, 35) and -2 < pct and price > prev_close and float(volume_ratio or 0) >= 1.5:
                key = f"{track.id}-weak2strong"
                if not _recent_same_alert(db, track.symbol, key):
                    label = "回调弱转强买点" if track.source == "weak_pullback" else "弱转强买点"
                    reason = (
                        "回调结束后的弱转强，按计划最多 2 只、持有 1–3 天，跌破开盘价止损"
                        if track.source == "weak_pullback"
                        else "分歧转强，按候选池打法可小仓试错，跌破开盘价止损"
                    )
                    _suggest(
                        track, "buy", label,
                        f"9:35 前翻红 {pct:+.2f}%，量比 {float(volume_ratio):.1f}",
                        reason,
                        key, "intraday",
                    )
                    fired += 1

            if price >= limit_price - 0.001:
                key = f"{track.id}-sealed"
                if not _recent_same_alert(db, track.symbol, key):
                    _suggest(
                        track, "buy", "封板确认",
                        f"触及涨停 {limit_price:g}（{pct:+.2f}%）",
                        "封板确认，打板需看封单与换手；若封单快速减少注意炸板",
                        key, "intraday",
                    )
                    fired += 1
            elif high and float(high) >= limit_price - 0.001 and price < limit_price - 0.01:
                key = f"{track.id}-broken"
                if not _recent_same_alert(db, track.symbol, key):
                    _suggest(
                        track, "sell", "炸板风险",
                        f"涨停 {limit_price:g} 打开，现价 {price:g}",
                        "炸板回落，打板仓位注意止盈/止损",
                        key, "intraday",
                    )
                    fired += 1
        return fired
    finally:
        db.close()


def register_candidate_alert_jobs(scheduler) -> None:
    from apscheduler.triggers.cron import CronTrigger
    from apscheduler.triggers.interval import IntervalTrigger

    scheduler.add_job(
        auction_check,
        CronTrigger(day_of_week="mon-fri", hour=9, minute="26", timezone=TZ),
        id="candidate_alert_auction",
        replace_existing=True,
        coalesce=True,
        max_instances=1,
    )
    scheduler.add_job(
        intraday_scan,
        IntervalTrigger(seconds=60, timezone=TZ),
        id="candidate_alert_intraday",
        replace_existing=True,
        coalesce=True,
        max_instances=1,
    )

def send_test_alert() -> dict | None:
    """生成一条演示用提醒，方便确认通知样式（不依赖交易时段）。"""
    db = SessionLocal()
    try:
        tracks = _active_tracks(db)
        if not tracks:
            return None
        track = tracks[0]
        quote = _auction_map(date.today().isoformat()).get(track.symbol) or {}
        if not quote:
            quote = _quote_map([track.symbol]).get(track.symbol) or {}
        pct = float(quote.get("pct") if quote.get("pct") is not None else quote.get("change_pct") or 3.2)
        price = quote.get("open_price") or quote.get("current_price")
        pool = _pool_row(db, track.symbol, track.trade_date)
        breaks = int(getattr(pool, "break_count", 0) or 0)
        days = int(getattr(pool, "limit_up_days", 0) or 0)
        if pct >= 5:
            signal, reason = f"【测试】竞价高开 {pct:+.2f}%", "高度一致，等换手回封，不追一字"
        elif pct >= 2:
            signal, reason = f"【测试】竞价高开 {pct:+.2f}%", "正常溢价，开盘看承接；回踩不破开盘价可打板"
        elif pct > -2:
            signal, reason = f"【测试】竞价平开/低开 {pct:+.2f}%", "分歧，等 9:35 前翻红且量比≥1.5 再参与"
        else:
            signal, reason = f"【测试】竞价低开 {pct:+.2f}%", "转弱，放弃参与，观察是否跌停"
        _suggest(
            track, "watch", "测试提醒", signal,
            f"{reason}；昨日封板 {days} 天、开板 {breaks} 次（测试数据，仅用于预览提醒样式）",
            f"test-{datetime.now(TZ).strftime('%H%M%S')}", "test",
        )
        return {
            "symbol": track.symbol,
            "name": track.name,
            "label": "测试提醒",
            "signal": signal,
            "action": "watch",
        }
    finally:
        db.close()
