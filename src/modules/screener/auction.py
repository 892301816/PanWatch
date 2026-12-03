"""9:25 集合竞价快照。

腾讯行情（qt.gtimg.cn）在 9:25 撮合后返回的「今开 / 成交量」即为
集合竞价结果；9:30 后成交量会被全天覆盖，所以必须在 9:25–9:29 之间抓取。

定时任务在交易日 09:25:05 / 09:25:40 / 09:26:30 各抓一次（防网络抖动），
候选范围 = 今日涨停池 ∪ 昨日涨停 ∪ 昨日连板（打板候选与弱转强观察）。
"""

from __future__ import annotations

import logging
from datetime import datetime
from zoneinfo import ZoneInfo
from sqlalchemy.dialects.sqlite import insert
from src.platform.scheduling.trading_calendar import is_trading_day

import httpx
from sqlalchemy import Column, Float, Index, Integer, String, UniqueConstraint

from src.platform.persistence.database import SessionLocal
from src.platform.persistence.models import Base

logger = logging.getLogger(__name__)


class AuctionSnapshot(Base):
    """每日集合竞价快照（一条 = 一只股票一次抓取）。"""

    __tablename__ = "auction_snapshot"
    __table_args__ = (
        UniqueConstraint("trade_date", "symbol", name="uq_auction_day_symbol"),
        Index("ix_auction_date", "trade_date"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    trade_date = Column(String, nullable=False)
    symbol = Column(String, nullable=False)
    name = Column(String, default="")
    prev_close = Column(Float, nullable=True)
    open_price = Column(Float, nullable=True)
    volume = Column(Float, nullable=True)  # 手
    amount = Column(Float, nullable=True)  # 元
    pct = Column(Float, nullable=True)  # 竞价涨幅 %
    fetched_at = Column(String, default="")  # HH:MM:SS


def _parse(raw: str) -> dict | None:
    """解析腾讯行情一行。"""
    try:
        body = raw.split("=", 1)[1].strip().strip('"')
        parts = body.split("~")
        if len(parts) < 40:
            return None

        def num(value: str) -> float | None:
            try:
                return float(value)
            except (ValueError, TypeError):
                return None

        symbol = parts[2]
        name = parts[1]
        prev_close = num(parts[4])
        open_price = num(parts[5])
        volume = num(parts[6])
        amount = num(parts[37]) * 10000 if num(parts[37]) is not None else None
        pct = round((open_price / prev_close - 1) * 100, 2) if open_price and prev_close else None
        return {
            "symbol": symbol,
            "quote_time": parts[30],
            "last": num(parts[3]),
            "name": name,
            "prev_close": prev_close,
            "open_price": open_price,
            "volume": volume,
            "amount": amount,
            "pct": pct,
        }
    except Exception:  # noqa: BLE001
        return None


def _quote_key(symbol: str) -> str:
    code = str(symbol)
    for prefix in ("sz", "sh", "bj"):
        if code.startswith(prefix):
            code = code[2:]
            break
    if code.startswith("92"):
        return f"bj{code}"
    if code.startswith(("6", "9", "5")):
        return f"sh{code}"
    if code.startswith(("4", "8")):
        return f"bj{code}"
    return f"sz{code}"


def fetch_symbols(symbols: list[str], *, timeout: float = 12.0) -> list[dict]:
    """批量抓竞价快照，返回解析后的行。"""
    out: list[dict] = []
    symbols = list(dict.fromkeys(str(s) for s in symbols if s))
    for start in range(0, len(symbols), 60):
        chunk = symbols[start:start + 60]
        url = "https://qt.gtimg.cn/q=" + ",".join(_quote_key(s) for s in chunk)
        try:
            resp = httpx.get(url, timeout=timeout)
            resp.encoding = "gbk"
            for line in resp.text.splitlines():
                if "=" not in line:
                    continue
                row = _parse(line)
                if row and row.get("open_price"):
                    out.append(row)
        except Exception as exc:  # noqa: BLE001
            logger.warning("[竞价] 抓取失败 %s: %s", start, exc)
    return out


def candidate_symbols(trade_date: str) -> list[str]:
    """今日涨停池 ∪ 昨日涨停 ∪ 昨日连板。"""
    from sqlalchemy import text

    from src.modules.screener.engine import _local_ladder

    db = SessionLocal()
    symbols: list[str] = []
    try:
        rows = db.execute(
            text("SELECT symbol FROM limit_up_pool WHERE trade_date = :d"),
            {"d": trade_date},
        ).fetchall()
        symbols += [str(row[0]) for row in rows]
    finally:
        db.close()
    from src.modules.screener.desk import latest_completed, local_now, following
    prev_day = latest_completed(local_now().replace(hour=9))
    if following(prev_day) != trade_date:
        prev_day = None
    if prev_day:
        from src.modules.screener import desk
        desk.freeze(prev_day)
        for row in _local_ladder(prev_day):
            symbol = str(row.get("symbol") or "")
            if symbol:
                symbols.append(symbol)
        from src.modules.screener.desk import frozen_symbols
        symbols.extend(frozen_symbols(prev_day))
    return list(dict.fromkeys(symbols))


def capture(trade_date: str, *, store: bool = True) -> list[dict]:
    """抓取并（可选）落库，返回快照行。"""
    now = datetime.now(ZoneInfo("Asia/Shanghai"))
    if trade_date != now.date().isoformat() or not is_trading_day("CN", now.date()) or not "09:25" <= now.strftime("%H:%M") < "09:30":
        return []
    day_key = trade_date.replace("-", "")
    rows = [r for r in fetch_symbols(candidate_symbols(trade_date))
            if day_key + "092500" <= r["quote_time"] < day_key + "093000"]
    if store and rows:
        with SessionLocal.begin() as db:
            for row in rows:
                values = {k: v for k, v in row.items() if k not in ("quote_time","last")}
                values.update(trade_date=trade_date, fetched_at=now.strftime("%H:%M:%S"))
                stmt = insert(AuctionSnapshot).values(**values)
                db.execute(stmt.on_conflict_do_update(index_elements=["trade_date", "symbol"],
                           set_={k: stmt.excluded[k] for k in values if k not in ("trade_date","symbol")}))
    return rows


def snapshot_map(trade_date: str) -> dict[str, dict]:
    """读取当日竞价快照 → {symbol: row}。"""
    db = SessionLocal()
    try:
        rows = (
            db.query(AuctionSnapshot)
            .filter(AuctionSnapshot.trade_date == trade_date)
            .all()
        )
        out = {}
        for row in rows:
            out[str(row.symbol)] = {
                "open_price": row.open_price,
                "pct": row.pct,
                "volume": row.volume,
                "amount": row.amount,
                "fetched_at": row.fetched_at,
            }
        return out
    finally:
        db.close()


def register_auction_jobs(scheduler) -> None:
    """注册 9:25 竞价抓取（3 次，容忍单次失败）。"""
    from apscheduler.triggers.cron import CronTrigger

    def _capture() -> None:
        try:
            from src.modules.screener.snapshot import latest_trade_date

            day = latest_trade_date().isoformat()
            rows = capture(day)
            logger.info("[竞价] 9:25 快照 %s 抓取 %d 只", day, len(rows))
        except Exception:  # noqa: BLE001
            logger.exception("[竞价] 抓取任务失败")

    for index, (minute, second) in enumerate([(25, 5), (25, 40), (26, 30)]):
        job_id = f"auction_snapshot_{index}"
        if scheduler.get_job(job_id):
            scheduler.remove_job(job_id)
        scheduler.add_job(
            _capture,
            trigger=CronTrigger(
                day_of_week="mon-fri",
                hour=9,
                minute=minute,
                second=second,
                timezone="Asia/Shanghai",
            ),
            id=job_id,
            replace_existing=True,
            misfire_grace_time=120,
        )
    logger.info("[竞价] 9:25 抓取任务已注册（3 次）")

def register_candidate_jobs(scheduler) -> None:
    """收盘后刷新候选池缓存（一进二/二进三/弱转强观察）。"""
    from apscheduler.triggers.cron import CronTrigger

    def _refresh() -> None:
        try:
            from src.modules.screener.desk import freeze, local_now
            now = local_now()
            if is_trading_day("CN", now.date()):
                freeze(now.date().isoformat())
        except Exception:  # noqa: BLE001
            logger.exception("[候选池] 收盘刷新失败")

    job_id = "candidate_pool_refresh"
    if scheduler.get_job(job_id):
        scheduler.remove_job(job_id)
    scheduler.add_job(
        _refresh,
        trigger=CronTrigger(day_of_week="mon-fri", hour=16, minute=30, timezone="Asia/Shanghai"),
        id=job_id,
        replace_existing=True,
        misfire_grace_time=3600,
    )
    logger.info("[候选池] 收盘刷新任务已注册 16:30")

def register_watch_jobs(scheduler) -> None:
    """收盘后回填关注票结果（次日涨跌幅/是否连板）。"""
    from apscheduler.triggers.cron import CronTrigger

    def _settle() -> None:
        try:
            from src.modules.screener import watchtrack

            count = watchtrack.settle_pending()
            logger.info("[关注] 回填 %d 条关注记录", count)
        except Exception:  # noqa: BLE001
            logger.exception("[关注] 回填失败")

    job_id = "watch_settle"
    if scheduler.get_job(job_id):
        scheduler.remove_job(job_id)
    scheduler.add_job(
        _settle,
        trigger=CronTrigger(day_of_week="mon-fri", hour=16, minute=35, timezone="Asia/Shanghai"),
        id=job_id,
        replace_existing=True,
        misfire_grace_time=3600,
    )
    logger.info("[关注] 收盘回填任务已注册 16:35")
