"""连板概率打分：把游资打板逻辑量化为 9 因子 0-100 分。

因子（来自游资语录与打板统计的共识）：
1. seal_time      首封时间：越早越强，尾盘偷袭板减分
2. break_count    开板次数：0-1 次最佳，≥3 次分歧过大
3. seal_ratio     封单比：封单额/流通市值，>1% 强
4. turnover       换手率：10-25% 最佳，>45% 死亡换手
5. volume_ratio   量能：当日量/5日均量，1.5-3 倍健康
6. linkage        板块联动：同题材涨停家数
7. position       身位：空间板/板块龙一/前排/后排
8. abnormal       异动距离：距监管异动剩余空间
9. high_penalty   位置：高位缩量惩罚、低位首板加分

实盘（东财涨停池）9 因子全量；历史回测仅有 5 因子可算
（量比/联动/身位/异动/高位），缺失因子计 0 分并在 factors 里标注
missing，分层统计时按「可用因子数」归一，保证跨期可比。
"""

from __future__ import annotations

import logging

from sqlalchemy import bindparam, text

from src.platform.persistence.database import SessionLocal

logger = logging.getLogger(__name__)

BASE = 50.0

# 首封时间档位
SEAL_TIME_TIERS: list[tuple[str, float, str]] = [
    ("<=10:00", 10, "早盘秒板"),
    ("10:00-11:30", 6, "上午封板"),
    ("11:30-14:00", 0, "午间封板"),
    ("14:00-14:30", -4, "午后偏弱"),
    (">14:30", -8, "尾盘偷袭板"),
]

# 历史回测可用的因子（日K可算）
BACKTEST_FACTORS = {"volume_ratio", "linkage", "position", "abnormal", "high_penalty"}


def _tier_of(seal_time: str) -> tuple[float, str]:
    """HH:MM 首封时间 → (分, 描述)。"""
    try:
        raw = str(seal_time or "").strip()
        parts = [raw[:2], raw[2:4]] if raw.isdigit() and len(raw) in (4,6) else raw.split(":")
        minutes = int(parts[0]) * 60 + int(parts[1])
    except (ValueError, IndexError):
        return 0.0, "缺首封时间"
    if minutes <= 10 * 60:
        return SEAL_TIME_TIERS[0][1], SEAL_TIME_TIERS[0][2]
    if minutes <= 11 * 60 + 30:
        return SEAL_TIME_TIERS[1][1], SEAL_TIME_TIERS[1][2]
    if minutes < 14 * 60:
        return SEAL_TIME_TIERS[2][1], SEAL_TIME_TIERS[2][2]
    if minutes <= 14 * 60 + 30:
        return SEAL_TIME_TIERS[3][1], SEAL_TIME_TIERS[3][2]
    return SEAL_TIME_TIERS[4][1], SEAL_TIME_TIERS[4][2]


def _factor(key: str, label: str, points: float, detail: str, missing: bool = False) -> dict:
    return {
        "key": key,
        "label": label,
        "points": round(points, 1),
        "detail": detail,
        "missing": missing,
    }


def build_context(trade_date: str, pool: list[dict], *, skip_concept_build: bool = False) -> dict:
    """一次性准备所有池内股票需要的因子数据。

    ``skip_concept_build``：历史回测用——不触发概念索引构建（否则历史
    日期会走网络），概念表无当日数据时联动因子标记 missing。
    """
    from src.modules.screener import concepts as concept_index
    from src.modules.screener.engine import _concept_zt_stats, abnormal_metrics

    zt_codes = {str(item.get("symbol")) for item in pool if item.get("symbol")}
    context: dict = {"zt_codes": zt_codes, "max_height": 0, "concept_available": True}

    # 身位
    heights = [int(item.get("limit_up_days") or 0) for item in pool]
    context["max_height"] = max(heights) if heights else 0

    # 概念归属与联动
    try:
        from datetime import date
        if not skip_concept_build and trade_date == date.today().isoformat():
            concept_index.ensure_concept_index(trade_date)
        concept_map = concept_index.get_concept_map(trade_date) or {}
    except Exception:  # noqa: BLE001
        concept_map = {}
    stats_by_code = {}
    for item in pool:
        for topic in concept_map.get(str(item.get("symbol")), []):
            stat = stats_by_code.setdefault(topic.get("code"), {"count": 0, "max_days": 0})
            stat["count"] += 1
            stat["max_days"] = max(stat["max_days"], int(item.get("limit_up_days") or 0))
    context.update(symbol_concepts=concept_map, stats_by_code=stats_by_code, concept_available=bool(concept_map))

    # 量比：当日量 / 前5日均量
    db = SessionLocal()
    try:
        # Window only over these stocks; require today's volume and five earlier
        # non-zero observations, including across suspensions.
        stmt = text("""
            SELECT symbol, trade_date, volume FROM (
                SELECT symbol, trade_date, volume,
                       ROW_NUMBER() OVER (PARTITION BY symbol ORDER BY trade_date DESC) AS n
                FROM daily_bars WHERE symbol IN :symbols AND trade_date <= :day AND volume > 0
            ) WHERE n <= 6 ORDER BY symbol, trade_date DESC
        """).bindparams(bindparam("symbols", expanding=True))
        history = {}
        for symbol, day, volume in db.execute(stmt, {"symbols": sorted(zt_codes), "day": trade_date}):
            history.setdefault(symbol, []).append((day, volume))
        # 原始日线尚未同步到当日（云端收盘后常见）时，退回前复权日线补量能
        missing = [code for code in zt_codes if not history.get(code) or history[code][0][0] != trade_date]
        if missing:
            qfq_stmt = text("""
                SELECT symbol, trade_date, volume FROM (
                    SELECT symbol, trade_date, volume,
                           ROW_NUMBER() OVER (PARTITION BY symbol ORDER BY trade_date DESC) AS n
                    FROM daily_bars_qfq WHERE symbol IN :symbols AND trade_date <= :day AND volume > 0
                ) WHERE n <= 6 ORDER BY symbol, trade_date DESC
            """).bindparams(bindparam("symbols", expanding=True))
            for symbol, day, volume in db.execute(qfq_stmt, {"symbols": sorted(missing), "day": trade_date}):
                history.setdefault(symbol, []).append((day, volume))
        context["volume_ratio_map"] = {
            symbol: round(values[0][1] * 5 / sum(v for _, v in values[1:]), 2)
            for symbol, values in history.items() if len(values) == 6 and values[0][0] == trade_date
        }
    finally:
        db.close()

    # 异动距离（一次性算全池）
    try:
        abnormal = abnormal_metrics(trade_date, sorted(zt_codes))
    except Exception:  # noqa: BLE001
        abnormal = {}
    context["abnormal_map"] = abnormal
    return context


def score_item(item: dict, context: dict, *, backtest: bool = False) -> tuple[int, list[dict]]:
    """单只涨停股打分。返回 (总分, 因子明细)。"""
    score = BASE
    factors: list[dict] = []
    symbol = str(item.get("symbol") or "")
    limit_days = int(item.get("limit_up_days") or 0)
    turnover = item.get("turnover_rate")
    if turnover is not None:
        turnover = float(turnover)

    # 1) 首封时间（历史无）
    if backtest:
        factors.append(_factor("seal_time", "首封时间", 0.0, "历史回测不可用", missing=True))
    else:
        points, detail = _tier_of(item.get("first_seal_time") or "")
        if detail == "缺首封时间":
            factors.append(_factor("seal_time", "首封时间", 0.0, detail, missing=True))
        else:
            factors.append(_factor("seal_time", "首封时间", points, detail))
            score += points

    # 2) 开板次数（历史无）
    if backtest or item.get("break_count") is None or not item.get("first_seal_time") or (item.get("raw") or {}).get("break_count_available") is False:
        factors.append(_factor("break_count", "开板次数", 0.0, "历史回测不可用", missing=True))
    else:
        breaks = int(item.get("break_count") or 0)
        if breaks == 0:
            points, detail = 8.0, "一次封死"
        elif breaks == 1:
            points, detail = 4.0, "开板 1 次回封"
        elif breaks == 2:
            points, detail = 0.0, "开板 2 次"
        else:
            points, detail = -10.0, f"开板 {breaks} 次，分歧过大"
        factors.append(_factor("break_count", "开板次数", points, detail))
        score += points

    # 3) 封单比（历史无）
    seal_fund = item.get("seal_fund")
    float_cap = item.get("float_market_cap")
    if backtest or seal_fund is None or not float_cap:
        factors.append(_factor("seal_ratio", "封单比", 0.0, "历史回测不可用" if backtest else "缺封单/市值", missing=True))
    else:
        ratio = float(seal_fund) / float(float_cap) * 100
        if ratio > 1:
            points, detail = 10.0, f"封单比 {ratio:.2f}%"
        elif ratio >= 0.5:
            points, detail = 5.0, f"封单比 {ratio:.2f}%"
        elif ratio >= 0.3:
            points, detail = 0.0, f"封单比 {ratio:.2f}%"
        else:
            points, detail = -6.0, f"封单比 {ratio:.2f}%，封单薄"
        factors.append(_factor("seal_ratio", "封单比", points, detail))
        score += points

    # 4) 换手率（历史无）
    if backtest or turnover is None:
        factors.append(_factor("turnover", "换手率", 0.0, "历史回测不可用" if backtest else "缺换手数据", missing=True))
    else:
        if 10 <= turnover <= 25:
            points, detail = 6.0, f"换手 {turnover:.1f}%，健康"
        elif 25 < turnover <= 35:
            points, detail = 0.0, f"换手 {turnover:.1f}%，偏高"
        elif turnover > 45:
            points, detail = -12.0, f"换手 {turnover:.1f}%，死亡换手"
        elif turnover < 3 and limit_days >= 3:
            points, detail = 2.0, f"缩量 {turnover:.1f}%，一字锁筹"
        else:
            points, detail = 3.0, f"换手 {turnover:.1f}%"
        factors.append(_factor("turnover", "换手率", points, detail))
        score += points

    # 5) 量比（日K可算，历史可用）
    ratio = (context.get("volume_ratio_map") or {}).get(symbol)
    if ratio is None:
        factors.append(_factor("volume_ratio", "量能", 0.0, "缺量能数据", missing=True))
    else:
        if 1.5 <= ratio <= 3:
            points, detail = 5.0, f"量比 {ratio:.2f}，温和放量"
        elif 3 < ratio <= 4:
            points, detail = 0.0, f"量比 {ratio:.2f}，放量偏大"
        elif ratio > 4:
            points, detail = -5.0, f"量比 {ratio:.2f}，过度放量"
        elif ratio < 0.8 and limit_days <= 2:
            points, detail = 4.0, f"缩量 {ratio:.2f}，低位锁筹"
        else:
            points, detail = 2.0, f"量比 {ratio:.2f}"
        factors.append(_factor("volume_ratio", "量能", points, detail))
        score += points

    # 6) 板块联动
    cons = (context.get("symbol_concepts") or {}).get(symbol) or []
    stats_by_code = context.get("stats_by_code") or {}
    if not context.get("concept_available", True) or not cons:
        linked = -1
    else:
        linked = 0
    for con in cons:
        stat = stats_by_code.get(con.get("code")) if con.get("code") else None
        if stat:
            linked = max(linked, int(stat.get("count") or 0))
    if linked >= 5:
        points, detail = 8.0, f"同题材涨停 {linked} 家，主线共振"
    elif linked >= 3:
        points, detail = 5.0, f"同题材涨停 {linked} 家"
    elif linked >= 1:
        points, detail = 0.0, f"同题材涨停 {linked} 家，联动弱"
    elif linked < 0:
        points, detail = 0.0, "题材数据缺失"
    else:
        points, detail = -10.0, "孤立票，无板块联动"
    factors.append(_factor("linkage", "板块联动", points, detail, missing=linked < 0))
    score += points

    # 7) 身位
    max_height = context.get("max_height") or 0
    if limit_days >= max_height and limit_days >= 2:
        points, detail = 12.0, f"{limit_days} 板，全市场空间板"
    else:
        # 板块内龙一：该股概念里涨停家数最高且自身连板最高
        is_concept_leader = False
        if context.get("concept_available", True):
            for con in cons:
                stat = stats_by_code.get(con.get("code")) if con.get("code") else None
                if stat and int(stat.get("max_days") or 0) == limit_days and limit_days >= 2:
                    is_concept_leader = True
                    break
        if is_concept_leader:
            points, detail = 10.0, f"题材内最高 {limit_days} 板，龙一"
        elif limit_days >= 2:
            points, detail = 5.0, f"{limit_days} 板，前排"
        elif limit_days == 1:
            points, detail = 0.0, "首板"
        else:
            points, detail = -5.0, "后排跟风"
    factors.append(_factor("position", "身位", points, detail))
    score += points

    # 8) 异动距离
    abnormal = (context.get("abnormal_map") or {}).get(symbol) or {}
    room = abnormal.get("abnormal_room")
    hit = abnormal.get("abnormal_hit")
    if room is None:
        factors.append(_factor("abnormal", "异动距离", 0.0, "缺偏离数据", missing=True))
    elif hit:
        factors.append(_factor("abnormal", "异动距离", -8.0, "已触发异动"))
        score -= 8
    elif room > 10:
        factors.append(_factor("abnormal", "异动距离", 3.0, f"距异动 {room:.1f}%，空间充足"))
        score += 3
    elif room > 5:
        factors.append(_factor("abnormal", "异动距离", 0.0, f"距异动 {room:.1f}%"))
    else:
        factors.append(_factor("abnormal", "异动距离", -4.0, f"距异动 {room:.1f}%，随时被监管"))
        score -= 4

    # 9) 高位惩罚
    if limit_days >= 6 and (turnover is not None and turnover < 5 or ratio is not None and ratio < 0.8):
        points, detail = -8.0, f"{limit_days} 板缩量，高位一致风险"
    elif limit_days >= 6:
        points, detail = -3.0, f"{limit_days} 板高位"
    elif limit_days == 1:
        points, detail = 5.0, "低位首板，套牢盘少"
    elif limit_days <= 2:
        points, detail = 3.0, "低位"
    else:
        points, detail = 0.0, ""
    factors.append(_factor("high_penalty", "位置", points, detail))
    score += points

    return max(0, min(100, round(score))), factors


def score_pool(trade_date: str, pool: list[dict], *, backtest: bool = False) -> dict[str, dict]:
    """全池打分。返回 {symbol: {score, factors, usable, total}}。"""
    context = build_context(trade_date, pool, skip_concept_build=backtest)
    out: dict[str, dict] = {}
    for item in pool:
        symbol = str(item.get("symbol") or "")
        if not symbol:
            continue
        score, factors = score_item(item, context, backtest=backtest)
        usable = sum(1 for factor in factors if not factor["missing"])
        total = len(factors)
        out[symbol] = {"score": score, "factors": factors, "usable": usable, "total": total}
    return out


def normalize_score(entry: dict) -> int | None:
    """缺失因子按可用因子归一化，保证历史/实盘可比。"""
    usable = entry.get("usable") or 0
    total = entry.get("total") or 9
    if usable == 0 or usable == total:
        return entry.get("score")
    score = entry.get("score") or 0
    normalized = 50 + (score - 50) * (total / usable)
    return max(0, min(100, round(normalized)))
