"""图表工作台脚本运行时。

同一个文件现在承载**两套引擎**，由 :func:`compile_script` 自动路由：

1. ``v1`` 四语句 DSL —— ``FAST/SLOW/BUY/SELL``，纯正则、无代码执行面，
   历史草稿与既有报告继续按它解释。
2. ``pine`` —— Pine Script v5 子集（见 :mod:`src.modules.strategy.pine`），
   只要脚本里出现 ``//@version`` / ``indicator(...)`` / ``strategy(...)`` /
   ``ta.*`` / ``plot(...)`` 就走它。

对外四个函数名保持不变，避免动 ``playbooks`` / ``single`` / ``chart_writer``
的调用链。
"""

from __future__ import annotations

import re

from src.modules.strategy.pine import (
    PineError,
    compile_source as pine_compile_source,
    is_pine_source,
)

LEGACY_MAX_LENGTH = 2000
PINE_MAX_LENGTH = 200_000
INTERVAL_TIMEFRAME = {"1d": "D", "1w": "W", "1m": "M"}


def compile_script(source):
    """校验脚本；Pine 返回 ``{"engine": "pine", ...}``，旧 DSL 返回原元组。"""
    if is_pine_source(source):
        if len(source) > PINE_MAX_LENGTH:
            raise ValueError(f"Pine 脚本过长（上限 {PINE_MAX_LENGTH // 1000}KB）")
        result = pine_compile_source(source)
        if not result["ok"]:
            diagnostic = result["diagnostics"][0]
            raise ValueError(f"第 {diagnostic['line']} 行第 {diagnostic['column']} 列：{diagnostic['message']}")
        return {"engine": "pine", **result}

    if not isinstance(source, str) or len(source) > LEGACY_MAX_LENGTH:
        raise ValueError("脚本必须是 2000 字以内的文本")
    lines = source.strip().upper().splitlines()
    if len(lines) != 4:
        lowered = source.lower()
        if any(marker in lowered for marker in ("ta.", "plot(", "input.", "//@version")):
            raise ValueError(
                "脚本需要 indicator(...) 或 strategy(...) 声明开头（Pine 脚本），"
                "或者写成 FAST/SLOW/BUY/SELL 四行"
            )
        raise ValueError("脚本需要 FAST、SLOW、BUY、SELL 四行")
    averages = []
    for index, key in enumerate(("FAST", "SLOW")):
        match = re.fullmatch(rf"{key}\s*=\s*(MA|EMA)\s*\(\s*([0-9]{{1,2}})\s*\)", lines[index].strip())
        if not match or not 2 <= int(match[2]) <= 60:
            raise ValueError(f"第 {index+1} 行：{key} 需要 MA(n) 或 EMA(n)，周期为 2–60")
        averages.append((match[1], int(match[2])))
    crosses = []
    for index, key in enumerate(("BUY", "SELL"), 2):
        match = re.fullmatch(rf"{key}\s*=\s*(CROSSUP|CROSSDOWN)\s*\(\s*FAST\s*,\s*SLOW\s*\)", lines[index].strip())
        if not match:
            raise ValueError(f"第 {index+1} 行：使用 {key} = CROSSUP(FAST, SLOW) 或 CROSSDOWN(FAST, SLOW)")
        crosses.append(match[1])
    if crosses[0] == crosses[1]:
        raise ValueError("第 4 行：卖出和买入的交叉方向必须不同")
    return averages, crosses[0]


def series(bars, source, **context):
    """按脚本产出逐 bar 的行（含 ``template_entry/exit`` 与 Pine 的 plot 列）。"""
    rows, _meta = series_with_meta(bars, source, **context)
    return rows


def series_with_meta(bars, source, **context):
    """同 :func:`series`，但额外返回绘图/参数/告警等元数据。"""
    compiled = compile_script(source)
    if isinstance(compiled, dict) and compiled.get("engine") == "pine":
        return _pine_rows(bars, source, **context)
    return _legacy_rows(bars, source), {"engine": "v1", "plots": [], "inputs": [], "warnings": []}


def _pine_rows(bars, source, *, symbol="", market="CN", interval="1d", inputs=None):
    from src.modules.strategy.pine import rows_from_result, run_script

    try:
        result = run_script(
            source,
            bars,
            symbol=str(symbol or ""),
            market=str(market or "CN"),
            timeframe=INTERVAL_TIMEFRAME.get(str(interval), "D"),
            inputs=inputs,
        )
    except PineError as error:
        raise ValueError(error.render()) from error
    rows = rows_from_result(result, bars)
    meta = {
        "engine": "pine",
        "title": result.get("title"),
        "kind": result.get("kind"),
        "overlay": result.get("overlay"),
        "plots": [
            {
                "name": plot["name"],
                "overlay": plot["overlay"],
                "style": plot["style"],
                "color": plot["color"],
                "linewidth": plot["linewidth"],
            }
            for plot in result.get("plots", [])
        ],
        "inputs": result.get("inputs", []),
        "warnings": result.get("warnings", []),
        "hlines": result.get("hlines", []),
        "shapes": len(result.get("shapes", [])),
        "stats": result.get("stats") or {},
        "trades": result.get("trades") or [],
        "equity_curve": result.get("equity_curve") or [],
    }
    return rows, meta


def _legacy_rows(bars, source):
    averages, buy_cross = compile_script(source)
    columns = []
    for kind, n in averages:
        values = []
        rolling = 0.0
        for i, bar in enumerate(bars):
            rolling += bar.close
            if i >= n:
                rolling -= bars[i - n].close
            value = None
            if i >= n - 1:
                value = rolling / n if kind == "MA" or i == n - 1 else values[-1] + 2 / (n + 1) * (bar.close - values[-1])
            values.append(value)
        columns.append(values)
    previous = None
    result = []
    for fast, slow in zip(*columns):
        delta = None if fast is None or slow is None else fast - slow
        buy = sell = None
        if previous is not None and delta is not None:
            up, down = previous <= 0 < delta, previous >= 0 > delta
            buy, sell = (up, down) if buy_cross == "CROSSUP" else (down, up)
        result.append(dict(fast=fast, slow=slow, template_entry=buy, template_exit=sell))
        previous = delta
    return result


def chart_bar(bar, row):
    """单根 bar 的返回结构。

    旧 DSL 只回 4 个字段；Pine 会带任意多的 plot 列，所以这里改成
    「行情字段 + 行里出现过的其余键」的白名单式透传（行情字段以 bar 为准）。
    """
    data = {key: getattr(bar, key) for key in ("date", "open", "high", "low", "close", "volume")}
    for key, value in (row or {}).items():
        if key in data or str(key).startswith("__"):
            continue
        data[key] = value
    return data


def apply_paired_markers(rows, buy, sell, avoid):
    """唯一的信号实现：按持仓状态生成配对买卖点（图表与回测共用）。"""
    from src.modules.strategy.rule_engine import evaluate
    buy, sell, avoid = buy or [], sell or [], avoid or []
    holding = False
    for index, row in enumerate(rows):
        entry = bool(buy) and all(evaluate(rows, index, c) is True for c in buy)
        exit_hit = bool(sell) and any(evaluate(rows, index, c) is True for c in sell)
        avoid_hit = bool(avoid) and any(evaluate(rows, index, c) is True for c in avoid)
        if not holding and entry and not avoid_hit:
            row['template_entry'], row['template_exit'] = 1, None
            holding = True
        elif holding and (exit_hit or avoid_hit):
            row['template_exit'], row['template_entry'] = 1, None
            holding = False
        else:
            row['template_entry'] = row['template_exit'] = None
    return rows

def attach_factor_fields(rows, bars):
    """把因子引擎的 tf_* 字段并入行情行。

    ``compute_features(extended=False)`` 出于性能考虑把因子字段留空，
    但条件编辑器里能选到这些字段，所以必须在这里补齐。
    """
    if not rows or not bars:
        return rows
    try:
        from src.modules.strategy.factor_engine import field_rows

        factor_rows = field_rows(bars)
    except Exception:  # noqa: BLE001
        return rows
    for index, row in enumerate(rows):
        if index >= len(factor_rows):
            break
        for key, value in factor_rows[index].items():
            if key.startswith("tf_"):
                row[key] = value
            else:
                row.setdefault(key, value)
    return rows


def strategy_rows(bars, config, conditions, symbol, sides=None):
    from src.modules.strategy.patterns import compute_features
    from src.modules.strategy.factor_engine import field_rows
    from src.modules.strategy.template_runtime import attach

    rows = [compute_features(bars, index, extended=False) for index in range(len(bars))]
    attach_factor_fields(rows, bars)
    # 涨停/连板：与 tick-stock-panel 的 price_limits 完全一致
    #   涨停价 = 四舍五入(前收 × (1+板块涨跌幅))，按整数分计算
    #   板块：.BJ→30%，300/301/688/689→20%，其余→10%（ST 5% 需股票名称，回测无名称则不处理）
    if symbol:
        code = str(symbol)
        if code.endswith(".BJ"):
            limit_pct = 0.30
        elif code.split(".")[0].startswith(("300", "301", "688", "689")):
            limit_pct = 0.20
        else:
            limit_pct = 0.10
        numerator = int(round((1 + limit_pct) * 100))
        locked_flags, streak, counts = [], 0, []
        for index, bar in enumerate(bars):
            prev = float(bars[index - 1].close) if index else 0.0
            hit = False
            if prev > 0:
                cents = int((prev * 100) + 0.5)
                limit_price = ((cents * numerator + 50) // 100) / 100
                hit = float(bar.close) >= limit_price - 1e-6
            streak = streak + 1 if hit else 0
            locked_flags.append(hit)
            counts.append(streak)
        for index, row in enumerate(rows):
            row["limit_up_locked"] = 1 if locked_flags[index] else 0
            row["consecutive_limit_ups"] = counts[index]
            row["limit_up_count_60d"] = sum(locked_flags[max(0, index - 59): index + 1])
    if config.get("template_id") or any("tf_" in str(c) for c in conditions):
        for row, extra in zip(rows, field_rows(bars)):
            row.update({key: value for key, value in extra.items() if key.startswith("tf_")})

    rows = attach(rows, bars, config, symbol)

    # 自定义派生字段（用户/ AI 注册的表达式字段）在此统一求值
    try:
        from src.modules.strategy import custom_fields as _cf
        from src.platform.persistence.database import SessionLocal as _Session

        with _Session() as _db:
            _defs = _cf.load_definitions(_db)
        if _defs:
            _cf.register(_defs)
            _cf.apply(rows, _defs, bars)
    except Exception:  # noqa: BLE001
        pass

    # 条件型策略：先让脚本/模板写出信号，再用持仓状态机覆盖成配对买卖点
    # （没有买入就不会有卖出；持仓中不加仓，与回测口径一致）
    if sides:
        apply_paired_markers(rows, sides.get('buy'), sides.get('sell'), sides.get('avoid'))
    return rows


def describe(source):
    """给前端用的脚本概要（引擎、标题、参数、绘图）。"""
    compiled = compile_script(source)
    if isinstance(compiled, dict) and compiled.get("engine") == "pine":
        return {
            "engine": "pine",
            "title": compiled.get("title"),
            "kind": compiled.get("kind"),
            "warnings": compiled.get("warnings") or [],
        }
    return {"engine": "v1", "title": "四语句脚本", "kind": "strategy", "warnings": []}
