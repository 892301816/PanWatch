"""观察单的价格锚点：触发价与失效价。

P3 不引入新 DSL，先用可解释的机械锚点：

- 触发价 = 入池当日最高价（次日站上才算转强）
- 失效价 = 入池日往前 5 个交易日的最低价（跌破即作废）

两个价格都在建单时算好并落库，判定时不再现算，保证「判定口径 = 建单口径」。
"""

from __future__ import annotations

import logging

from sqlalchemy import text

from src.platform.persistence.database import SessionLocal

logger = logging.getLogger(__name__)

LOOKBACK = 5


def _rows(symbol: str, day: str, limit: int = LOOKBACK) -> list[tuple]:
    sql = text(
        """
SELECT trade_date, high, low, close
FROM daily_bars
WHERE symbol = :symbol AND trade_date <= :day AND close > 0
ORDER BY trade_date DESC
LIMIT :n
"""
    )
    try:
        with SessionLocal() as db:
            return list(db.execute(sql, {"symbol": symbol, "day": day, "n": limit}).fetchall())
    except Exception:  # noqa: BLE001
        logger.exception("[机会中心] 读日K失败 symbol=%s", symbol)
        return []


def anchors(symbol: str, day: str) -> dict:
    """返回触发价 / 失效价 / 人话描述；缺数据时价格为空但说明原因。"""
    rows = _rows(symbol, day)
    if not rows:
        return {
            "trigger_price": None,
            "invalid_price": None,
            "trigger_desc": "缺少日K，暂不设价格锚点",
            "data_as_of": "",
        }
    latest = rows[0]
    today_high = float(latest[1]) if latest[1] else None
    lows = [float(row[2]) for row in rows if row[2]]
    support = min(lows) if lows else None
    trigger_price = round(today_high, 2) if today_high else None
    invalid_price = round(support, 2) if support else None
    if trigger_price:
        desc = f"站上 {trigger_price:.2f}（入池日最高）才算转强"
    else:
        desc = "等次日确认"
    if invalid_price:
        desc += f"；跌破 {invalid_price:.2f}（近{LOOKBACK}日低点）作废"
    return {
        "trigger_price": trigger_price,
        "invalid_price": invalid_price,
        "trigger_desc": desc,
        "data_as_of": str(latest[0]),
    }


def resolve(spec: dict | None, symbol: str, day: str) -> dict:
    """按策略自带锚点算出触发价与失效价。

    ``spec`` 来自策略卡 ``policy_config.anchors``；没配就退回机械口径
    （触发=入池日最高、失效=近5日低点），并在描述里写明依据，避免"为什么是这个价"说不清。
    """
    rows = _rows(symbol, day, limit=LOOKBACK + 1)
    if not rows:
        return {
            "trigger_price": None,
            "invalid_price": None,
            "trigger_desc": "缺少日K，暂不设价格锚点",
            "data_as_of": "",
            "expire_days": None,
        }
    entry = rows[0]
    previous = rows[1] if len(rows) > 1 else None
    entry_high = float(entry[1]) if entry[1] else None
    entry_close = float(entry[3]) if entry[3] else None
    prev_high = float(previous[1]) if previous and previous[1] else None
    lows = [float(row[2]) for row in rows if row[2]][:LOOKBACK]
    low5 = min(lows) if lows else None

    spec = spec or {}
    trigger_spec = spec.get("trigger") or {"mode": "entry_high"}
    trigger_mode = trigger_spec.get("mode") or "entry_high"
    trigger_value = trigger_spec.get("value")
    trigger_price = None
    if trigger_mode == "prev_high":
        trigger_price, desc = prev_high, "站上前一日高点"
    elif trigger_mode == "price":
        trigger_price, desc = (float(trigger_value) if trigger_value else None), "策略指定买点"
    elif trigger_mode == "pct":
        if entry_close and trigger_value is not None:
            trigger_price = entry_close * (1 + float(trigger_value) / 100)
        desc = f"较入池收盘再涨 {float(trigger_value):g}%" if trigger_value is not None else "相对涨幅触发"
    else:
        trigger_price, desc = entry_high, "站上入池日最高"
    trigger_text = f"{desc} {trigger_price:.2f}" if trigger_price else f"{desc}（缺少数据）"

    invalid_spec = spec.get("invalid") or {"mode": "low5"}
    invalid_mode = invalid_spec.get("mode") or "low5"
    invalid_value = invalid_spec.get("value")
    invalid_price = None
    if invalid_mode == "pct":
        if entry_close and invalid_value is not None:
            invalid_price = entry_close * (1 - float(invalid_value) / 100)
        invalid_text = f"较入池收盘回撤 {float(invalid_value):g}%" if invalid_value is not None else "回撤作废"
    elif invalid_mode == "price":
        invalid_price = float(invalid_value) if invalid_value else None
        invalid_text = "跌破策略指定失效价"
    else:
        invalid_price, invalid_text = low5, "跌破近5日低点"

    pieces = [trigger_text]
    if invalid_price:
        pieces.append(f"{invalid_text} {invalid_price:.2f} 作废")
    return {
        "trigger_price": round(trigger_price, 2) if trigger_price else None,
        "invalid_price": round(invalid_price, 2) if invalid_price else None,
        "trigger_desc": "；".join(pieces),
        "data_as_of": str(entry[0]),
        "expire_days": spec.get("expire_days"),
    }


def close_of(symbol: str, day: str) -> float | None:
    sql = text(
        "SELECT close FROM daily_bars WHERE symbol = :symbol AND trade_date = :day LIMIT 1"
    )
    try:
        with SessionLocal() as db:
            row = db.execute(sql, {"symbol": symbol, "day": day}).first()
        return float(row[0]) if row and row[0] else None
    except Exception:  # noqa: BLE001
        logger.exception("[机会中心] 读收盘价失败 symbol=%s day=%s", symbol, day)
        return None
