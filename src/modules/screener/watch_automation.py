"""候选池跟踪的自动化链路：AI 研判 → 操作计划 → 价格提醒 → 竞价/盘中监控。"""

from __future__ import annotations

import asyncio
import logging
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from sqlalchemy.orm import Session

from src.platform.persistence.database import SessionLocal
from src.platform.persistence.models import AppSettings, OperationPlan, PriceAlertRule, Stock, StockSuggestion
from src.platform.scheduling.trading_calendar import is_trading_day
from src.platform.marketdata.models import MarketCode, MARKETS

logger = logging.getLogger(__name__)
TZ = ZoneInfo("Asia/Shanghai")

SETTING_KEYS = {
    "auto_plan": "watch_auto_plan",
    "auto_alert": "watch_auto_alert",
    "intraday": "watch_auto_intraday",
}
DEFAULTS = {"auto_plan": True, "auto_alert": True, "intraday": True}
MODE_KEY = "watch_plan_mode"
MODE_DEFAULT = "candidate"


def _get_flag(db: Session, key: str, default: bool) -> bool:
    row = db.query(AppSettings).filter(AppSettings.key == key).first()
    if not row or row.value in (None, ""):
        return default
    return str(row.value).strip() not in ("0", "false", "False", "off")


def get_automation(db: Session) -> dict:
    result = {name: _get_flag(db, SETTING_KEYS[name], DEFAULTS[name]) for name in SETTING_KEYS}
    row = db.query(AppSettings).filter(AppSettings.key == MODE_KEY).first()
    mode = (row.value if row and row.value else MODE_DEFAULT).strip()
    result["plan_mode"] = mode if mode in ("candidate", "operation_plan") else MODE_DEFAULT
    return result


def set_automation(db: Session, values: dict) -> dict:
    for name, key in SETTING_KEYS.items():
        if name not in values:
            continue
        row = db.query(AppSettings).filter(AppSettings.key == key).first()
        text = "1" if values[name] else "0"
        if row:
            row.value = text
        else:
            db.add(AppSettings(key=key, value=text, description="候选池跟踪自动化开关"))
    if values.get("plan_mode") in ("candidate", "operation_plan"):
        row = db.query(AppSettings).filter(AppSettings.key == MODE_KEY).first()
        if row:
            row.value = values["plan_mode"]
        else:
            db.add(AppSettings(key=MODE_KEY, value=values["plan_mode"], description="跟踪通知方案"))
    db.commit()
    return get_automation(db)


def _active_plans(db: Session) -> list[OperationPlan]:
    """最近一个交易日以来、仍在跟踪中的计划。"""
    from src.modules.screener import watchtrack

    tracked = {
        row.symbol
        for row in db.query(watchtrack.CandidateTrack)
        .filter(watchtrack.CandidateTrack.archived == 0)
        .all()
    }
    if not tracked:
        return []
    plans: list[OperationPlan] = []
    for symbol in tracked:
        row = (
            db.query(OperationPlan)
            .filter(OperationPlan.stock_symbol == symbol, OperationPlan.market == "CN")
            .order_by(OperationPlan.plan_date.desc(), OperationPlan.id.desc())
            .first()
        )
        if not row:
            continue
        try:
            if row.plan_date < (date.today() - timedelta(days=5)).isoformat():
                continue
        except Exception:  # noqa: BLE001
            pass
        plans.append(row)
    return plans


def _expire_at(plan: OperationPlan) -> str:
    day = date.today() + timedelta(days=1)
    for _ in range(10):
        if day.weekday() < 5:
            break
        day += timedelta(days=1)
    return f"{day.isoformat()} 15:00"


def _level_condition(level: str, scenario: dict):
    if level == "entry":
        low = float(scenario.get("entry_low") or 0)
        high = float(scenario.get("entry_high") or 0)
        if low <= 0 or high <= 0:
            return None
        return {"op": "and", "items": [{"type": "price", "op": "between", "value": [low, high]}]}
    if level == "stop_loss":
        price = float(scenario.get("stop_loss_num") or 0)
        if price <= 0:
            return None
        return {"op": "and", "items": [{"type": "price", "op": "<=", "value": price}]}
    lo = float(scenario.get(f"{level}_low") or 0)
    hi = float(scenario.get(f"{level}_high") or 0)
    price = lo or hi
    if price <= 0:
        return None
    return {"op": "and", "items": [{"type": "price", "op": ">=", "value": price}]}


def create_alerts_for_plan(plan_id: int) -> int:
    """把操作计划里的买入/止损/目标位自动建成价格提醒。"""
    db = SessionLocal()
    try:
        if not get_automation(db)["auto_alert"]:
            return 0
        plan = db.query(OperationPlan).filter(OperationPlan.id == plan_id).first()
        if not plan:
            return 0
        stock = (
            db.query(Stock)
            .filter(Stock.symbol == plan.stock_symbol, Stock.market == plan.market)
            .first()
        )
        if not stock:
            from sqlalchemy import func

            max_order = db.query(func.max(Stock.sort_order)).scalar() or 0
            stock = Stock(
                symbol=plan.stock_symbol,
                name=plan.stock_name or plan.stock_symbol,
                market=plan.market or "CN",
                sort_order=int(max_order) + 1,
            )
            db.add(stock)
            db.commit()
            db.refresh(stock)
        from src.modules.market import price_alert_service

        created = 0
        expire = _expire_at(plan)
        scenarios = plan.scenarios or []
        for index, scenario in enumerate(scenarios):
            if not isinstance(scenario, dict) or scenario.get("action_type") not in ("buy", "add"):
                continue
            title = str(scenario.get("title") or f"情景{index + 1}")
            for level in ("entry", "stop_loss", "target1"):
                condition = _level_condition(level, scenario)
                if not condition:
                    continue
                label = f"{title} · {level}"
                exists = (
                    db.query(PriceAlertRule)
                    .filter(
                        PriceAlertRule.source_plan_id == plan.id,
                        PriceAlertRule.source_label == label,
                    )
                    .first()
                )
                if exists:
                    continue
                try:
                    price_alert_service.create_alert_rule(
                        db,
                        stock_id=stock.id,
                        name=f"【计划】{plan.stock_name} {title} · {level}",
                        condition_group=condition,
                        market_hours_mode="trading_only",
                        cooldown_minutes=30,
                        max_triggers_per_day=2,
                        repeat_mode="repeat",
                        expire_at=price_alert_service.parse_expire_at(expire),
                        source="operation_plan",
                        source_plan_id=plan.id,
                        source_label=label,
                    )
                    created += 1
                except (ValueError, LookupError) as exc:
                    logger.warning("[跟踪自动化] 建提醒失败 %s %s: %s", plan.stock_symbol, level, exc)
            if created >= 6:
                break
        logger.info("[跟踪自动化] %s 自动创建提醒 %s 条", plan.stock_symbol, created)
        return created
    finally:
        db.close()


async def generate_plan_for_track(track_id: int, force: bool = False) -> int | None:
    """跟踪记录生成操作计划；成功后按开关自动建提醒。"""
    db = SessionLocal()
    try:
        settings = get_automation(db)
        if not force and (not settings["auto_plan"] or settings.get("plan_mode") != "operation_plan"):
            return None
        from src.modules.screener import watchtrack

        track = db.query(watchtrack.CandidateTrack).filter(watchtrack.CandidateTrack.id == track_id).first()
        if not track:
            return None
        symbol, name = track.symbol, track.name or track.symbol
    finally:
        db.close()

    try:
        from src.platform.runtime.config import StockConfig
        from src.modules.automation.operation_plan import OperationPlanAgent
        import server

        context = server.build_context("operation_plan")
        context.suppress_notify = True
        if not any(item.symbol == symbol for item in context.config.watchlist):
            context.config.watchlist.append(
                StockConfig(symbol=symbol, name=name, market=MarketCode.CN)
            )
        agent = OperationPlanAgent()
        await agent.run_single(context, symbol)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[跟踪自动化] %s 生成操作计划失败: %s", symbol, exc, exc_info=True)
        return None

    db = SessionLocal()
    try:
        plan = (
            db.query(OperationPlan)
            .filter(OperationPlan.stock_symbol == symbol, OperationPlan.market == "CN")
            .order_by(OperationPlan.plan_date.desc(), OperationPlan.id.desc())
            .first()
        )
        plan_id = plan.id if plan else None
    finally:
        db.close()
    if plan_id:
        create_alerts_for_plan(plan_id)
    return plan_id


def _suggest(plan: OperationPlan, action: str, label: str, signal: str, reason: str, meta: dict) -> None:
    from src.modules.automation.suggestion_pool import save_suggestion

    save_suggestion(
        stock_symbol=plan.stock_symbol,
        stock_name=plan.stock_name or plan.stock_symbol,
        action=action,
        action_label=label,
        agent_name="intraday_monitor",
        agent_label="计划监控",
        signal=signal,
        reason=reason,
        expires_hours=2,
        meta={**meta, "plan_id": plan.id, "plan_date": plan.plan_date},
    )


def _recent_same_alert(db: Session, symbol: str, key: str) -> bool:
    since = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(minutes=20)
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


def _scan(phase: str) -> int:
    now = datetime.now(TZ)
    if not is_trading_day("CN", now.date()):
        return 0
    db_settings = SessionLocal()
    try:
        settings = get_automation(db_settings)
    finally:
        db_settings.close()
    if not settings.get("intraday") or settings.get("plan_mode") != "operation_plan":
        return 0
    if phase == "auction" and not (now.hour == 9 and 15 <= now.minute <= 29):
        return 0
    if phase == "intraday":
        market = MARKETS.get(MarketCode.CN)
        if not market or not market.is_trading_time():
            return 0

    from src.platform.marketdata.marketdata_client import md_quote_rows

    db = SessionLocal()
    try:
        plans = _active_plans(db)
        if not plans:
            return 0
        symbols = [plan.stock_symbol for plan in plans]
        quotes: dict[str, dict] = {}
        if phase == "auction":
            from src.modules.screener import auction

            snapshots = auction.snapshot_map(now.date().isoformat())
            for symbol in symbols:
                snap = snapshots.get(symbol)
                if snap:
                    quotes[symbol] = {
                        "current_price": snap.get("open_price"),
                        "change_pct": snap.get("pct"),
                        "prev_close": snap.get("prev_close"),
                        "amount": snap.get("amount"),
                    }
        if not quotes:
            try:
                for row in md_quote_rows(symbols, "CN"):
                    quotes[row["symbol"]] = row
            except Exception as exc:  # noqa: BLE001
                logger.warning("[跟踪自动化] 取行情失败: %s", exc)
        fired = 0
        for plan in plans:
            quote = quotes.get(plan.stock_symbol) or {}
            price = quote.get("current_price")
            pct = quote.get("change_pct")
            if price is None:
                continue
            price = float(price)
            for index, scenario in enumerate(plan.scenarios or []):
                if not isinstance(scenario, dict):
                    continue
                title = str(scenario.get("title") or f"情景{index + 1}")
                entry_low = float(scenario.get("entry_low") or 0)
                entry_high = float(scenario.get("entry_high") or 0)
                stop = float(scenario.get("stop_loss_num") or 0)
                target = float(scenario.get("target1_low") or scenario.get("target1_high") or 0)
                if entry_low and entry_high and entry_low <= price <= entry_high:
                    key = f"{plan.id}-{index}-entry"
                    if not _recent_same_alert(db, plan.stock_symbol, key):
                        _suggest(
                            plan, "buy", "计划买点", f"现价 {price:g} 进入 {entry_low:g}-{entry_high:g} 区间",
                            f"{title}：{scenario.get('condition') or ''}",
                            {"alert_key": key, "phase": phase},
                        )
                        fired += 1
                if stop and price <= stop:
                    key = f"{plan.id}-{index}-stop"
                    if not _recent_same_alert(db, plan.stock_symbol, key):
                        _suggest(
                            plan, "sell", "计划止损", f"现价 {price:g} 跌破止损 {stop:g}",
                            f"{title}：止损条件触发",
                            {"alert_key": key, "phase": phase},
                        )
                        fired += 1
                if target and price >= target:
                    key = f"{plan.id}-{index}-target"
                    if not _recent_same_alert(db, plan.stock_symbol, key):
                        _suggest(
                            plan, "reduce", "计划目标", f"现价 {price:g} 触及目标 {target:g}",
                            f"{title}：目标位到达",
                            {"alert_key": key, "phase": phase},
                        )
                        fired += 1
            if phase == "auction" and pct is not None and abs(float(pct)) >= 3:
                key = f"{plan.id}-auction-move"
                if not _recent_same_alert(db, plan.stock_symbol, key):
                    direction = "高开" if float(pct) > 0 else "低开"
                    _suggest(
                        plan, "watch", "竞价异动", f"{direction} {float(pct):+.2f}%",
                        f"竞价价格 {price:g}，请对照操作计划决定是否参与",
                        {"alert_key": key, "phase": "auction"},
                    )
                    fired += 1
        return fired
    finally:
        db.close()


def auction_check() -> int:
    try:
        return _scan("auction")
    except Exception:  # noqa: BLE001
        logger.exception("[跟踪自动化] 竞价检查失败")
        return 0


def intraday_scan() -> int:
    try:
        return _scan("intraday")
    except Exception:  # noqa: BLE001
        logger.exception("[跟踪自动化] 盘中计划监控失败")
        return 0


def register_watch_automation_jobs(scheduler) -> None:
    from apscheduler.triggers.cron import CronTrigger
    from apscheduler.triggers.interval import IntervalTrigger

    scheduler.add_job(
        auction_check,
        CronTrigger(day_of_week="mon-fri", hour=9, minute="20,26", timezone=TZ),
        id="watch_automation_auction",
        replace_existing=True,
        coalesce=True,
        max_instances=1,
    )
    scheduler.add_job(
        intraday_scan,
        IntervalTrigger(seconds=120, timezone=TZ),
        id="watch_automation_intraday",
        replace_existing=True,
        coalesce=True,
        max_instances=1,
    )
