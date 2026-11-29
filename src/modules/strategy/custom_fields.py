"""自定义派生字段。

把"字段"从代码常量变成可注册表达式，用户/AI 都能新增，不必改代码。

定义保存在 AppSettings(key=strategy_custom_fields)，结构：
[
  {"key": "limit_up_price", "label": "最近涨停价", "unit": "元", "group": "自定义",
   "expr": "last_when(limit_up_locked, close)"}
]

表达式运行在"序列"上：变量是字段名（list[float|bool]），支持
shift/roll_mean/roll_max/roll_min/bars_since/last_when/where/abs/min/max/round
以及四则、比较、and/or、三元 if-else。只允许白名单 AST 节点，禁止属性访问与下标以外的操作。
"""

from __future__ import annotations

import ast
import json
import math

SETTINGS_KEY = "strategy_custom_fields"

_BUILTINS = {
    "abs": abs,
    "min": min,
    "max": max,
    "round": round,
    "len": len,
}

_ALLOWED_NODES = (
    ast.Expression, ast.BinOp, ast.UnaryOp, ast.BoolOp, ast.Compare, ast.IfExp,
    ast.Call, ast.Name, ast.Constant, ast.List, ast.Tuple, ast.Subscript,
    ast.Load, ast.And, ast.Or, ast.Not, ast.USub, ast.UAdd,
    ast.Add, ast.Sub, ast.Mult, ast.Div, ast.Mod, ast.Pow,
    ast.Eq, ast.NotEq, ast.Gt, ast.GtE, ast.Lt, ast.LtE,
)


class Series(list):
    """逐元素运算的序列包装：None 参与运算结果为 None。"""

    def _op(self, other, fn):
        others = other if isinstance(other, (list, tuple)) else [other] * len(self)
        out = []
        for index, value in enumerate(self):
            peer = others[index] if index < len(others) else None
            if value is None or peer is None:
                out.append(None)
                continue
            try:
                out.append(fn(value, peer))
            except Exception:  # noqa: BLE001
                out.append(None)
        return Series(out)

    def __add__(self, o): return self._op(o, lambda a, b: a + b)
    def __radd__(self, o): return self._op(o, lambda a, b: b + a)
    def __sub__(self, o): return self._op(o, lambda a, b: a - b)
    def __rsub__(self, o): return self._op(o, lambda a, b: b - a)
    def __mul__(self, o): return self._op(o, lambda a, b: a * b)
    def __rmul__(self, o): return self._op(o, lambda a, b: b * a)
    def __truediv__(self, o): return self._op(o, lambda a, b: a / b if b else None)
    def __rtruediv__(self, o): return self._op(o, lambda a, b: b / a if a else None)
    def __neg__(self): return Series([None if v is None else -v for v in self])
    def __ge__(self, o): return self._op(o, lambda a, b: a >= b)
    def __le__(self, o): return self._op(o, lambda a, b: a <= b)
    def __gt__(self, o): return self._op(o, lambda a, b: a > b)
    def __lt__(self, o): return self._op(o, lambda a, b: a < b)
    def __eq__(self, o): return self._op(o, lambda a, b: a == b)
    def __ne__(self, o): return self._op(o, lambda a, b: a != b)
    def __hash__(self): return id(self)


def _shift(series, n=1):
    n = int(n)
    return [series[i - n] if i - n >= 0 else None for i in range(len(series))]


def _roll(series, n, fn):
    n = max(1, int(n))
    out = []
    for i in range(len(series)):
        window = [v for v in series[max(0, i - n + 1): i + 1] if v is not None]
        out.append(fn(window) if window else None)
    return out


def _roll_mean(series, n):
    return _roll(series, n, lambda w: sum(w) / len(w))


def _roll_max(series, n):
    return _roll(series, n, max)


def _roll_min(series, n):
    return _roll(series, n, min)


def _bars_since(cond):
    """距离最近一次条件成立过了几根（当天成立=0，没有=很大）。"""
    out, last = [], None
    for i, flag in enumerate(cond):
        if flag:
            last = i
        out.append(None if last is None else i - last)
    return out


def _last_when(cond, series):
    """最近一次条件成立时的取值（条件当天成立取当天）。"""
    out, value = [], None
    for i, flag in enumerate(cond):
        if flag and series[i] is not None:
            value = series[i]
        out.append(value)
    return out


def _broadcast(value, n: int) -> list:
    """把标量/短序列补齐到 n，供逐元素函数使用。"""
    if isinstance(value, (list, tuple)):
        items = list(value)
        if not items:
            return [None] * n
        if len(items) < n:
            items = items + [items[-1]] * (n - len(items))
        return items[:n]
    return [value] * n


def _where(cond, a, b):
    cond = _broadcast(cond, len(a) if isinstance(a, (list, tuple)) else len(cond))
    n = max(len(cond) if isinstance(cond, (list, tuple)) else 0,
            len(a) if isinstance(a, (list, tuple)) else 0,
            len(b) if isinstance(b, (list, tuple)) else 0)
    cond, a, b = _broadcast(cond, n), _broadcast(a, n), _broadcast(b, n)
    return [x if c else y for c, x, y in zip(cond, a, b)]


_FUNCS = {
    "shift": _shift,
    "roll_mean": _roll_mean,
    "roll_max": _roll_max,
    "roll_min": _roll_min,
    "bars_since": _bars_since,
    "last_when": _last_when,
    "where": _where,
    "abs": lambda x: [None if v is None else abs(v) for v in x] if isinstance(x, (list, tuple)) else abs(x),
    "min": lambda a, b: [min(x, y) if x is not None and y is not None else None
                          for x, y in zip(_broadcast(a, max(len(a) if isinstance(a, (list, tuple)) else 1,
                                                             len(b) if isinstance(b, (list, tuple)) else 1)),
                                          _broadcast(b, max(len(a) if isinstance(a, (list, tuple)) else 1,
                                                             len(b) if isinstance(b, (list, tuple)) else 1)))],
    "max": lambda a, b: [max(x, y) if x is not None and y is not None else None
                          for x, y in zip(_broadcast(a, max(len(a) if isinstance(a, (list, tuple)) else 1,
                                                             len(b) if isinstance(b, (list, tuple)) else 1)),
                                          _broadcast(b, max(len(a) if isinstance(a, (list, tuple)) else 1,
                                                             len(b) if isinstance(b, (list, tuple)) else 1)))],
}


def normalize_expr(expr: str) -> str:
    """JS 风格字面量 → Python（AI 常写 null/true/false）。"""
    import re as _re

    out = str(expr or "")
    out = _re.sub(r"\bnull\b", "None", out)
    out = _re.sub(r"\btrue\b", "True", out)
    out = _re.sub(r"\bfalse\b", "False", out)
    return out


def validate_expr(expr: str) -> str:
    """校验表达式只使用白名单节点，返回清洗后的源码。"""
    expr = normalize_expr(expr)
    try:
        tree = ast.parse(expr, mode="eval")
    except SyntaxError as exc:
        raise ValueError(f"表达式语法错误：{exc.msg}") from exc
    for node in ast.walk(tree):
        if not isinstance(node, _ALLOWED_NODES):
            raise ValueError(f"表达式包含不允许的语法：{type(node).__name__}")
        if isinstance(node, ast.Call):
            if not isinstance(node.func, ast.Name) or node.func.id not in _FUNCS:
                raise ValueError("表达式只能调用内置函数：" + "、".join(sorted(_FUNCS)))
    return expr


def infer_kind(expr: str, kind: str | None = None) -> str:
    """顶层是比较/逻辑运算的表达式，结果是布尔值。"""
    if kind == "boolean":
        return "boolean"
    try:
        tree = ast.parse(expr, mode="eval")
    except SyntaxError:
        return kind or "number"
    if isinstance(tree.body, (ast.Compare, ast.BoolOp)):
        return "boolean"
    return "number"


def validate_definition(item: dict, existing: list[dict] | None = None) -> dict:
    key = str(item.get("key") or "").strip()
    if not key or not key.replace("_", "").isalnum():
        raise ValueError("字段 key 只能包含字母、数字与下划线")
    if key in {d["key"] for d in (existing or [])}:
        raise ValueError(f"字段 {key} 已存在")
    label = str(item.get("label") or key).strip()
    expr = validate_expr(str(item.get("expr") or "").strip())
    return {
        "key": key,
        "label": label,
        "unit": str(item.get("unit") or ""),
        "group": str(item.get("group") or "自定义"),
        "kind": infer_kind(expr, item.get("kind")),
        "expr": expr,
        "description": str(item.get("description") or ""),
    }


def load_definitions(db) -> list[dict]:
    from src.platform.persistence.models import AppSettings

    row = db.query(AppSettings).filter(AppSettings.key == SETTINGS_KEY).first()
    if not row or not row.value:
        return [dict(d) for d in DEFAULT_DEFINITIONS]
    try:
        data = json.loads(row.value)
        items = [d for d in data if isinstance(d, dict) and d.get("key") and d.get("expr")]
        for item in items:
            item["kind"] = infer_kind(str(item.get("expr") or ""), None if item.get("kind") == "number" else item.get("kind"))
        return items or [dict(d) for d in DEFAULT_DEFINITIONS]
    except json.JSONDecodeError:
        return [dict(d) for d in DEFAULT_DEFINITIONS]


def save_definitions(db, items: list[dict]) -> list[dict]:
    from src.platform.persistence.models import AppSettings

    seen: set[str] = set()
    cleaned: list[dict] = []
    for item in items:
        definition = validate_definition(item, cleaned)
        if definition["key"] in seen:
            raise ValueError(f"字段 {definition['key']} 重复")
        seen.add(definition["key"])
        cleaned.append(definition)
    row = db.query(AppSettings).filter(AppSettings.key == SETTINGS_KEY).first()
    payload = json.dumps(cleaned, ensure_ascii=False)
    if row is None:
        db.add(AppSettings(key=SETTINGS_KEY, value=payload, description="自定义派生字段"))
    else:
        row.value = payload
    db.commit()
    return cleaned


def register(definitions: list[dict] | None = None) -> list[dict]:
    """把自定义字段注册进字段目录（patterns 与 playbooks 两处）。"""
    from src.modules.strategy import patterns, playbooks

    definitions = definitions if definitions is not None else DEFAULT_DEFINITIONS
    existing = {f["key"] for f in patterns.FEATURES}
    for definition in definitions:
        key = definition["key"]
        feature = {
            "key": key,
            "label": definition.get("label") or key,
            "unit": definition.get("unit") or "",
            "group": definition.get("group") or "自定义",
            "kind": definition.get("kind") or "number",
            "custom": True,
            "description": definition.get("description") or definition.get("expr") or "",
        }
        if key not in existing:
            patterns.FEATURES.append(feature)
            existing.add(key)
        patterns.FIELD_MAP[key] = feature
        patterns.VALID_FIELDS.add(key)
        try:
            if key not in {f["key"] for f in playbooks.FEATURES}:
                playbooks.FEATURES.append(feature)
        except Exception:  # noqa: BLE001
            pass
    return definitions


def apply(rows: list[dict], definitions: list[dict] | None = None, bars=None, errors: list | None = None) -> list[dict]:
    """把自定义字段算进 rows（每行一个值）。"""
    if not definitions or not rows:
        return rows
    context: dict[str, list] = {}
    for key in rows[0].keys():
        context[key] = Series([row.get(key) for row in rows])
    # 行情原始列（compute_features 不一定输出 close/open 等）
    if bars is not None:
        for name in ("open", "high", "low", "close", "volume"):
            context.setdefault(name, Series([getattr(bar, name, None) for bar in bars]))
    for definition in definitions:
        key = definition["key"]
        try:
            value = eval(  # noqa: S307 - 已做 AST 白名单校验
                compile(validate_expr(definition["expr"]), "<custom_field>", "eval"),
                {"__builtins__": {}},
                {**context, **_FUNCS, **_BUILTINS},
            )
        except Exception as exc:  # noqa: BLE001
            if errors is not None:
                errors.append({"key": key, "expr": definition.get("expr"), "error": f"{type(exc).__name__}: {exc}"})
            for row in rows:
                row.setdefault(key, None)
            continue
        if not isinstance(value, list):
            value = [value] * len(rows)
        for index, row in enumerate(rows):
            raw = value[index] if index < len(value) else None
            if isinstance(raw, bool):
                row[key] = 1 if raw else 0
            elif isinstance(raw, (int, float)) and math.isfinite(raw):
                row[key] = float(raw)
            else:
                row[key] = None
        context[key] = Series([row.get(key) for row in rows])
    return rows


DEFAULT_DEFINITIONS = [
    {"key": "limit_up_price", "label": "最近涨停价", "unit": "元", "group": "涨停",
     "expr": "last_when(limit_up_locked, close)",
     "description": "最近一次涨停当天的收盘价（可作为涨停价参考）"},
    {"key": "days_since_limit_up", "label": "距最近涨停天数", "unit": "天", "group": "涨停",
     "expr": "bars_since(limit_up_locked)",
     "description": "0=当天涨停，1=昨天涨停"},
    {"key": "pullback_from_limit_pct", "label": "距涨停价回撤", "unit": "%", "group": "涨停",
     "expr": "(limit_up_price - low) / limit_up_price * 100",
     "description": "当日最低价相对最近涨停价的回撤幅度"},
    {"key": "above_limit_price", "label": "站上涨停价", "unit": "", "group": "涨停", "kind": "boolean",
     "expr": "close >= limit_up_price",
     "description": "收盘价是否重新站上最近涨停价"},
]
