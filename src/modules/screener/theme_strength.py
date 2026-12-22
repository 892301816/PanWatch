"""题材强度：把「板块强不强」量化成 0-100，并给出阶段、策略与风险判断。

判断维度（与打板/游资共识对齐）：
1. 涨停家数 + 横向/纵向变化（加速或衰减）
2. 龙头高度（最高连板）与梯队厚度
3. 板块宽度（成分股站上 MA20 的比例）
4. 成交额占比（资金集中度）
5. 平均涨幅

输出 stage / action / tips / risks，供前端直接展示「策略判断逻辑」。
"""

from __future__ import annotations

import logging
import time
from datetime import timedelta

import json

from sqlalchemy import bindparam, text

from src.modules.screener import concepts, engine, snapshot
from src.platform.persistence.database import SessionLocal

logger = logging.getLogger(__name__)

_CACHE: dict = {"key": "", "ts": 0.0, "data": None}
_TTL_SEC = 120.0
_BOARD_KINDS = {"theme"}
_MIN_MEMBERS = 3


def _trade_dates(day: str, count: int = 21) -> list[str]:
    db = SessionLocal()
    try:
        rows = db.execute(
            text(
                "SELECT DISTINCT trade_date FROM daily_bars "
                "WHERE trade_date <= :day ORDER BY trade_date DESC LIMIT :n"
            ),
            {"day": day, "n": int(count)},
        ).fetchall()
    except Exception:  # noqa: BLE001
        return []
    finally:
        db.close()
    return sorted(str(row[0]) for row in rows)


def _prev_limit_up_day(day: str) -> str:
    db = SessionLocal()
    try:
        row = db.execute(
            text(
                "SELECT MAX(trade_date) FROM limit_up_pool WHERE trade_date < :day"
            ),
            {"day": day},
        ).fetchone()
    finally:
        db.close()
    return str(row[0]) if row and row[0] else ""


def _bars_for(symbols: list[str], start: str, end: str) -> dict[str, list[tuple[str, float, float]]]:
    if not symbols:
        return {}
    db = SessionLocal()
    out: dict[str, list[tuple[str, float, float]]] = {}
    try:
        rows = db.execute(
            text(
                "SELECT symbol, trade_date, close, amount FROM daily_bars "
                "WHERE trade_date >= :start AND trade_date <= :end AND close > 0 "
                "AND symbol IN :symbols ORDER BY symbol, trade_date"
            ).bindparams(bindparam("symbols", expanding=True)),
            {"start": start, "end": end, "symbols": list(symbols)},
        ).fetchall()
        for symbol, trade_date, close, amount in rows:
            out.setdefault(str(symbol), []).append(
                (str(trade_date), float(close), float(amount or 0.0))
            )
    except Exception:  # noqa: BLE001
        logger.exception("[题材强度] 读取日线失败")
        return {}
    finally:
        db.close()
    return out


def _save_names(names: dict[str, str]) -> None:
    if not names:
        return
    db = SessionLocal()
    try:
        db.execute(
            text(
                "INSERT INTO stock_names(symbol, name, market, updated_at) "
                "VALUES(:symbol, :name, 'CN', CURRENT_TIMESTAMP) "
                "ON CONFLICT(symbol) DO UPDATE SET name=excluded.name, updated_at=CURRENT_TIMESTAMP"
            ),
            [{"symbol": symbol, "name": name} for symbol, name in names.items()],
        )
        db.commit()
    except Exception:  # noqa: BLE001
        db.rollback()
        logger.warning("[题材强度] 写入股票名称缓存失败", exc_info=True)
    finally:
        db.close()


def _names_for(symbols: list[str]) -> dict[str, str]:
    """股票名称：本地名称缓存 → 自选表 → 涨停池历史 → 行情快照，并回写缓存。"""
    wanted = {str(symbol) for symbol in symbols if symbol}
    if not wanted:
        return {}
    names: dict[str, str] = {}
    cached: set[str] = set()
    db = SessionLocal()
    try:
        rows = db.execute(
            text("SELECT symbol, name FROM stock_names WHERE symbol IN :symbols").bindparams(
                bindparam("symbols", expanding=True)
            ),
            {"symbols": list(wanted)},
        ).fetchall()
        for symbol, name in rows:
            if name:
                names[str(symbol)] = str(name)
                cached.add(str(symbol))
        if len(names) < len(wanted):
            rows = db.execute(
                text("SELECT symbol, name FROM stocks WHERE symbol IN :symbols").bindparams(
                    bindparam("symbols", expanding=True)
                ),
                {"symbols": list(wanted)},
            ).fetchall()
            for symbol, name in rows:
                if name and str(symbol) not in names:
                    names[str(symbol)] = str(name)
        if len(names) < len(wanted):
            rows = db.execute(
                text(
                    "SELECT symbol, name FROM limit_up_pool "
                    "WHERE symbol IN :symbols AND name IS NOT NULL AND name != '' "
                    "GROUP BY symbol"
                ).bindparams(bindparam("symbols", expanding=True)),
                {"symbols": list(wanted)},
            ).fetchall()
            for symbol, name in rows:
                if name and str(symbol) not in names:
                    names[str(symbol)] = str(name)
    except Exception:  # noqa: BLE001
        pass
    finally:
        db.close()

    missing = wanted - set(names)
    if missing:
        try:
            from src.modules.screener import snapshot as snapshot_mod

            for row in snapshot_mod.get_snapshot() or []:
                symbol = str(row.get("symbol") or "")
                if symbol in missing and row.get("name"):
                    names[symbol] = str(row["name"])
        except Exception:  # noqa: BLE001
            pass

    fresh = {symbol: name for symbol, name in names.items() if symbol not in cached}
    if fresh:
        _save_names(fresh)
    return names


def _market_amount(day: str) -> float:
    db = SessionLocal()
    try:
        row = db.execute(
            text("SELECT SUM(amount) FROM daily_bars WHERE trade_date = :day"),
            {"day": day},
        ).fetchone()
    finally:
        db.close()
    return float(row[0] or 0.0) if row else 0.0


def _clamp(value: float, low: float = 0.0, high: float = 1.0) -> float:
    return max(low, min(high, value))




def _seal_minutes(value: str) -> int:
    digits = str(value or "").replace(":", "")
    if len(digits) < 4 or not digits[:4].isdigit():
        return 24 * 60
    return int(digits[:2]) * 60 + int(digits[2:4])


def _leader_score(row: dict, ladder: int) -> tuple[float, list[str]]:
    """龙头分：高度 + 首封 + 封单比 + 换手 + 梯队 + 市值/流动性 - 开板惩罚。"""
    days = int(row.get("limit_up_days") or 0)
    seal = str(row.get("first_seal_time") or "")
    seal_fund = float(row.get("seal_fund") or 0.0)
    amount = float(row.get("amount") or 0.0)
    turnover = float(row.get("turnover_rate") or 0.0)
    float_mv = float(row.get("float_market_cap") or 0.0)
    breaks = int(row.get("break_count") or 0)
    minutes = _seal_minutes(seal)

    height = min(30.0, days * 8.0)
    if minutes <= 9 * 60 + 25:
        seal_score, seal_label = 20.0, "9:25 秒板"
    elif minutes <= 10 * 60:
        seal_score, seal_label = 17.0, "早盘封板"
    elif minutes <= 11 * 60 + 30:
        seal_score, seal_label = 12.0, "上午封板"
    elif minutes <= 14 * 60:
        seal_score, seal_label = 5.0, "午后封板"
    else:
        seal_score, seal_label = 0.0, "尾盘封板"

    ratio = (seal_fund / amount * 100) if amount > 0 and seal_fund > 0 else 0.0
    seal_ratio_score = min(15.0, ratio * 1.5)
    turnover_score = 10.0 if 10 <= turnover <= 20 else 6.0 if 5 <= turnover < 10 or 20 < turnover <= 30 else 3.0
    ladder_score = min(15.0, max(0, ladder) * 3.0)
    if 0 < float_mv <= 5e9:
        mv_score = 6.0
    elif float_mv <= 1e10:
        mv_score = 4.0
    elif float_mv <= 2e10:
        mv_score = 2.0
    else:
        mv_score = 0.0
    mv_score += 2.0 if amount >= 1e9 else 1.0 if amount >= 5e8 else 0.0
    penalty = min(9.0, breaks * 3.0)
    total = max(
        0.0,
        min(100.0, height + seal_score + seal_ratio_score + turnover_score + ladder_score + mv_score - penalty),
    )

    reasons = [f"{days}板", seal_label]
    if ratio > 0:
        reasons.append(f"封单比 {ratio:.1f}%")
    reasons.append("0 开板" if breaks == 0 else f"{breaks} 次开板")
    if float_mv > 0:
        reasons.append(f"流通 {float_mv / 1e8:.0f} 亿")
    return round(total, 1), reasons


def _verdict(
    *, score: float, zt: int, zt_prev: int, max_days: int, breadth: float, amount_share: float, avg_change: float
) -> dict:
    accel = zt - zt_prev
    tips: list[str] = []
    risks: list[str] = []

    if accel >= 3 and zt >= 5:
        tips.append(f"加速：涨停 {zt_prev} → {zt} 家，资金在集中")
    elif accel <= -3 and zt_prev >= 5:
        risks.append(f"衰减：涨停 {zt_prev} → {zt} 家，强度在退")

    if score >= 75 and breadth >= 0.55:
        stage, action = "主升", "可打板：龙头回封 / 前排首板，优先梯队完整的题材"
    elif score >= 60:
        stage, action = "发酵", "只做前排：龙头或龙二，次日竞价确认后再上"
    elif score >= 45:
        stage, action = "分歧", "仅龙头、等竞价；不加仓、不接后排"
    else:
        stage, action = "退潮", "不参与，放观察；等下一次涨停家数重新放大"

    if zt >= 8 and breadth < 0.3:
        stage, action = "分歧", "高度有余、宽度不足（虚火），只做龙头且缩量确认"
        risks.append("涨停很多但站上 MA20 的比例偏低，跟风盘不扎实")
    if amount_share >= 0.08 and avg_change >= 6:
        risks.append("拥挤：成交额占比偏高、涨幅偏大，注意兑现")
    if max_days >= 4 and zt <= 3:
        risks.append("龙头孤立、梯队断层，接力容易断")
    if zt >= 5 and max_days <= 1:
        risks.append("只有首板、没有高度，持续性待验证")

    if not tips:
        tips.append("横向比较：看它涨停家数是否排在当日前三")
    if zt >= 5:
        tips.append("联动验证：龙头封板后 5–30 分钟内是否有跟风股响应")
        tips.append("次日验证：核心股次日溢价 ≥5% 才算真强")

    return {"stage": stage, "action": action, "tips": tips[:4], "risks": risks[:3], "accel": accel}


def build(day: str | None = None, *, limit: int = 40, q: str | None = None) -> dict:
    day = (day or snapshot.latest_trade_date().isoformat()).strip()
    limit = max(10, min(int(limit or 40), 100))
    key = f"{day}:{limit}:{(q or '').strip().lower()}"
    if _CACHE["data"] is not None and _CACHE["key"] == key and time.time() - float(_CACHE["ts"] or 0) < _TTL_SEC:
        return _CACHE["data"]

    board_payload = engine.get_boards(day, limit=100)
    boards = [
        board
        for board in (board_payload.get("items") or [])
        if (board.get("kind") or "theme") in (None, "", "theme", "concept")
    ]
    if not boards:
        logger.warning("[题材强度] 板块数据不可用: %s", day)
        return {
            "trade_date": day,
            "prev_trade_date": "",
            "count": 0,
            "stages": {},
            "items": [],
            "error": board_payload.get("error") or "板块数据源不可用",
        }
    mapping = concepts.get_concept_map(day) or {}
    members: dict[str, set[str]] = {}
    for symbol, themes in mapping.items():
        for theme in themes or []:
            code = str(theme.get("code") or "")
            if code:
                members.setdefault(code, set()).add(str(symbol))

    zt_rows = engine.get_zt_pool(day) or []
    zt_symbols = {str(row.get("symbol")) for row in zt_rows if row.get("symbol")}
    zt_by_symbol = {str(row.get("symbol")): row for row in zt_rows if row.get("symbol")}
    prev_day = _prev_limit_up_day(day)
    prev_zt: set[str] = set()
    if prev_day:
        db = SessionLocal()
        try:
            prev_zt = {
                str(row[0])
                for row in db.execute(
                    text("SELECT symbol FROM limit_up_pool WHERE trade_date = :day"),
                    {"day": prev_day},
                ).fetchall()
            }
        finally:
            db.close()

    total_amount = _market_amount(day)
    dates = _trade_dates(day, 21)
    start_day = dates[0] if dates else (snapshot.latest_trade_date() - timedelta(days=40)).isoformat()

    prelim: list[dict] = []
    for board in boards:
        code = str(board.get("code") or "")
        name = str(board.get("name") or code)
        syms = members.get(code) or set()
        if len(syms) < _MIN_MEMBERS:
            continue
        hits = [zt_by_symbol[symbol] for symbol in syms if symbol in zt_symbols]
        prev_hits = len(syms & prev_zt)
        max_days = max([int(row.get("limit_up_days") or 0) for row in hits] or [0])
        seals = sorted(
            str(row.get("first_seal_time") or "") for row in hits if row.get("first_seal_time")
        )
        change_pct = float(board.get("change_pct") or 0.0)
        prelim.append(
            {
                "code": code,
                "name": name,
                "members": len(syms),
                "symbols": syms,
                "zt": len(hits),
                "zt_prev": prev_hits,
                "max_days": max_days,
                "first_seal": seals[0] if seals else "",
                "change_pct": change_pct,
                "raw_score": len(hits) * 4 + max_days * 5 + max(0.0, change_pct) * 3,
            }
        )

    prelim.sort(key=lambda item: (-item["raw_score"], -item["zt"]))
    selected = prelim[: max(limit * 2, 60)]
    union: set[str] = set()
    for item in selected:
        union |= item["symbols"]
    bars = _bars_for(sorted(union), start_day, day)
    names = _names_for(sorted(union))

    items: list[dict] = []
    for item in selected:
        closes: list[tuple[str, float, float]] = []
        amounts = 0.0
        above = 0
        counted = 0
        changes: list[float] = []
        member_change: dict[str, float] = {}
        member_amount: dict[str, float] = {}
        for symbol in item["symbols"]:
            series = bars.get(symbol) or []
            if not series:
                continue
            day_close = next((close for trade_date, close, _ in reversed(series) if trade_date == day), None)
            if day_close is None:
                continue
            day_amount = next((amount for trade_date, _, amount in reversed(series) if trade_date == day), 0.0)
            member_amount[symbol] = day_amount
            amounts += day_amount
            last20 = [close for trade_date, close, _ in series if trade_date <= day][-20:]
            if len(last20) >= 20:
                counted += 1
                if day_close > sum(last20) / len(last20):
                    above += 1
            if len(series) >= 2:
                prev_close = series[-2][1]
                if prev_close > 0:
                    pct = (day_close / prev_close - 1) * 100
                    changes.append(pct)
                    member_change[symbol] = pct
        breadth = (above / counted) if counted else 0.0
        avg_change = sum(changes) / len(changes) if changes else item["change_pct"]
        amount_share = (amounts / total_amount) if total_amount else 0.0

        zt_score = min(30.0, item["zt"] * 4.0)
        accel = item["zt"] - item["zt_prev"]
        if accel >= 3 and item["zt"] >= 5:
            zt_score = min(32.0, zt_score + 6.0)
        elif accel <= -3 and item["zt_prev"] >= 5:
            zt_score = max(0.0, zt_score - 8.0)
        height_score = min(20.0, item["max_days"] * 5.0)
        breadth_score = min(20.0, breadth * 25.0)
        amount_score = min(15.0, amount_share * 150.0)
        change_score = min(15.0, max(0.0, avg_change) * 2.5)
        score = round(
            min(100.0, zt_score + height_score + breadth_score + amount_score + change_score), 1
        )

        verdict = _verdict(
            score=score,
            zt=item["zt"],
            zt_prev=item["zt_prev"],
            max_days=item["max_days"],
            breadth=breadth,
            amount_share=amount_share,
            avg_change=avg_change,
        )
        leaders: list[dict] = []
        seen: set[str] = set()
        zt_members = [
            (symbol, zt_by_symbol[symbol])
            for symbol in item["symbols"]
            if symbol in zt_by_symbol
        ]
        theme_ladder = max(0, item["zt"] - 1)
        scored = []
        for symbol, row in zt_members:
            leader_points, reasons = _leader_score(row, theme_ladder)
            scored.append((symbol, row, leader_points, reasons))
        scored.sort(
            key=lambda entry: (
                -entry[2],
                -int(entry[1].get("limit_up_days") or 0),
                str(entry[1].get("first_seal_time") or "99:99"),
            )
        )
        rank = 0
        for symbol, row, leader_points, reasons in scored[:10]:
            seen.add(symbol)
            rank += 1
            tag = "龙头" if rank == 1 else "龙二" if rank == 2 else "龙三" if rank == 3 else "跟风"
            leaders.append(
                {
                    "symbol": symbol,
                    "name": str(row.get("name") or names.get(symbol) or symbol),
                    "days": int(row.get("limit_up_days") or 0),
                    "first_seal": str(row.get("first_seal_time") or ""),
                    "change_pct": round(member_change.get(symbol, float(row.get("change_pct") or 0.0)), 2),
                    "amount": round(member_amount.get(symbol, 0.0) / 1e8, 2),
                    "is_zt": True,
                    "tag": tag,
                    "leader_score": leader_points,
                    "leader_reasons": reasons,
                }
            )
        if len(leaders) < 10:
            others = sorted(
                [
                    symbol
                    for symbol in item["symbols"]
                    if symbol not in seen and symbol in member_change
                ],
                key=lambda symbol: -member_change[symbol],
            )
            for symbol in others[: 10 - len(leaders)]:
                leaders.append(
                    {
                        "symbol": symbol,
                        "name": names.get(symbol) or symbol,
                        "days": 0,
                        "first_seal": "",
                        "change_pct": round(member_change[symbol], 2),
                        "amount": round(member_amount.get(symbol, 0.0) / 1e8, 2),
                        "is_zt": False,
                        "tag": "前排",
                    }
                )

        items.append(
            {
                "code": item["code"],
                "name": item["name"],
                "members": item["members"],
                "score": score,
                "change_pct": round(avg_change, 2),
                "zt_today": item["zt"],
                "zt_prev": item["zt_prev"],
                "max_days": item["max_days"],
                "first_seal": item["first_seal"],
                "ladder": max(0, item["zt"] - 1),
                "breadth": round(breadth * 100, 1),
                "amount_share": round(amount_share * 100, 2),
                "stage": verdict["stage"],
                "action": verdict["action"],
                "accel": verdict["accel"],
                "tips": verdict["tips"],
                "risks": verdict["risks"],
                "leaders": leaders,
                "parts": {
                    "涨停结构": round(zt_score, 1),
                    "龙头高度": round(height_score, 1),
                    "板块宽度": round(breadth_score, 1),
                    "资金占比": round(amount_score, 1),
                    "平均涨幅": round(change_score, 1),
                },
            }
        )

    items.sort(key=lambda item: -item["score"])
    if q:
        needle = q.strip().lower()
        items = [item for item in items if needle in item["name"].lower() or needle in item["code"].lower()]
    items = items[:limit]

    stages = {"主升": 0, "发酵": 0, "分歧": 0, "退潮": 0}
    for item in items:
        stages[item["stage"]] = stages.get(item["stage"], 0) + 1

    data = {
        "trade_date": day,
        "prev_trade_date": prev_day,
        "count": len(items),
        "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "stages": stages,
        "items": items,
        "rules": {
            "score": "涨停结构 ≤32 + 龙头高度 ≤20 + 宽度 ≤20 + 成交额占比 ≤15 + 平均涨幅 ≤15",
            "stage": "≥75 主升；60–75 发酵；45–60 分歧；<45 退潮",
            "risk": "涨停≥8 但宽度<30% → 分歧；成交额占比≥8% 且均涨≥6% → 拥挤；高度≥4 但涨停≤3 → 梯队断层",
        },
    }
    _CACHE.update(key=key, ts=time.time(), data=data)
    return data


def _json_value(value, fallback):
    if isinstance(value, (dict, list)):
        return value
    if isinstance(value, str) and value.strip():
        try:
            return json.loads(value)
        except (TypeError, ValueError):
            return fallback
    return fallback


def _row_to_item(row) -> dict:
    parts = _json_value(row.parts, {})
    leaders = _json_value(row.leaders, [])
    # 旧快照没有 tag 字段，按排序位置补：龙头 / 龙二 / 龙三 / 跟风 / 前排
    for index, leader in enumerate(leaders):
        if not isinstance(leader, dict) or leader.get("tag"):
            continue
        if leader.get("is_zt"):
            leader["tag"] = "龙头" if index == 0 else "龙二" if index == 1 else "龙三" if index == 2 else "跟风"
        else:
            leader["tag"] = "前排"
    return {
        "code": row.code,
        "name": row.name,
        "members": row.members or 0,
        "score": round(float(row.score or 0.0), 1),
        "change_pct": round(float(row.change_pct or 0.0), 2),
        "zt_today": int(row.zt_today or 0),
        "zt_prev": int(row.zt_prev or 0),
        "max_days": int(row.max_days or 0),
        "breadth": round(float(row.breadth or 0.0), 1),
        "amount_share": round(float(row.amount_share or 0.0), 2),
        "stage": row.stage or "",
        "action": row.action or "",
        "accel": int(row.zt_today or 0) - int(row.zt_prev or 0),
        "tips": [],
        "risks": [],
        "leaders": leaders,
        "parts": parts,
        "first_seal": "",
        "ladder": max(0, int(row.zt_today or 0) - 1),
    }


def available_days(limit: int = 15) -> list[str]:
    db = SessionLocal()
    try:
        rows = db.execute(
            text(
                "SELECT DISTINCT trade_date FROM theme_strength_snapshots "
                "ORDER BY trade_date DESC LIMIT :n"
            ),
            {"n": int(limit)},
        ).fetchall()
    except Exception:  # noqa: BLE001
        return []
    finally:
        db.close()
    return [str(row[0]) for row in rows]


def read_snapshot(day: str | None = None, *, limit: int = 60, q: str | None = None) -> dict:
    """读取已落库的题材强度（不做实时计算）。"""
    dates = available_days(15)
    target = (day or (dates[0] if dates else "")).strip()
    if not target:
        return {
            "trade_date": "",
            "count": 0,
            "items": [],
            "dates": dates,
            "error": "题材强度尚未计算：每日 16:33 定时任务计算后可在本页查看",
        }
    db = SessionLocal()
    try:
        rows = db.execute(
            text(
                "SELECT * FROM theme_strength_snapshots WHERE trade_date = :day "
                "ORDER BY score DESC LIMIT :n"
            ),
            {"day": target, "n": max(10, min(int(limit or 60), 100))},
        ).fetchall()
    finally:
        db.close()

    items = []
    for row in rows:
        item = _row_to_item(row)
        if q and q.strip().lower() not in item["name"].lower() and q.strip().lower() not in item["code"].lower():
            continue
        items.append(item)
    stages: dict[str, int] = {}
    for item in items:
        stages[item["stage"]] = stages.get(item["stage"], 0) + 1
    return {
        "trade_date": target,
        "count": len(items),
        "items": items,
        "dates": dates,
        "stages": stages,
        "error": "" if items else f"{target} 没有题材强度快照，可能是非交易日或尚未计算",
    }


def history(*, days: int = 10, codes: list[str] | None = None) -> dict:
    """近 N 日题材强度序列（用于变化曲线）。"""
    limit_days = max(2, min(int(days or 10), 30))
    dates = available_days(limit_days)
    if not dates:
        return {"dates": [], "series": {}}
    code_filter = [str(code) for code in (codes or []) if str(code)]
    params: dict = {"days": dates}
    sql = (
        "SELECT trade_date, code, name, score, zt_today, stage FROM theme_strength_snapshots "
        "WHERE trade_date IN :days"
    )
    if code_filter:
        sql += " AND code IN :codes"
        params["codes"] = code_filter
    sql += " ORDER BY code, trade_date"
    db = SessionLocal()
    try:
        statement = text(sql).bindparams(bindparam("days", expanding=True))
        if code_filter:
            statement = statement.bindparams(bindparam("codes", expanding=True))
        rows = db.execute(statement, params).fetchall()
    finally:
        db.close()
    ordered = sorted(dates)
    series: dict[str, dict] = {}
    for row in rows:
        bucket = series.setdefault(
            str(row.code),
            {"code": str(row.code), "name": str(row.name or row.code), "points": {}},
        )
        bucket["points"][str(row.trade_date)] = {
            "score": round(float(row.score or 0.0), 1),
            "zt": int(row.zt_today or 0),
            "stage": str(row.stage or ""),
        }
    for bucket in series.values():
        bucket["points"] = [
            {"date": day, **(bucket["points"].get(day) or {"score": None, "zt": None, "stage": ""})}
            for day in ordered
        ]
    return {"dates": ordered, "series": series}


def _ensure_concept_completeness(day: str) -> bool:
    """题材强度依赖概念归属；概念抓取偏少时先重试，仍不完整则跳过，避免落错误快照。"""
    from sqlalchemy import text as _text

    from src.modules.screener import concepts

    db = SessionLocal()
    try:
        rows = db.execute(
            _text(
                "SELECT trade_date, COUNT(*) FROM screener_concept_members "
                "WHERE trade_date <= :day GROUP BY trade_date ORDER BY trade_date DESC LIMIT 12"
            ),
            {"day": day},
        ).fetchall()
    finally:
        db.close()
    counts = {str(row[0]): int(row[1]) for row in rows}
    current = counts.get(day, 0)
    previous = [value for date_key, value in counts.items() if date_key != day]
    expected = max(previous, default=0)
    if expected <= 0 or current >= expected * 0.9:
        return True
    logger.warning("[题材强度] %s 概念归属偏少(%s < 近期 %s)，尝试重建", day, current, expected)
    for _ in range(2):
        try:
            concepts.build_concept_index(day)
        except Exception:  # noqa: BLE001
            logger.exception("[题材强度] 概念归属重建失败 %s", day)
        current = concepts._count_rows(day)
        if current >= expected * 0.9:
            return True
    logger.warning("[题材强度] %s 概念归属仍不完整(%s < %s)，跳过本次快照", day, current, expected)
    return False


def persist_day(day: str, *, limit: int = 60) -> int:
    """计算某日并落库（覆盖同日旧数据）。"""
    if not _ensure_concept_completeness(day):
        return 0
    data = build(day, limit=limit)
    items = data.get("items") or []
    if not items:
        logger.warning("[题材强度] %s 没有可落库的题材", day)
        return 0
    db = SessionLocal()
    try:
        db.execute(text("DELETE FROM theme_strength_snapshots WHERE trade_date = :day"), {"day": day})
        db.execute(
            text(
                """
INSERT INTO theme_strength_snapshots
(trade_date, code, name, score, stage, action, zt_today, zt_prev, max_days,
 breadth, amount_share, change_pct, members, parts, leaders)
VALUES (:trade_date, :code, :name, :score, :stage, :action, :zt_today, :zt_prev, :max_days,
        :breadth, :amount_share, :change_pct, :members, :parts, :leaders)
"""
            ),
            [
                {
                    "trade_date": day,
                    "code": item["code"],
                    "name": item["name"],
                    "score": item["score"],
                    "stage": item["stage"],
                    "action": item["action"],
                    "zt_today": item["zt_today"],
                    "zt_prev": item["zt_prev"],
                    "max_days": item["max_days"],
                    "breadth": item["breadth"],
                    "amount_share": item["amount_share"],
                    "change_pct": item["change_pct"],
                    "members": item["members"],
                    "parts": json.dumps(item.get("parts") or {}, ensure_ascii=False),
                    "leaders": json.dumps(item.get("leaders") or [], ensure_ascii=False),
                }
                for item in items
            ],
        )
        db.commit()
    except Exception:  # noqa: BLE001
        db.rollback()
        logger.exception("[题材强度] 落库失败 %s", day)
        return 0
    finally:
        db.close()
    return len(items)


def persist_recent(*, days: int = 10, force: bool = False) -> dict:
    """补齐最近 N 个交易日的快照；概念源切换时自动按新源重建近 N 日。"""
    limit_days = max(1, min(int(days or 10), 20))
    db = SessionLocal()
    try:
        rows = db.execute(
            text(
                "SELECT DISTINCT trade_date FROM daily_bars ORDER BY trade_date DESC LIMIT :n"
            ),
            {"n": limit_days},
        ).fetchall()
        dates = sorted(str(row[0]) for row in rows)
        existing = {
            str(row[0])
            for row in db.execute(
                text(
                    "SELECT DISTINCT trade_date FROM theme_strength_snapshots "
                    "WHERE trade_date IN :days"
                ).bindparams(bindparam("days", expanding=True)),
                {"days": dates or [""]},
            ).fetchall()
        }
        codes_by_day: dict[str, set[str]] = {}
        for day_key, code in db.execute(
            text(
                "SELECT DISTINCT trade_date, code FROM theme_strength_snapshots "
                "WHERE trade_date IN :days"
            ).bindparams(bindparam("days", expanding=True)),
            {"days": dates or [""]},
        ).fetchall():
            codes_by_day.setdefault(str(day_key), set()).add(str(code))
    finally:
        db.close()

    from src.modules.screener import concepts

    cur_source = ""
    try:
        concepts.fetch_concept_boards()
        cur_source = concepts.board_source()
    except Exception:  # noqa: BLE001
        cur_source = ""

    persisted: dict[str, int] = {}
    rebuilt: list[str] = []
    for day in dates:
        stored_source = concepts._read_index_source(day)
        legacy_codes = any(
            not str(code).startswith("tdx:") for code in codes_by_day.get(day, ())
        )
        # 旧东财 code（BKxxxx）必须连同概念索引一起重建，否则趋势线按 code 取不到历史。
        # 只在「已有快照仍是旧 code」或「缺快照且索引不是通达信」时重建；
        # concept_index_source.json 只保留最近 10 天，读不到记录不能当成旧来源反复重建。
        need_rebuild = bool(
            force
            or legacy_codes
            or (cur_source == "tdx" and day not in existing and stored_source != "tdx")
        )
        if day in existing and not need_rebuild:
            continue
        if need_rebuild and cur_source == "tdx":
            try:
                concepts.build_concept_index(day)
                rebuilt.append(day)
            except Exception:  # noqa: BLE001
                logger.exception("[题材强度] 重建概念索引失败 %s", day)
        count = persist_day(day)
        if count:
            persisted[day] = count
    return {"days": dates, "persisted": persisted, "rebuilt_concepts": rebuilt}


def register_theme_strength_jobs(scheduler) -> None:
    """交易日 16:33 计算并落库当天题材强度；缺近 10 日则自动补齐。"""
    from apscheduler.triggers.cron import CronTrigger

    from src.platform.scheduling.trading_calendar import is_trading_day

    def _run() -> None:
        try:
            from datetime import datetime
            from zoneinfo import ZoneInfo

            now = datetime.now(ZoneInfo("Asia/Shanghai"))
            if not is_trading_day("CN", now.date()):
                return
            from src.platform.scheduling.job_gate import heavy_job

            with heavy_job("theme_strength", wait_dataset=True) as acquired:
                if not acquired:
                    return
                result = persist_recent(days=10)
                logger.info("[题材强度] 落库完成 %s", result.get("persisted"))
        except Exception:  # noqa: BLE001
            logger.exception("[题材强度] 定时落库失败")

    job_id = "theme_strength_daily"
    if scheduler.get_job(job_id):
        scheduler.remove_job(job_id)
    scheduler.add_job(
        _run,
        trigger=CronTrigger(day_of_week="mon-fri", hour=16, minute=38, timezone="Asia/Shanghai"),
        id=job_id,
        replace_existing=True,
        misfire_grace_time=3600,
    )
    retry_id = "theme_strength_retry"
    if scheduler.get_job(retry_id):
        scheduler.remove_job(retry_id)
    scheduler.add_job(
        _run,
        trigger=CronTrigger(day_of_week="mon-fri", hour=19, minute=35, timezone="Asia/Shanghai"),
        id=retry_id,
        replace_existing=True,
        misfire_grace_time=3600,
    )
    late_id = "theme_strength_retry_late"
    if scheduler.get_job(late_id):
        scheduler.remove_job(late_id)
    scheduler.add_job(
        _run,
        trigger=CronTrigger(day_of_week="mon-fri", hour=21, minute=25, timezone="Asia/Shanghai"),
        id=late_id,
        replace_existing=True,
        misfire_grace_time=3600,
    )
    logger.info("[题材强度] 每日 16:38 / 19:35 / 21:25 计算任务已注册")
