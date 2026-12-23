"""选股执行器 + 涨停天梯 + 板块强弱。

三个阶段(顺序固定,不能乱):
1. 粗筛:本地快照表上按行情字段过滤,5500 只缩到几百只;
2. 精算:叠加涨停池(连板数/封单/炸板)与概念索引;
3. 补齐:只对最终结果的前 N 只拉 20 日收盘做迷你图。

所有网络请求都放在阶段 1 之外,所以条件越多、结果越少,反而越快。
"""

from __future__ import annotations

import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor, wait
from datetime import date, timedelta

from src.modules.screener import concepts as concept_index
from src.modules.screener import snapshot as snapshot_mod
from src.modules.screener.constants import FIELD_SCALE, FIELD_KEYS

logger = logging.getLogger(__name__)

_LADDER_CACHE: dict = {"date": "", "ts": 0.0, "items": [], "local": False}
_LADDER_TTL_S = 120.0
_LADDER_LOCK = threading.Lock()

_SPARK_CACHE: dict[tuple[str, str], list[float]] = {}
_SPARK_LOCK = threading.Lock()


# ── 涨停池 ────────────────────────────────────────────────────────────
def _compact(date_str: str) -> str:
    return date_str.replace("-", "")


def _limit_threshold(code: str) -> float:
    """按板块返回涨停阈值(留 0.5 个点容差,避免四舍五入误差)。"""
    if code.startswith(("30", "68")):
        return 0.19
    if code.startswith(("4", "8")) or code.startswith("92"):
        return 0.29
    return 0.09


def _board_limit_pct(code: str) -> float:
    """按代码前缀返回涨跌幅比例（不含 ST，ST 需名称判断）。"""
    c = str(code)
    for prefix in ("sz", "sh", "bj"):
        if c.startswith(prefix):
            c = c[2:]
            break
    c = c.split(".")[0]
    if c.startswith(("300", "301", "688", "689")):
        return 0.20
    if c.startswith(("4", "8", "92")):
        return 0.30
    return 0.10


def _limit_price(prev_close: float, pct: float) -> float:
    """按整数分四舍五入计算涨停价（与交易所口径一致）。"""
    cents = int(float(prev_close) * 100 + 0.5)
    numerator = int(round((1 + float(pct)) * 100))
    return ((cents * numerator + 50) // 100) / 100


def _is_limit_up(code: str, close: float, prev_close: float, name: str = "") -> bool:
    """精确判定是否涨停：收盘价 >= 涨停价（ST 按 5%，其余按板块）。"""
    if not close or not prev_close or float(prev_close) <= 0:
        return False
    # 注：ST 股 5% 板需要可靠的名称来源；本地快照的名称可能滞后，
    # 曾把已摘帽个股按 5% 误判为涨停，因此这里只按板块比例判定。
    return float(close) >= _limit_price(prev_close, _board_limit_pct(code)) - 1e-6


def _local_ladder(trade_date: str, *, days: int = 21) -> list[dict]:
    """用本地 daily_bars 推算当日涨停与连板数(涨停池不可用时的兜底)。

    只能给出:代码、名称、涨跌幅、连板数、涨停统计(近似)。
    封板资金、首封时间、炸板次数这些只有东财涨停池才有,这里留空。
    """
    from sqlalchemy import bindparam, text

    from src.platform.persistence.database import SessionLocal

    end = date.fromisoformat(trade_date)
    since = (end - timedelta(days=max(30, days * 2))).isoformat()
    quotes = snapshot_mod.get_snapshot()
    live = snapshot_mod._MEM.get("trade_date") == trade_date
    # 连板数只需要计算当日涨停股。全市场窗口函数会让 SQLite 扫描多年
    # 的 (symbol, trade_date) 索引；先缩到几十只，再按同一索引回看历史。
    candidates = (
        {q["symbol"] for q in quotes
         if _is_limit_up(q["symbol"], q.get("price"), q.get("prev_close"), q.get("name") or "")}
        if live else _local_limit_up_symbols(trade_date)
    )
    if not candidates:
        return []
    db = SessionLocal()
    try:
        dates = [str(r[0]) for r in db.execute(text(
            "SELECT DISTINCT trade_date FROM daily_bars "
            "WHERE trade_date BETWEEN :since AND :day ORDER BY trade_date"
        ), {"since": since, "day": trade_date})]
        rows = db.execute(
            text(
                "SELECT symbol, trade_date, close, prev_close FROM ("
                "  SELECT symbol, trade_date, close,"
                "         LAG(close) OVER (PARTITION BY symbol ORDER BY trade_date) AS prev_close"
                "  FROM daily_bars WHERE symbol IN :symbols AND trade_date BETWEEN :since AND :day"
                ") WHERE prev_close IS NOT NULL AND prev_close > 0"
            ).bindparams(bindparam("symbols", expanding=True)),
            {"since": since, "day": trade_date, "symbols": sorted(candidates)},
        ).fetchall()
    finally:
        db.close()
    if live:
        rows = [r for r in rows if str(r[1]) != trade_date]
        rows += [(q["symbol"], trade_date, q["price"], q["prev_close"]) for q in quotes
                 if q["symbol"] in candidates]
        dates = sorted(set(dates) | {trade_date})
    if not rows:
        return []

    if trade_date not in dates:
        return []
    day_index = {d: i for i, d in enumerate(dates)}

    try:
        names = {r["symbol"]: r.get("name") or "" for r in quotes}
    except Exception:  # noqa: BLE001
        names = {}
    # 行情快照可能只覆盖部分股票或缺少名称；离线/历史日期不能因此丢掉名称。
    missing_names = [code for code in candidates if not names.get(code)]
    if missing_names:
        try:
            from src.modules.screener.theme_strength import _names_for

            names.update(_names_for(sorted(missing_names)))
        except Exception:  # noqa: BLE001
            logger.warning("[选股] 本地连板推算补充股票名称失败", exc_info=True)

    hit: dict[tuple[str, str], float] = {}
    pct_by_symbol: dict[str, float] = {}
    for symbol, day, close, prev in rows:
        code = str(symbol)
        pct = (float(close) - float(prev)) / float(prev)
        if _is_limit_up(code, float(close), float(prev), names.get(code, "")):
            hit[(code, str(day))] = pct * 100
            if str(day) == trade_date:
                pct_by_symbol[code] = pct * 100
    if not pct_by_symbol:
        return []

    items: list[dict] = []
    for symbol, pct in pct_by_symbol.items():
        streak = 0
        i = day_index[trade_date]
        while i >= 0 and (symbol, dates[i]) in hit:
            streak += 1
            if i > 0:
                previous = date.fromisoformat(dates[i - 1]) + timedelta(days=1)
                while previous.weekday() >= 5:
                    previous += timedelta(days=1)
                if previous.isoformat() != dates[i]:
                    break
            i -= 1
        items.append(
            {
                "symbol": symbol,
                "name": names.get(symbol, ""),
                "change_pct": round(pct, 2),
                # 本地只算得上「连续涨停天数」,涨停统计用同一值近似
                "limit_up_days": streak,
                "stat_days": streak,
                "stat_count": streak,
                "first_seal_time": "",
                "seal_fund": None,
                "break_count": 0,
                "amount": None,
                "turnover_rate": None,
                "industry": "",
                "float_market_cap": None,
            }
        )
    items.sort(key=lambda x: (-x["limit_up_days"], -x["change_pct"]))
    logger.warning(
        f"[选股] 涨停池不可用,已用本地日K推算 {trade_date}: {len(items)} 只涨停"
    )
    return items


def get_zt_pool(date_str: str | None = None) -> list[dict]:
    """当日/指定日涨停池：东财为主，本地日K校验/兜底，结果落本地表。"""
    from src.modules.screener import limit_up_service

    trade_date = date_str or snapshot_mod.latest_trade_date().isoformat()
    now = time.monotonic()
    if (
        _LADDER_CACHE["date"] == trade_date
        and now - _LADDER_CACHE["ts"] <= _LADDER_TTL_S
    ):
        return _LADDER_CACHE["items"]

    with _LADDER_LOCK:
        if (
            _LADDER_CACHE["date"] == trade_date
            and time.monotonic() - _LADDER_CACHE["ts"] <= _LADDER_TTL_S
        ):
            return _LADDER_CACHE["items"]
        payload = limit_up_service.get_pool(trade_date)
        items = payload["items"]
        _LADDER_CACHE.update(
            date=trade_date,
            ts=time.monotonic(),
            items=items,
            local=payload["source"] == "local",
            meta=payload,
        )
        return items


_TECH_CACHE: dict = {"date": "", "ts": 0.0, "map": {}}
_TECH_TTL_S = 60.0
_TECH_LOCK = threading.Lock()


def _technical_map(trade_date: str) -> dict[str, dict]:
    """本地日K算出的技术指标(近20日均线/新高/量能)。

    行情快照只有当天,趋势类条件必须回看日K;这里一次批量算全市场,结果缓存 1 分钟。
    ``ma20_dev`` 单位 %,``high20_gap`` 单位 %(0 = 正好新高),``amount_ratio_5d`` 倍数。
    """
    now = time.monotonic()
    if (
        _TECH_CACHE["date"] == trade_date
        and now - _TECH_CACHE["ts"] <= _TECH_TTL_S
    ):
        return _TECH_CACHE["map"]

    with _TECH_LOCK:
        if (
            _TECH_CACHE["date"] == trade_date
            and time.monotonic() - _TECH_CACHE["ts"] <= _TECH_TTL_S
        ):
            return _TECH_CACHE["map"]

        from sqlalchemy import text

        from src.platform.persistence.database import SessionLocal

        end = date.fromisoformat(trade_date)
        since = (end - timedelta(days=45)).isoformat()
        db = SessionLocal()
        try:
            rows = db.execute(
                text(
                    "SELECT symbol, trade_date, close, high, amount FROM ("
                    "  SELECT symbol, trade_date, close, high, amount,"
                    "         ROW_NUMBER() OVER (PARTITION BY symbol ORDER BY trade_date DESC) AS rn"
                    "  FROM daily_bars WHERE trade_date BETWEEN :since AND :day"
                    ") WHERE rn <= 21"
                ),
                {"since": since, "day": trade_date},
            ).fetchall()
        finally:
            db.close()

        grouped: dict[str, list] = {}
        for symbol, day, close, high, amount in rows:
            grouped.setdefault(str(symbol), []).append((str(day), close, high, amount))

        # 前复权日K:除权日不会制造假跳空;没有的股票退回不复权
        try:
            from src.platform.dataset import qfq as qfq_store

            qfq_map = qfq_store.load_recent(days=26)
        except Exception:  # noqa: BLE001
            qfq_map = {}

        # 快照里的现价/成交额(日K可能还没同步到当天)
        try:
            quotes = {r["symbol"]: r for r in snapshot_mod.get_snapshot()}
        except Exception:  # noqa: BLE001
            quotes = {}

        out: dict[str, dict] = {}
        for symbol, bars in grouped.items():
            bars.sort(key=lambda x: x[0], reverse=True)
            if bars and bars[0][0] == trade_date:
                bars = bars[1:]  # 已同步当天,避免和现价重复
            # 成交额是真实金额,不受复权影响,始终用原始表
            amounts = [float(b[3]) for b in bars[:5] if b[3] is not None]

            qbars = [b for b in (qfq_map.get(symbol) or []) if b["date"] != trade_date]
            if len(qbars) >= 15:
                closes = [float(b["close"]) for b in qbars[-20:] if b["close"] is not None]
                highs = [float(b["high"]) for b in qbars[-20:] if b["high"] is not None]
            else:
                closes = [float(b[1]) for b in bars[:20] if b[1] is not None]
                highs = [float(b[2]) for b in bars[:20] if b[2] is not None]
            quote = quotes.get(symbol) or {}
            price = quote.get("price")
            amount = quote.get("amount")

            ma20_dev = None
            if closes:
                window = closes[:19] if price else closes[:20]
                if price:
                    window = [float(price)] + window
                if len(window) >= 15:
                    ma = sum(window) / len(window)
                    if ma > 0:
                        ma20_dev = round((float(price or closes[0]) - ma) / ma * 100, 2)

            high20_gap = None
            if highs:
                peak = max(highs)
                base = float(price) if price else (closes[0] if closes else None)
                if peak > 0 and base:
                    high20_gap = round((base - peak) / peak * 100, 2)

            amount_ratio = None
            if amounts and amount:
                avg = sum(amounts) / len(amounts)
                if avg > 0:
                    amount_ratio = round(float(amount) / avg, 2)

            out[symbol] = {
                "ma20_dev": ma20_dev,
                "high20_gap": high20_gap,
                "amount_ratio_5d": amount_ratio,
            }

        _TECH_CACHE.update(date=trade_date, ts=time.monotonic(), map=out)
        logger.info(f"[选股] 技术指标计算完成: {len(out)} 只")
        return out


def _ladder_by_symbol(date_str: str) -> dict[str, dict]:
    return {x["symbol"]: x for x in get_zt_pool(date_str) if x.get("symbol")}


def ladder_is_local() -> bool:
    """当前涨停池是否来自本地推算(用于给用户提示数据降级)。"""
    return bool(_LADDER_CACHE.get("local"))


# ── 近 N 日涨停(选"回踩""N天M板"必须的历史窗口)─────────────────────
# 当日涨停池里的 stat_days/stat_count 只对「今天涨停」的股票有值,
# 而"近5日有过涨停、今天回调"的股票不在今日池里 —— 必须回看历史池。
_RECENT_ZT_CACHE: dict = {"date": "", "days": 0, "ts": 0.0, "map": {}, "local_dates": []}
_RECENT_ZT_TTL_S = 60.0
_RECENT_ZT_LOCK = threading.Lock()


def _recent_weekdays(end: date, n: int) -> list[date]:
    out: list[date] = []
    d = end
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d -= timedelta(days=1)
    return out


def _local_limit_up_symbols(day: str) -> set[str]:
    """用本地 daily_bars 推算某日涨停,东财涨停池取不到时兜底。

    阈值按板块:创业板/科创板 19.5%,北交所 29.5%,其余 9.5%;ST 的 5% 涨停会漏,
    但选股规则通常已排除 ST。返回空集表示本地也没有该日数据。
    """
    if snapshot_mod._MEM.get("trade_date") == day and snapshot_mod._MEM.get("rows"):
        return {q["symbol"] for q in snapshot_mod._MEM["rows"]
                if _is_limit_up(q["symbol"], q.get("price"), q.get("prev_close"), q.get("name") or "")}
    from sqlalchemy import text

    from src.platform.persistence.database import SessionLocal

    db = SessionLocal()
    try:
        # 昨收取「该股自己最近的一根」,而不是固定前一天:个别股票当天缺一根
        # (停牌/同步漏抓),用固定日期 join 会把它们直接漏掉。
        rows = db.execute(
            text(
                "SELECT b.symbol, b.close, ("
                "  SELECT p.close FROM daily_bars p "
                "  WHERE p.symbol = b.symbol AND p.trade_date < b.trade_date "
                "  ORDER BY p.trade_date DESC LIMIT 1"
                ") AS prev_close "
                "FROM daily_bars b WHERE b.trade_date = :day AND b.close IS NOT NULL"
            ),
            {"day": day},
        ).fetchall()
    finally:
        db.close()

    out: set[str] = set()
    for symbol, close, prev_close in rows:
        try:
            ratio = float(close) / float(prev_close) - 1.0
        except (TypeError, ValueError, ZeroDivisionError):
            continue
        code = str(symbol)
        # 阈值比名义涨跌幅略放宽:涨停价按昨收四舍五入到分,加上前复权与实时价的差异,
        # 实际算出来常常是 19.9x% / 9.9x%,卡 19.5% 会漏掉临界的那一只。
        if code.startswith(("300", "301", "688", "689")):
            threshold = 0.19
        elif code.startswith(("4", "8")) or code.startswith("92"):
            threshold = 0.29
        else:
            threshold = 0.09
        if ratio >= threshold:
            out.add(code)
    return out


def get_recent_limit_up(trade_date: str, days: int = 5, *, local_only: bool = False) -> dict[str, dict]:
    """近 N 个交易日的涨停统计:{symbol: {count, max_days, last_days_ago}}。

    节假日会返回空池,只影响计数不影响正确性(节假日本来也没有涨停)。
    每个日期一次请求,并发执行,结果缓存 10 分钟。
    """
    now = time.monotonic()
    if (
        _RECENT_ZT_CACHE["date"] == trade_date
        and _RECENT_ZT_CACHE["days"] == days
        and _RECENT_ZT_CACHE.get("local_only", False) == local_only
        and now - _RECENT_ZT_CACHE["ts"] <= _RECENT_ZT_TTL_S
    ):
        return _RECENT_ZT_CACHE["map"]

    with _RECENT_ZT_LOCK:
        if (
            _RECENT_ZT_CACHE["date"] == trade_date
            and _RECENT_ZT_CACHE["days"] == days
            and _RECENT_ZT_CACHE.get("local_only", False) == local_only
            and time.monotonic() - _RECENT_ZT_CACHE["ts"] <= _RECENT_ZT_TTL_S
        ):
            return _RECENT_ZT_CACHE["map"]

        end = date.fromisoformat(trade_date)
        dates = _recent_weekdays(end, max(1, int(days)))

        def _fetch(d: date) -> tuple[date, list]:
            if local_only:
                return d, []
            # 东财偶发 TLS 中断,单日失败重试一次;两次都失败再由本地日K兜底
            for attempt in (1, 2):
                try:
                    from src.platform.marketdata.marketdata_client import get_market_data

                    rows = get_market_data().zt_pool(date=d.strftime("%Y%m%d"), limit=300)
                    if rows:
                        return d, rows
                except Exception as exc:  # noqa: BLE001
                    logger.debug(f"[选股] 历史涨停池 {d} 获取失败({attempt}): {exc}")
                if attempt == 1:
                    time.sleep(0.5)
            return d, []

        local_used: list[str] = []
        day_maps: dict[date, dict[str, int]] = {}
        with ThreadPoolExecutor(max_workers=max(1, len(dates))) as pool:
            for d, rows in pool.map(_fetch, dates):
                remote = {
                    getattr(r, "code", "") or "": int(getattr(r, "limit_up_days", 0) or 0)
                    for r in rows
                    if getattr(r, "code", "")
                }
                if not remote:
                    # 东财涨停池取不到(常见的是 TLS 被中断):用本地日K推算,避免条件全部落空
                    local = _local_limit_up_symbols(d.isoformat())
                    if local:
                        local_used.append(d.isoformat())
                        remote = {s: 0 for s in local}
                day_maps[d] = remote

        result: dict[str, dict] = {}
        for d, remote in day_maps.items():
            ago = (end - d).days
            for sym, zt_days in remote.items():
                bucket = result.setdefault(
                    sym, {"count": 0, "max_days": 0, "last_days_ago": 99}
                )
                bucket["count"] += 1
                bucket["max_days"] = max(bucket["max_days"], zt_days)
                bucket["last_days_ago"] = min(bucket["last_days_ago"], ago)

        # 本地推算拿不到「连板数」,用窗口内的连续天数补一个近似值
        if local_used:
            for sym, bucket in result.items():
                if bucket["max_days"] > 0:
                    continue
                streak = 0
                for d in dates:  # 由近到远
                    if sym not in day_maps.get(d, {}):
                        break
                    streak += 1
                bucket["max_days"] = streak

        _RECENT_ZT_CACHE.update(
            date=trade_date,
            days=days,
            ts=time.monotonic(),
            map=result,
            local_dates=local_used,
            local_only=local_only,
        )
        if local_used:
            logger.warning(
                f"[选股] 涨停池取数失败,已用本地日K推算 {len(local_used)} 天: {', '.join(local_used)}"
            )
        logger.info(
            f"[选股] 近{days}日涨停统计完成: {len(result)} 只 / {len(dates)} 个交易日"
        )
        return result


def get_market_stats(date_str: str | None = None) -> dict:
    """涨停/跌停家数与最高连板,供天梯页顶部使用。"""
    trade_date = date_str or snapshot_mod.latest_trade_date().isoformat()
    zt = get_zt_pool(trade_date)
    dt_count = 0
    dt_source = "eastmoney"
    try:
        from src.platform.marketdata.marketdata_client import get_market_data

        dt_rows = get_market_data().dt_pool(date=_compact(trade_date), limit=200)
        dt_count = len(dt_rows)
    except Exception as exc:  # noqa: BLE001
        logger.debug(f"[选股] 跌停池获取失败: {exc}")
    if dt_count == 0:
        from src.modules.screener import limit_up_service

        local_dt = limit_up_service.local_limit_down_count(trade_date)
        if local_dt:
            dt_count = local_dt
            dt_source = "local"
    max_days = max((x["limit_up_days"] for x in zt), default=0)
    return {
        "trade_date": trade_date,
        "limit_up": len(zt),
        "limit_down": dt_count,
        "limit_down_source": dt_source,
        "max_days": max_days,
    }


# ── 条件求值 ──────────────────────────────────────────────────────────
def _scaled(row: dict, field: str):
    value = row.get(field)
    if value is None:
        return None
    scale = FIELD_SCALE.get(field)
    return value / scale if scale else value


# 「创业板/科创板/主板/北交所」是上市板块,不是概念。用户(或 AI)常把它们写进
# 「所属概念」条件里,这里做一层兼容:整组值都是板块名时,按「上市板块」求值。
_BOARD_NAMES = frozenset({"主板", "创业板", "科创板", "北交所"})

# 概念的「概念/板块/指数」后缀在两家数据源里不一致(东财「光伏概念」/ 通达信「光伏」),
# 比较前统一剥掉,否则用户从另一个入口带过来的名字会一个都匹配不上。
_CONCEPT_SUFFIXES = ("概念", "板块", "指数")


def _norm_concept(name: str) -> str:
    text = str(name or "").strip()
    for suffix in _CONCEPT_SUFFIXES:
        if text.endswith(suffix) and len(text) > len(suffix):
            return text[: -len(suffix)]
    return text


def _concept_warnings(conditions: list[dict], concept_map: dict) -> list[str]:
    """概念条件里的名字如果今日索引里根本没有,给出提示。

    否则用户只能看到「0 只」,分不清是条件太严还是名字写错。
    """
    wanted: list[str] = []
    for cond in conditions:
        if str(cond.get("field") or "") != "concept":
            continue
        value = cond.get("value")
        values = value if isinstance(value, list) else [value]
        wanted.extend(str(v).strip() for v in values if str(v or "").strip())
    if not wanted:
        return []

    raw_names: set[str] = set()
    for cons in concept_map.values():
        for c in cons:
            name = str(c.get("name") or "").strip()
            if name:
                raw_names.add(name)
    known = {_norm_concept(n) for n in raw_names}

    out: list[str] = []
    for word in dict.fromkeys(wanted):
        if word in _BOARD_NAMES:
            continue  # 已按上市板块处理,不再提示「概念不存在」
        key = _norm_concept(word)
        if key in known:
            continue
        near = sorted((n for n in raw_names if key and (key in n or n in key)), key=len)[:2]
        hint = f",最接近的是「{'」「'.join(near)}」" if near else ""
        out.append(
            f"概念「{word}」不在今日板块索引里{hint};请从候选里选,或点「刷新数据」重建索引"
        )
    return out


def _match(row: dict, cond: dict) -> bool:
    field = str(cond.get("field") or "").strip()
    op = str(cond.get("op") or "eq").strip()
    expected = cond.get("value")
    if field not in FIELD_KEYS:
        return False

    if field == "concept":
        names = [_norm_concept(c.get("name", "")) for c in (row.get("concepts") or [])]
        if op in ("in", "not_in"):
            wanted = expected if isinstance(expected, list) else [expected]
            raw = [str(w).strip() for w in wanted if str(w or "").strip()]
            if raw and all(w in _BOARD_NAMES for w in raw):
                # 兼容「所属概念 不属于 创业板」这类写法:按上市板块判断
                hit = (row.get("board") or "") in raw
                return hit if op == "in" else not hit
            keys = {_norm_concept(w) for w in raw}
            hit = any(n in keys for n in names)
            return hit if op == "in" else not hit
        if op == "contains":
            key = _norm_concept(expected)
            return bool(key) and any(key in n for n in names)
        return bool(names)

    actual = _scaled(row, field)
    if actual is None:
        return False

    try:
        if op == "eq":
            return actual == expected
        if op == "ne":
            return actual != expected
        if op == "gt":
            return actual > float(expected)
        if op == "gte":
            return actual >= float(expected)
        if op == "lt":
            return actual < float(expected)
        if op == "lte":
            return actual <= float(expected)
        if op == "between":
            lo, hi = float(expected[0]), float(expected[1])
            return lo <= actual <= hi
        if op in ("in", "not_in"):
            wanted = expected if isinstance(expected, list) else [expected]
            hit = actual in wanted
            return hit if op == "in" else not hit
        if op == "contains":
            return str(expected) in str(actual)
    except (TypeError, ValueError, IndexError):
        return False
    return False


def _apply(rows: list[dict], payload: dict) -> list[dict]:
    conditions = payload.get("conditions") or []
    logic = str(payload.get("logic") or "all").lower()
    exclude = set(payload.get("exclude") or [])

    out = []
    for row in rows:
        if "st" in exclude and row.get("is_st"):
            continue
        if "suspended" in exclude and row.get("is_suspended"):
            continue
        checks = [_match(row, c) for c in conditions if c.get("field")]
        if not checks:
            out.append(row)
        elif (all(checks) if logic == "all" else any(checks)):
            out.append(row)
    return out


def _sort(rows: list[dict], order_by: str) -> list[dict]:
    raw = (order_by or "change_pct desc").strip()
    parts = raw.split()
    field = parts[0] if parts else "change_pct"
    desc = len(parts) < 2 or parts[1].lower() != "asc"

    def key(row):
        value = _scaled(row, field)
        if value is None:
            return float("-inf") if desc else float("inf")
        return value

    return sorted(rows, key=key, reverse=desc)


def _board(symbol: str) -> str:
    """按代码段判断上市板块。AI 的「排除创业板/科创板」需要这个字段。"""
    code = str(symbol or "").strip()
    if code.startswith(("300", "301")):
        return "创业板"
    if code.startswith(("688", "689")):
        return "科创板"
    if code.startswith(("4", "8")) or code.startswith("92"):
        return "北交所"
    if code.startswith(("600", "601", "603", "605", "000", "001", "002", "003")):
        return "主板"
    return "其他"


def _tags(row: dict) -> list[str]:
    tags: list[str] = []
    days = int(row.get("limit_up_days") or 0)
    if days >= 2:
        tags.append(f"{days}连板")
    elif days == 1:
        tags.append("首板")
    stat_days = int(row.get("limit_up_stat_days") or 0)
    stat_count = int(row.get("limit_up_stat_count") or 0)
    if stat_count and (days == 0 or stat_days > days):
        tags.append(f"{stat_days}天{stat_count}板")
    if int(row.get("break_count") or 0) > 0 and days == 0:
        tags.append("炸板")
    if row.get("is_st"):
        tags.append("ST")
    return tags


# ── 迷你走势 ──────────────────────────────────────────────────────────
def _spark_for(symbol: str, trade_date: str) -> list[float]:
    key = (symbol, trade_date)
    with _SPARK_LOCK:
        if key in _SPARK_CACHE:
            return _SPARK_CACHE[key]
    try:
        from src.platform.marketdata.collectors.kline_collector import KlineCollector
        from src.platform.marketdata.models import MarketCode

        bars = KlineCollector(MarketCode.CN).get_klines(symbol, days=20)
        closes = [round(float(b.close), 2) for b in bars if b.close is not None][-20:]
    except Exception:  # noqa: BLE001 — 迷你图失败不影响选股本身
        closes = []
    with _SPARK_LOCK:
        if len(_SPARK_CACHE) >= 6000:
            _SPARK_CACHE.clear()
        _SPARK_CACHE[key] = closes
    return closes


def _attach_spark(rows: list[dict], trade_date: str, limit: int) -> None:
    """优先读本地 daily_bars(0 网络);缺数据的个股再回退逐只 K 线。"""
    targets = rows[: max(0, limit)]
    if not targets:
        return

    local: dict[str, list[float]] = {}
    try:
        from src.platform.dataset.store import recent_closes

        local = recent_closes([r["symbol"] for r in targets], 20)
    except Exception:  # noqa: BLE001 — 本地库不可用时退回网络
        local = {}

    missing = [r for r in targets if len(local.get(r["symbol"], [])) < 2]
    if missing:
        with ThreadPoolExecutor(max_workers=6) as pool:
            results = list(
                pool.map(lambda r: _spark_for(r["symbol"], trade_date), missing)
            )
        for row, closes in zip(missing, results):
            local[row["symbol"]] = closes

    for row in targets:
        row["spark"] = local.get(row["symbol"], [])


# ── 主流程 ────────────────────────────────────────────────────────────
def run_screen(payload: dict) -> dict:
    trade_date = snapshot_mod.latest_trade_date().isoformat()
    rows = snapshot_mod.get_snapshot(force_refresh=bool(payload.get("refresh")))

    data_date = snapshot_mod._MEM.get("trade_date") or trade_date
    concept_index.refresh_index_background(trade_date)
    concept_map = concept_index.get_concept_map(trade_date)
    # 使用共享涨停池：东财为主、本地日K校验/兜底，选股与天梯口径一致。
    from src.modules.screener import limit_up_service

    pool_data = limit_up_service.get_pool(data_date)
    ladder_local = pool_data.get("source") == "local"
    ladder = {x["symbol"]: x for x in (pool_data.get("items") or [])}
    ladder_warnings = list(pool_data.get("warnings") or [])
    # 首屏不展示的历史派生字段按条件/排序计算，避免浏览全部股票时先
    # 为全市场加载数十万根历史K线。未计算的值保持未知，不伪装成零。
    requested = {c.get("field") for c in (payload.get("conditions") or [])}
    sort_parts = str(payload.get("order_by") or "change_pct desc").split()
    requested.add(sort_parts[0] if sort_parts else "change_pct")
    recent_fields = {"limit_up_count_5d", "limit_up_days_5d", "limit_up_last_days_ago"}
    technical_fields = {"ma20_dev", "high20_gap", "amount_ratio_5d"}
    recent_zt = get_recent_limit_up(data_date, 5, local_only=True) if requested & recent_fields else None
    tech = _technical_map(trade_date) if requested & technical_fields else {}
    enriched: list[dict] = []
    for base in rows:
        symbol = base["symbol"]
        zt = ladder.get(symbol) or {}
        recent = (recent_zt or {}).get(symbol) or {}
        cons = concept_map.get(symbol) or []
        row = dict(base)
        row["limit_up_days"] = int(zt.get("limit_up_days") or 0)
        row["limit_up_stat_days"] = int(zt.get("stat_days") or 0)
        row["limit_up_stat_count"] = int(zt.get("stat_count") or 0)
        row["limit_up_count_5d"] = int(recent.get("count") or 0) if recent_zt is not None else None
        row["limit_up_days_5d"] = int(recent.get("max_days") or 0) if recent_zt is not None else None
        row["limit_up_last_days_ago"] = int(recent.get("last_days_ago", 99)) if recent_zt is not None else None
        row["seal_fund"] = zt.get("seal_fund")
        row["break_count"] = int(zt.get("break_count") or 0)
        row["first_seal_time"] = zt.get("first_seal_time") or ""
        row["concepts"] = cons
        row["board"] = _board(symbol)
        row["concept_rank"] = min((c.get("rank") or 9999) for c in cons) if cons else None
        t = tech.get(symbol) or {}
        row["ma20_dev"] = t.get("ma20_dev")
        row["high20_gap"] = t.get("high20_gap")
        row["amount_ratio_5d"] = t.get("amount_ratio_5d")
        enriched.append(row)

    matched = _apply(enriched, payload)
    matched = _sort(matched, payload.get("order_by") or "change_pct desc")

    # limit<=0 表示返回全部;上限 6000 只(全市场约 5600)
    # offset + limit 供服务端分页:首屏只回一页,避免一次传几 MB
    total = len(matched)
    offset = max(0, int(payload.get("offset") or 0))
    raw_limit = int(payload.get("limit") or 0)
    limit = 6000 if raw_limit <= 0 else max(1, min(raw_limit, 6000))

    matched = matched[offset: offset + limit]

    for row in matched:
        row["tags"] = _tags(row)
        row["spark"] = []

    # 迷你走势默认不再随选股返回(前端按页懒加载),避免一次算几千只
    if bool(payload.get("with_spark", False)):
        _attach_spark(matched, trade_date, int(payload.get("spark_limit") or 80))

    warnings: list[str] = []
    local_dates = _RECENT_ZT_CACHE.get("local_dates") or []
    if recent_zt is not None and local_dates:
        warnings.append(
            f"近 5 日涨停次数使用本地日K推算({len(local_dates)} 个交易日)"
        )
    if not ladder:
        warnings.append("今日涨停池为空:涨停相关字段(连板数、封板资金)可能不准确")
    elif ladder_local or ladder_is_local():
        warnings.append(
            "连板数使用本地日K推算(封板资金、首封时间、炸板次数缺失)"
        )
    warnings.extend(ladder_warnings)

    if data_date != trade_date:
        warnings.append(f"当前展示 {data_date} 的本地行情，最新行情在后台更新")
    warnings.extend(_concept_warnings(payload.get("conditions") or [], concept_map))

    return {
        "trade_date": data_date,
        "refreshing": snapshot_mod._REFRESH_STATE["running"],
        "data_source": "local-cache",
        # count/total = 命中的总数;returned = 本次实际返回条数(分页后)
        "count": total,
        "total": total,
        "returned": len(matched),
        "offset": offset,
        "universe": len(rows),
        "items": [_serialize_item(r) for r in matched],
        "as_of": snapshot_mod._MEM.get("updated_at") or "",
        "warnings": warnings,
        # 回显本次真正生效的条件,前端可直接展示,避免"条件看起来是 A、实际按 B 跑"
        "applied": {
            "logic": str(payload.get("logic") or "all").lower(),
            "conditions": payload.get("conditions") or [],
            "exclude": payload.get("exclude") or [],
            "order_by": payload.get("order_by") or "change_pct desc",
            "limit": limit,
        },
    }


def _yi(value):
    return round(value / 1e8, 2) if value is not None else None


def _serialize_item(row: dict) -> dict:
    return {
        "symbol": row.get("symbol"),
        "name": row.get("name"),
        "market": "CN",
        "price": row.get("price"),
        "change_pct": row.get("change_pct"),
        "amplitude": row.get("amplitude"),
        "turnover_rate": row.get("turnover_rate"),
        "volume_ratio": row.get("volume_ratio"),
        "amount": _yi(row.get("amount")),
        "float_mv": _yi(row.get("float_mv")),
        "total_mv": _yi(row.get("total_mv")),
        "main_net_inflow": _yi(row.get("main_net_inflow")),
        "ma20_dev": row.get("ma20_dev"),
        "high20_gap": row.get("high20_gap"),
        "amount_ratio_5d": row.get("amount_ratio_5d"),
        "pe_ttm": row.get("pe_ttm"),
        "pb": row.get("pb"),
        "industry": row.get("industry") or "",
        "board": row.get("board") or "",
        "is_st": bool(row.get("is_st")),
        "limit_up_days": row.get("limit_up_days") or 0,
        "limit_up_stat_days": row.get("limit_up_stat_days") or 0,
        "limit_up_stat_count": row.get("limit_up_stat_count") or 0,
        "limit_up_count_5d": row.get("limit_up_count_5d"),
        "limit_up_days_5d": row.get("limit_up_days_5d"),
        "limit_up_last_days_ago": row.get("limit_up_last_days_ago"),
        "seal_fund": _yi(row.get("seal_fund")),
        "break_count": row.get("break_count") or 0,
        "first_seal_time": row.get("first_seal_time") or "",
        "concepts": [
            {"code": c.get("code"), "name": c.get("name"), "change_pct": c.get("change_pct")}
            for c in (row.get("concepts") or [])[:6]
        ],
        "tags": row.get("tags") or [],
        "spark": row.get("spark") or [],
    }


# ── 连涨天梯 ──────────────────────────────────────────────────────────
def get_ladder_down(date_str: str | None = None) -> dict:
    """跌停天梯：东财跌停池 + 本地日K连续跌停天数。"""
    from src.modules.screener import limit_up_service

    trade_date = date_str or snapshot_mod.latest_trade_date().isoformat()
    return limit_up_service.get_limit_down_ladder(trade_date)


# ── 断板 / 异动提醒 ──────────────────────────────────────────────────
# 监管口径：主板 20%、创业板/科创板 30%、ST 12%、北交所 40%
_ABNORMAL_THRESHOLD = {"main": 20.0, "growth": 30.0, "st": 12.0, "bj": 40.0}

# 对应分类指数（偏离值必须扣这一条，不能用上证综指/深证成指/创业板指代替）
_ABNORMAL_INDEX = {
    "sh_main": "000002",   # 上证A股指数
    "sz_main": "399107",   # 深证A股指数
    "growth": "399102",    # 创业板综合指数
    "star": "000688",      # 科创50
}
# 抓不到分类指数时退到可用的近似序列，并在结果里标记 index_fallback
_ABNORMAL_INDEX_FALLBACK = {
    "000002": ("000001",),
    "399107": ("399001",),
    "399102": ("399006",),
    "000688": ("000001", "399001"),
}


def _bare_code(symbol: str) -> str:
    code = str(symbol)
    for prefix in ("sz", "sh", "bj"):
        if code.startswith(prefix):
            code = code[2:]
            break
    return code.split(".")[0]


def _threshold_of(symbol: str, name: str | None = None) -> float:
    code = _bare_code(symbol)
    if name and "ST" in str(name).upper():
        return _ABNORMAL_THRESHOLD["st"]
    if str(symbol).startswith("bj") or code.startswith(("8", "4", "920")):
        return _ABNORMAL_THRESHOLD["bj"]
    if code.startswith(("300", "301", "688", "689")):
        return _ABNORMAL_THRESHOLD["growth"]
    return _ABNORMAL_THRESHOLD["main"]


def _index_code_of(symbol: str) -> str:
    code = _bare_code(symbol)
    if code.startswith(("300", "301")):
        return _ABNORMAL_INDEX["growth"]
    if code.startswith(("688", "689")):
        return _ABNORMAL_INDEX["star"]
    if str(symbol).startswith("sh") or code.startswith(("6", "9")):
        return _ABNORMAL_INDEX["sh_main"]
    return _ABNORMAL_INDEX["sz_main"]


def _index_series_path():
    from pathlib import Path

    import os

    candidates = []
    data_dir = os.getenv("PANWATCH_DATA_DIR")
    if data_dir:
        candidates.append(Path(data_dir))
    candidates += [Path("/app/data"), Path("data"), Path(__file__).resolve().parents[3] / "data"]
    for base in candidates:
        target = base / "index_closes.json"
        if target.exists():
            return target
    return None


def _load_index_map(code: str) -> dict[str, float]:
    path = _index_series_path()
    if path is None:
        return {}
    try:
        import json

        raw = json.loads(path.read_text(encoding="utf-8"))
        series = raw.get(code) or []
        return {str(day): float(close) for day, close in series}
    except Exception:  # noqa: BLE001
        return {}


def abnormal_metrics(trade_date: str, symbols: list[str]) -> dict[str, dict]:
    """计算「距监管异动」的涨幅空间。

    口径：连续 3 个交易日收盘价涨跌幅偏离值累计达到阈值（主板 20%、创业板/科创板 30%）。
    图标里展示「还需再涨多少」= 阈值 − 已累计偏离。
    """
    from sqlalchemy import bindparam, text

    from src.platform.persistence.database import SessionLocal

    symbols = [str(item) for item in symbols if item]
    if not symbols:
        return {}
    db = SessionLocal()
    try:
        dates = [
            str(row[0])
            for row in db.execute(
                text(
                    "SELECT DISTINCT trade_date FROM daily_bars "
                    "WHERE trade_date <= :day ORDER BY trade_date DESC LIMIT 4"
                ),
                {"day": trade_date},
            )
        ]
        if len(dates) < 4:
            return {}
        first, last = dates[0], dates[3]
        rows = db.execute(
            text(
                "SELECT symbol, trade_date, close FROM daily_bars "
                "WHERE trade_date IN (:a, :b) AND symbol IN :symbols"
            ).bindparams(bindparam("symbols", expanding=True)),
            {"a": first, "b": last, "symbols": symbols},
        ).fetchall()
        name_rows = db.execute(
            text("SELECT symbol, name FROM stocks WHERE symbol IN :symbols").bindparams(
                bindparam("symbols", expanding=True)
            ),
            {"symbols": symbols},
        ).fetchall()
    finally:
        db.close()
    names = {str(symbol): str(name or "") for symbol, name in name_rows}
    closes: dict[str, dict[str, float]] = {}
    for symbol, day, close in rows:
        if close is None:
            continue
        closes.setdefault(str(symbol), {})[str(day)] = float(close)

    cache: dict[str, tuple[dict[str, float], str, bool]] = {}

    def _index_for(code: str) -> tuple[dict[str, float], str, bool]:
        """返回 (序列, 实际使用的指数代码, 是否用了近似代理)。"""
        if code in cache:
            return cache[code]
        series = _load_index_map(code)
        if series.get(last) and series.get(first):
            cache[code] = (series, code, False)
            return cache[code]
        for fallback in _ABNORMAL_INDEX_FALLBACK.get(code, ()):
            alt = _load_index_map(fallback)
            if alt.get(last) and alt.get(first):
                cache[code] = (alt, fallback, True)
                return cache[code]
        cache[code] = ({}, "", False)
        return cache[code]

    result: dict[str, dict] = {}
    for symbol in symbols:
        prices = closes.get(symbol) or {}
        start, end = prices.get(last), prices.get(first)
        if not start or not end:
            continue
        index_map, index_code, fallback = _index_for(_index_code_of(symbol))
        index_start, index_end = index_map.get(last), index_map.get(first)
        stock_pct = (end / start - 1) * 100
        index_pct = ((index_end / index_start - 1) * 100) if index_start and index_end else 0.0
        deviation = stock_pct - index_pct
        threshold = _threshold_of(symbol, names.get(symbol))
        room = threshold - deviation
        result[symbol] = {
            "abnormal_threshold": round(threshold, 1),
            "abnormal_deviation": round(deviation, 2),
            "abnormal_room": round(max(0.0, room), 2),
            "abnormal_hit": deviation >= threshold,
            "index_code": index_code,
            "index_fallback": fallback,
            "index_available": bool(index_start and index_end),
        }
    return result


def _previous_trade_date(trade_date: str) -> str | None:
    from sqlalchemy import text

    from src.platform.persistence.database import SessionLocal

    db = SessionLocal()
    try:
        row = db.execute(
            text("SELECT MAX(trade_date) FROM daily_bars WHERE trade_date < :day"),
            {"day": trade_date},
        ).fetchone()
        return str(row[0]) if row and row[0] else None
    finally:
        db.close()


def broken_items(trade_date: str, today_symbols: set[str]) -> list[dict]:
    """昨日涨停、今日未涨停的股票：板位记为「昨日连板数 + 1」，标记为断板失败。"""
    prev_day = _previous_trade_date(trade_date)
    if not prev_day:
        return []
    try:
        rows = _local_ladder(prev_day)
    except Exception:  # noqa: BLE001
        return []
    if not rows:
        return []
    candidates = [row for row in rows if str(row.get("symbol") or "") not in today_symbols]
    rooms: dict[str, float] = {}
    if candidates:
        try:
            # 用昨日数据判断「今日断板是否由监管异动引发」
            rooms = {
                symbol: float(info.get("abnormal_room") or 0.0)
                for symbol, info in (
                    abnormal_metrics(prev_day, [str(row.get("symbol")) for row in candidates]) or {}
                ).items()
            }
        except Exception:  # noqa: BLE001
            rooms = {}
    items = []
    for row in candidates:
        symbol = str(row.get("symbol") or "")
        if not symbol:
            continue
        room = rooms.get(symbol)
        items.append(
            {
                **row,
                "limit_up_days": int(row.get("limit_up_days") or 1) + 1,
                "broken": True,
                "broken_from": int(row.get("limit_up_days") or 1),
                "broken_reason": "abnormal" if room is not None and room <= 5.0 else "emotion",
                "broken_room": room,
                "first_seal_time": "",
            }
        )
    return items


def prev_ladder_rows(trade_date: str) -> list[dict]:
    """上一交易日的连板梯队（用于晋级率与断板）。"""
    prev_day = _previous_trade_date(trade_date)
    if not prev_day:
        return []
    try:
        return _local_ladder(prev_day)
    except Exception:  # noqa: BLE001
        return []


def get_ladder(date_str: str | None = None, concept: str | None = None) -> dict:
    from src.modules.screener import limit_up_service

    trade_date = date_str or snapshot_mod.latest_trade_date().isoformat()
    pool_meta = limit_up_service.get_pool(trade_date)
    stats = get_market_stats(trade_date)
    pool = pool_meta["items"]
    # Keep the header count in sync with the reconciled pool even when the
    # in-process ladder cache predates a refresh.
    stats["limit_up"] = pool_meta["counts"]["merged"]
    stats["max_days"] = max((int(x.get("limit_up_days") or 0) for x in pool), default=0)
    # 板块筛选依赖概念索引:当天还没构建时在这里补一次(异步,构建中则先返回空)
    if (concept or "").strip():
        concept_index.ensure_concept_index(trade_date)
    concept_map = concept_index.get_concept_map(trade_date)

    def concept_names(symbol: str) -> list[str]:
        return [c.get("name") or "" for c in (concept_map.get(symbol) or [])]

    def ordered_concepts(symbol: str) -> list[str]:
        """按「主题优先、风格靠后」排好序的概念名（最多 3 个）。"""
        return [c["name"] for c in concept_index.theme_first(concept_map.get(symbol) or [])[:3]]

    def concept_of(item: dict) -> str:
        names = ordered_concepts(item["symbol"])
        if names:
            return names[0]
        return item.get("industry") or ""

    # 板块筛选:按概念成分归属过滤涨停池,天梯分组保持不变,空分组不返回
    wanted = (concept or "").strip()
    topic_member_set: set[str] = set()
    if wanted:
        # 先看是不是合成题材：是则按题材成员过滤
        try:
            from src.modules.screener import topics as topic_mod

            members = topic_mod.topic_symbols(trade_date, wanted)
        except Exception:  # noqa: BLE001
            members = set()
        if members:
            pool = [x for x in pool if x["symbol"] in members]
            topic_member_set = set(members)
            wanted = ""  # 题材过滤后不再按概念名匹配
    if wanted:
        exact = [x for x in pool if wanted in concept_names(x["symbol"])]
        pool = exact or [
            x
            for x in pool
            if any(
                wanted in name or name in wanted
                for name in concept_names(x["symbol"])
                if name
            )
        ]

    buckets: dict[int, list[dict]] = {}
    for item in pool:
        days = int(item.get("limit_up_days") or 0)
        buckets.setdefault(days, []).append(item)

    # 连板概率打分（游资 9 因子），只对今日涨停的池内股票
    try:
        from src.modules.screener import limitup_score

        _score_map = limitup_score.score_pool(trade_date, pool)
        stats["scored"] = len(_score_map)
    except Exception:  # noqa: BLE001
        _score_map = {}
        stats["scored"] = 0

    # 当日竞价快照（9:25 后才有）
    try:
        from src.modules.screener import auction

        _auction_map = auction.snapshot_map(trade_date)
        stats["auction_count"] = len(_auction_map)
    except Exception:  # noqa: BLE001
        _auction_map = {}

    # 断板：昨日涨停、今日未涨停 → 记在「昨日板数+1」并标记 failed
    today_symbols = {str(item.get("symbol")) for item in pool if item.get("symbol")}
    broken = broken_items(trade_date, today_symbols)
    if topic_member_set:
        broken = [row for row in broken if str(row.get("symbol")) in topic_member_set]
    elif wanted:
        broken = [row for row in broken if wanted in concept_names(row["symbol"])]
    for item in broken:
        buckets.setdefault(int(item.get("limit_up_days") or 0), []).append(item)
    stats["broken_count"] = len(broken)

    # 板位晋级率：今日 N 板家数 / 昨日 N-1 板家数
    prev_rows = prev_ladder_rows(trade_date)
    prev_levels: dict[int, int] = {}
    for row in prev_rows:
        level = int(row.get("limit_up_days") or 1)
        prev_levels[level] = prev_levels.get(level, 0) + 1
    today_levels: dict[int, int] = {}
    for item in pool:
        level = int(item.get("limit_up_days") or 0)
        if level > 0:
            today_levels[level] = today_levels.get(level, 0) + 1
    promotion: dict[int, float] = {}
    for level, count in today_levels.items():
        base = prev_levels.get(level - 1, 0)
        if base:
            promotion[level] = round(count / base * 100, 1)

    # 距监管异动的涨幅空间（主板 20%、创业板/科创板 30%，近 3 日累计偏离）
    abnormal = abnormal_metrics(trade_date, [str(item.get("symbol")) for item in pool + broken if item.get("symbol")])

    # 筛选后「打开高度」按当前可见的最高板算,避免空分组占位
    max_days = (max(buckets) if wanted and buckets else (stats.get("max_days") or 0))
    groups = []
    for days in sorted(buckets, reverse=True):
        label = "打开高度" if days == max_days and days >= 3 else (f"{days} 板" if days > 1 else "首板")
        items = sorted(
            buckets[days],
            key=lambda x: (x.get("first_seal_time") or "99:99"),
        )
        groups.append(
            {
                "level": label,
                "days": days,
            "promotion": promotion.get(days),
                "items": [
                    {
                        "symbol": x["symbol"],
                        "name": x["name"],
                        "time": x.get("first_seal_time") or "",
                        "concept": concept_of(x),
                        "concepts": ordered_concepts(x["symbol"]),
                        "industry": x.get("industry") or "",
                        "stat": (
                            f"{x['stat_days']}天{x['stat_count']}板"
                            if x.get("stat_days") and x.get("stat_count")
                            else ""
                        ),
                        "seal_fund": _yi(x.get("seal_fund")),
                        "break_count": x.get("break_count") or 0,
                        "source": x.get("source") or "eastmoney",
                    "broken": bool(x.get("broken")),
                    "broken_from": int(x.get("broken_from") or 0),
                    "broken_reason": x.get("broken_reason") or "",
                    "broken_room": x.get("broken_room"),
                    "score": (lambda entry: limitup_score.normalize_score(entry) if entry else None)(_score_map.get(str(x["symbol"]))),
                    "score_factors": (_score_map.get(str(x["symbol"])) or {}).get("factors") or [],
                    "auction_pct": _auction_map.get(str(x["symbol"]), {}).get("pct") if _auction_map else None,
                    "abnormal_threshold": (abnormal.get(str(x["symbol"])) or {}).get("abnormal_threshold"),
                    "abnormal_deviation": (abnormal.get(str(x["symbol"])) or {}).get("abnormal_deviation"),
                    "abnormal_room": (abnormal.get(str(x["symbol"])) or {}).get("abnormal_room"),
                    "abnormal_hit": (abnormal.get(str(x["symbol"])) or {}).get("abnormal_hit"),
                        "fields_complete": bool(x.get("fields_complete")),
                        "confirmed_local": bool(x.get("confirmed_local")),
                        "conflict": bool(x.get("conflict")),
                    }
                    for x in items
                ],
            }
        )

    return {
        "trade_date": trade_date,
        "side": "up",
        "stats": stats,
        "groups": groups,
        "filter": {
            "concept": wanted or None,
            "count": sum(len(g["items"]) for g in groups),
            "max_days": max((g["days"] for g in groups), default=0),
        },
        "concept_index_ready": concept_index.concept_index_status(trade_date)["rows"] > 0,
        "source": pool_meta["source"],
        "quality": pool_meta["quality"],
        "counts": pool_meta["counts"],
        "warnings": pool_meta["warnings"],
    }


# ── 板块强弱 ──────────────────────────────────────────────────────────
def _concept_zt_stats(trade_date: str, zt_codes: set[str]) -> dict[str, dict]:
    """按概念统计:成分股数 / 涨停家数 / 最高连板。一次查询聚合。"""
    from src.platform.persistence.database import SessionLocal
    from src.platform.persistence.models import ScreenerConceptMember

    db = SessionLocal()
    try:
        rows = (
            db.query(ScreenerConceptMember.concept_code, ScreenerConceptMember.symbol)
            .filter(ScreenerConceptMember.trade_date == trade_date)
            .all()
        )
    finally:
        db.close()

    ladder = _ladder_by_symbol(trade_date)
    out: dict[str, dict] = {}
    for code, symbol in rows:
        bucket = out.setdefault(
            code, {"count": 0, "max_days": 0, "members": 0}
        )
        bucket["members"] += 1
        if symbol not in zt_codes:
            continue
        bucket["count"] += 1
        bucket["max_days"] = max(
            bucket["max_days"], int((ladder.get(symbol) or {}).get("limit_up_days") or 0)
        )
    return out


def _tdx_zt_stats(trade_date: str, zt_codes: set[str]) -> dict[str, dict]:
    """通达信兜底时的板块统计:直接按板块文件算,不依赖当天索引。"""
    from src.modules.screener import tdx_blocks

    groups = tdx_blocks.fetch_groups()
    ladder = _ladder_by_symbol(trade_date)
    out: dict[str, dict] = {}
    for kind in ("theme", "style", "index"):
        for name, codes in (groups.get(kind) or {}).items():
            bucket = out.setdefault(
                f"tdx:{name}", {"count": 0, "max_days": 0, "members": len(codes)}
            )
            for symbol in codes:
                if symbol not in zt_codes:
                    continue
                bucket["count"] += 1
                bucket["max_days"] = max(
                    bucket["max_days"],
                    int((ladder.get(symbol) or {}).get("limit_up_days") or 0),
                )
    return out


def _symbols_avg_change(trade_date: str, symbols: set[str]) -> float | None:
    """一组股票当日平均涨跌幅（用不复权收盘价）。"""
    symbols = {str(item) for item in symbols if item}
    if not symbols:
        return None
    from sqlalchemy import bindparam, text

    from src.platform.persistence.database import SessionLocal

    db = SessionLocal()
    try:
        prev_row = db.execute(
            text("SELECT MAX(trade_date) FROM daily_bars WHERE trade_date < :d"),
            {"d": trade_date},
        ).fetchone()
        prev_day = str(prev_row[0]) if prev_row and prev_row[0] else None
        if not prev_day:
            return None
        rows = db.execute(
            text(
                "SELECT symbol, trade_date, close FROM daily_bars "
                "WHERE trade_date IN (:a, :b) AND symbol IN :symbols"
            ).bindparams(bindparam("symbols", expanding=True)),
            {"a": trade_date, "b": prev_day, "symbols": list(symbols)},
        ).fetchall()
    finally:
        db.close()
    closes: dict[str, dict[str, float]] = {}
    for symbol, day, close in rows:
        if close is None:
            continue
        closes.setdefault(str(symbol), {})[str(day)] = float(close)
    changes = []
    for values in closes.values():
        start, end = values.get(prev_day), values.get(trade_date)
        if start and end and start > 0:
            changes.append((end / start - 1) * 100)
    if not changes:
        return None
    return round(sum(changes) / len(changes), 2)


def get_boards(date_str: str | None = None, limit: int = 30, include_style: bool = False, sort: str = "score", q: str | None = None, include_topics: bool = True) -> dict:
    trade_date = date_str or snapshot_mod.latest_trade_date().isoformat()
    concept_index.ensure_concept_index(trade_date)
    boards = concept_index.fetch_concept_boards()
    show_all_kinds = bool(include_style)
    if boards and not show_all_kinds:
        try:
            from src.modules.screener import board_prefs

            show_all_kinds = board_prefs.get_prefs().get("mode") == "all"
        except Exception:  # noqa: BLE001
            show_all_kinds = False
    if boards and not show_all_kinds:
        # 默认只留主题类:新高/破净/红利/昨日连板这些是选股条件,不是板块
        boards = [
            b for b in boards
            if (b.get("kind") or concept_index.classify_board(b.get("name") or ""))
            == "theme"
        ]
    if not boards:
        return {"trade_date": trade_date, "items": [], "error": "概念板块数据源不可用"}

    zt_codes = {x["symbol"] for x in get_zt_pool(trade_date)}
    if concept_index.board_source() == "tdx":
        # 通达信源的板块代码是 tdx:<名称>,和东财索引对不上,现算
        zt_stats = _tdx_zt_stats(trade_date, zt_codes)
    else:
        zt_stats = _concept_zt_stats(trade_date, zt_codes)

    items = []
    for b in boards:
        stat = zt_stats.get(b["code"]) or {}
        raw_inflow = b.get("main_net_inflow")
        inflow_yi = (raw_inflow or 0.0) / 1e8
        change_pct = b.get("change_pct") or 0.0
        score = (
            0.35 * min(1.0, stat.get("count", 0) / 15)
            + 0.20 * min(1.0, stat.get("max_days", 0) / 5)
            + 0.25 * min(1.0, max(0.0, inflow_yi) / 50)
            + 0.20 * min(1.0, max(0.0, change_pct) / 5)
        )
        items.append(
            {
                "code": b["code"],
                "name": b["name"],
                "kind": "concept",
                "change_pct": change_pct,
                # 通达信兜底时没有资金流数据,给 None 而不是 0,避免误读
                "main_net_inflow": (
                    round(inflow_yi, 2) if raw_inflow is not None else None
                ),
                "limit_up_count": stat.get("count", 0),
                "max_days": stat.get("max_days", 0),
                "members": stat.get("members", 0),
                "leader_name": "",
                "leader_code": "",
                "leader_change_pct": None,
                "score": round(score * 100, 1),
            }
        )

    if include_topics:
        try:
            from src.modules.screener import topics as topic_mod

            ladder = _ladder_by_symbol(trade_date)
            for name, stat in topic_mod.build_topic_stats(trade_date, zt_codes, ladder).items():
                count = int(stat.get("count") or 0)
                max_days = int(stat.get("max_days") or 0)
                if count <= 0:
                    continue
                # 题材没有资金流口径，权重改由涨停家数与高度承担
                score = 0.5 * min(1.0, count / 15) + 0.3 * min(1.0, max_days / 5) + 0.2 * min(1.0, count / 40)
                members = stat.get("symbols") or set()
                items.append(
                    {
                        "code": f"topic:{name}",
                        "name": name,
                        "kind": "topic",
                        "change_pct": _symbols_avg_change(trade_date, set(members)),
                        "main_net_inflow": None,
                        "limit_up_count": count,
                        "max_days": max_days,
                        "members": int(stat.get("members") or 0),
                        "leader_name": "",
                        "leader_code": "",
                        "leader_change_pct": None,
                        "concepts": stat.get("concepts") or [],
                        "score": round(score * 100, 1),
                    }
                )
        except Exception:  # noqa: BLE001
            pass

    keyword = (q or "").strip()
    if keyword:
        items = [item for item in items if keyword in str(item.get("name") or "")]
    if (sort or "score") == "limit_up":
        items.sort(key=lambda x: (x.get("limit_up_count") or 0, x.get("score") or 0), reverse=True)
    else:
        items.sort(key=lambda x: (x.get("score") or 0, x.get("limit_up_count") or 0), reverse=True)
    # 天梯板块显示配置：隐藏指定板块、置顶关注板块（不改分值，只改展示顺序）
    try:
        from src.modules.screener import board_prefs

        prefs = board_prefs.get_prefs()
        if not include_style and prefs.get("mode") == "all":
            pass  # 已在上面按 mode 放行
        items = board_prefs.apply_prefs(items, prefs)
    except Exception:  # noqa: BLE001
        pass
    return {
        "trade_date": trade_date,
        "sort": sort or "score",
        "items": items[: max(1, min(int(limit), 200))],
        "total": len(items),
    }
