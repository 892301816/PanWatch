from concurrent.futures import ThreadPoolExecutor
from fastapi import APIRouter, HTTPException
from datetime import datetime

from pydantic import BaseModel, Field

from src.platform.marketdata.collectors.kline_collector import KlineCollector
from src.platform.marketdata.models import MarketCode

router = APIRouter()


class KlineItem(BaseModel):
    symbol: str = Field(..., description="股票代码")
    market: str = Field(..., description="市场: CN/HK/US")
    days: int | None = Field(default=60, description="K线天数")
    interval: str | None = Field(default="1d", description="周期: 1d/1w/1m")


class KlineBatchRequest(BaseModel):
    items: list[KlineItem]


class KlineSummaryItem(BaseModel):
    symbol: str = Field(..., description="股票代码")
    market: str = Field(..., description="市场: CN/HK/US")


class KlineSummaryBatchRequest(BaseModel):
    items: list[KlineSummaryItem]


def _parse_market(market: str) -> MarketCode:
    try:
        return MarketCode(market)
    except ValueError:
        raise HTTPException(400, f"不支持的市场: {market}")


def _serialize_klines(klines) -> list[dict]:
    rows: list[dict] = []
    for k in klines:
        row = {
            "date": k.date,
            "open": k.open,
            "close": k.close,
            "high": k.high,
            "low": k.low,
            "volume": k.volume,
        }
        # 分钟 K 可选成交额（如 mootdx）；日线/不提供成交额的源保持原响应字段不变
        amount = getattr(k, "amount", None)
        if amount is not None:
            row["amount"] = amount
        rows.append(row)
    return rows


def _aggregate_klines(klines, interval: str) -> list:
    """Aggregate daily klines to week/month."""

    iv = (interval or "1d").lower()
    if iv in ("1d", "day", "d"):
        return klines
    if iv not in ("1w", "1m", "week", "month", "w", "m"):
        return klines

    parsed = []
    for k in klines or []:
        try:
            dt = datetime.strptime(k.date, "%Y-%m-%d")
        except Exception:
            continue
        parsed.append((dt, k))

    parsed.sort(key=lambda x: x[0])
    buckets: dict[str, list] = {}
    for dt, k in parsed:
        if iv in ("1w", "week", "w"):
            y, w, _ = dt.isocalendar()
            key = f"{y:04d}-W{w:02d}"
        else:
            key = f"{dt.year:04d}-{dt.month:02d}"
        buckets.setdefault(key, []).append((dt, k))

    out = []
    for _, items in buckets.items():
        items.sort(key=lambda x: x[0])
        first = items[0][1]
        last = items[-1][1]
        high = max(it[1].high for it in items)
        low = min(it[1].low for it in items)
        vol = sum(it[1].volume for it in items)
        out.append(
            type(first)(
                date=items[-1][0].strftime("%Y-%m-%d"),
                open=first.open,
                close=last.close,
                high=high,
                low=low,
                volume=vol,
            )
        )
    out.sort(key=lambda k: k.date)
    return out


def _local_daily_klines(symbol: str, days: int) -> list[dict]:
    """本地日K兜底。数据源全部失败时,详情页/抽屉仍能出图。"""
    try:
        from src.platform.dataset.store import bars_for_symbol
        from src.platform.dataset.symbols import to_std

        return bars_for_symbol(to_std(symbol), days)
    except Exception:  # noqa: BLE001
        return []


def _load_klines(
    symbol: str,
    market_code: MarketCode,
    days: int,
    interval: str,
    *,
    prefer_local: bool = False,
) -> tuple[list[dict], str]:
    """先走网络(含多源转移),为空再读本地库。返回 (序列化K线, 来源)。

    ``prefer_local=True`` 时先读本地日线（工作台口径：本地留存约 3 年），
    本地没有才回退网络，避免弹窗里只看到小半年的行情。
    """
    daily = (interval or "1d").lower() in ("1d", "day", "d")
    if prefer_local and daily:
        local = _local_daily_klines(symbol, days)
        if local:
            return local, "local"
    try:
        klines = KlineCollector(market_code).get_klines(symbol, days=days)
    except Exception:  # noqa: BLE001
        klines = []
    if klines:
        return _serialize_klines(_aggregate_klines(klines, interval)), "live"
    if daily:
        local = _local_daily_klines(symbol, days)
        if local:
            return local, "local"
    return [], "none"


@router.get("/{symbol}")
def get_klines(
    symbol: str,
    market: str = "CN",
    days: int = 60,
    interval: str = "1d",
    source: str | None = None,
):
    """获取单只股票K线数据(网络失败自动回退本地 daily_bars)

    ``source=local`` 时优先本地日线，适合需要长历史（工作台同款 3 年）的场景。
    """
    market_code = _parse_market(market)
    rows, resolved = _load_klines(
        symbol, market_code, days, interval, prefer_local=(source or "").lower() == "local"
    )
    return {
        "symbol": symbol,
        "market": market_code.value,
        "days": days,
        "interval": interval,
        "source": source,
        "klines": rows,
    }


@router.post("/batch")
def get_klines_batch(payload: KlineBatchRequest):
    """批量获取K线数据"""
    if not payload.items:
        return []

    results = []
    for item in payload.items:
        market_code = _parse_market(item.market)
        days = item.days or 60
        interval = item.interval or "1d"
        rows, source = _load_klines(item.symbol, market_code, days, interval)
        results.append(
            {
                "symbol": item.symbol,
                "market": market_code.value,
                "days": days,
                "interval": interval,
                "source": source,
                "klines": rows,
            }
        )

    return results


# A 股连续竞价时段。腾讯分时接口在 15:00 之后还会带出 15:06–15:30 的填充点
# (价格与量都不再变化),留着会把分时图的横轴拉长 25/242,走势被压扁。
_SESSION_RANGES: tuple[tuple[str, str], ...] = (("0930", "1130"), ("1300", "1500"))


def _in_session(t: str) -> bool:
    return any(lo <= t <= hi for lo, hi in _SESSION_RANGES)


def _to_float(value) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number or number in (float("inf"), float("-inf")):
        return None
    return number


def _minute_bar_clock(bar) -> tuple[str, str] | None:
    raw = str(getattr(bar, "date", "") or "").strip().replace("T", " ")
    parts = raw.split()
    if len(parts) < 2:
        return None
    try:
        hour, minute = parts[1][:5].split(":")
        clock = f"{int(hour):02d}{int(minute):02d}"
    except (TypeError, ValueError):
        return None
    return parts[0], clock


def _intraday_from_minute_bars(
    market_data, symbol: str, market_code: MarketCode
) -> tuple[list[dict], float | None, str | None]:
    """当日分时取不到时，用 1 分钟 K 合成同一形状的分时点。

    分钟 K 是每分钟增量；这里累计量额以计算均价，并输出增量量柱。只保留
    最新交易日、连续竞价时段（与腾讯分时口径一致）。
    """
    try:
        bars = market_data.minute_klines(
            symbol, market=market_code.value, period="m1", count=320
        ) or []
    except Exception:  # noqa: BLE001 — 回退源也不可用时保持空分时
        return [], None, None

    parsed: list[tuple[str, str, object]] = []
    for bar in bars:
        clock = _minute_bar_clock(bar)
        close = _to_float(getattr(bar, "close", None))
        if clock is None or close is None or close <= 0:
            continue
        parsed.append((clock[0], clock[1], bar))
    if not parsed:
        return [], None, None

    latest_day = max(day for day, _, _ in parsed)
    selected = sorted(
        (clock, bar)
        for day, clock, bar in parsed
        if day == latest_day and _in_session(clock)
    )
    points: list[dict] = []
    cum_volume = 0.0
    cum_amount = 0.0
    for clock, bar in selected:
        close = _to_float(getattr(bar, "close", None))
        if close is None or close <= 0:
            continue
        volume = max(0.0, _to_float(getattr(bar, "volume", None)) or 0.0)
        amount = _to_float(getattr(bar, "amount", None))
        if amount is None or amount <= 0:
            amount = close * volume * 100.0
        cum_volume += volume
        cum_amount += amount
        avg_price = cum_amount / (cum_volume * 100.0) if cum_volume > 0 else None
        points.append(
            {
                "time": clock,
                "price": close,
                "avg_price": round(avg_price, 4) if avg_price else None,
                "volume": volume,
                "amount": amount,
            }
        )
    if not points:
        return [], None, None

    prev_close: float | None = None
    try:
        quotes = market_data.quotes([symbol], market=market_code.value) or []
        for quote in quotes:
            value = _to_float(getattr(quote, "prev_close", None))
            if value is not None and value > 0:
                prev_close = value
                break
    except Exception:  # noqa: BLE001 — 昨收仅用于基准线，缺失不影响分时点
        prev_close = None
    return points, prev_close, latest_day


def _intraday_trade_date(points) -> str | None:
    """从分时点携带的 trade_date（如 20261229 / 2026-12-29）取交易日。"""
    for point in points or []:
        digits = "".join(ch for ch in str(getattr(point, "trade_date", "") or "") if ch.isdigit())
        if len(digits) >= 8:
            return f"{digits[:4]}-{digits[4:6]}-{digits[6:8]}"
    return None


@router.get("/{symbol}/minute")
def get_minute_klines(
    symbol: str, market: str = "CN", period: str = "m5", count: int = 320
):
    """分钟K线(m1/m5/m15/m30/m60)。

    数据源为腾讯,**不带复权**(该端点无复权参数),与日线的前复权口径不同:
    看当日/近几日形态无影响,跨除权日做对比时需注意。
    """
    from marketdata.vendors.kline import MINUTE_PERIODS

    market_code = _parse_market(market)
    period = (period or "m5").strip().lower()
    if period not in MINUTE_PERIODS:
        raise HTTPException(
            400, f"不支持的周期: {period}（可选 {'/'.join(sorted(MINUTE_PERIODS))}）"
        )

    from src.platform.marketdata.marketdata_client import get_market_data

    bars = get_market_data().minute_klines(
        symbol, market=market_code.value, period=period, count=count
    )
    return {
        "symbol": symbol,
        "market": market_code.value,
        "period": period,
        "count": len(bars),
        "klines": _serialize_klines(bars),
    }


@router.get("/{symbol}/intraday")
def get_intraday(symbol: str, market: str = "CN"):
    """当日分时曲线。返回价/均价/每分钟量额,并已剔除收盘后的填充点。

    源数据给的是**累计**量额;这里换算成图需要的形态:
    - ``avg_price`` = 累计额 / 累计量 / 100(量单位是手)—— 分时图的均价线
    - ``volume``/``amount`` = 相邻两点的差值,即**每分钟**增量 —— 量柱
    """
    market_code = _parse_market(market)

    from src.platform.marketdata.marketdata_client import get_market_data

    market_data = get_market_data()
    raw_points, prev_close = market_data.intraday(
        symbol, market=market_code.value
    )
    trade_date = _intraday_trade_date(raw_points)
    if not raw_points:
        fallback_points, fallback_prev, fallback_date = _intraday_from_minute_bars(
            market_data, symbol, market_code
        )
        if fallback_points:
            return {
                "symbol": symbol,
                "market": market_code.value,
                "prev_close": fallback_prev,
                "trade_date": fallback_date,
                "count": len(fallback_points),
                "points": fallback_points,
            }

    points: list[dict] = []
    prev_vol = 0.0
    prev_amt = 0.0
    for p in raw_points:
        if not _in_session(p.time):
            continue
        cum_vol = float(p.volume or 0.0)
        cum_amt = float(p.amount or 0.0)
        # 累计量是手(=100 股),换算成每股均价
        avg_price = (cum_amt / (cum_vol * 100)) if cum_vol > 0 else None
        points.append(
            {
                "time": p.time,
                "price": p.price,
                "avg_price": round(avg_price, 4) if avg_price else None,
                "volume": max(0.0, cum_vol - prev_vol),   # 每分钟增量(手)
                "amount": max(0.0, cum_amt - prev_amt),   # 每分钟增量(元)
            }
        )
        prev_vol, prev_amt = cum_vol, cum_amt

    return {
        "symbol": symbol,
        "market": market_code.value,
        "prev_close": prev_close,
        "trade_date": trade_date,
        "count": len(points),
        "points": points,
    }


@router.get("/{symbol}/summary")
def get_kline_summary(symbol: str, market: str = "CN"):
    """获取单只股票K线摘要"""
    market_code = _parse_market(market)
    collector = KlineCollector(market_code)
    summary = collector.get_kline_summary(symbol)
    return {
        "symbol": symbol,
        "market": market_code.value,
        "summary": summary,
    }


@router.post("/summary/batch")
def get_kline_summary_batch(payload: KlineSummaryBatchRequest):
    """批量获取K线摘要"""
    if not payload.items:
        return []

    market_codes = [_parse_market(item.market) for item in payload.items]

    def load_one(index: int):
        item = payload.items[index]
        market_code = market_codes[index]
        try:
            summary = KlineCollector(market_code).get_kline_summary(item.symbol)
        except Exception as exc:
            summary = {"error": str(exc)}
        return {
            "symbol": item.symbol,
            "market": market_code.value,
            "summary": summary,
        }

    # 与前端原先的并发上限保持一致，减少批量接口对数据源的瞬时压力。
    with ThreadPoolExecutor(max_workers=min(5, len(payload.items))) as executor:
        futures = [executor.submit(load_one, index) for index in range(len(payload.items))]
        return [future.result() for future in futures]
