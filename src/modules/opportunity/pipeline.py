"""收盘选股流水线：范围 → 候选 → 准入 → 排序 → 观察单 → 汇总消息。

P1 的范围按用户选择固定为「选股候选池」，不接全 A、不接市场榜单。
P2 补上「为什么没选它」的落选记录，P3 补上情绪门控与价格锚点。

每一步都可以单独替换：``builder`` 换候选来源，``checker`` 换准入实现。
幂等：同日重复运行只会补建缺失的单，不会重复建单、不会重复推送。
"""

from __future__ import annotations

import logging
import time
from datetime import date, timedelta

from sqlalchemy.orm import Session

from src.modules.opportunity import anchors, emotion, messages, sources, watches
from src.platform.persistence.database import SessionLocal

logger = logging.getLogger(__name__)

DEFAULT_QUOTA = 2
DEFAULT_EXPIRE_DAYS = 2


def _playbook_settings(db: Session) -> dict:
    """取启用策略卡的配额/有效期/门控；多张卡取最宽松的配额与最严格的情绪门控。"""
    from src.platform.persistence.models import StrategyPlaybook

    rows = db.query(StrategyPlaybook).filter(StrategyPlaybook.enabled.is_(True)).all()
    if not rows:
        return {
            "enabled": 0,
            "quota": DEFAULT_QUOTA,
            "expire_days": DEFAULT_EXPIRE_DAYS,
            "gate": "record",
        }
    quota = max(int(getattr(row, "watch_quota", 0) or 0) for row in rows) or DEFAULT_QUOTA
    expire_days = max(int(getattr(row, "expire_days", 0) or 0) for row in rows) or DEFAULT_EXPIRE_DAYS
    gate = emotion.pick_gate([str(getattr(row, "emotion_gate", "") or "") for row in rows])
    return {"enabled": len(rows), "quota": quota, "expire_days": expire_days, "gate": gate}


def _rank(rows: list[dict], quota: int) -> tuple[list[dict], list[dict]]:
    """名次按策略分开算：同一条策略内按候选分、命中数排序，只留前 N 只。

    名额之外的票不是「没命中」，而是「命中了但排不进名额」，
    单独记成 below_quota，复盘时才能算出漏掉多少。
    """
    kept: list[dict] = []
    dropped: list[dict] = []
    counters: dict[str, int] = {}
    for row in rows:
        name = str(row.get("strategy_name") or "我的策略")
        counters[name] = counters.get(name, 0) + 1
        rank = counters[name]
        if rank > max(1, int(quota)):
            dropped.append({**row, "rank_in_strategy": rank})
            continue
        kept.append({**row, "rank_in_strategy": rank})
    return kept, dropped


def _rejections_from_stats(stats: dict) -> list[dict]:
    return list(stats.get("rejections") or [])


def _save_rejections(db: Session, run_id: int, trade_date: str, rows: list[dict]) -> int:
    from src.platform.persistence.models import OpportunityRejection

    if not rows:
        # 空结果不覆盖既有画面：宁可留着上一次的落选原因，也不要一次空跑把它抹掉
        return 0

    # 同一天重跑只保留最近一次的落选画面，避免同一只票堆多份原因
    db.query(OpportunityRejection).filter(
        OpportunityRejection.trade_date == str(trade_date)
    ).delete(synchronize_session=False)

    seen: set[tuple[str, str]] = set()
    saved = 0
    for row in rows:
        key = (str(row.get("symbol") or ""), str(row.get("kind") or ""))
        if not key[0] or key in seen:
            continue
        seen.add(key)
        db.add(
            OpportunityRejection(
                run_id=run_id,
                trade_date=trade_date,
                market=str(row.get("market") or "CN"),
                symbol=key[0],
                name=str(row.get("name") or ""),
                source=str(row.get("source") or ""),
                strategy_name=str(row.get("strategy_name") or ""),
                kind=key[1],
                reason=str(row.get("reason") or "")[:500],
                missing=list(row.get("missing") or [])[:8],
                candidate_score=row.get("candidate_score"),
                rank_in_strategy=row.get("rank_in_strategy"),
            )
        )
        saved += 1
    return saved


def run_close(
    as_of: str | None = None,
    *,
    db: Session | None = None,
    notify: bool = True,
    builder=None,
    checker=None,
    stage_reader=None,
    anchor_reader=None,
) -> dict:
    """执行一次收盘选股，返回本次运行的可核对结果。"""
    from src.modules.screener.snapshot import latest_trade_date

    read_anchor = anchor_reader or anchors.anchors

    trade_date = str(as_of or latest_trade_date().isoformat())
    own = db is None
    db = db or SessionLocal()
    try:
        run = watches.create_run(db, "close", trade_date)
        settings = _playbook_settings(db)

        stage_info = (stage_reader or emotion.stage_of)(trade_date)
        action = emotion.decide(settings["gate"], stage_info.get("stage", ""), stage_info.get("available", False))

        candidates = sources.screener_pool(trade_date, builder=builder)
        if not candidates and builder is None:
            # 服务刚启动时涨停池还没就绪，候选池会瞬间读空；收盘任务只跑一次，多等一会儿
            for delay in (5, 15):
                time.sleep(delay)
                candidates = sources.screener_pool(trade_date, builder=builder)
                if candidates:
                    break
        universe_size = len(candidates)

        rows, stats = sources.playbook_matches(candidates, db, checker=checker)

        # 只有「候选里根本没有适用的策略卡」才兜底；
        # 有卡但一条都没命中，是真实的零命中，不能用候选分凑名额。
        if not stats.get("configured"):
            rows = sources.pool_fallback(candidates, settings["quota"])
            stats["checked"] = universe_size

        kept, dropped = _rank(rows, settings["quota"])

        rejections = _rejections_from_stats(stats)
        kept_symbols = {str(row.get("symbol") or "") for row in kept}
        rejections = [row for row in rejections if str(row.get("symbol") or "") not in kept_symbols]
        for row in dropped:
            rejections.append(
                {
                    "market": row.get("market"),
                    "symbol": row.get("symbol"),
                    "name": row.get("name"),
                    "source": row.get("enter_source"),
                    "strategy_name": row.get("strategy_name"),
                    "kind": "below_quota",
                    "reason": f"命中但排在第 {row.get('rank_in_strategy')} 名，超出名额 {settings['quota']}",
                    "candidate_score": row.get("candidate_score"),
                    "rank_in_strategy": row.get("rank_in_strategy"),
                }
            )

        created = 0
        saved: list[dict] = []
        watch_rows = []
        blocked = action == emotion.BLOCK
        for row in kept:
            if blocked:
                rejections.append(
                    {
                        "market": row.get("market"),
                        "symbol": row.get("symbol"),
                        "name": row.get("name"),
                        "source": row.get("enter_source"),
                        "strategy_name": row.get("strategy_name"),
                        "kind": "emotion_gate",
                        "reason": f"情绪「{stage_info.get('stage')}」按门控 {settings['gate']} 不建单",
                        "candidate_score": row.get("candidate_score"),
                        "rank_in_strategy": row.get("rank_in_strategy"),
                    }
                )
                continue

            # 策略自带锚点优先：这才是「我的策略」决定「等什么」的地方
            spec = row.get("anchors")
            if spec:
                price_anchor = anchors.resolve(spec, row["symbol"], trade_date)
            else:
                price_anchor = read_anchor(row["symbol"], trade_date)
            expire_days = int(price_anchor.get("expire_days") or settings["expire_days"])
            watch, is_new = watches.upsert_watch(
                db,
                **{
                    "market": row.get("market") or "CN",
                    "symbol": row["symbol"],
                    "name": row.get("name") or "",
                    "strategy_id": row.get("strategy_id") or 0,
                    "revision_id": row.get("revision_id") or 0,
                    "rules_hash": row.get("rules_hash") or "",
                    "strategy_name": row.get("strategy_name") or "",
                    "enter_date": trade_date,
                    "enter_source": row.get("enter_source") or "screener_pool",
                    "enter_reason": row.get("enter_reason") or "",
                    "candidate_score": row.get("candidate_score"),
                    "rank_in_strategy": row.get("rank_in_strategy"),
                    "trigger_desc": price_anchor.get("trigger_desc") or row.get("trigger_desc") or "",
                    "trigger_price": price_anchor.get("trigger_price"),
                    "invalid_price": price_anchor.get("invalid_price"),
                    "expire_date": watches.expire_date_for(trade_date, expire_days),
                    "data_as_of": price_anchor.get("data_as_of") or row.get("data_as_of") or "",
                },
            )
            if is_new:
                watch.emotion_stage = str(stage_info.get("stage") or "")
                if action == emotion.RECORD:
                    watch.push_state = "skipped"
                created += 1
                watches.add_event(
                    db,
                    watch,
                    "check",
                    payload={
                        "enter_reason": watch.enter_reason,
                        "strategy_name": watch.strategy_name,
                        "rules_hash": watch.rules_hash,
                        "candidate_score": watch.candidate_score,
                        "emotion_stage": watch.emotion_stage,
                        "trigger_price": watch.trigger_price,
                        "invalid_price": watch.invalid_price,
                    },
                )
            watch_rows.append(watch)
            saved.append(watches.to_dict(watch))
            if not is_new and watch.trigger_price is None and price_anchor.get("trigger_price") is not None:
                # 老记录只补锚点，不动状态与推送标记（保持幂等）
                watch.trigger_price = price_anchor["trigger_price"]
                watch.invalid_price = price_anchor.get("invalid_price")
                watch.trigger_desc = price_anchor.get("trigger_desc") or watch.trigger_desc
                if not watch.emotion_stage:
                    watch.emotion_stage = str(stage_info.get("stage") or "")
                db.flush()

        rejected = _save_rejections(db, run.id, trade_date, rejections)

        run.quota = settings["quota"]
        run.emotion_stage = str(stage_info.get("stage") or "")
        finish_status = "ok" if universe_size else "partial"
        finish_error = ""
        if not universe_size:
            finish_error = "候选池为空：当日涨停池尚未就绪或没有候选，本次未生成观察单"
        run_summary = watches.finish_run(
            db,
            run,
            status=finish_status,
            error=finish_error,
            universe_size=universe_size,
            checked=stats.get("checked", 0),
            missing_data=stats.get("missing_data", 0),
            hit_count=len(kept),
            watch_created=created,
        )
        result = {
            "run_id": run.id,
            "trade_date": trade_date,
            "status": runs_status(run_summary),
            "universe_size": run_summary.universe_size,
            "checked": run_summary.checked,
            "missing_data": run_summary.missing_data,
            "hit_count": run_summary.hit_count,
            "watch_created": created,
            "rejected": rejected,
            "emotion": {"stage": stage_info.get("stage"), "gate": settings["gate"], "action": action},
            "items": saved,
        }

        # 只推还没推过的单：同日重跑不会重复打扰；情绪门控 record 的票标记 skipped，不推
        targets = [
            watch
            for watch in watch_rows
            if (watch.push_state or "none") == "none"
        ]
        pushed = 0
        if notify and targets:
            pushed = messages.send_close_summary(trade_date, runs_payload(run_summary), saved)
            if pushed:
                for watch in targets:
                    watch.push_state = "sent"
                    watch.push_key = f"{trade_date}:{watch.id}"
                    watch.push_at = watches.now()
                db.flush()
        run.pushed = pushed
        db.flush()
        result["pushed"] = pushed

        if own:
            db.commit()
        return result
    except Exception as exc:  # noqa: BLE001
        logger.exception("[机会中心] 收盘选股失败")
        try:
            # 记失败账，方便页面区分「零命中」与「没跑完」
            failed = watches.create_run(db, "close", trade_date)
            watches.finish_run(db, failed, status="failed", error=repr(exc))
            if own:
                db.commit()
        except Exception:  # noqa: BLE001
            logger.exception("[机会中心] 失败账写入也失败")
        return {
            "run_id": None,
            "trade_date": trade_date,
            "status": "failed",
            "error": repr(exc),
            "items": [],
        }
    finally:
        if own:
            db.close()


def runs_status(run) -> str:
    return str(getattr(run, "status", "") or "")


def runs_payload(run) -> dict:
    return {
        "universe_size": getattr(run, "universe_size", 0) or 0,
        "checked": getattr(run, "checked", 0) or 0,
        "missing_data": getattr(run, "missing_data", 0) or 0,
        "hit_count": getattr(run, "hit_count", 0) or 0,
        "watch_created": getattr(run, "watch_created", 0) or 0,
    }


def run_settle(day: str | None = None, *, db: Session | None = None) -> dict:
    """到期结算：把过了有效期仍未触发的观察单归位。"""
    own = db is None
    db = db or SessionLocal()
    run = None
    try:
        run = watches.create_run(db, "settle", str(day or watches.today()))
        expired = watches.expire_stale(db, day=day)
        watches.finish_run(db, run, status="ok", hit_count=expired)
        if own:
            db.commit()
        return {"run_id": run.id, "expired": expired}
    except Exception as exc:  # noqa: BLE001
        logger.exception("[机会中心] 结算失败")
        try:
            if run is not None:
                watches.finish_run(db, run, status="failed", error=repr(exc))
                if own:
                    db.commit()
        except Exception:  # noqa: BLE001
            logger.exception("[机会中心] 结算失败账写入也失败")
        return {"run_id": None, "expired": 0, "error": repr(exc)}
    finally:
        if own:
            db.close()


def review(days: int = 10, *, db: Session | None = None) -> dict:
    """复盘：每天建了几单、触发几单、名额之外还命中几单。"""
    from src.platform.persistence.models import (
        OpportunityRejection,
        OpportunityRun,
        OpportunityWatch,
    )

    own = db is None
    db = db or SessionLocal()
    try:
        end = date.today()
        start = (end - timedelta(days=max(1, int(days)) - 1)).isoformat()
        rows = (
            db.query(OpportunityWatch)
            .filter(OpportunityWatch.enter_date >= start)
            .all()
        )
        by_day: dict[str, dict] = {}
        for row in rows:
            bucket = by_day.setdefault(
                row.enter_date,
                {"trade_date": row.enter_date, "created": 0, "triggered": 0, "invalidated": 0, "expired": 0, "pending": 0},
            )
            bucket["created"] += 1
            if row.status == watches.TRIGGERED:
                bucket["triggered"] += 1
            elif row.status == watches.INVALIDATED:
                bucket["invalidated"] += 1
            elif row.status == watches.EXPIRED:
                bucket["expired"] += 1
            elif row.status == watches.PENDING:
                bucket["pending"] += 1

        rejects = (
            db.query(OpportunityRejection)
            .filter(OpportunityRejection.trade_date >= start)
            .all()
        )
        for row in rejects:
            bucket = by_day.setdefault(
                row.trade_date,
                {"trade_date": row.trade_date, "created": 0, "triggered": 0, "invalidated": 0, "expired": 0, "pending": 0},
            )
            key = f"{row.kind}"
            bucket[key] = (bucket.get(key) or 0) + 1

        runs = (
            db.query(OpportunityRun)
            .filter(OpportunityRun.trade_date >= start, OpportunityRun.kind == "close")
            .all()
        )
        for row in runs:
            bucket = by_day.setdefault(row.trade_date, {"trade_date": row.trade_date})
            bucket["run_status"] = row.status
            bucket["universe_size"] = row.universe_size or 0
            bucket["emotion_stage"] = row.emotion_stage or ""
            bucket["quota"] = row.quota or 0

        days_sorted = sorted(by_day.values(), key=lambda item: item.get("trade_date") or "", reverse=True)
        created = sum(item.get("created") or 0 for item in days_sorted)
        triggered = sum(item.get("triggered") or 0 for item in days_sorted)
        return {
            "start": start,
            "end": end.isoformat(),
            "days": days_sorted,
            "totals": {
                "created": created,
                "triggered": triggered,
                "invalidated": sum(item.get("invalidated") or 0 for item in days_sorted),
                "expired": sum(item.get("expired") or 0 for item in days_sorted),
                "below_quota": sum(item.get("below_quota") or 0 for item in days_sorted),
                "not_matched": sum(item.get("not_matched") or 0 for item in days_sorted),
                "trigger_rate": round(triggered / created, 4) if created else 0,
            },
        }
    finally:
        if own:
            db.close()
