"""回调弱转强：涨停（1–2 板）→ 回调 1–3 天 → 次日竞价/盘中分时转强。

盘后扫描 T 日收盘数据，输出「回调结束、等待转强」的候选：

- 最近 1–3 个交易日内有过涨停（首板 / 2 板优先，3 板降权，4 板及以上剔除）
- 涨停后累计回调 -2% ~ -15%，回调期缩量、不破涨停日最低价与 MA10
- 剔除 ST、创业板、北交所、新股、一字板、低成交额
- 情绪温度 > 40 且非退潮才允许开仓，最多 2 只

次日 9:25 竞价高开 ≥2%，或 9:30–9:35 翻红且量比 ≥1.5，是买点；持有 1–3 天，
跌破买入日开盘价 / 回调低点 / 5 日线止损。扫描只使用 T 日及之前的数据。
"""

from __future__ import annotations

import logging
import time
from collections import defaultdict
from datetime import date, timedelta
from statistics import mean

from sqlalchemy import bindparam, text

from src.platform.persistence.database import SessionLocal

logger = logging.getLogger(__name__)

# 策略参数（用户确认的默认值）
PULLBACK_MIN_DAYS = 1
PULLBACK_MAX_DAYS = 3
MAX_ZT_DAYS = 3  # 3 板降权，4 板及以上剔除
MIN_PULLBACK_PCT = -15.0
MAX_PULLBACK_PCT = -2.0
MIN_AMOUNT = 2e8  # 当日成交额低于 2 亿不参与
MIN_LISTED_BARS = 60  # 上市不足 60 个交易日视为新股
GATE_SCORE = 40.0  # 情绪温度必须 > 40
MIN_SCORE = 60  # 入池评分门槛
MAX_POSITIONS = 2  # 最多同时持有 2 只

_CACHE_TTL = 300
_cache: dict[str, dict] = {}


def _trade_dates(db, end_day: str, n: int = 15) -> list[str]:
    rows = db.execute(
        text(
            "SELECT DISTINCT trade_date FROM daily_bars WHERE trade_date <= :end "
            "ORDER BY trade_date DESC LIMIT :n"
        ),
        {"end": end_day, "n": n},
    ).fetchall()
    return sorted(str(row[0]) for row in rows)


def _pool_rows(db, days: list[str]) -> list:
    if not days:
        return []
    stmt = text(
        "SELECT symbol, name, trade_date, limit_up_days, first_seal_time, seal_fund, "
        "break_count, industry, amount, turnover_rate, board, limit_pct, is_st "
        "FROM limit_up_pool WHERE trade_date IN :days"
    ).bindparams(bindparam("days", expanding=True))
    return db.execute(stmt, {"days": days}).fetchall()


def _sentiment(db, day: str) -> dict:
    row = db.execute(
        text("SELECT score, stage FROM board_sentiment_snapshots WHERE trade_date = :d"),
        {"d": day},
    ).fetchone()
    if row and row[0] is not None:
        return {"score": float(row[0]), "stage": str(row[1] or "")}
    try:
        from src.modules.screener import sentiment

        data = sentiment.compute_sentiment(day)
        return {"score": float(data.get("score") or 0), "stage": str(data.get("stage") or "")}
    except Exception:  # noqa: BLE001
        return {"score": None, "stage": ""}


def _theme_ranks(db, day: str) -> dict[str, int]:
    rows = db.execute(
        text(
            "SELECT name FROM theme_strength_snapshots WHERE trade_date = :d "
            "ORDER BY score DESC"
        ),
        {"d": day},
    ).fetchall()
    return {str(row[0]): index + 1 for index, row in enumerate(rows)}


def _board_label(zt_days: int) -> str:
    return {1: "首板", 2: "2板", 3: "3板"}.get(zt_days, f"{zt_days}板")


def _score_item(item: dict, *, gate: bool, market_score: float | None) -> tuple[int, dict, list[str]]:
    """按「涨停基因 / 回调质量 / 止跌蓄势 / 题材 / 市场环境」打分。"""
    parts = {
        "gene": 0,
        "pullback": 0,
        "stabilize": 0,
        "theme": 0,
        "market": 0,
    }
    reasons: list[str] = []

    zt_days = item["zt_days"]
    parts["gene"] = {1: 20, 2: 16, 3: 8}.get(zt_days, 0)
    reasons.append(_board_label(zt_days) + ("（降权）" if zt_days >= 3 else ""))

    # 回调质量：缩量 10 + 幅度 8 + 支撑 7
    vol_ratio = item["vol_ratio"]
    if vol_ratio <= 0.5:
        parts["pullback"] += 10
    elif vol_ratio <= 0.65:
        parts["pullback"] += 8
    elif vol_ratio <= 0.8:
        parts["pullback"] += 5
    elif vol_ratio <= 1.0:
        parts["pullback"] += 2

    pct = item["pullback_pct"]
    if -10 <= pct <= -3:
        parts["pullback"] += 8
    elif -15 <= pct < -10:
        parts["pullback"] += 5
    else:
        parts["pullback"] += 2

    if item["holds_zt_low"] and item["above_ma5"] and item["above_ma10"]:
        parts["pullback"] += 7
    elif item["holds_zt_low"] and item["above_ma10"]:
        parts["pullback"] += 5
    else:
        parts["pullback"] += 2

    if vol_ratio <= 0.8:
        reasons.append(f"回调缩量（均量仅为涨停日的 {vol_ratio:.0%}）")
    reasons.append(f"回调 {item['pullback_days']} 天 {pct:+.1f}%")
    if item["holds_zt_low"]:
        reasons.append("守住涨停日低点")

    # 止跌蓄势：T 日 K 线、量能、均线
    if item["t_close"] > item["t_open"]:
        parts["stabilize"] += 5
        reasons.append("T 日收阳")
    elif item["t_amplitude"] > 0 and (item["t_close"] - item["t_low"]) / item["t_amplitude"] >= 0.6:
        parts["stabilize"] += 3
        reasons.append("T 日收长下影")
    if item["t_change"] > 0:
        parts["stabilize"] += 4
    elif item["t_change"] > item["prev_change"]:
        parts["stabilize"] += 2
        reasons.append("跌幅收窄")
    if item["t_vol_ratio5"] and item["t_vol_ratio5"] <= 0.8:
        parts["stabilize"] += 3
        reasons.append("T 日缩量止跌")
    elif item["t_vol_ratio5"] and item["t_vol_ratio5"] <= 1.0:
        parts["stabilize"] += 2
    if item["above_ma5"]:
        parts["stabilize"] += 3
        reasons.append("收盘站上 MA5")

    # 题材：题材强度排名（通达信概念 + 题材强度快照）
    rank = item.get("theme_rank")
    if rank:
        parts["theme"] = 20 if rank <= 10 else 12 if rank <= 30 else 6
        if rank <= 10:
            reasons.append(f"主线题材（{item.get('theme_name') or '—'} 第 {rank}）")
    elif item.get("theme_name"):
        reasons.append(f"题材：{item['theme_name']}")

    # 市场环境
    if gate:
        parts["market"] = 20 if (market_score or 0) <= 60 else 16

    total = sum(parts.values())
    return total, parts, reasons


def scan(trade_date: str | None = None, *, force: bool = False) -> dict:
    """扫描某交易日收盘后的「回调弱转强」候选。"""
    from src.modules.screener import desk
    from src.platform.scheduling.trading_calendar import next_trading_day

    day = trade_date or desk.latest_completed()
    day = str(day)[:10]
    try:
        date.fromisoformat(day)
    except ValueError as exc:
        raise ValueError("日期格式无效") from exc

    cached = _cache.get(day)
    if cached and not force and time.time() - float(cached.get("_ts") or 0) < _CACHE_TTL:
        return cached

    db = SessionLocal()
    try:
        dates = _trade_dates(db, day, 15)
        if day not in dates or dates.index(day) < 10:
            raise ValueError(f"{day} 没有足够的本地日K")
        t_idx = dates.index(day)
        zt_dates = dates[t_idx - PULLBACK_MAX_DAYS:t_idx]

        pool_rows = _pool_rows(db, zt_dates)
        by_symbol: dict[str, object] = {}
        for row in pool_rows:
            symbol = str(row[0])
            if symbol not in by_symbol or str(row[2]) > str(by_symbol[symbol][2]):
                by_symbol[symbol] = row

        today_limit_up = {
            str(row[0])
            for row in db.execute(
                text("SELECT symbol FROM limit_up_pool WHERE trade_date = :d"), {"d": day}
            ).fetchall()
        }
        symbols = list(by_symbol)
        if not symbols:
            result = _empty_result(day, db)
            _cache[day] = result
            return result

        window_dates = dates[t_idx - 9:t_idx + 1]
        bars: dict[str, dict[str, dict]] = defaultdict(dict)
        stmt = text(
            "SELECT symbol, trade_date, open, high, low, close, volume, amount "
            "FROM daily_bars WHERE trade_date IN :days AND symbol IN :symbols"
        ).bindparams(bindparam("days", expanding=True), bindparam("symbols", expanding=True))
        for row in db.execute(stmt, {"days": window_dates, "symbols": symbols}).fetchall():
            bars[str(row[0])][str(row[1])] = {
                "open": float(row[2] or 0),
                "high": float(row[3] or 0),
                "low": float(row[4] or 0),
                "close": float(row[5] or 0),
                "volume": float(row[6] or 0),
                "amount": float(row[7] or 0),
            }

        count_stmt = text(
            "SELECT symbol, COUNT(*) FROM daily_bars WHERE symbol IN :symbols GROUP BY symbol"
        ).bindparams(bindparam("symbols", expanding=True))
        listed_bars = {
            str(row[0]): int(row[1])
            for row in db.execute(count_stmt, {"symbols": symbols}).fetchall()
        }

        sentiment = _sentiment(db, day)
        score = sentiment.get("score")
        stage = sentiment.get("stage") or ""
        gate = bool(score is not None and score > GATE_SCORE and "退潮" not in stage)
        if gate:
            gate_reason = f"情绪温度 {score:g} · {stage}，允许开仓（最多 {MAX_POSITIONS} 只）"
        elif score is None:
            gate_reason = "情绪温度未知，暂不开仓"
        else:
            gate_reason = f"情绪温度 {score:g} · {stage}，不满足「> {GATE_SCORE:g} 且非退潮」，今日不开仓"

        theme_ranks: dict[str, int] = {}
        try:
            theme_ranks = _theme_ranks(db, day)
        except Exception:  # noqa: BLE001
            theme_ranks = {}
        concept_map: dict[str, list[dict]] = {}
        if theme_ranks:
            try:
                from src.modules.screener import concepts

                concept_map = concepts.get_concept_map(day) or {}
            except Exception:  # noqa: BLE001
                concept_map = {}

        items: list[dict] = []
        for symbol, zt in by_symbol.items():
            name = str(zt[1] or symbol)
            if "ST" in name.upper() or bool(zt[12]):
                continue  # ST / *ST
            board = str(zt[10] or "")
            if symbol.startswith(("300", "301")) or board == "创业板":
                continue
            if symbol.startswith(("4", "8", "920")) or board == "北交所":
                continue
            if listed_bars.get(symbol, 0) < MIN_LISTED_BARS:
                continue
            if symbol in today_limit_up:
                continue  # T 日已涨停，已经转强
            zt_day = str(zt[2])
            if zt_day not in dates:
                continue
            pullback_days = t_idx - dates.index(zt_day)
            if not (PULLBACK_MIN_DAYS <= pullback_days <= PULLBACK_MAX_DAYS):
                continue
            zt_days = int(zt[3] or 0)
            if zt_days < 1 or zt_days > MAX_ZT_DAYS:
                continue
            zt_bar = bars[symbol].get(zt_day)
            t_bar = bars[symbol].get(day)
            if not zt_bar or not t_bar:
                continue
            if abs(zt_bar["high"] - zt_bar["low"]) < 1e-6:
                continue  # 一字板，没有回调过程
            if t_bar["amount"] < MIN_AMOUNT:
                continue

            pb_dates = dates[dates.index(zt_day) + 1:t_idx + 1]
            pb_bars = [bars[symbol].get(d) for d in pb_dates]
            if any(bar is None for bar in pb_bars):
                continue

            zt_close = zt_bar["close"]
            if zt_close <= 0:
                continue
            pullback_pct = (t_bar["close"] / zt_close - 1) * 100
            if not (MIN_PULLBACK_PCT <= pullback_pct <= MAX_PULLBACK_PCT):
                continue

            closes = [bars[symbol].get(d, {}).get("close") for d in window_dates]
            if any(value is None for value in closes):
                continue
            ma5 = mean(closes[-5:])
            ma10 = mean(closes[-10:])
            above_ma5 = t_bar["close"] >= ma5
            above_ma10 = t_bar["close"] >= ma10
            zt_low = zt_bar["low"]
            pullback_low = min(bar["low"] for bar in pb_bars)
            holds_zt_low = pullback_low >= zt_low * 0.995
            if not (holds_zt_low and above_ma10):
                continue

            limit_pct = float(zt[11] or 10.0)
            prev_close = zt_close
            bad = False
            for bar in pb_bars:
                change = (bar["close"] / prev_close - 1) * 100 if prev_close else 0.0
                if change <= -(limit_pct - 0.8):
                    bad = True
                    break
                # 放量大阴线：回调期出现接近 -7%（20cm 约 -14%）且量能大于涨停日 80%
                if change <= -(limit_pct * 0.7) and bar["volume"] > zt_bar["volume"] * 0.8:
                    bad = True
                    break
                prev_close = bar["close"]
            if bad:
                continue

            zt_volume = zt_bar["volume"] or 0.0
            vol_ratio = (
                mean(bar["volume"] for bar in pb_bars) / zt_volume if zt_volume else 0.0
            )
            avg5_volume = mean(
                bars[symbol][d]["volume"]
                for d in dates[t_idx - 4:t_idx + 1]
                if bars[symbol].get(d)
            ) if all(bars[symbol].get(d) for d in dates[t_idx - 4:t_idx + 1]) else 0.0
            t_vol_ratio5 = (t_bar["volume"] / avg5_volume) if avg5_volume else None
            t_change = (
                (t_bar["close"] / pb_bars[-2]["close"] - 1) * 100
                if len(pb_bars) >= 2
                else pullback_pct
            )
            prev_change = (
                (pb_bars[-1]["close"] / zt_close - 1) * 100
                if len(pb_bars) == 1
                else (pb_bars[-1]["close"] / pb_bars[-2]["close"] - 1) * 100
            )

            theme_name = ""
            theme_rank = None
            for concept in concept_map.get(symbol) or []:
                cname = str(concept.get("name") or "")
                if cname and cname in theme_ranks:
                    rank = theme_ranks[cname]
                    if theme_rank is None or rank < theme_rank:
                        theme_rank = rank
                        theme_name = cname
            if not theme_name:
                theme_name = str(zt[7] or "")

            item = {
                "symbol": symbol,
                "name": name,
                "zt_date": zt_day,
                "zt_days": zt_days,
                "board_label": _board_label(zt_days),
                "pullback_days": pullback_days,
                "pullback_pct": round(pullback_pct, 2),
                "vol_ratio": round(vol_ratio, 2),
                "zt_close": round(zt_close, 2),
                "t_close": round(t_bar["close"], 2),
                "t_open": t_bar["open"],
                "t_high": t_bar["high"],
                "t_low": t_bar["low"],
                "t_amplitude": t_bar["high"] - t_bar["low"],
                "t_change": round(t_change, 2),
                "prev_change": round(prev_change, 2),
                "t_vol_ratio5": round(t_vol_ratio5, 2) if t_vol_ratio5 is not None else None,
                "above_ma5": above_ma5,
                "above_ma10": above_ma10,
                "holds_zt_low": holds_zt_low,
                "ma5": round(ma5, 2),
                "ma10": round(ma10, 2),
                "zt_low": round(zt_low, 2),
                "support_price": round(max(zt_low, ma10), 2),
                "amount": round(t_bar["amount"] / 1e8, 2),
                "turnover_rate": round(float(zt[9]), 2) if zt[9] is not None else None,
                "first_seal_time": str(zt[4] or ""),
                "break_count": int(zt[6] or 0),
                "seal_fund": round(float(zt[5] or 0) / 1e8, 2),
                "limit_pct": limit_pct,
                "industry": str(zt[7] or ""),
                "theme_name": theme_name,
                "theme_rank": theme_rank,
            }
            total, parts, reasons = _score_item(item, gate=gate, market_score=score)
            item.update(
                score=total,
                base_score=total - parts["market"],
                parts=parts,
                reasons=reasons,
            )
            items.append(item)

        items.sort(key=lambda row: (-row["score"], row["pullback_pct"], row["symbol"]))

        observation = next_trading_day(
            "CN", date.fromisoformat(day), include_self=False
        ).isoformat()
        # 次日实际表现（用于回看/测试；观察日未到时为空）
        obs_stmt = text(
            "SELECT symbol, open, close FROM daily_bars WHERE trade_date = :d AND symbol IN :symbols"
        ).bindparams(bindparam("symbols", expanding=True))
        obs_rows = {
            str(row[0]): (float(row[1] or 0), float(row[2] or 0))
            for row in db.execute(obs_stmt, {"d": observation, "symbols": [i["symbol"] for i in items]}).fetchall()
        }
        for index, item in enumerate(items, start=1):
            item["rank"] = index
            obs = obs_rows.get(item["symbol"])
            if obs and item["t_close"] > 0:
                obs_open, obs_close = obs
                item["next_open_pct"] = round((obs_open / item["t_close"] - 1) * 100, 2)
                item["next_pct"] = round((obs_close / item["t_close"] - 1) * 100, 2)
                limit_price = round(item["t_close"] * (1 + item["limit_pct"] / 100), 2)
                item["next_limit_up"] = bool(obs_close >= limit_price - 0.001)
            else:
                item["next_open_pct"] = None
                item["next_pct"] = None
                item["next_limit_up"] = None

        actionable = [i["symbol"] for i in items if gate and i["score"] >= MIN_SCORE][:MAX_POSITIONS]
        for item in items:
            item["actionable"] = item["symbol"] in actionable

        result = {
            "trade_date": day,
            "observation_date": observation,
            "count": len(items),
            "items": items,
            "actionable": actionable,
            "max_positions": MAX_POSITIONS,
            "min_score": MIN_SCORE,
            "market": {
                "score": score,
                "stage": stage,
                "tradable": gate,
                "reason": gate_reason,
            },
            "params": {
                "pullback_min_days": PULLBACK_MIN_DAYS,
                "pullback_max_days": PULLBACK_MAX_DAYS,
                "max_zt_days": MAX_ZT_DAYS,
                "min_pullback_pct": MIN_PULLBACK_PCT,
                "max_pullback_pct": MAX_PULLBACK_PCT,
                "min_amount": MIN_AMOUNT,
                "gate_score": GATE_SCORE,
                "min_score": MIN_SCORE,
                "max_positions": MAX_POSITIONS,
            },
            "dates": [
                str(row[0])
                for row in db.execute(
                    text("SELECT DISTINCT trade_date FROM limit_up_pool ORDER BY trade_date DESC LIMIT 20")
                ).fetchall()
            ],
            "_ts": time.time(),
        }
        _cache[day] = result
        return result
    finally:
        db.close()


def _empty_result(day: str, db) -> dict:
    from src.platform.scheduling.trading_calendar import next_trading_day

    return {
        "trade_date": day,
        "observation_date": next_trading_day(
            "CN", date.fromisoformat(day), include_self=False
        ).isoformat(),
        "count": 0,
        "items": [],
        "actionable": [],
        "max_positions": MAX_POSITIONS,
        "min_score": MIN_SCORE,
        "market": {"score": None, "stage": "", "tradable": False, "reason": "暂无数据"},
        "params": {},
        "dates": [
            str(row[0])
            for row in db.execute(
                text("SELECT DISTINCT trade_date FROM limit_up_pool ORDER BY trade_date DESC LIMIT 20")
            ).fetchall()
        ],
        "_ts": time.time(),
    }


def auction_status(pct: float | None, observation_date: str) -> str:
    """把次日竞价涨幅翻译成买点提示。"""
    if pct is None:
        from src.modules.screener import desk

        today = desk.local_now().date().isoformat()
        return "待竞价" if observation_date > today else "无竞价快照"
    if pct >= 7:
        return "高开≥7%：只等回封，不追"
    if pct >= 2:
        return "竞价确认：高开 2–5% 最佳，看开盘承接"
    if pct > -2:
        return "平开/低开：等 9:35 前翻红且量比≥1.5"
    return "低开>2%：放弃"


def available_dates(limit: int = 20) -> list[str]:
    db = SessionLocal()
    try:
        return [
            str(row[0])
            for row in db.execute(
                text(
                    "SELECT DISTINCT trade_date FROM limit_up_pool ORDER BY trade_date DESC LIMIT :n"
                ),
                {"n": limit},
            ).fetchall()
        ]
    finally:
        db.close()
