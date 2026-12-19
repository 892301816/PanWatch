"""前复权日K同步(只服务技术指标)。

原始 ``daily_bars`` 是不复权价:除权除息当天会出现"假跳空",均线、20 日新高、
MACD 这类指标会因此失真。这里用腾讯的 ``qfq`` 日线单独落一张表:

- 只存最近若干天(默认 260 根),供选股技术字段使用;
- 不影响行情快照与 K 线展示,也不改 ``daily_bars``;
- 成交量单位与 ``daily_bars`` 一致(手),腾讯不返回成交额,量能比仍用原始价的成交额。

同步是一天一跑的后台任务:全市场约 5,500 只,6 线程 + 节流大约 3 分钟。
"""

from __future__ import annotations

import logging
import os
import re
import threading
import time
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo
from concurrent.futures import ThreadPoolExecutor

import httpx
from sqlalchemy import func, text

from src.platform.persistence.database import SessionLocal
from src.platform.persistence.models import DailyBarQfq

logger = logging.getLogger(__name__)

_URL = "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get"
_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
    "Referer": "https://gu.qq.com/",
}
_MIN_INTERVAL_S = 0.12
_THROTTLE_LOCK = threading.Lock()
_LAST_CALL = [0.0]
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_TZ = ZoneInfo("Asia/Shanghai")
_FUYAO_KEY: list[str | None] = [None]


def tencent_code(symbol: str) -> str:
    """标准代码 → 腾讯符号;不支持的板块返回空串。"""
    code = str(symbol or "").strip()
    if not code:
        return ""
    if code.startswith(("5", "6")):
        return "sh" + code
    if code.startswith(("0", "3", "1")):
        return "sz" + code
    if code.startswith(("4", "8", "92")):
        return "bj" + code
    return ""


def parse_qfq_payload(payload: dict, tc: str) -> list[dict]:
    """解析腾讯 ``qfqday``:[日期, 开, 收, 高, 低, 量(手)]。"""
    data = (payload or {}).get("data") or {}
    node = data.get(tc) or {}
    rows = node.get("qfqday") or []
    out: list[dict] = []
    for row in rows:
        if not isinstance(row, (list, tuple)) or len(row) < 6:
            continue
        day = str(row[0])
        if not _DATE_RE.match(day):
            continue
        try:
            out.append(
                {
                    "trade_date": day,
                    "open": float(row[1]),
                    "close": float(row[2]),
                    "high": float(row[3]),
                    "low": float(row[4]),
                    "volume": float(row[5]),
                }
            )
        except (TypeError, ValueError):
            continue
    return out


def _fuyao_key() -> str:
    """扶摇 API Key:环境变量优先,其次取「同花顺K线(fuyao)」数据源配置。"""
    if _FUYAO_KEY[0] is not None:
        return _FUYAO_KEY[0] or ""
    key = os.environ.get("FUYAO_API_KEY", "").strip()
    if not key:
        from src.platform.persistence.models import DataSource

        db = SessionLocal()
        try:
            row = (
                db.query(DataSource)
                .filter(DataSource.name.like("%fuyao%"))
                .first()
            )
            key = str((row.config or {}).get("api_key") or "").strip() if row else ""
        finally:
            db.close()
    _FUYAO_KEY[0] = key
    return key


def _fetch_fuyao(symbol: str, days: int) -> list[dict]:
    """扶摇前复权日线(付费接口,稳定性好于腾讯网页端)。"""
    key = _fuyao_key()
    if not key:
        return []
    from src.platform.dataset.providers.fuyao import FuyaoClient
    from src.platform.dataset.symbols import to_exchange_code

    end = datetime.now(tz=_TZ)
    start = end - timedelta(days=max(60, int(days) * 2))
    with _THROTTLE_LOCK:
        wait = _MIN_INTERVAL_S - (time.monotonic() - _LAST_CALL[0])
        if wait > 0:
            time.sleep(wait)
        _LAST_CALL[0] = time.monotonic()
    try:
        client = FuyaoClient(key)
        try:
            rows = client.historical_kline(
                to_exchange_code(symbol),
                int(start.timestamp() * 1000),
                int(end.timestamp() * 1000),
                adjust="forward",
            )
        finally:
            client.close()
    except Exception as exc:  # noqa: BLE001
        logger.debug(f"[前复权] {symbol} 扶摇获取失败: {exc}")
        return []

    out: list[dict] = []
    for row in rows:
        try:
            day = datetime.fromtimestamp(
                int(row["date_ms"]) / 1000, tz=_TZ
            ).strftime("%Y-%m-%d")
            out.append(
                {
                    "trade_date": day,
                    "open": float(row["open_price"]),
                    "close": float(row["close_price"]),
                    "high": float(row["high_price"]),
                    "low": float(row["low_price"]),
                    # 扶摇 volume 是股,本表统一成手
                    "volume": float(row["volume"]) / 100.0,
                }
            )
        except (KeyError, TypeError, ValueError):
            continue
    out.sort(key=lambda b: b["trade_date"])
    return out[-int(days):]


def fetch_qfq(symbol: str, days: int = 260) -> list[dict]:
    bars = _fetch_fuyao(symbol, days)
    if bars:
        return bars
    return _fetch_tencent(symbol, days)


def _fetch_tencent(symbol: str, days: int) -> list[dict]:
    tc = tencent_code(symbol)
    if not tc:
        return []
    with _THROTTLE_LOCK:
        wait = _MIN_INTERVAL_S - (time.monotonic() - _LAST_CALL[0])
        if wait > 0:
            time.sleep(wait)
        _LAST_CALL[0] = time.monotonic()
    try:
        resp = httpx.get(
            _URL,
            params={"param": f"{tc},day,,,{max(60, int(days))},qfq"},
            headers=_HEADERS,
            timeout=12,
        )
        if resp.status_code != 200:
            return []
        return parse_qfq_payload(resp.json(), tc)
    except Exception as exc:  # noqa: BLE001
        logger.debug(f"[前复权] {symbol} 获取失败: {exc}")
        return []


def _store(rows: list[dict]) -> int:
    if not rows:
        return 0
    db = SessionLocal()
    try:
        db.execute(
            text(
                "INSERT OR REPLACE INTO daily_bars_qfq "
                "(symbol, trade_date, open, high, low, close, volume, source) "
                "VALUES (:symbol, :trade_date, :open, :high, :low, :close, :volume, 'tencent_qfq')"
            ),
            rows,
        )
        db.commit()
        return len(rows)
    finally:
        db.close()


def sync_symbols(
    symbols: list[str], *, days: int = 260, workers: int = 6
) -> dict:
    """拉取并写入前复权日K;返回 {symbols, rows, failed}。"""
    symbols = [s for s in dict.fromkeys(symbols) if tencent_code(s)]
    if not symbols:
        return {"symbols": 0, "rows": 0, "failed": 0}

    written = 0
    failed = 0
    batch: list[dict] = []

    def _one(symbol: str) -> list[dict]:
        return [{"symbol": symbol, **bar} for bar in fetch_qfq(symbol, days)]

    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        for rows in pool.map(_one, symbols):
            if rows:
                batch.extend(rows)
            else:
                failed += 1
            if len(batch) >= 2000:
                written += _store(batch)
                batch = []
    written += _store(batch)
    logger.info(
        f"[前复权] 同步完成: {len(symbols)} 只 / 写入 {written} 行 / 失败 {failed} 只"
    )
    return {"symbols": len(symbols), "rows": written, "failed": failed}


def sync_incremental(
    *,
    history_days: int = 1095,
    window_days: int = 10,
    workers: int = 8,
    factor_tolerance: float = 0.001,
) -> dict:
    """智能增量同步前复权日K。

    规则：
    - 该股没有前复权数据          → 全量拉 history_days（默认 3 年）
    - 前复权最新日期落后于原始日线 → 只拉最近 window_days（覆盖停牌/缺口）
    - 检测到除权（复权因子跳变）   → 该股全量重算
    - 已经是最新且因子稳定        → 跳过
    """
    from sqlalchemy import text as _text

    db = SessionLocal()
    latest: dict[str, dict] = {}
    try:
        db_rows = db.execute(_text(
            "SELECT symbol, trade_date, close FROM ("
            "  SELECT symbol, trade_date, close,"
            "         ROW_NUMBER() OVER (PARTITION BY symbol ORDER BY trade_date DESC) rn"
            "  FROM daily_bars"
            ") WHERE rn <= 2"
        )).fetchall()
        raw_last: dict[str, list[tuple[str, float]]] = {}
        for symbol, day, close in db_rows:
            raw_last.setdefault(str(symbol), []).append((str(day), float(close or 0)))

        db_rows = db.execute(_text(
            "SELECT symbol, trade_date, close FROM ("
            "  SELECT symbol, trade_date, close,"
            "         ROW_NUMBER() OVER (PARTITION BY symbol ORDER BY trade_date DESC) rn"
            "  FROM daily_bars_qfq"
            ") WHERE rn <= 2"
        )).fetchall()
        qfq_last: dict[str, list[tuple[str, float]]] = {}
        for symbol, day, close in db_rows:
            qfq_last.setdefault(str(symbol), []).append((str(day), float(close or 0)))
        latest = {"raw": raw_last, "qfq": qfq_last}
    finally:
        db.close()

    full: list[str] = []
    window: list[str] = []
    for symbol, raws in latest["raw"].items():
        if not raws:
            continue
        qfqs = latest.get("qfq", {}).get(symbol) or []
        if not qfqs:
            full.append(symbol)
            continue
        raw_day, raw_close = raws[0]
        qfq_day, qfq_close = qfqs[0]
        if qfq_day < raw_day:
            window.append(symbol)
            continue
        # 除权检测：最新一天 raw/qfq 比值应与前一天一致（前复权锚定最新价，比值≈1）
        if len(qfqs) >= 2 and len(raws) >= 2 and qfq_close > 0 and raw_close > 0:
            # 只有两表"同一天"都有数据时才能比较因子（停牌股日期会错位，不能据此判除权）
            raw_prev = dict(raws).get(raws[1][0])
            qfq_prev = dict(qfqs).get(raws[1][0])
            if raw_prev and qfq_prev and raw_prev > 0 and qfq_prev > 0:
                f_now = raw_close / qfq_close
                f_prev = raw_prev / qfq_prev
                if f_prev > 0 and abs(f_now / f_prev - 1) > factor_tolerance:
                    full.append(symbol)
    # 仅存在于前复权表的标的（如 ETF/LOF）不在 daily_bars，原逻辑永远不会更新。
    # 以原始日线的最新交易日为基准，把落后的基金/其它标的也纳入增量同步。
    raw_latest_days = [raws[0][0] for raws in latest["raw"].values() if raws]
    raw_latest_day = max(raw_latest_days) if raw_latest_days else ""
    extra_window: list[str] = []
    if raw_latest_day:
        for symbol, qfqs in latest["qfq"].items():
            if symbol in latest["raw"] or not qfqs:
                continue
            qfq_day = qfqs[0][0]
            if qfq_day >= raw_latest_day:
                continue
            try:
                stale_days = (date.fromisoformat(raw_latest_day) - date.fromisoformat(qfq_day)).days
            except ValueError:
                stale_days = 0
            if stale_days > 14:
                full.append(symbol)
            else:
                extra_window.append(symbol)
    window = extra_window + window
    result = {"full": 0, "window": 0, "rows": 0, "failed": 0}
    if full:
        done = sync_symbols(full, days=history_days, workers=workers)
        result["full"] = done["symbols"]
        result["rows"] += done["rows"]
        result["failed"] += done["failed"]
    if window:
        done = sync_symbols(window, days=window_days, workers=workers)
        result["window"] = done["symbols"]
        result["rows"] += done["rows"]
        result["failed"] += done["failed"]
    logger.info(
        f"[前复权] 智能增量: 全量 {result['full']} 只 / 增量 {result['window']} 只 / "
        f"写入 {result['rows']} 行 / 失败 {result['failed']} 只"
    )
    return result


def sync_all(*, days: int = 260, workers: int = 6, only_missing: bool = True) -> dict:
    """同步全市场(以 daily_bars 里的代码为准)。

    ``only_missing`` 只补还没有前复权数据的股票,便于中断后断点续传。
    """
    db = SessionLocal()
    try:
        if only_missing:
            sql = (
                "SELECT DISTINCT d.symbol FROM daily_bars d "
                "LEFT JOIN daily_bars_qfq q ON q.symbol = d.symbol "
                "WHERE q.symbol IS NULL"
            )
        else:
            sql = "SELECT DISTINCT symbol FROM daily_bars"
        symbols = [str(r[0]) for r in db.execute(text(sql)).fetchall() if r[0]]
    finally:
        db.close()
    return sync_symbols(symbols, days=days, workers=workers)


def load_recent(*, days: int = 21) -> dict[str, list[dict]]:
    """读取每只股票最近 N 根前复权日K(按日期升序)。"""
    since = (date.today() - timedelta(days=max(90, int(days) * 4))).isoformat()
    db = SessionLocal()
    try:
        rows = db.execute(
            text(
                "SELECT symbol, trade_date, close, high FROM ("
                "  SELECT symbol, trade_date, close, high,"
                "         ROW_NUMBER() OVER (PARTITION BY symbol ORDER BY trade_date DESC) AS rn"
                "  FROM daily_bars_qfq WHERE trade_date >= :since"
                ") WHERE rn <= :days"
            ),
            {"days": max(1, int(days)), "since": since},
        ).fetchall()
    finally:
        db.close()

    out: dict[str, list[dict]] = {}
    for symbol, day, close, high in rows:
        out.setdefault(str(symbol), []).append(
            {"date": str(day), "close": close, "high": high}
        )
    for bars in out.values():
        bars.sort(key=lambda b: b["date"])
    return out


def status() -> dict:
    db = SessionLocal()
    try:
        rows = int(db.query(func.count(DailyBarQfq.id)).scalar() or 0)
        symbols = int(
            db.query(func.count(func.distinct(DailyBarQfq.symbol))).scalar() or 0
        )
        latest = db.query(func.max(DailyBarQfq.trade_date)).scalar()
    finally:
        db.close()
    return {"rows": rows, "symbols": symbols, "latest": latest}
