"""宽基 ETF 申购净流入估算（T+1）。

口径：沪深交易所披露的 ETF 份额变动 × 当日收盘价（场内 ETF 收盘价与单位净值
接近，作为估算代理）。份额来自上交所 ``query.sse.com.cn`` 与深交所每日基金
规模接口，收盘价来自腾讯日线，ETF 全称来自天天基金基金代码表；仅聚合宽基
指数 ETF（沪深300/上证50/中证500/
中证1000/创业板/科创50/中证A500 等），剔除行业、主题、策略、跨境、债券、
商品等非宽基品种。交易所份额通常次日早间披露，因此页面标注 T+1，并在每日
08:45 后台刷新缓存；首次无缓存时由首页请求触发后台刷新，不让首页被长任务阻塞。
"""

from __future__ import annotations

import io
import json
import logging
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

logger = logging.getLogger(__name__)
TZ = ZoneInfo("Asia/Shanghai")

SETTING_KEY = "market_etf_flow_cache"
JOB_ID = "market_etf_flow_refresh"
CACHE_MAX_AGE_SECONDS = 36 * 3600
LOOKBACK_DAYS = 140
MAX_SERIES_POINTS = 60
NOTE = "按沪深交易所 ETF 份额变动 × 当日收盘价估算，T+1 更新；仅含宽基指数 ETF（剔除行业、主题、策略、跨境、债券、商品等）。"

_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0 Safari/537.36"
)
_SSE_URL = "https://query.sse.com.cn/commonQuery.do"
_SZSE_URL = "https://www.szse.cn/api/report/ShowReport"
_TENCENT_KLINE_URL = "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get"
_NAV_URL = "https://api.fund.eastmoney.com/f10/lsjz"
_FUNDCODES_URL = "https://fund.eastmoney.com/js/fundcode_search.js"

_BROAD_INCLUDE = re.compile(
    r"沪深300|上证50|中证500|中证1000|中证2000|中证A500|A500|中证A50|中证A100|中证A800|"
    r"创业板|科创50|科创板50|科创100|科创板100|深证100|上证180|中证100|中证800|"
    r"北证50|深证50|上证综指|上证指数|国证2000|中证流通|深证成指|中证200"
)
_BROAD_EXCLUDE = re.compile(
    r"价值|成长|增强|红利|低波|ESG|碳中和|央企|国企|改革|消费|医药|医疗|生物|金融|银行|证券|保险|"
    r"科技|芯片|半导体|人工智能|AI|机器人|新能源|光伏|军工|国防|有色|煤炭|钢铁|化工|地产|基建|"
    r"电力|农业|农牧渔|食品|旅游|传媒|游戏|云|大数据|5G|通信|电子|汽车|机械|建材|交运|物流|"
    r"黄金|商品|债|货币|跨境|港股|恒生|中概|纳指|标普|日经|德国|法国|沙特|东南亚|新兴|亚太|"
    r"海外|QDII|创新药|动漫|影视|养殖|畜牧|白酒|家电|家用电器|环保|公用|建筑|石油|天然气|"
    r"稀土|锂电|电池|储能|风电|电网|航天|航空|船舶|港口|铁路|水利|软|计算机|信息|互联网|网|"
    r"数字|智能|卫星|低空|量子|信创|数据|算力|教育|养老|自由现金流|现金流|质量|动量|基本面|"
    r"防御|周期|资源|高股息|股息|MSCI|富时|港股通|现金|全指现",
    re.IGNORECASE,
)

_MEM_LOCK = threading.Lock()
_REFRESH_LOCK = threading.Lock()
_MEM_CACHE: dict[str, Any] | None = None
_REFRESHING = False
_LAST_ATTEMPT_TS = 0.0


def is_broad_etf(name: str) -> bool:
    name = str(name or "")
    return bool(name) and bool(_BROAD_INCLUDE.search(name)) and not bool(_BROAD_EXCLUDE.search(name))


def _session() -> Any:
    import requests

    session = requests.Session()
    session.headers.update({"User-Agent": _UA})
    return session


def _get_with_retry(session, url: str, *, params: dict | None = None, headers: dict | None = None, timeout: float = 20.0, attempts: int = 3):
    last: Exception | None = None
    for attempt in range(max(1, attempts)):
        try:
            response = session.get(url, params=params, headers=headers, timeout=timeout)
            response.raise_for_status()
            return response
        except Exception as exc:  # noqa: BLE001
            last = exc
            if attempt + 1 < max(1, attempts):
                time.sleep(0.35 * (attempt + 1))
    if last is not None:
        raise last
    raise RuntimeError("request failed")


def _fetch_fund_names(session) -> dict[str, str]:
    response = _get_with_retry(
        session,
        _FUNDCODES_URL,
        headers={"Referer": "https://fund.eastmoney.com/"},
        timeout=30,
    )
    text = response.text.strip()
    start, end = text.find("["), text.rfind("]")
    if start < 0 or end <= start:
        return {}
    rows = json.loads(text[start : end + 1])
    names: dict[str, str] = {}
    for row in rows or []:
        if isinstance(row, list) and len(row) >= 3:
            code = str(row[0] or "").strip().zfill(6)
            name = str(row[2] or "").strip()
            if code and name:
                names[code] = name
    return names


def _parse_szse_xlsx(content: bytes) -> dict[str, dict[str, float]]:
    import pandas as pd

    frame = pd.read_excel(io.BytesIO(content), dtype=str)
    columns = [str(column).strip() for column in frame.columns]
    if "日期" not in columns or "基金代码" not in columns:
        return {}
    date_col = columns.index("日期")
    code_col = columns.index("基金代码")
    share_col = next(
        (i for i, value in enumerate(columns) if "规模" in value or "份额" in value),
        -1,
    )
    if share_col < 0:
        return {}
    by_date: dict[str, dict[str, float]] = {}
    for values in frame.itertuples(index=False, name=None):
        if len(values) <= max(date_col, code_col, share_col):
            continue
        day = str(values[date_col] or "").strip()[:10]
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day):
            continue
        code = str(values[code_col] or "").strip().split(".")[0].zfill(6)
        if not re.fullmatch(r"\d{6}", code):
            continue
        try:
            shares = float(str(values[share_col]).replace(",", ""))
        except (TypeError, ValueError):
            continue
        if shares <= 0:
            continue
        by_date.setdefault(day, {})[code] = shares
    return by_date


def _fetch_szse_shares(session, start: date, end: date) -> dict[str, dict[str, float]]:
    response = _get_with_retry(
        session,
        _SZSE_URL,
        params={
            "SHOWTYPE": "xlsx",
            "CATALOGID": "scsj_fund_jjgm",
            "TABKEY": "tab1",
            "txtStart": start.isoformat(),
            "txtEnd": end.isoformat(),
            "jjlb": "ETF",
            "random": "0.314159",
        },
        headers={"Referer": "https://www.szse.cn/market/fund/volume/etf/index.html"},
        timeout=30,
        attempts=2,
    )
    return _parse_szse_xlsx(response.content)


def _fetch_sse_day(session, day: str) -> dict[str, float]:
    response = _get_with_retry(
        session,
        _SSE_URL,
        params={
            "isPagination": "true",
            "pageHelp.pageSize": "10000",
            "pageHelp.pageNo": "1",
            "pageHelp.beginPage": "1",
            "pageHelp.cacheSize": "1",
            "pageHelp.endPage": "1",
            "sqlId": "COMMON_SSE_ZQPZ_ETFZL_XXPL_ETFGM_SEARCH_L",
            "STAT_DATE": day.replace("-", ""),
        },
        headers={"Referer": "https://www.sse.com.cn/"},
        timeout=20,
        attempts=2,
    )
    rows = (response.json() or {}).get("result") or []
    out: dict[str, float] = {}
    for row in rows:
        guard = str(row.get("SEC_CODE") or "").strip()
        if not re.fullmatch(r"\d{6}", guard):
            continue
        try:
            shares = float(row.get("TOT_VOL") or 0) * 10000
        except (TypeError, ValueError):
            continue
        if shares > 0:
            out[guard] = shares
    return out


def _fetch_price(session, code: str, count: int = 100) -> dict[str, float]:
    """Tencent daily qfq close series for one ETF (fast, one request per code)."""
    prefix = "sh" if code.startswith(("5", "6", "9")) else "sz"
    symbol = f"{prefix}{code}"
    out: dict[str, float] = {}
    try:
        response = _get_with_retry(
            session,
            _TENCENT_KLINE_URL,
            params={"param": f"{symbol},day,,,{max(20, count)},qfq"},
            headers={"Referer": "https://gu.qq.com/"},
            timeout=15,
            attempts=2,
        )
        data = ((response.json() or {}).get("data") or {}).get(symbol) or {}
        rows = data.get("qfqday") or data.get("day") or []
        for row in rows:
            if not isinstance(row, list) or len(row) < 3:
                continue
            day = str(row[0] or "")[:10]
            try:
                close = float(row[2])
            except (TypeError, ValueError):
                continue
            if re.fullmatch(r"\d{4}-\d{2}-\d{2}", day) and close > 0:
                out[day] = close
    except Exception:  # noqa: BLE001 — Tencent Kline may be blocked; fall back to NAV pages
        out = {}
    if out:
        return out
    # Local/restricted networks sometimes reset the Tencent Kline host. The
    # Eastmoney fund NAV endpoint returns 20 records per page; 5 pages cover
    # the 60-trading-day window and keep this fallback self-contained.
    for page in range(1, 6):
        try:
            response = _get_with_retry(
                session,
                _NAV_URL,
                params={"fundCode": code, "pageIndex": page, "pageSize": 20},
                headers={"Referer": "https://fundf10.eastmoney.com/"},
                timeout=15,
                attempts=2,
            )
            items = (response.json().get("Data") or {}).get("LSJZList") or []
        except Exception:  # noqa: BLE001
            break
        if not items:
            break
        for item in items:
            day = str(item.get("FSRQ") or "")[:10]
            try:
                nav = float(item.get("DWJZ") or 0)
            except (TypeError, ValueError):
                continue
            if re.fullmatch(r"\d{4}-\d{2}-\d{2}", day) and nav > 0:
                out[day] = nav
        if len(items) < 20:
            break
    return out


def build_series(
    dates: list[str],
    shares: dict[str, dict[str, float]],
    prices: dict[str, dict[str, float]],
    broad_codes: list[str],
    *,
    max_points: int = MAX_SERIES_POINTS,
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """Pure calculation: (shares[d] - shares[prev]) * nav[d] for each day."""
    series: list[dict[str, Any]] = []
    used_min = 10**9
    used_max = 0
    for index in range(1, len(dates)):
        day, prev = dates[index], dates[index - 1]
        total = 0.0
        used = 0
        for code in broad_codes:
            current = shares.get(code, {}).get(day)
            before = shares.get(code, {}).get(prev)
            price = prices.get(code, {}).get(day)
            if current is None or before is None or price is None:
                continue
            total += (current - before) * price
            used += 1
        if used == 0:
            continue
        used_min = min(used_min, used)
        used_max = max(used_max, used)
        series.append({"date": day, "net_inflow_yi": round(total / 1e8, 2)})
    stats = {
        "series_count": len(series),
        "codes_used_min": 0 if used_max == 0 else used_min,
        "codes_used_max": used_max,
    }
    return series[-max(1, max_points):], stats


def _compute_payload() -> dict[str, Any]:
    session = _session()
    today = datetime.now(TZ).date()
    start = today - timedelta(days=LOOKBACK_DAYS)
    szse: dict[str, dict[str, float]] = {}
    for attempt in range(3):
        szse = _fetch_szse_shares(session, start, today)
        if len(szse) >= 2:
            break
        logger.warning("[ETF申赎] 深交所份额为空，%.1fs 后重试（%d/3）", 1.2 * (attempt + 1), attempt + 1)
        time.sleep(1.2 * (attempt + 1))
    dates = sorted(szse)
    if len(dates) < 2:
        raise RuntimeError("深交所 ETF 份额数据不足")
    dates = dates[-(MAX_SERIES_POINTS + 1):]

    sse: dict[str, dict[str, float]] = {}
    with ThreadPoolExecutor(max_workers=6) as pool:
        for day, day_shares in zip(dates, pool.map(lambda d: _fetch_sse_day(session, d), dates)):
            if day_shares:
                sse[day] = day_shares
    missing_sse = [day for day in dates if day not in sse]
    for day in missing_sse:
        try:
            retried = _fetch_sse_day(session, day)
        except Exception:  # noqa: BLE001
            retried = {}
        if retried:
            sse[day] = retried
        else:
            logger.warning("[ETF申赎] 上交所 %s 无份额数据，已跳过", day)
    usable_dates = [d for d in dates if d in sse and d in szse]
    if len(usable_dates) < 2 or len(usable_dates) < len(dates) - 2:
        raise RuntimeError("上交所/深交所 ETF 份额有效日期不足")

    shares: dict[str, dict[str, float]] = {}
    for day in usable_dates:
        for code, value in sse.get(day, {}).items():
            shares.setdefault(code, {})[day] = value
        for code, value in szse.get(day, {}).items():
            shares.setdefault(code, {})[day] = value

    names = _fetch_fund_names(session)
    share_codes = set(shares)
    broad_codes = sorted(
        code for code in share_codes if is_broad_etf(names.get(code, ""))
    )
    if not broad_codes:
        raise RuntimeError("未识别到宽基 ETF")

    prices: dict[str, dict[str, float]] = {}
    with ThreadPoolExecutor(max_workers=10) as pool:
        for code, price in zip(broad_codes, pool.map(lambda c: _fetch_price(session, c), broad_codes)):
            prices[code] = price
    series, stats = build_series(usable_dates, shares, prices, broad_codes)
    if not series:
        raise RuntimeError("宽基 ETF 净申购序列为空")

    latest, previous = series[-1], series[-2] if len(series) > 1 else None
    warnings: list[str] = []
    if stats["codes_used_max"] < len(broad_codes) * 0.8:
        warnings.append(f"仅 {stats['codes_used_max']}/{len(broad_codes)} 只宽基 ETF 有完整份额与价格")
    return {
        "available": True,
        "status": "ok",
        "latest_date": latest["date"],
        "latest_net_inflow_yi": latest["net_inflow_yi"],
        "previous_date": previous["date"] if previous else None,
        "previous_net_inflow_yi": previous["net_inflow_yi"] if previous else None,
        "change_vs_previous_yi": round(latest["net_inflow_yi"] - previous["net_inflow_yi"], 2) if previous else None,
        "sum_60d_yi": round(sum(item["net_inflow_yi"] for item in series), 2),
        "series": series,
        "etf_count": len(broad_codes),
        "codes_used": stats["codes_used_max"],
        "source": "上交所/深交所 ETF 份额 + 行情收盘价（缺失时用单位净值）",
        "note": NOTE,
        "warnings": warnings,
        "computed_at": datetime.now(TZ).isoformat(timespec="seconds"),
    }


def _load_cache() -> dict[str, Any] | None:
    global _MEM_CACHE
    with _MEM_LOCK:
        if _MEM_CACHE is not None:
            return _MEM_CACHE
    try:
        from src.platform.persistence.database import SessionLocal
        from src.platform.persistence.models import AppSettings

        with SessionLocal() as db:
            row = db.query(AppSettings).filter(AppSettings.key == SETTING_KEY).one_or_none()
            if row and row.value:
                parsed = json.loads(row.value)
                if isinstance(parsed, dict) and isinstance(parsed.get("payload"), dict):
                    with _MEM_LOCK:
                        _MEM_CACHE = parsed
                    return parsed
    except Exception:  # noqa: BLE001
        logger.exception("[ETF申赎] 读取缓存失败")
    return None


def _save_cache(payload: dict[str, Any]) -> None:
    global _MEM_CACHE
    wrapped = {
        "computed_at": datetime.now(TZ).isoformat(timespec="seconds"),
        "payload": payload,
    }
    with _MEM_LOCK:
        _MEM_CACHE = wrapped
    from src.platform.persistence.database import SessionLocal
    from src.platform.persistence.models import AppSettings

    with SessionLocal() as db:
        row = db.query(AppSettings).filter(AppSettings.key == SETTING_KEY).one_or_none()
        if row is None:
            row = AppSettings(
                key=SETTING_KEY,
                value="",
                description="首页宽基ETF申赎缓存",
            )
            db.add(row)
        row.value = json.dumps(wrapped, ensure_ascii=False)
        db.commit()


def _cache_fresh(cache: dict[str, Any] | None) -> bool:
    if not cache:
        return False
    computed_at = str(cache.get("computed_at") or "")
    try:
        when = datetime.fromisoformat(computed_at)
        if when.tzinfo is None:
            when = when.replace(tzinfo=TZ)
        age = (datetime.now(TZ) - when).total_seconds()
        return age < CACHE_MAX_AGE_SECONDS
    except ValueError:
        return False


def clear_caches() -> None:
    global _MEM_CACHE
    with _MEM_LOCK:
        _MEM_CACHE = None


def refresh(*, force: bool = False, blocking: bool = True) -> dict[str, Any]:
    """Refresh cache. Non-blocking mode returns current cache when another refresh runs."""
    global _REFRESHING, _LAST_ATTEMPT_TS
    cached = _load_cache()
    if not force and _cache_fresh(cached) and cached:
        return cached["payload"]
    if not _REFRESH_LOCK.acquire(blocking=blocking):
        return (cached or {}).get("payload") or {"available": False, "status": "refreshing", "series": []}
    try:
        _LAST_ATTEMPT_TS = time.monotonic()
        payload = _compute_payload()
        _save_cache(payload)
        return payload
    except Exception as exc:  # noqa: BLE001
        logger.exception("[ETF申赎] 刷新失败")
        if cached and isinstance(cached.get("payload"), dict):
            old = dict(cached["payload"])
            old["stale"] = True
            old["error"] = str(exc)[:200]
            return old
        return {
            "available": False,
            "status": "error",
            "error": str(exc)[:200],
            "series": [],
            "note": NOTE,
        }
    finally:
        _REFRESH_LOCK.release()


def refresh_in_background(*, only_if_stale: bool = True) -> None:
    if only_if_stale and _cache_fresh(_load_cache()):
        return
    if time.monotonic() - _LAST_ATTEMPT_TS < 20:
        return

    def _run() -> None:
        try:
            refresh(force=True, blocking=False)
        except Exception:  # noqa: BLE001
            logger.exception("[ETF申赎] 后台刷新异常")

    threading.Thread(target=_run, name="etf-flow-refresh", daemon=True).start()


def get_cached_payload() -> dict[str, Any]:
    """Never block the home page: return DB cache and warm in background when stale."""
    cache = _load_cache()
    if not _cache_fresh(cache):
        refresh_in_background(only_if_stale=False)
    if cache and isinstance(cache.get("payload"), dict):
        payload = dict(cache["payload"])
        payload["stale"] = not _cache_fresh(cache)
        payload["computed_at"] = cache.get("computed_at") or payload.get("computed_at")
        return payload
    return {
        "available": False,
        "status": "loading",
        "series": [],
        "note": NOTE,
    }


def register_etf_flow_jobs(scheduler) -> None:
    """Daily T+1 refresh at 08:45 Asia/Shanghai."""
    from apscheduler.triggers.cron import CronTrigger

    def _job() -> None:
        try:
            refresh(force=True, blocking=True)
            logger.info("[ETF申赎] 定时刷新完成")
        except Exception:  # noqa: BLE001
            logger.exception("[ETF申赎] 定时刷新失败")

    if scheduler.get_job(JOB_ID):
        scheduler.remove_job(JOB_ID)
    scheduler.add_job(
        _job,
        trigger=CronTrigger(day_of_week="mon-fri", hour=8, minute=45, timezone=TZ),
        id=JOB_ID,
        replace_existing=True,
        misfire_grace_time=3600,
    )
    logger.info("[ETF申赎] 每日 08:45 刷新任务已注册")
