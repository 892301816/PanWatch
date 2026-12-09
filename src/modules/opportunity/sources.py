"""候选来源：把「选股候选池」和「我的策略」变成统一的 Candidate。

P1 只接两个来源（用户选择的范围 = 选股候选池）：

- ``screener_pool``：一进二 / 二进三 / 弱转强，带候选分；
- ``playbook``：用启用的策略卡对同一个池子做准入判断。

后续要加 ``market_scan`` / ``watchlist_agent`` 时，只需在这里补一个函数并注册，
不改变 pipeline 的编排。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

logger = logging.getLogger(__name__)

SOURCE_LABELS = {
    "screener_pool": "选股候选池",
    "playbook": "我的策略",
    "market_scan": "市场池",
    "watchlist_agent": "Agent建议",
}

_BUY_PASS = ("符合买入",)
_BUY_NEAR = ("接近买入",)


@dataclass(frozen=True)
class Candidate:
    """一个候选票，带来源、分数与人话理由。"""

    market: str
    symbol: str
    name: str
    source: str
    score: float | None
    reason: str
    data_as_of: str
    extra: dict = field(default_factory=dict)


def screener_pool(trade_date: str, *, builder=None, force: bool = True) -> list[Candidate]:
    """选股候选池：一进二 / 二进三 / 弱转强，按候选分排序去重。

    默认 ``force=True`` 现算：候选池有 5 分钟缓存，若在涨停池就绪前被请求过一次，
    缓存里会留下空结果，收盘任务直接读缓存就会「扫描 0 只」。收盘只跑一次，
    现算的几秒钟不差，换的是不漏票。
    """
    if builder is None:
        from src.modules.screener import candidates as screener_candidates

        builder = lambda day: screener_candidates.build(day, force=force)  # noqa: E731

    data = builder(trade_date) or {}
    as_of = str(data.get("trade_date") or trade_date or "")
    merged: dict[str, Candidate] = {}
    for bucket, label in (
        ("yijiner", "一进二候选"),
        ("erjinsan", "二进三候选"),
        ("weak_to_strong", "弱转强观察"),
    ):
        for row in data.get(bucket) or []:
            symbol = str(row.get("symbol") or "").strip()
            if not symbol:
                continue
            score = row.get("score")
            score = float(score) if isinstance(score, (int, float)) else None
            reason = label
            if score is not None:
                reason = f"{label} · 候选分 {score:.0f}"
            if bucket == "weak_to_strong" and row.get("change_pct") is not None:
                reason = f"{label} · 断板后 {float(row['change_pct']):+.2f}%"
            candidate = Candidate(
                market="CN",
                symbol=symbol,
                name=str(row.get("name") or ""),
                source="screener_pool",
                score=score,
                reason=reason,
                data_as_of=as_of,
                extra={"bucket": bucket, "raw": row},
            )
            existing = merged.get(symbol)
            if existing is None or (candidate.score or -1) > (existing.score or -1):
                merged[symbol] = candidate
    return sorted(merged.values(), key=lambda item: (-(item.score or 0), item.symbol))


def playbook_checks(universe: list[str], db=None, *, checker=None) -> list[dict]:
    """跑策略准入。默认用 ``playbooks.board``（不联网补数，只读库）。"""
    if not universe:
        return []
    if checker is None:
        from src.modules.strategy import playbooks

        checker = playbooks.board
    try:
        result = checker(list(universe), db)
        return list((result or {}).get("items") or [])
    except Exception:  # noqa: BLE001
        logger.exception("[机会中心] 策略准入执行失败")
        return []


def _reason_text(check: dict) -> str:
    """为什么：先说命中哪条策略，再列已满足的条件，让「为什么是它」有据可查。"""
    name = check.get("name") or "我的策略"
    hits = int(check.get("buy_hits") or 0)
    total = int(check.get("buy_total") or 0)
    base = f"命中「{name}」：买入条件 {hits}/{total} 成立" if total else f"命中「{name}」"
    passed = [
        str(item.get("text") or item.get("label") or "")
        for item in check.get("buy_checks") or []
        if item.get("ok")
    ]
    passed = [item for item in passed if item][:2]
    return base + ("（" + "、".join(passed) + "）" if passed else "")


def _trigger_text(check: dict) -> str:
    """P1 只给「等什么」的文字描述，价格锚点留到接入触发条件后补。"""
    verdict = check.get("verdict")
    if verdict in _BUY_PASS:
        return "买入条件已全部成立，等次日执行"
    missing = [
        str(item.get("label") or item.get("field") or "")
        for item in check.get("buy_checks") or []
        if not item.get("ok")
    ]
    missing = [item for item in missing if item]
    if missing:
        return "还差：" + "、".join(missing[:3])
    return "等次日确认"


def playbook_matches(
    candidates: list[Candidate],
    db=None,
    *,
    checker=None,
    allow_near: bool = True,
) -> tuple[list[dict], dict]:
    """用策略卡过滤候选，返回可建单的行与本次统计。

    ``checked`` 只统计真正判出结论的票；``missing_data`` 单独计，
    不静默丢弃（日线不足、停牌都会落进这里）。
    """
    by_symbol = {item.symbol: item for item in candidates}
    checks = playbook_checks([item.symbol for item in candidates], db, checker=checker)

    rows: list[dict] = []
    rejections: list[dict] = []
    checked = 0
    missing = 0
    configured = 0
    for check in checks:
        symbol = str(check.get("symbol") or "")
        candidate = by_symbol.get(symbol)
        if candidate is None:
            continue
        if check.get("has_playbook"):
            configured += 1
        else:
            rejections.append(
                {
                    "market": candidate.market,
                    "symbol": symbol,
                    "name": candidate.name,
                    "source": "playbook",
                    "strategy_name": "",
                    "kind": "no_strategy",
                    "reason": "候选中没有适用这张策略卡的规则（仅能按候选分观察）",
                    "candidate_score": candidate.score,
                }
            )
            continue
        if check.get("error") or check.get("verdict") == "数据不足":
            missing += 1
            rejections.append(
                {
                    "market": candidate.market,
                    "symbol": symbol,
                    "name": candidate.name,
                    "source": "playbook",
                    "strategy_name": str(check.get("name") or ""),
                    "kind": "no_data",
                    "reason": "日线不足 60 根或行情缺失，留待补算",
                    "candidate_score": candidate.score,
                }
            )
            continue
        checked += 1
        verdict = check.get("verdict")
        if verdict not in _BUY_PASS and not (allow_near and verdict in _BUY_NEAR):
            failed = [
                str(item.get("label") or item.get("field") or "")
                for item in check.get("buy_checks") or []
                if not item.get("ok")
            ]
            failed = [item for item in failed if item]
            reason = (
                "未满足：" + "、".join(failed[:3])
                if failed
                else f"结论「{verdict}」，未达买入条件"
            )
            rejections.append(
                {
                    "market": candidate.market,
                    "symbol": symbol,
                    "name": candidate.name,
                    "source": "playbook",
                    "strategy_name": str(check.get("name") or ""),
                    "kind": "not_matched",
                    "reason": reason,
                    "missing": failed[:5],
                    "candidate_score": candidate.score,
                }
            )
            continue

        playbook_row = None
        if db is not None:
            try:
                from src.modules.strategy import playbooks

                playbook_row = playbooks.resolve(symbol, db, market=candidate.market)
            except Exception:  # noqa: BLE001
                logger.exception("[机会中心] 读取策略卡失败 %s", symbol)
        anchor_spec = ((playbook_row.policy_config or {}).get("anchors") if playbook_row else None)
        rows.append(
            {
                "market": candidate.market,
                "symbol": candidate.symbol,
                "name": candidate.name or str(check.get("symbol") or ""),
                "strategy_id": int(playbook_row.id) if playbook_row is not None else 0,
                "revision_id": int(check.get("revision_id") or 0),
                "rules_hash": str(check.get("rules_hash") or ""),
                "strategy_name": str(check.get("name") or "我的策略"),
                "enter_source": "playbook",
                "enter_reason": _reason_text(check),
                "candidate_score": candidate.score,
                "trigger_desc": _trigger_text(check),
                "data_as_of": str(check.get("as_of") or candidate.data_as_of or ""),
                "buy_hits": int(check.get("buy_hits") or 0),
                "anchors": anchor_spec,
                "uses_screener_pool": candidate.source == "screener_pool",
            }
        )

    rows.sort(key=lambda row: (-(row.get("candidate_score") or 0), -(row.get("buy_hits") or 0)))
    return rows, {
        "checked": checked,
        "missing_data": missing,
        "configured": configured,
        "rejections": rejections,
    }


def _candidate_evidence(candidate: Candidate) -> dict:
    """候选池为什么给它这个分：把打分因子原样带上，建单后可解释。"""
    raw = (candidate.extra or {}).get("raw") or {}
    factors: list[dict] = []
    for item in raw.get("factors") or []:
        if not isinstance(item, dict):
            continue
        factors.append(
            {
                "key": str(item.get("key") or ""),
                "label": str(item.get("label") or item.get("key") or ""),
                "points": item.get("points"),
                "detail": str(item.get("detail") or ""),
                "missing": bool(item.get("missing")),
            }
        )
    return {
        "bucket": str((candidate.extra or {}).get("bucket") or ""),
        "reason": candidate.reason,
        "score": candidate.score,
        "raw_score": raw.get("raw_score"),
        "limit_up_days": raw.get("limit_up_days"),
        "first_seal_time": raw.get("first_seal_time") or "",
        "turnover_rate": raw.get("turnover_rate"),
        "factors": factors,
    }


def pool_fallback(candidates: list[Candidate], quota: int) -> list[dict]:
    """一条策略都没配置时的兜底：直接给候选池前 N 名，保证系统不是空的。"""
    out = []
    for index, candidate in enumerate(candidates[: max(0, int(quota))], start=1):
        out.append(
            {
                "market": candidate.market,
                "symbol": candidate.symbol,
                "name": candidate.name,
                "strategy_id": 0,
                "revision_id": 0,
                "rules_hash": "",
                "strategy_name": "候选池兜底",
                "enter_source": "screener_pool",
                "enter_reason": f"候选池第 {index} 名（尚未配置策略）：{candidate.reason}",
                "candidate_score": candidate.score,
                "candidate_evidence": _candidate_evidence(candidate),
                "trigger_desc": "尚未配置策略，仅按候选分排序观察",
                "data_as_of": candidate.data_as_of,
                "buy_hits": 0,
            }
        )
    return out
