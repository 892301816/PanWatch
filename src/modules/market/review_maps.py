"""收盘复盘的三张地图：确定性计算，不依赖大模型。

情绪地图回答“市场天气如何”，资金地图回答“钱集中在哪”，风险地图回答
“哪里在扩散亏钱效应”，行动地图把结论收窄成 5–8 只次日观察标的。
大模型只在这些结构化证据之上做解释和情景推演。
"""

from __future__ import annotations

import json
import statistics
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import text
from sqlalchemy.orm import Session

TZ = ZoneInfo("Asia/Shanghai")
MAPS_VERSION = "review_maps_v1"
TARGET_POOL_MIN = 5
TARGET_POOL_MAX = 8

BUCKET_LABELS = {
    "leader": "日内龙头",
    "broken_reverse": "断板反包",
    "resilient": "逆势抗跌",
    "low_volume": "低位放量",
}


def _num(value: Any, digits: int = 2) -> float | None:
    try:
        if value is None:
            return None
        out = float(value)
        if out != out:  # NaN
            return None
        return round(out, digits)
    except (TypeError, ValueError):
        return None


def _time_key(value: Any) -> str:
    raw = str(value or "").strip().replace(":", "").replace(" ", "")
    digits = "".join(ch for ch in raw if ch.isdigit())
    return digits[:6] if len(digits) >= 6 else ""


def _time_label(value: Any) -> str:
    digits = _time_key(value)
    return f"{digits[:2]}:{digits[2:4]}" if digits else "—"


def _is_st(name: str, flag: Any = None) -> bool:
    if flag not in (None, "", 0, False):
        return True
    upper = str(name or "").upper().replace(" ", "")
    return "ST" in upper


def _latest_trade_dates(db: Session, trade_date: str | None) -> list[str]:
    params: dict[str, Any] = {}
    where = ""
    if trade_date:
        where = "WHERE trade_date <= :day"
        params["day"] = trade_date
    rows = db.execute(
        text(
            f"SELECT DISTINCT trade_date FROM daily_bars {where} "
            "ORDER BY trade_date DESC LIMIT 21"
        ),
        params,
    ).scalars().all()
    return sorted(str(row) for row in rows if row)


def _load_bars(db: Session, dates: list[str]) -> dict[str, dict[str, dict[str, float]]]:
    rows = db.execute(
        text(
            "SELECT symbol, trade_date, open, high, low, close, volume, amount "
            "FROM daily_bars WHERE trade_date BETWEEN :start AND :end"
        ),
        {"start": dates[0], "end": dates[-1]},
    ).mappings().all()
    out: dict[str, dict[str, dict[str, float]]] = {}
    for row in rows:
        symbol = str(row["symbol"] or "")
        if not symbol:
            continue
        day = str(row["trade_date"] or "")
        try:
            out.setdefault(symbol, {})[day] = {
                "open": float(row["open"] or 0),
                "high": float(row["high"] or 0),
                "low": float(row["low"] or 0),
                "close": float(row["close"] or 0),
                "volume": float(row["volume"] or 0),
                "amount": float(row["amount"] or 0),
            }
        except (TypeError, ValueError):
            continue
    return out


def _load_snapshot_meta(db: Session, day: str, gaps: list[str]) -> dict[str, dict[str, Any]]:
    snap_date = db.execute(
        text(
            "SELECT MAX(trade_date) FROM screener_snapshots "
            "WHERE trade_date <= :day AND market = 'CN'"
        ),
        {"day": day},
    ).scalar()
    if not snap_date:
        gaps.append("缺少全市场快照（screener_snapshots），名称/行业/ST 标记不完整")
        return {}
    rows = db.execute(
        text(
            "SELECT symbol, name, industry, is_st, is_suspended, float_mv, total_mv "
            "FROM screener_snapshots WHERE trade_date = :day AND market = 'CN'"
        ),
        {"day": str(snap_date)},
    ).mappings().all()
    fallback_names: dict[str, str] = {}
    try:
        for symbol, name in db.execute(text("SELECT symbol, name FROM stock_names")).all():
            if symbol and str(name or "").strip():
                fallback_names[str(symbol)] = str(name).strip()
    except Exception:  # noqa: BLE001
        pass
    out: dict[str, dict[str, Any]] = {}
    for row in rows:
        symbol = str(row["symbol"] or "")
        if not symbol:
            continue
        out[symbol] = {
            "name": str(row["name"] or "").strip() or fallback_names.get(symbol, ""),
            "industry": str(row["industry"] or "").strip(),
            "is_st": _is_st(str(row["name"] or ""), row["is_st"]),
            "is_suspended": bool(row["is_suspended"]),
            "float_mv_yi": _num(float(row["float_mv"]) / 1e8, 2) if row["float_mv"] else None,
            "total_mv_yi": _num(float(row["total_mv"]) / 1e8, 2) if row["total_mv"] else None,
        }
    for symbol, name in fallback_names.items():
        if symbol not in out and name:
            out[symbol] = {
                "name": name,
                "industry": "",
                "is_st": _is_st(name),
                "is_suspended": False,
                "float_mv_yi": None,
                "total_mv_yi": None,
            }
    if str(snap_date) != day:
        gaps.append(f"全市场快照日期为 {snap_date}（复盘行情截止 {day}），名称/行业沿用最近快照")
    return out


def _load_limit_rows(db: Session, day: str) -> list[dict[str, Any]]:
    rows = db.execute(
        text(
            "SELECT symbol, name, limit_up_days, first_seal_time, seal_fund, break_count, "
            "industry, amount, turnover_rate, float_market_cap, board, is_st, raw "
            "FROM limit_up_pool WHERE trade_date = :day"
        ),
        {"day": day},
    ).mappings().all()
    out: list[dict[str, Any]] = []
    for row in rows:
        raw = row["raw"]
        if isinstance(raw, str):
            try:
                raw = json.loads(raw)
            except Exception:  # noqa: BLE001
                raw = {}
        if not isinstance(raw, dict):
            raw = {}
        first = _time_key(row["first_seal_time"])
        last = _time_key(raw.get("last_seal_time")) or first
        out.append(
            {
                "symbol": str(row["symbol"] or ""),
                "name": str(row["name"] or ""),
                "limit_up_days": int(row["limit_up_days"] or 0),
                "first_seal_time": first,
                "last_seal_time": last,
                "seal_fund": _num(row["seal_fund"], 2),
                "break_count": int(row["break_count"] or 0),
                "industry": str(row["industry"] or "").strip(),
                "amount": _num(row["amount"], 2),
                "turnover_rate": _num(row["turnover_rate"], 2),
                "float_market_cap": _num(row["float_market_cap"], 2),
                "board": str(row["board"] or ""),
                "is_st": bool(row["is_st"]),
            }
        )
    return out


def _build_metrics(
    dates: list[str],
    bars: dict[str, dict[str, dict[str, float]]],
    snap_meta: dict[str, dict[str, Any]],
    day: str,
    limit_rows: list[dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    limit_names = {row["symbol"]: row for row in limit_rows}
    metrics: dict[str, dict[str, Any]] = {}
    for symbol, history in bars.items():
        today = history.get(day)
        if not today or today["close"] <= 0:
            continue
        earlier_dates = sorted(d for d in history if d < day)
        if not earlier_dates:
            continue
        prev_date = earlier_dates[-1]
        prev_close = history[prev_date]["close"]
        if prev_close <= 0:
            continue
        meta = snap_meta.get(symbol) or {}
        limit_row = limit_names.get(symbol) or {}
        def _clean_name(value: Any) -> str:
            text = str(value or "").strip()
            return text if text and text != symbol else ""

        name = _clean_name(meta.get("name")) or _clean_name(limit_row.get("name")) or symbol
        industry = str(meta.get("industry") or limit_row.get("industry") or "").strip()
        close = today["close"]
        open_ = today["open"]
        high = today["high"]
        low = today["low"]
        change_pct = (close / prev_close - 1) * 100
        open_pct = (open_ / prev_close - 1) * 100 if open_ > 0 else None
        high_pct = (high / prev_close - 1) * 100 if high > 0 else None
        drop_from_high = (close / high - 1) * 100 if high > 0 else None
        history_dates = [d for d in sorted(history) if d <= day]
        recent = [history[d] for d in history_dates[-5:]]
        ma5 = (
            sum(bar["close"] for bar in recent) / len(recent)
            if len(recent) >= 5
            else None
        )
        prior_bars = [history[d] for d in earlier_dates[-5:]]
        prior_volumes = [bar["volume"] for bar in prior_bars if bar["volume"] > 0]
        prior_amounts = [bar["amount"] for bar in prior_bars if bar["amount"] > 0]
        volume_ratio_5d = (
            today["volume"] / statistics.fmean(prior_volumes)
            if prior_volumes and statistics.fmean(prior_volumes) > 0
            else None
        )
        amount_ratio_5d = (
            today["amount"] / statistics.fmean(prior_amounts)
            if prior_amounts and statistics.fmean(prior_amounts) > 0
            else None
        )
        recent20 = [history[d] for d in history_dates[-20:]]
        high20 = max((bar["high"] for bar in recent20), default=0.0)
        position_20d = close / high20 if high20 > 0 else None
        metrics[symbol] = {
            "symbol": symbol,
            "name": name,
            "industry": industry,
            "is_st": bool(meta.get("is_st")) or _is_st(name, limit_row.get("is_st")),
            "is_suspended": bool(meta.get("is_suspended")),
            "close": round(close, 3),
            "open": round(open_, 3),
            "high": round(high, 3),
            "low": round(low, 3),
            "prev_close": round(prev_close, 3),
            "change_pct": round(change_pct, 2),
            "open_pct": _num(open_pct),
            "high_pct": _num(high_pct),
            "drop_from_high": _num(drop_from_high),
            "amount": round(today["amount"], 2),
            "amount_yi": _num(today["amount"] / 1e8, 2),
            "volume": today["volume"],
            "volume_ratio_5d": _num(volume_ratio_5d, 2),
            "amount_ratio_5d": _num(amount_ratio_5d, 2),
            "ma5": _num(ma5, 3),
            "position_20d": _num(position_20d, 3),
            "limit_up_days": int(limit_row.get("limit_up_days") or 0),
            "board": str(limit_row.get("board") or ""),
            "float_mv_yi": _num(
                float(meta["float_mv_yi"]) if meta.get("float_mv_yi") is not None else
                (limit_row["float_market_cap"] / 1e8 if limit_row.get("float_market_cap") else None),
                2,
            ),
        }
    return metrics


def _get_sentiment(day: str, gaps: list[str]) -> dict[str, Any]:
    try:
        from src.modules.screener import sentiment as board_sentiment

        today = board_sentiment.stored_snapshot(day)
        if not today:
            today = board_sentiment.compute_sentiment(day)
    except Exception as exc:  # noqa: BLE001
        gaps.append(f"情绪温度读取失败: {str(exc)[:100]}")
        return {}
    if not isinstance(today, dict) or not today.get("available"):
        gaps.append("尚无当日情绪温度快照")
        return {}
    if str(today.get("trade_date") or today.get("date") or "") not in ("", day):
        gaps.append(f"情绪快照日期{today.get('trade_date') or today.get('date')}与行情截止日{day}不一致")
    return today


def _sentiment_map(
    day: str,
    sentiment: dict[str, Any],
    limit_rows: list[dict[str, Any]],
    gaps: list[str],
) -> dict[str, Any]:
    sent = sentiment or {}
    groups: dict[int, list[dict[str, Any]]] = {}
    for row in limit_rows:
        days = int(row.get("limit_up_days") or 0)
        if days > 0:
            groups.setdefault(days, []).append(row)
    max_days = max(groups) if groups else 0
    ladder: list[dict[str, Any]] = []
    for days in sorted(groups, reverse=True):
        items = sorted(
            groups[days],
            key=lambda r: (r.get("first_seal_time") or "999999", -(r.get("seal_fund") or 0)),
        )
        ladder.append(
            {
                "days": days,
                "label": "首板" if days == 1 else f"{days}连板",
                "count": len(items),
                "names": [row["name"] for row in items[:6]],
                "symbols": [row["symbol"] for row in items[:6]],
            }
        )
    ladder_gaps = (
        [d for d in range(2, max_days) if d not in groups]
        if max_days >= 3
        else []
    )

    sector_groups: dict[str, list[dict[str, Any]]] = {}
    for row in limit_rows:
        sector = (row.get("industry") or "未分类").strip() or "未分类"
        sector_groups.setdefault(sector, []).append(row)
    sectors: list[dict[str, Any]] = []
    for name, rows in sector_groups.items():
        rows_sorted = sorted(
            rows,
            key=lambda r: (-int(r.get("limit_up_days") or 0), r.get("first_seal_time") or "999999"),
        )
        sectors.append(
            {
                "name": name,
                "count": len(rows),
                "max_days": max(int(r.get("limit_up_days") or 0) for r in rows),
                "resonant": len(rows) >= 3,
                "has_leader": len(rows) >= 3 and max(int(r.get("limit_up_days") or 0) for r in rows) >= 2,
                "leaders": [
                    {"symbol": r["symbol"], "name": r["name"], "days": int(r.get("limit_up_days") or 0)}
                    for r in rows_sorted[:3]
                ],
            }
        )
    sectors.sort(key=lambda s: (-s["count"], -s["max_days"], s["name"]))

    premium = _num(sent.get("prev_zt_premium"))
    zhaban = _num(sent.get("zhaban_rate"))
    broken = sent.get("broken") if isinstance(sent.get("broken"), dict) else {}
    broken_avg = _num(broken.get("avg_pct"))
    promotion = sent.get("promotion") if isinstance(sent.get("promotion"), dict) else {}
    promo_12 = _num(promotion.get("1->2"))
    if (
        premium is not None
        and premium >= 1.5
        and (promo_12 is None or promo_12 >= 35)
        and (zhaban is None or zhaban < 35)
    ):
        effect = ("hot", "接力赚钱效应较强")
    elif (
        (premium is not None and premium <= -1)
        or (broken_avg is not None and broken_avg <= -4)
        or (zhaban is not None and zhaban >= 45)
        or (promo_12 is not None and promo_12 < 20)
    ):
        effect = ("cold", "亏钱效应扩散")
    else:
        effect = ("neutral", "分歧/中性")

    if limit_rows and sent.get("zt_count") is not None:
        try:
            diff = abs(len(limit_rows) - int(sent["zt_count"]))
            if diff >= 3:
                gaps.append(
                    f"涨停池 {len(limit_rows)} 只与情绪快照涨停数 {sent['zt_count']} 只口径不同；梯队按涨停池展示"
                )
        except (TypeError, ValueError):
            pass

    return {
        "trade_date": day,
        "score": _num(sent.get("score")),
        "stage": sent.get("stage") or "",
        "verdict": sent.get("verdict") or "",
        "zt_count": sent.get("zt_count"),
        "dt_count": sent.get("dt_count"),
        "zhaban_rate": _num(sent.get("zhaban_rate")),
        "prev_zt_premium": premium,
        "promotion": promotion,
        "broken": broken,
        "leader": sent.get("leader") or {},
        "relay": sent.get("relay") or {},
        "board_env": sent.get("board_env") or {},
        "reasons": list(sent.get("reasons") or []),
        "money_effect": {"tone": effect[0], "label": effect[1]},
        "limit_up_pool_count": len(limit_rows),
        "max_days": max_days,
        "ladder": ladder,
        "ladder_gaps": ladder_gaps,
        "sectors": sectors[:8],
        "resonant_sector_count": sum(1 for s in sectors if s["resonant"]),
    }


def _etf_style(db: Session, day: str, gaps: list[str]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    try:
        for code, label in (("510880", "红利ETF"), ("159915", "创业板ETF")):
            rows = db.execute(
                text(
                    "SELECT trade_date, close FROM daily_bars_qfq "
                    "WHERE symbol = :symbol AND trade_date <= :day "
                    "ORDER BY trade_date DESC LIMIT 21"
                ),
                {"symbol": code, "day": day},
            ).fetchall()
            rows = sorted(rows, key=lambda item: str(item[0]))
            values = [float(row[1]) for row in rows if row[1] and float(row[1]) > 0]
            if len(values) >= 21:
                out[code] = {
                    "label": label,
                    "return_20d": round((values[-1] / values[0] - 1) * 100, 2),
                    "date": str(rows[-1][0]),
                }
    except Exception as exc:  # noqa: BLE001
        gaps.append(f"ETF 风格数据读取失败: {str(exc)[:80]}")
    a = (out.get("510880") or {}).get("return_20d")
    b = (out.get("159915") or {}).get("return_20d")
    if a is not None and b is not None:
        out["relative_20d"] = round(a - b, 2)
        out["summary"] = (
            f"近20日红利ETF {a:+.2f}% vs 创业板ETF {b:+.2f}%（相对差 {a - b:+.2f}%）"
        )
    else:
        out["summary"] = "ETF 风格数据不足"
    return out


def _large_vs_small(
    day: str,
    metrics: dict[str, dict[str, Any]],
    gaps: list[str],
) -> dict[str, Any]:
    try:
        from src.platform.marketdata import index_store

        closes = index_store.load_closes() or {}
        values: dict[str, tuple[str, float]] = {}
        for code, label in (("000300", "沪深300"), ("000852", "中证1000")):
            rows = closes.get(code) or []
            pairs: list[tuple[str, float]] = []
            for row in rows:
                if isinstance(row, (list, tuple)) and len(row) >= 2:
                    try:
                        if str(row[0])[:10] <= day and float(row[1]) > 0:
                            pairs.append((str(row[0])[:10], float(row[1])))
                    except (TypeError, ValueError):
                        continue
            pairs.sort(key=lambda item: item[0])
            if len(pairs) >= 2:
                values[code] = (label, round((pairs[-1][1] / pairs[-2][1] - 1) * 100, 2))
        if "000300" in values and "000852" in values:
            spread = round(values["000300"][1] - values["000852"][1], 2)
            label = "权重/大盘相对强" if spread > 0.3 else "小盘/题材相对强" if spread < -0.3 else "大小盘均衡"
            return {
                "available": True,
                "label": label,
                "spread_1d": spread,
                "large": {"name": values["000300"][0], "change_1d": values["000300"][1]},
                "small": {"name": values["000852"][0], "change_1d": values["000852"][1]},
            }
    except Exception as exc:  # noqa: BLE001
        gaps.append(f"指数收盘序列读取失败: {str(exc)[:80]}")
    # 指数序列不完整时，用全市场快照的流通市值分位 + 当日涨跌幅中位数做横截面代理。
    capped = [
        (float(metric["float_mv_yi"]), metric)
        for metric in metrics.values()
        if metric.get("float_mv_yi") and metric.get("change_pct") is not None
    ]
    if len(capped) >= 50:
        capped.sort(key=lambda item: item[0])
        n = len(capped)
        large = [metric for _, metric in capped[int(n * 0.8):]]
        small = [metric for _, metric in capped[:int(n * 0.5)]]
        large_vals = [float(metric["change_pct"]) for metric in large]
        small_vals = [float(metric["change_pct"]) for metric in small]
        if large_vals and small_vals:
            large_med = round(statistics.median(large_vals), 2)
            small_med = round(statistics.median(small_vals), 2)
            spread = round(large_med - small_med, 2)
            return {
                "available": True,
                "source": "cross_section_float_mv",
                "label": "权重/大市值相对强" if spread > 0.3 else "小盘/题材相对强" if spread < -0.3 else "大小盘均衡",
                "spread_1d": spread,
                "large": {"name": "大市值(流通市值前20%)", "change_1d": large_med},
                "small": {"name": "小市值(流通市值后50%)", "change_1d": small_med},
                "note": "指数收盘序列不足时，按当日全市场快照流通市值分组计算涨跌幅中位数，作为大小盘强弱代理。",
            }
    gaps.append("指数收盘序列与全市场流通市值不足，大小盘强弱未计算")
    return {"available": False, "label": "数据不足"}


def _capital_map(
    db: Session,
    day: str,
    metrics: dict[str, dict[str, Any]],
    limit_rows: list[dict[str, Any]],
    prev_total_amount: float | None,
    gaps: list[str],
) -> dict[str, Any]:
    ranked = sorted(metrics.values(), key=lambda m: m.get("amount") or 0, reverse=True)
    total_amount = sum((m.get("amount") or 0) for m in ranked)
    top = ranked[:5]
    top5_amount = sum((m.get("amount") or 0) for m in top)
    top5 = [
        {
            "rank": idx + 1,
            "symbol": m["symbol"],
            "name": m["name"],
            "amount_yi": _num((m.get("amount") or 0) / 1e8),
            "change_pct": m.get("change_pct"),
            "industry": m.get("industry") or "",
        }
        for idx, m in enumerate(top)
    ]
    style = _etf_style(db, day, gaps)
    large_small = _large_vs_small(day, metrics, gaps)

    one_shot = 0
    reopened = 0
    late_seal = 0
    early_seal = 0
    weak_seal = 0
    seal_ratios: list[float] = []
    for row in limit_rows:
        first = row.get("first_seal_time") or ""
        last = row.get("last_seal_time") or first
        breaks = int(row.get("break_count") or 0)
        is_one_shot = breaks == 0
        is_late = bool(last and last >= "143000")
        is_early = bool(first and first <= "100000")
        if is_one_shot:
            one_shot += 1
        else:
            reopened += 1
        if is_late:
            late_seal += 1
        if is_early:
            early_seal += 1
        if breaks >= 2 or is_late:
            weak_seal += 1
        seal_fund = row.get("seal_fund")
        float_cap = row.get("float_market_cap")
        if seal_fund and float_cap and float_cap > 0 and seal_fund > 0:
            seal_ratios.append(seal_fund / float_cap * 100)
    seal_quality = {
        "count": len(limit_rows),
        "one_shot_count": one_shot,
        "reopened_count": reopened,
        "reopened_ratio_pct": _num(reopened / len(limit_rows) * 100, 1) if limit_rows else None,
        "early_seal_count": early_seal,
        "late_seal_count": late_seal,
        "weak_seal_count": weak_seal,
        "median_seal_ratio_pct": _num(
            statistics.median(seal_ratios), 2
        ) if seal_ratios else None,
    }
    return {
        "trade_date": day,
        "total_amount_yi": _num(total_amount / 1e8, 1),
        "prev_total_amount_yi": _num(prev_total_amount / 1e8, 1) if prev_total_amount else None,
        "amount_change_pct": _num(
            (total_amount / prev_total_amount - 1) * 100
        ) if prev_total_amount and total_amount else None,
        "top5": top5,
        "top5_amount_yi": _num(top5_amount / 1e8, 1),
        "top5_share_pct": _num(top5_amount / total_amount * 100, 2) if total_amount else None,
        "style": style,
        "large_small": large_small,
        "seal_quality": seal_quality,
        "dragon_tiger": {
            "available": False,
            "note": "每日龙虎榜与机构/游资席位数据尚未接入复盘快照（P2）",
        },
    }


def _classify_risk(
    sentiment: dict[str, Any],
    big_loss_count: int,
    volume_down_count: int,
    high_board_broken_count: int,
) -> dict[str, Any]:
    sent = sentiment or {}
    dt_count = int(sent.get("dt_count") or 0)
    premium = _num(sent.get("prev_zt_premium"))
    zhaban = _num(sent.get("zhaban_rate"))
    broken = sent.get("broken") if isinstance(sent.get("broken"), dict) else {}
    broken_avg = _num(broken.get("avg_pct"))
    reasons: list[str] = []
    level = "green"
    if dt_count >= 30:
        level = "red"
        reasons.append(f"跌停 {dt_count} 家（≥30）")
    if premium is not None and premium <= -2:
        level = "red"
        reasons.append(f"昨日涨停今日溢价 {premium:+.2f}%（≤-2%）")
    if zhaban is not None and zhaban >= 45:
        level = "red"
        reasons.append(f"炸板率 {zhaban:.1f}%（≥45%）")
    if broken_avg is not None and broken_avg <= -5:
        level = "red"
        reasons.append(f"断板股均跌 {broken_avg:+.2f}%（≤-5%）")
    if big_loss_count >= 25:
        level = "red"
        reasons.append(f"冲高回落大面 {big_loss_count} 只（≥25）")
    if level != "red":
        if dt_count >= 10:
            level = "yellow"
            reasons.append(f"跌停 {dt_count} 家（≥10）")
        if premium is not None and premium <= 0:
            level = "yellow"
            reasons.append(f"昨日涨停今日溢价 {premium:+.2f}%（≤0）")
        if zhaban is not None and zhaban >= 35:
            level = "yellow"
            reasons.append(f"炸板率 {zhaban:.1f}%（≥35%）")
        if broken_avg is not None and broken_avg <= -2:
            level = "yellow"
            reasons.append(f"断板股均跌 {broken_avg:+.2f}%（≤-2%）")
        if big_loss_count >= 8:
            level = "yellow"
            reasons.append(f"冲高回落大面 {big_loss_count} 只（≥8）")
        if volume_down_count >= 10:
            level = "yellow"
            reasons.append(f"放量下跌 {volume_down_count} 只（≥10）")
        if high_board_broken_count >= 3:
            level = "yellow"
            reasons.append(f"高位断板 {high_board_broken_count} 只（≥3）")
    if level == "green":
        reasons.append("主要亏钱效应指标未到预警阈值")
    labels = {
        "red": ("风险扩散", "亏钱效应扩散时管住手；观察池只做跟踪，不主动追涨，等亏钱效应收敛后再试错"),
        "yellow": ("分歧预警", "分歧阶段等确认信号，控制仓位；只关注有板块支撑和量能确认的标的"),
        "green": ("相对平稳", "亏钱效应未明显扩散，可按观察池的触发条件执行，仍需以盘面确认为准"),
    }
    return {"level": level, "label": labels[level][0], "action_hint": labels[level][1], "reasons": reasons}


def _risk_map(
    day: str,
    prev_day: str | None,
    sentiment: dict[str, Any],
    metrics: dict[str, dict[str, Any]],
    prev_limit_rows: list[dict[str, Any]],
    today_limit_symbols: set[str],
    gaps: list[str],
) -> dict[str, Any]:
    rows = list(metrics.values())
    prev_rows_by_symbol = {row["symbol"]: row for row in prev_limit_rows}
    prev_losers: list[dict[str, Any]] = []
    for symbol, prev in prev_rows_by_symbol.items():
        metric = metrics.get(symbol)
        if not metric:
            continue
        if (metric.get("change_pct") or 0) <= -5:
            prev_losers.append(
                {
                    "symbol": symbol,
                    "name": metric.get("name") or prev.get("name") or symbol,
                    "prev_limit_up_days": prev.get("limit_up_days") or 0,
                    "change_pct": metric.get("change_pct"),
                    "limit_down_like": (metric.get("change_pct") or 0) <= -9.5,
                    "industry": metric.get("industry") or prev.get("industry") or "",
                }
            )
    prev_losers.sort(key=lambda item: item.get("change_pct") or 0)

    big_loss: list[dict[str, Any]] = []
    for metric in rows:
        high_pct = metric.get("high_pct")
        drop = metric.get("drop_from_high")
        if high_pct is None or drop is None:
            continue
        if high_pct >= 5 and drop <= -7:
            big_loss.append(
                {
                    "symbol": metric["symbol"],
                    "name": metric["name"],
                    "change_pct": metric.get("change_pct"),
                    "high_pct": high_pct,
                    "drop_from_high": drop,
                    "amount_yi": metric.get("amount_yi"),
                    "industry": metric.get("industry") or "",
                }
            )
    big_loss.sort(key=lambda item: item.get("drop_from_high") or 0)

    volume_down: list[dict[str, Any]] = []
    for metric in rows:
        if (metric.get("change_pct") or 0) > -4:
            continue
        if (metric.get("amount_ratio_5d") or 0) < 1.5:
            continue
        if (metric.get("amount_yi") or 0) < 1:
            continue
        volume_down.append(
            {
                "symbol": metric["symbol"],
                "name": metric["name"],
                "change_pct": metric.get("change_pct"),
                "amount_yi": metric.get("amount_yi"),
                "amount_ratio_5d": metric.get("amount_ratio_5d"),
                "industry": metric.get("industry") or "",
            }
        )
    volume_down.sort(key=lambda item: item.get("amount_yi") or 0, reverse=True)

    high_board_broken: list[dict[str, Any]] = []
    for symbol, prev in prev_rows_by_symbol.items():
        if int(prev.get("limit_up_days") or 0) < 2:
            continue
        if symbol in today_limit_symbols:
            continue
        metric = metrics.get(symbol)
        if not metric:
            continue
        high_board_broken.append(
            {
                "symbol": symbol,
                "name": metric.get("name") or prev.get("name") or symbol,
                "prev_days": int(prev.get("limit_up_days") or 0),
                "change_pct": metric.get("change_pct"),
                "industry": metric.get("industry") or prev.get("industry") or "",
            }
        )
    high_board_broken.sort(key=lambda item: (-int(item.get("prev_days") or 0), item.get("change_pct") or 0))

    dt_count = int(sentiment.get("dt_count") or 0) if sentiment else 0
    risk = _classify_risk(
        sentiment,
        len(big_loss),
        len(volume_down),
        len(high_board_broken),
    )
    return {
        "trade_date": day,
        "prev_trade_date": prev_day,
        "level": risk["level"],
        "label": risk["label"],
        "action_hint": risk["action_hint"],
        "reasons": risk["reasons"],
        "limit_down_count": dt_count,
        "prev_limit_loser_count": len(prev_losers),
        "big_loss_count": len(big_loss),
        "volume_down_count": len(volume_down),
        "high_board_broken_count": len(high_board_broken),
        "prev_limit_losers": prev_losers[:8],
        "big_loss": big_loss[:8],
        "volume_down": volume_down[:8],
        "high_board_broken": high_board_broken[:8],
        "approx_note": "大面股用日线最高价与收盘价近似衡量冲高回落，非逐笔成交口径；风险等级为规则提示，不构成投资建议。",
    }


def _action_map(
    day: str,
    sentiment: dict[str, Any],
    sentiment_map: dict[str, Any],
    risk_map: dict[str, Any],
    metrics: dict[str, dict[str, Any]],
    today_limit_rows: list[dict[str, Any]],
    prev_limit_rows: list[dict[str, Any]],
    prev_day: str | None,
    gaps: list[str],
) -> dict[str, Any]:
    used: set[str] = set()
    today_limit_symbols = {row["symbol"] for row in today_limit_rows}
    prev_limit_by_symbol = {row["symbol"]: row for row in prev_limit_rows}
    values = [m["change_pct"] for m in metrics.values() if m.get("change_pct") is not None]
    median_change = statistics.median(values) if values else None
    risk_level = risk_map.get("level") or "yellow"
    bias = {"red": "谨慎观察", "yellow": "等确认", "green": "关注"}.get(risk_level, "等确认")
    buckets: list[dict[str, Any]] = []

    def make_item(
        symbol: str,
        bucket_key: str,
        role: str,
        thesis: str,
        trigger: str,
        invalidation: str,
        metrics_fields: dict[str, Any],
    ) -> dict[str, Any]:
        metric = metrics.get(symbol) or {}
        used.add(symbol)
        return {
            "symbol": symbol,
            "name": metric.get("name") or symbol,
            "bucket": bucket_key,
            "bucket_label": BUCKET_LABELS[bucket_key],
            "role": role,
            "thesis": thesis,
            "trigger": trigger,
            "invalidation": invalidation,
            "bias": bias,
            "metrics": metrics_fields,
        }

    # 1) 日内龙头：只从今日涨停数 >= 3 的板块中选，避免把孤立涨停当龙头
    sector_members: dict[str, list[dict[str, Any]]] = {}
    for row in today_limit_rows:
        sector = row.get("industry") or (metrics.get(row["symbol"]) or {}).get("industry") or "未分类"
        sector_members.setdefault(sector, []).append(row)
    sector_order = sorted(
        sector_members.items(),
        key=lambda item: (
            -len(item[1]),
            -max(int(r.get("limit_up_days") or 0) for r in item[1]),
            min((r.get("first_seal_time") or "999999") for r in item[1]),
        ),
    )
    leader_items: list[dict[str, Any]] = []
    for sector, rows in sector_order:
        if len(rows) < 3:
            continue
        rows_sorted = sorted(
            rows,
            key=lambda r: (
                -int(r.get("limit_up_days") or 0),
                r.get("first_seal_time") or "999999",
                int(r.get("break_count") or 0),
                -(r.get("seal_fund") or 0),
            ),
        )
        for row in rows_sorted:
            symbol = row["symbol"]
            metric = metrics.get(symbol) or {}
            if symbol in used or metric.get("is_st"):
                continue
            thesis = (
                f"{sector}今日 {len(rows)} 家涨停，该股 {int(row.get('limit_up_days') or 0)} 连板，"
                f"首封 {_time_label(row.get('first_seal_time'))}，开板 {int(row.get('break_count') or 0)} 次"
            )
            leader_items.append(
                make_item(
                    symbol,
                    "leader",
                    f"{sector}最高标 / 龙头候选",
                    thesis,
                    "次日竞价不弱、同板块仍有跟随（≥2 家涨停）时，观察回踩分时均线不破或快速回封；不追一字加速",
                    "竞价明显低开或板块前排分歧加大、开板后不能回封，视为转弱，降低预期",
                    {
                        "sector": sector,
                        "sector_limit_up_count": len(rows),
                        "limit_up_days": int(row.get("limit_up_days") or 0),
                        "first_seal": _time_label(row.get("first_seal_time")),
                        "break_count": int(row.get("break_count") or 0),
                    },
                )
            )
            if len(leader_items) >= 2:
                break
        if len(leader_items) >= 2:
            break
    if not leader_items:
        gaps.append("今日没有涨停≥3家的板块，日内龙头桶不强行选股")
    buckets.append({"key": "leader", "label": BUCKET_LABELS["leader"], "items": leader_items})

    # 2) 断板反包：前一日 2 连板以上、今日断板但收盘不弱/收涨的观察候选
    broken_candidates: list[tuple[tuple[Any, ...], dict[str, Any], dict[str, Any], dict[str, Any]]] = []
    for symbol, prev in prev_limit_by_symbol.items():
        if symbol in used or symbol in today_limit_symbols:
            continue
        if int(prev.get("limit_up_days") or 0) < 2:
            continue
        metric = metrics.get(symbol)
        if not metric or metric.get("is_st"):
            continue
        chg = metric.get("change_pct") or 0
        if chg < -3:
            continue
        if not (chg > 0 or metric.get("close", 0) > metric.get("open", 0)):
            continue
        broken_candidates.append(
            (
                (-int(prev.get("limit_up_days") or 0), -chg),
                prev,
                metric,
                {},
            )
        )
    broken_candidates.sort(key=lambda item: item[0])
    broken_items: list[dict[str, Any]] = []
    for _, prev, metric, _ in broken_candidates[:2]:
        symbol = prev["symbol"]
        broken_items.append(
            make_item(
                symbol,
                "broken_reverse",
                "断板承接观察",
                f"昨日 {int(prev.get('limit_up_days') or 0)} 连板，今日断板但收 {metric.get('change_pct'):+.2f}%，"
                f"收盘{'高于' if metric.get('close', 0) > metric.get('open', 0) else '低于'}开盘价，"
                f"{'仍有承接' if metric.get('close', 0) > metric.get('open', 0) else '承接一般，只做弱转强确认观察'}",
                "次日高开不追高；若回踩今日低点或分时均线企稳并放量翻红，观察反包；直接低开走弱则不参与",
                "次日低开低走、跌破今日低点或放量补跌，则断板风险确认",
                {
                    "prev_limit_up_days": int(prev.get("limit_up_days") or 0),
                    "change_pct": metric.get("change_pct"),
                    "amount_yi": metric.get("amount_yi"),
                    "today_low": metric.get("low"),
                },
            )
        )
    buckets.append({"key": "broken_reverse", "label": BUCKET_LABELS["broken_reverse"], "items": broken_items})

    # 3) 逆势抗跌：全市场中位下跌时，仍上涨、站上 5 日线、成交额达标
    resilient_items: list[dict[str, Any]] = []
    weak_market = median_change is not None and median_change < 0
    if weak_market:
        candidates = []
        for symbol, metric in metrics.items():
            if symbol in used or symbol in today_limit_symbols:
                continue
            if metric.get("is_st") or metric.get("is_suspended"):
                continue
            chg = metric.get("change_pct")
            if chg is None:
                continue
            if chg >= 1.0 and chg <= 8.0 and chg >= median_change + 2.0:
                if (metric.get("amount_yi") or 0) < 1.0:
                    continue
                if metric.get("ma5") is None or (metric.get("close") or 0) < (metric.get("ma5") or 0):
                    continue
                candidates.append((chg - median_change, chg, metric))
        candidates.sort(key=lambda item: (-item[0], -item[1]))
        for _, _, metric in candidates[:2]:
            symbol = metric["symbol"]
            resilient_items.append(
                make_item(
                    symbol,
                    "resilient",
                    "逆势抗跌",
                    f"全市场中位涨跌 {median_change:+.2f}% 时逆势上涨 {metric.get('change_pct'):+.2f}%，成交额 {metric.get('amount_yi') or 0:.1f} 亿，收盘站上5日线",
                    "次日若大盘/板块不再加速走弱，回踩5日线或分时均线企稳、成交量维持时再观察转强",
                    "补跌跌破5日线或成交额明显萎缩，则抗跌逻辑失效",
                    {
                        "change_pct": metric.get("change_pct"),
                        "relative_to_median_pct": _num((metric.get("change_pct") or 0) - median_change),
                        "amount_yi": metric.get("amount_yi"),
                        "ma5": metric.get("ma5"),
                    },
                )
            )
    else:
        gaps.append("全市场中位数不为负，未单列逆势抗跌候选")
    buckets.append({"key": "resilient", "label": BUCKET_LABELS["resilient"], "items": resilient_items})

    # 4) 低位放量：距 20 日高点仍有一段距离，今日温和上涨、成交额明显放大
    low_volume_items: list[dict[str, Any]] = []
    low_candidates = []
    for symbol, metric in metrics.items():
        if symbol in used or symbol in today_limit_symbols:
            continue
        if metric.get("is_st") or metric.get("is_suspended"):
            continue
        chg = metric.get("change_pct")
        if chg is None or not (0.5 <= chg <= 8.0):
            continue
        if (metric.get("amount_yi") or 0) < 1.0:
            continue
        vr = metric.get("volume_ratio_5d")
        if vr is None or vr < 1.5:
            continue
        pos = metric.get("position_20d")
        if pos is None or pos > 0.9:
            continue
        if metric.get("ma5") is None or (metric.get("close") or 0) < (metric.get("ma5") or 0):
            continue
        low_candidates.append((vr, chg, metric))
    low_candidates.sort(key=lambda item: (-item[0], -item[1]))
    for vr, _, metric in low_candidates[:2]:
        symbol = metric["symbol"]
        pos = metric.get("position_20d") or 0
        low_volume_items.append(
            make_item(
                symbol,
                "low_volume",
                "低位放量",
                f"距20日高点约 {(1 - pos) * 100:.1f}%，今日涨 {metric.get('change_pct'):+.2f}%，成交额为前5日均值 {vr:.1f} 倍，收盘站上5日线",
                "次日若继续放量并站上今日高点，观察趋势延续；若缩量回踩5日线不破，也可继续跟踪",
                "缩量回落跌破今日开盘价或5日线，说明放量只是一日脉冲",
                {
                    "change_pct": metric.get("change_pct"),
                    "volume_ratio_5d": vr,
                    "position_20d": metric.get("position_20d"),
                    "amount_yi": metric.get("amount_yi"),
                },
            )
        )
    buckets.append({"key": "low_volume", "label": BUCKET_LABELS["low_volume"], "items": low_volume_items})

    all_items = [item for bucket in buckets for item in bucket["items"]]
    if len(all_items) < TARGET_POOL_MIN:
        gaps.append(
            f"明日观察池规则筛选仅 {len(all_items)} 只（目标 {TARGET_POOL_MIN}–{TARGET_POOL_MAX} 只），未为凑数放宽条件"
        )
    return {
        "trade_date": day,
        "prev_trade_date": prev_day,
        "risk_level": risk_level,
        "bias": bias,
        "target_min": TARGET_POOL_MIN,
        "target_max": TARGET_POOL_MAX,
        "count": len(all_items),
        "buckets": buckets,
        "data_note": "规则化次日观察池，仅供复盘研究，不构成投资建议；并不是买入名单。",
    }


def build_market_maps(db: Session, trade_date: str | None = None) -> dict[str, Any]:
    """Build deterministic sentiment/capital/risk/action maps for one trade date."""
    gaps: list[str] = []
    now = datetime.now(TZ)
    requested = str(trade_date or "").strip()[:10] or None
    dates = _latest_trade_dates(db, requested)
    if not dates:
        return {
            "meta": {"trade_date": "", "prev_trade_date": None, "version": MAPS_VERSION, "generated_at": now.isoformat(timespec="seconds")},
            "data_gaps": ["日线数据缺失，无法生成复盘地图"],
        }
    day = dates[-1]
    prev_day = dates[-2] if len(dates) >= 2 else None
    bars = _load_bars(db, dates)
    snap_meta = _load_snapshot_meta(db, day, gaps)
    limit_rows = _load_limit_rows(db, day)
    prev_limit_rows = _load_limit_rows(db, prev_day) if prev_day else []
    if prev_day and not prev_limit_rows:
        gaps.append(f"上一交易日 {prev_day} 的涨停池缺失，断板/晋级相关地图不完整")
    if not limit_rows:
        gaps.append(f"{day} 涨停池缺失，梯队和封板质量不完整")
    sentiment = _get_sentiment(day, gaps)
    metrics = _build_metrics(dates, bars, snap_meta, day, limit_rows)
    prev_total_amount = None
    if prev_day:
        prev_amounts = [history[prev_day]["amount"] for history in bars.values() if prev_day in history]
        prev_total_amount = sum(prev_amounts) if prev_amounts else None

    sentiment_map = _sentiment_map(day, sentiment, limit_rows, gaps)
    capital_map = _capital_map(db, day, metrics, limit_rows, prev_total_amount, gaps)
    risk_map = _risk_map(
        day,
        prev_day,
        sentiment,
        metrics,
        prev_limit_rows,
        {row["symbol"] for row in limit_rows},
        gaps,
    )
    action_map = _action_map(
        day,
        sentiment,
        sentiment_map,
        risk_map,
        metrics,
        limit_rows,
        prev_limit_rows,
        prev_day,
        gaps,
    )
    return {
        "meta": {
            "trade_date": day,
            "prev_trade_date": prev_day,
            "requested_date": requested,
            "version": MAPS_VERSION,
            "generated_at": now.isoformat(timespec="seconds"),
            "data_source_note": "由本地日线、全市场快照、涨停池与情绪温度计算；不调用大模型。",
            "counts": {
                "daily_bars": len(metrics),
                "limit_up_pool": len(limit_rows),
                "prev_limit_up_pool": len(prev_limit_rows),
            },
        },
        "sentiment": sentiment_map,
        "capital": capital_map,
        "risk": risk_map,
        "action": action_map,
        "data_gaps": list(dict.fromkeys(gaps)),
    }
