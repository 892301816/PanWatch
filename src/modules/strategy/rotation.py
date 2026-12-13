"""红利/创业板等 ETF 的相对强弱与轮动回测。

只使用本地前复权日线（daily_bars_qfq），输出：
- 两条归一化价格曲线、比值曲线与均线
- 轮动净值、买入持有净值、切换记录与指标
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date as date_cls


@dataclass(frozen=True)
class RotationBar:
    date: str
    close: float


def _load(symbol: str, days: int = 1400) -> list[RotationBar]:
    from src.modules.strategy.backtest.single import load_bars

    bars = load_bars(symbol, days=days)
    return [RotationBar(date=b.date, close=float(b.close)) for b in bars if b.close and float(b.close) > 0]


def load_pair(symbol_a: str, symbol_b: str, days: int = 1400) -> tuple[list[str], list[float], list[float]]:
    a = {bar.date: bar.close for bar in _load(symbol_a, days)}
    b = {bar.date: bar.close for bar in _load(symbol_b, days)}
    dates = sorted(set(a) & set(b))
    return dates, [a[d] for d in dates], [b[d] for d in dates]


def _ma(values: list[float], length: int) -> list[float | None]:
    out: list[float | None] = []
    total = 0.0
    for index, value in enumerate(values):
        total += value
        if index >= length:
            total -= values[index - length]
        out.append(total / length if index >= length - 1 else None)
    return out


def _window(values: list[float], length: int) -> int:
    return max(2, min(int(length or 20), len(values) - 2))


def _ratio_states(ratio: list[float], ma: list[float | None], start_index: int) -> list[str]:
    states: list[str] = []
    current = "A"
    for index in range(len(ratio)):
        if index <= start_index or ma[index] is None:
            states.append(current)
            continue
        states.append("A" if ratio[index] >= float(ma[index]) else "B")
        current = states[-1]
    return states


def _momentum_states(closes_a: list[float], closes_b: list[float], lookback: int, step: int, start_index: int) -> list[str]:
    states: list[str] = []
    current = "A"
    for index in range(len(closes_a)):
        if index <= start_index or index < lookback:
            states.append(current)
            continue
        if (index - start_index) % max(1, step) == 0:
            mom_a = closes_a[index] / closes_a[index - lookback] - 1
            mom_b = closes_b[index] / closes_b[index - lookback] - 1
            current = "A" if mom_a >= mom_b else "B"
        states.append(current)
    return states


def _simulate(
    dates: list[str],
    closes_a: list[float],
    closes_b: list[float],
    states: list[str],
    start_index: int,
    cost_rate: float,
) -> dict:
    equity = 1.0
    hold_a = 1.0
    hold_b = 1.0
    peak = 1.0
    mdd = 0.0
    switches: list[dict] = []
    equity_curve: list[float] = []
    hold_a_curve: list[float] = []
    hold_b_curve: list[float] = []
    position = states[start_index] if start_index < len(states) else "A"

    for index in range(start_index, len(dates)):
        target = states[index - 1] if index > start_index else position
        if target != position:
            equity *= 1 - cost_rate
            switches.append(
                {
                    "date": dates[index],
                    "from": position,
                    "to": target,
                }
            )
            position = target
        if index > start_index:
            equity *= closes_a[index] / closes_a[index - 1] if position == "A" else closes_b[index] / closes_b[index - 1]
            hold_a *= closes_a[index] / closes_a[index - 1]
            hold_b *= closes_b[index] / closes_b[index - 1]
        peak = max(peak, equity)
        mdd = min(mdd, equity / peak - 1)
        equity_curve.append(round(equity, 6))
        hold_a_curve.append(round(hold_a, 6))
        hold_b_curve.append(round(hold_b, 6))

    years = max(1e-9, (len(dates) - start_index) / 243)
    total = equity - 1
    return {
        "equity": equity_curve,
        "hold_a": hold_a_curve,
        "hold_b": hold_b_curve,
        "switches": switches,
        "metrics": {
            "total_return": round(total * 100, 2),
            "annualized_return": round(((1 + total) ** (1 / years) - 1) * 100, 2),
            "max_drawdown": round(mdd * 100, 2),
            "switch_count": len(switches),
            "hold_a_return": round((hold_a - 1) * 100, 2),
            "hold_b_return": round((hold_b - 1) * 100, 2),
            "years": round(years, 2),
        },
    }


def _start_index(dates: list[str], start: str | None) -> int:
    if not start:
        return 0
    for index, day in enumerate(dates):
        if day >= start:
            return index
    return 0


def rotation_series(symbol_a: str, symbol_b: str, days: int = 1400, ma_lengths: tuple[int, ...] = (20, 60)) -> dict:
    dates, closes_a, closes_b = load_pair(symbol_a, symbol_b, days)
    if not dates:
        return {"dates": [], "a": [], "b": [], "ratio": [], "ma": {}, "error": "两只标的没有共同日线"}
    ratio = [a / b if b else 0.0 for a, b in zip(closes_a, closes_b)]
    base_a, base_b = closes_a[0], closes_b[0]
    return {
        "symbol_a": symbol_a,
        "symbol_b": symbol_b,
        "dates": dates,
        "a": [round(value / base_a * 100, 3) for value in closes_a],
        "b": [round(value / base_b * 100, 3) for value in closes_b],
        "ratio": [round(value, 5) for value in ratio],
        "ma": {str(length): [None if value is None else round(value, 5) for value in _ma(ratio, length)] for length in ma_lengths},
        "error": "",
    }


def rotation_backtest(
    symbol_a: str,
    symbol_b: str,
    *,
    method: str = "ratio_ma",
    lookback: int = 20,
    rebalance: int = 5,
    start: str | None = None,
    end: str | None = None,
    cost_rate: float = 0.0002,
    days: int = 1400,
) -> dict:
    dates, closes_a, closes_b = load_pair(symbol_a, symbol_b, days)
    if not dates:
        return {"error": "两只标的没有共同日线", "dates": []}
    start_index = _start_index(dates, start)
    end_index = len(dates) - 1
    if end:
        for index, day in enumerate(dates):
            if day > end:
                end_index = index - 1
                break
    if end_index <= start_index:
        return {"error": "回测区间内没有数据", "dates": []}
    dates_slice = dates[: end_index + 1]
    closes_a_slice = closes_a[: end_index + 1]
    closes_b_slice = closes_b[: end_index + 1]

    ratio = [a / b if b else 0.0 for a, b in zip(closes_a_slice, closes_b_slice)]
    lookback_value = _window(ratio, lookback)
    if method == "ratio_ma":
        ma = _ma(ratio, lookback_value)
        states = _ratio_states(ratio, ma, start_index)
        label = f"比值 MA{lookback_value}"
    else:
        states = _momentum_states(closes_a_slice, closes_b_slice, lookback_value, max(1, rebalance), start_index)
        label = f"相对动量 {lookback_value} 日 / {max(1, rebalance)} 日调仓"

    result = _simulate(dates_slice, closes_a_slice, closes_b_slice, states, start_index, max(0.0, float(cost_rate)))
    dates_axis = dates_slice[start_index:]
    return {
        "symbol_a": symbol_a,
        "symbol_b": symbol_b,
        "method": method,
        "label": label,
        "dates": dates_axis,
        "equity": result["equity"],
        "hold_a": result["hold_a"],
        "hold_b": result["hold_b"],
        "switches": result["switches"],
        "metrics": result["metrics"],
        "start": dates_axis[0] if dates_axis else "",
        "end": dates_axis[-1] if dates_axis else "",
        "error": "",
    }
