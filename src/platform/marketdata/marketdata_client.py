"""PanWatch ↔ marketdata 接线:DB 配置端口 + 单例 + flag 门控的报价兼容层。

- DbConfigProvider:把 DataSource 表映射成 marketdata 的 SourceConfig(实现 ConfigProvider 端口)。
- get_market_data():进程级单例(无状态 vendor + 现查 DB 的配置端口)。
- md_quote_rows():新包 MarketData.quotes 转 dict,返回 list[dict](与旧 orchestrator 输出同形)。
- md_news()/md_news_by_keyword():新包 MarketData.news/news_by_keyword 转 host NewsItem。
"""

from __future__ import annotations

import logging

from marketdata import MarketData, Quote, SourceConfig

logger = logging.getLogger(__name__)


class DbConfigProvider:
    """ConfigProvider 端口实现:从 DataSource 表按 priority 读某类型的启用源。"""

    def _query_rows(self, datatype: str) -> list:
        from src.platform.persistence.database import SessionLocal
        from src.platform.persistence.models import DataSource

        db = SessionLocal()
        try:
            return (
                db.query(DataSource)
                .filter(DataSource.type == datatype, DataSource.enabled == True)  # noqa: E712
                .order_by(DataSource.priority)
                .all()
            )
        finally:
            db.close()

    def sources_for(self, datatype: str, market: str | None) -> list[SourceConfig]:
        """按 priority 输出启用源,不额外改写顺序。

        曾经这里对「kline + US + tencent」硬编码跳过,理由是腾讯美股接口会返回 501。
        但那条跳过会**覆盖用户在数据源页配的优先级**,且实测(2026-09)腾讯美股 K 线
        9/9 成功、单次 0.2s 内;而它要退让给的 stooq 在本网络单次可挂 90s+、
        yahoo 也拿不到数据 —— 结果是美股 K 线整条链取不到数据。
        真遇到 501 时,Engine 本身会按 priority 继续失败转移,无需在此静态改写顺序。
        """
        rows = self._query_rows(datatype)
        return [
            SourceConfig(
                vendor=row.provider,
                priority=row.priority,
                enabled=True,
                config=row.config or {},
                supports_batch=bool(row.supports_batch),
            )
            for row in rows
        ]


_md: MarketData | None = None


def get_market_data() -> MarketData:
    """进程级单例。vendor 无状态、配置现查 DB,故无需失效钩子。"""
    global _md
    if _md is None:
        _md = MarketData(config=DbConfigProvider())
    return _md


def reset_market_data() -> None:
    """测试或热重载时重置单例。"""
    global _md
    _md = None


def fill_missing_names(quotes: list) -> list:
    """补齐行情里缺失的股票名称。

    扶摇(优先级最高)的 snapshot 接口**不返回名称**,引擎命中它就不会再往
    腾讯/东财兜底,导致首页、通知、盘中分析里只剩代码。这里用本地 stocks 表补名。
    """
    missing = [q for q in quotes if not str(getattr(q, "name", "") or "").strip()]
    if not missing:
        return quotes
    try:
        from src.platform.persistence.database import SessionLocal
        from src.platform.persistence.models import Stock, StockName

        db = SessionLocal()
        try:
            rows = (
                db.query(Stock.symbol, Stock.name)
                .filter(Stock.symbol.in_([q.symbol for q in missing]))
                .all()
            )
        finally:
            db.close()
        names = {str(sym): (name or "") for sym, name in rows}
        missing_after_stock = [q for q in missing if not names.get(str(q.symbol))]
        if missing_after_stock:
            try:
                cache_rows = (
                    db.query(StockName.symbol, StockName.name)
                    .filter(StockName.symbol.in_([q.symbol for q in missing_after_stock]))
                    .all()
                )
                for sym, name in cache_rows:
                    names.setdefault(str(sym), name or "")
            except Exception:  # noqa: BLE001 — 名称缓存不可用时仍保留原行情
                pass
        for q in missing:
            q.name = names.get(q.symbol, "")
    except Exception:  # noqa: BLE001 — 补名失败不影响行情主体
        pass
    return quotes


def _quote_to_row(q: Quote) -> dict:
    """marketdata.Quote → 旧 orchestrator 同形 dict。"""
    return {
        "symbol": q.symbol,
        "name": q.name,
        "market": q.market,
        "current_price": q.current_price,
        "change_pct": q.change_pct,
        "change_amount": q.change_amount,
        "prev_close": q.prev_close,
        "open_price": q.open_price,
        "high_price": q.high_price,
        "low_price": q.low_price,
        "volume": q.volume,
        "turnover": q.turnover,
        "turnover_rate": q.turnover_rate,
        "volume_ratio": q.volume_ratio,
        "pe_ratio": q.pe_ratio,
        "circulating_market_value": q.circulating_market_value,
        "total_market_value": q.total_market_value,
    }


def md_quote_rows(symbols: list[str], market: str) -> list[dict]:
    """批量报价,返回 list[dict](与旧 orchestrator 输出同形)。

    同步函数;async 调用方用 `await asyncio.to_thread(md_quote_rows, ...)`。
    """
    syms = list(symbols)
    if not syms:
        return []
    quotes = fill_missing_names(get_market_data().quotes(syms, market=market))
    return [_quote_to_row(q) for q in quotes]


def _article_to_newsitem(a):
    """marketdata.NewsArticle → host NewsItem(同名字段直拷)。

    lazy import 避免与 news_collector 的模块级循环引用(news_collector 会
    在模块级 import 本模块的 md_news)。
    """
    from src.platform.marketdata.collectors.news_collector import NewsItem

    return NewsItem(
        source=a.source,
        external_id=a.external_id,
        title=a.title,
        content=a.content,
        publish_time=a.publish_time,
        symbols=a.symbols,
        importance=a.importance,
        url=a.url,
    )


def md_news(
    symbols: list[str], since_hours: int = 2, names: dict[str, str] | None = None
) -> list:
    """聚合新闻(个股新闻 + 公告),返回 list[NewsItem](与旧 NewsCollector.fetch_all 同形)。

    host 侧可以用 datetime.now() 做 since 过滤(包内不允许偷偷调 datetime.now(),
    必须由调用方显式传 now)。

    同步函数;async 调用方用 `await asyncio.to_thread(md_news, ...)`。
    """
    from datetime import datetime, timezone

    # 包内 news vendor 的 publish_time 是 aware(UTC);这里的 now 也必须 aware,
    # 否则 since 过滤会 "can't compare offset-naive and offset-aware datetimes"。
    arts = get_market_data().news(
        list(symbols or []), since_hours=since_hours, names=names,
        now=datetime.now(timezone.utc),
    )
    return [_article_to_newsitem(a) for a in arts]


def md_news_by_keyword(keyword: str) -> list:
    """按关键词(行业/主题词)搜中文新闻,返回 list[NewsItem]。同步。"""
    arts = get_market_data().news_by_keyword(keyword)
    return [_article_to_newsitem(a) for a in arts]


def md_stock_data(symbols: list[str], market: str) -> list:
    """返回 list[StockData](旧 AkshareCollector.get_stock_data 同形)。同步。"""
    from src.platform.marketdata.models import MarketCode, StockData

    syms = list(symbols)
    if not syms:
        return []
    quotes = fill_missing_names(get_market_data().quotes(syms, market=market))
    return [StockData(
        symbol=q.symbol, name=q.name or "", market=MarketCode(q.market),
        current_price=q.current_price or 0.0, change_pct=q.change_pct or 0.0,
        change_amount=q.change_amount or 0.0, volume=q.volume or 0.0,
        turnover=q.turnover or 0.0, open_price=q.open_price or 0.0,
        high_price=q.high_price or 0.0, low_price=q.low_price or 0.0,
        prev_close=q.prev_close or 0.0) for q in quotes]
