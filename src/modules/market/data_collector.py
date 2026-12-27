"""统一数据源管理器"""

import asyncio
import logging
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable

from marketdata import PACKAGE_VENDORS_BY_TYPE, capture_errors

from src.platform.persistence.database import SessionLocal
from src.platform.persistence.models import DataSource
from src.platform.marketdata.models import MarketCode

# 数据源测试的统一样本。每个市场固定两个稳定、容易识别的代码，避免新建数据源
# 时只测到 A 股，导致港股/美股 provider 的市场路由问题直到生产才暴露。
DEFAULT_TEST_SYMBOLS_BY_MARKET: dict[str, tuple[str, str]] = {
    "CN": ("600519", "601127"),
    "HK": ("00700", "00386"),
    "US": ("AAPL", "NVDA"),
}
DEFAULT_TEST_SYMBOLS: tuple[str, ...] = tuple(
    symbol
    for symbols in DEFAULT_TEST_SYMBOLS_BY_MARKET.values()
    for symbol in symbols
)


def _mootdx_a_share_symbols(symbols: list[str]) -> list[str]:
    """mootdx 只支持 A 股：测试面板只保留沪深 A 股样本，非 A 股不再发起测试。

    用户没有配置任何 A 股代码时回退到默认 A 股样本（600519 / 601127），
    避免把全部非 A 股代码算成 mootdx 的失败。
    """
    from marketdata import Symbol

    out: list[str] = []
    seen: set[str] = set()
    for raw in symbols:
        try:
            sym = Symbol.parse(raw)
        except Exception:  # noqa: BLE001
            continue
        # tdxdata 不支持北交所（4/8/92 开头），这类也跳过。
        if sym.market.value != "CN" or not sym.code or sym.code.startswith(("4", "8", "920")):
            continue
        if sym.code in seen:
            continue
        seen.add(sym.code)
        out.append(raw)
    return out or list(DEFAULT_TEST_SYMBOLS_BY_MARKET["CN"])


logger = logging.getLogger(__name__)

# 数据源"测试"最多测多少个配置的 test_symbols(上限,防用户贴一大串把源打爆)。
# 取 10 覆盖常见配置(此前 kline/capital_flow 写死 [:3]、quote/events [:5],会把用户
# 配的第 4/6 个悄悄切掉,造成"配了 N 个只返回前几个"的意外)。
_TEST_SYMBOL_LIMIT = 10


def _recent_trading_days(*, limit: int = 5, lookback_days: int = 20) -> list[str]:
    """最近若干个 A 股交易日(YYYY-MM-DD,由近及远)。

    给"只在交易日有数据"的源自检用(如龙虎榜):拿 today 去探,周末/节假日必然是
    0 条,会把"今天休市"误报成"数据源不可用"。返回多个而非一个,是因为交易日历
    可能不含临时休市,且当日数据发布有延迟——调用方可以往前多试几天。
    日历不可用时退回"今天起往前若干自然日",保持原行为不失真。
    """
    from datetime import date, timedelta

    today = date.today()
    try:
        from src.platform.scheduling.trading_calendar import is_trading_day
    except Exception:
        return [(today - timedelta(days=i)).strftime("%Y-%m-%d") for i in range(max(1, limit))]

    days: list[str] = []
    for offset in range(max(1, lookback_days)):
        if len(days) >= max(1, limit):
            break
        day = today - timedelta(days=offset)
        try:
            if is_trading_day("CN", day):
                days.append(day.strftime("%Y-%m-%d"))
        except Exception:
            break
    return days or [today.strftime("%Y-%m-%d")]


@dataclass
class CollectorResult:
    """采集结果"""

    success: bool
    data: Any = None
    count: int = 0
    duration_ms: int = 0
    error: str = ""
    source_name: str = ""
    source_provider: str = ""
    # 本次实际执行的代码(包含未返回的数据),用于测试弹窗回显配置/默认值。
    test_symbols: list[str] = field(default_factory=list)
    # 部分成功时保留逐代码失败原因，避免无数据代码(如 APPL)静默消失。
    errors: list[dict[str, str]] = field(default_factory=list)


@dataclass
class CollectorLog:
    """采集日志"""

    timestamp: datetime
    source_name: str
    source_type: str
    action: str  # "start" / "success" / "error"
    message: str
    duration_ms: int = 0
    count: int = 0


class DataCollectorManager:
    """
    统一数据源管理器

    提供统一的数据采集接口，支持：
    - 从数据库配置加载数据源
    - 记录采集日志
    - 批量/单个采集
    """

    # 数据源类型 -> (provider -> 采集器工厂)
    COLLECTOR_FACTORIES: dict[str, dict[str, Callable]] = {}

    def __init__(self):
        self.logs: list[CollectorLog] = []
        self._register_collectors()

    def _register_collectors(self):
        """注册所有采集器"""
        from src.platform.marketdata.collectors.kline_collector import KlineCollector
        from src.platform.marketdata.collectors.capital_flow_collector import CapitalFlowCollector
        from src.platform.marketdata.collectors.events_collector import EastMoneyEventsCollector

        self.COLLECTOR_FACTORIES = {
            "kline": {
                "tencent": lambda cfg: ("tencent", KlineCollector),
            },
            "capital_flow": {
                "eastmoney": lambda cfg: CapitalFlowCollector(MarketCode.CN),
            },
            "chart": {
                "xueqiu": lambda cfg: ("xueqiu", cfg),
                "eastmoney": lambda cfg: ("eastmoney", cfg),
            },
            "events": {
                "eastmoney": lambda cfg: EastMoneyEventsCollector(),
            },
        }

    def _log(
        self,
        source_name: str,
        source_type: str,
        action: str,
        message: str,
        duration_ms: int = 0,
        count: int = 0,
    ):
        """记录日志"""
        log = CollectorLog(
            timestamp=datetime.now(),
            source_name=source_name,
            source_type=source_type,
            action=action,
            message=message,
            duration_ms=duration_ms,
            count=count,
        )
        self.logs.append(log)

        # 同时输出到 logger:error 走 WARNING；start/success 是底层心跳,降到 DEBUG。
        # UI 日志板始终从 self.logs 读完整记录,不受这里影响。
        if action == "error":
            logger.warning(f"[{source_name}] {message}")
        else:
            logger.debug(f"[{source_name}] {message}")

    def get_logs(self) -> list[dict]:
        """获取日志（用于 UI 展示）"""
        return [
            {
                "timestamp": log.timestamp.strftime("%H:%M:%S"),
                "source_name": log.source_name,
                "source_type": log.source_type,
                "action": log.action,
                "message": log.message,
                "duration_ms": log.duration_ms,
                "count": log.count,
            }
            for log in self.logs
        ]

    def clear_logs(self):
        """清空日志"""
        self.logs = []

    def get_enabled_sources(self, source_type: str) -> list[DataSource]:
        """获取指定类型的已启用数据源"""
        db = SessionLocal()
        try:
            return (
                db.query(DataSource)
                .filter(DataSource.type == source_type, DataSource.enabled == True)
                .order_by(DataSource.priority)
                .all()
            )
        finally:
            db.close()

    def get_source_by_id(self, source_id: int) -> DataSource | None:
        """根据 ID 获取数据源"""
        db = SessionLocal()
        try:
            return db.query(DataSource).filter(DataSource.id == source_id).first()
        finally:
            db.close()

    def _get_stock_names(self, symbols: list[str]) -> dict[str, str]:
        """获取股票代码到名称的映射"""
        from src.platform.persistence.models import Stock

        # 默认测试股票名称映射
        default_names = {
            "601127": "赛力斯",
            "600519": "贵州茅台",
            "000001": "平安银行",
            "000858": "五粮液",
            "300750": "宁德时代",
        }

        db = SessionLocal()
        try:
            stocks = db.query(Stock).filter(Stock.symbol.in_(symbols)).all()
            result = {s.symbol: s.name for s in stocks}

            # 对于数据库中没有的股票，使用默认名称
            for symbol in symbols:
                if symbol not in result and symbol in default_names:
                    result[symbol] = default_names[symbol]

            return result
        except Exception as e:
            logger.warning(f"获取股票名称失败: {e}")
            # 返回默认名称
            return {s: default_names.get(s, s) for s in symbols if s in default_names}
        finally:
            db.close()

    async def collect_news(
        self, symbols: list[str], hours: int = 12
    ) -> CollectorResult:
        """采集新闻（使用所有已启用的新闻数据源）"""
        from src.platform.marketdata.collectors.news_collector import NewsCollector

        start_time = datetime.now()
        self._log("新闻采集", "news", "start", f"开始采集 {len(symbols)} 只股票的新闻")

        try:
            collector = NewsCollector.from_database()
            news_list = await collector.fetch_all(symbols=symbols, since_hours=hours)

            duration_ms = int((datetime.now() - start_time).total_seconds() * 1000)
            self._log(
                "新闻采集",
                "news",
                "success",
                f"采集完成，共 {len(news_list)} 条",
                duration_ms=duration_ms,
                count=len(news_list),
            )

            return CollectorResult(
                success=True,
                data=news_list,
                count=len(news_list),
                duration_ms=duration_ms,
            )
        except Exception as e:
            duration_ms = int((datetime.now() - start_time).total_seconds() * 1000)
            self._log("新闻采集", "news", "error", str(e), duration_ms=duration_ms)
            return CollectorResult(success=False, error=str(e), duration_ms=duration_ms)

    async def collect_kline(
        self, symbol: str, market: str = "CN", days: int = 60
    ) -> CollectorResult:
        """采集 K 线数据"""
        from src.platform.marketdata.collectors.kline_collector import KlineCollector
        from src.platform.marketdata.models import MarketCode

        start_time = datetime.now()
        self._log("K线数据", "kline", "start", f"获取 {symbol} 的 K 线数据")

        try:
            market_code = MarketCode(market)
            collector = KlineCollector(market_code)
            summary = collector.get_kline_summary(symbol)

            duration_ms = int((datetime.now() - start_time).total_seconds() * 1000)

            if summary.get("error"):
                self._log(
                    "K线数据",
                    "kline",
                    "error",
                    summary["error"],
                    duration_ms=duration_ms,
                )
                return CollectorResult(
                    success=False, error=summary["error"], duration_ms=duration_ms
                )

            self._log(
                "K线数据",
                "kline",
                "success",
                f"获取成功，最新收盘价 {summary.get('last_close', 'N/A')}",
                duration_ms=duration_ms,
            )

            return CollectorResult(
                success=True,
                data=summary,
                count=1,
                duration_ms=duration_ms,
            )
        except Exception as e:
            duration_ms = int((datetime.now() - start_time).total_seconds() * 1000)
            self._log("K线数据", "kline", "error", str(e), duration_ms=duration_ms)
            return CollectorResult(success=False, error=str(e), duration_ms=duration_ms)

    async def collect_capital_flow(self, symbol: str) -> CollectorResult:
        """采集资金流向"""
        from src.platform.marketdata.collectors.capital_flow_collector import CapitalFlowCollector

        start_time = datetime.now()
        self._log("资金流向", "capital_flow", "start", f"获取 {symbol} 的资金流向")

        try:
            collector = CapitalFlowCollector(MarketCode.CN)
            data = collector.get_capital_flow(symbol)

            duration_ms = int((datetime.now() - start_time).total_seconds() * 1000)

            if not data:
                self._log(
                    "资金流向",
                    "capital_flow",
                    "error",
                    "无数据",
                    duration_ms=duration_ms,
                )
                return CollectorResult(
                    success=False, error="无数据", duration_ms=duration_ms
                )

            self._log(
                "资金流向",
                "capital_flow",
                "success",
                f"获取成功，主力净流入 {data.main_net_inflow / 10000:.2f}万",
                duration_ms=duration_ms,
            )

            return CollectorResult(
                success=True,
                data=data,
                count=1,
                duration_ms=duration_ms,
            )
        except Exception as e:
            duration_ms = int((datetime.now() - start_time).total_seconds() * 1000)
            self._log(
                "资金流向", "capital_flow", "error", str(e), duration_ms=duration_ms
            )
            return CollectorResult(success=False, error=str(e), duration_ms=duration_ms)

    async def collect_quote(self, symbols: list[str]) -> CollectorResult:
        """采集实时行情"""
        from src.platform.marketdata.marketdata_client import md_stock_data

        start_time = datetime.now()
        self._log("实时行情", "quote", "start", f"获取 {len(symbols)} 只股票的行情")

        try:
            stocks = await asyncio.to_thread(md_stock_data, symbols, MarketCode.CN.value)

            duration_ms = int((datetime.now() - start_time).total_seconds() * 1000)
            self._log(
                "实时行情",
                "quote",
                "success",
                f"获取成功，共 {len(stocks)} 只",
                duration_ms=duration_ms,
                count=len(stocks),
            )

            return CollectorResult(
                success=True,
                data=stocks,
                count=len(stocks),
                duration_ms=duration_ms,
            )
        except Exception as e:
            duration_ms = int((datetime.now() - start_time).total_seconds() * 1000)
            self._log("实时行情", "quote", "error", str(e), duration_ms=duration_ms)
            return CollectorResult(success=False, error=str(e), duration_ms=duration_ms)

    async def test_source(self, source: DataSource) -> CollectorResult:
        """测试单个数据源"""
        test_symbols = source.test_symbols or list(DEFAULT_TEST_SYMBOLS)
        if source.provider == "mootdx" and source.type in ("kline", "quote"):
            # mootdx 只支持 A 股；不要拿港股/美股样本测试它，也不要在结果里报它们的"无数据"。
            test_symbols = _mootdx_a_share_symbols(test_symbols)

        start_time = datetime.now()
        self._log(
            source.name,
            source.type,
            "start",
            f"开始测试，测试股票: {','.join(test_symbols)}",
        )

        try:
            # 收集 vendor/market_get 的真实失败原因,失败时透到 UI(而不是笼统的"无数据")
            with capture_errors() as errs:
                result = await self._test_source_impl(source, test_symbols)
            result.test_symbols = list(test_symbols)
            if not result.success and errs:
                # 去重保序 + 截断,拼成真因;若原本已有更具体的 error(如"provider 无对应 vendor")保留在前
                seen: dict[str, None] = {}
                for m in errs:
                    seen.setdefault(m, None)
                detail = "; ".join(list(seen)[:8])
                generic = {"", "无数据", "获取行情失败", "获取 K 线数据失败", "获取资金流向失败",
                           "未获取到新闻数据", "未获取到快讯数据", "未获取到基本面数据",
                           "未获取到龙虎榜数据", "未获取到融资融券数据", "未获取到股东数据",
                           "未获取到分红数据", "未获取到北向资金数据"}
                result.error = detail if (result.error or "") in generic else f"{result.error};真因: {detail}"
            duration_ms = int((datetime.now() - start_time).total_seconds() * 1000)

            if result.success:
                self._log(
                    source.name,
                    source.type,
                    "success",
                    f"测试成功，获取到 {result.count} 条数据",
                    duration_ms=duration_ms,
                    count=result.count,
                )
            else:
                self._log(
                    source.name,
                    source.type,
                    "error",
                    result.error,
                    duration_ms=duration_ms,
                )

            result.duration_ms = duration_ms
            result.source_name = source.name
            result.source_provider = source.provider
            return result

        except Exception as e:
            duration_ms = int((datetime.now() - start_time).total_seconds() * 1000)
            self._log(
                source.name, source.type, "error", str(e), duration_ms=duration_ms
            )
            return CollectorResult(
                success=False,
                error=str(e),
                duration_ms=duration_ms,
                source_name=source.name,
                source_provider=source.provider,
                test_symbols=list(test_symbols),
            )

    async def _test_source_impl(
        self, source: DataSource, test_symbols: list[str]
    ) -> CollectorResult:
        """测试数据源的具体实现"""
        if source.type == "news":
            return await self._test_news_source(source, test_symbols)

        elif source.type == "kline":
            # 按 provider 路由到对应 Provider,而不是写死走 tencent (KlineCollector)。
            # Tushare/YFinance 的 token 等配置从 source.config 注入。
            return await self._test_kline_source(source, test_symbols)

        elif source.type == "capital_flow":
            from src.platform.marketdata.collectors.capital_flow_collector import CapitalFlowCollector

            collector = CapitalFlowCollector(MarketCode.CN)
            results = []
            for symbol in test_symbols[:_TEST_SYMBOL_LIMIT]:
                # get_capital_flow 是同步阻塞调用,必须下线程 —— 直接在协程里调会堵死
                # 事件循环,体检跑一次就够让整个服务失去响应(见 _test_kline_source 注释)。
                data = await asyncio.to_thread(collector.get_capital_flow, symbol)
                if data:
                    results.append(
                        {
                            "symbol": symbol,
                            "name": data.name,
                            "main_net": data.main_net_inflow,
                            "main_pct": data.main_net_inflow_pct,
                        }
                    )

            return CollectorResult(
                success=len(results) > 0,
                data=results,
                count=len(results),
                error="" if results else "获取资金流向失败",
            )

        elif source.type == "quote":
            # 按 provider 路由到对应 Provider,Tushare(暂无 quote)/YFinance 可正确测到。
            return await self._test_quote_source(source, test_symbols)

        elif source.type == "discovery":
            # 市场级、非 symbol 模型:拉一次板块榜单即验证连通与格式。
            return await self._test_discovery_source(source)

        elif source.type == "chart":
            from src.platform.marketdata.collectors.screenshot_collector import ScreenshotCollector
            import base64

            collector = ScreenshotCollector(config={"extra_wait_ms": 3000})
            try:
                symbol = test_symbols[0] if test_symbols else "601127"
                screenshot = await collector.capture(
                    symbol=symbol,
                    name="测试",
                    market="CN",
                    provider=source.provider,
                )
                if screenshot and screenshot.exists:
                    with open(screenshot.filepath, "rb") as f:
                        img_base64 = base64.b64encode(f.read()).decode("utf-8")
                    return CollectorResult(
                        success=True,
                        data={"image": f"data:image/png;base64,{img_base64}"},
                        count=1,
                    )
                return CollectorResult(success=False, error="截图失败")
            finally:
                await collector.close()

        elif source.type == "events":
            from src.platform.marketdata.collectors.events_collector import EastMoneyEventsCollector

            from datetime import timedelta

            # Use a longer window for tests to avoid "recently empty" false negatives.
            # This is only for connectivity/format validation, not for production logic.
            lookback_days = 365
            since = datetime.now() - timedelta(days=lookback_days)
            if source.provider == "eastmoney":
                cfg = source.config or {}
                collector = EastMoneyEventsCollector(
                    timeout_s=cfg.get("timeout_s", 10.0),
                    connect_timeout_s=cfg.get("connect_timeout_s"),
                    verify_ssl=cfg.get("verify_ssl", False),
                    proxy=cfg.get("proxy"),
                    retries=cfg.get("retries", 1),
                    backoff_s=cfg.get("backoff_s", 0.6),
                )
                items = await collector.fetch_events(
                    symbols=test_symbols[:_TEST_SYMBOL_LIMIT],
                    since=since,
                    page_size=100,
                )
                if not items and getattr(collector, "last_error", None):
                    return CollectorResult(
                        success=False,
                        data=[],
                        count=0,
                        error=str(collector.last_error),
                    )
                return CollectorResult(
                    success=len(items) > 0,
                    data=[
                        {
                            "title": i.title[:80],
                            "time": i.publish_time.strftime("%m-%d %H:%M"),
                            "event_type": i.event_type,
                        }
                        for i in items[:10]
                    ],
                    count=len(items),
                    error=""
                    if items
                    else f"未获取到事件数据（lookback={lookback_days}d）",
                )

        elif source.type == "flash_news":
            return await self._test_flash_news_source(source)

        elif source.type == "fundamentals":
            return await self._test_fundamentals_source(source)

        elif source.type == "dragon_tiger":
            return await self._test_dragon_tiger_source(source)

        elif source.type == "margin":
            return await self._test_margin_source(source)

        elif source.type == "shareholders":
            return await self._test_shareholders_source(source)

        elif source.type == "dividend":
            return await self._test_dividend_source(source)

        elif source.type == "northbound":
            return await self._test_northbound_source(source)

        return CollectorResult(
            success=False, error=f"不支持的数据源类型: {source.type}"
        )

    # 包内 kline/quote/flash_news/fundamentals Engine 各自只注册了这些 vendor(权威来源见 marketdata.PACKAGE_VENDORS_BY_TYPE)。
    # provider 不在这个集合里 = 包内没实现该源,测试应给出明确 error,不能构造 Engine 硬跑。
    _NEWS_PACKAGE_VENDORS = PACKAGE_VENDORS_BY_TYPE["news"]
    _KLINE_PACKAGE_VENDORS = PACKAGE_VENDORS_BY_TYPE["kline"]
    _QUOTE_PACKAGE_VENDORS = PACKAGE_VENDORS_BY_TYPE["quote"]
    _FLASH_NEWS_PACKAGE_VENDORS = PACKAGE_VENDORS_BY_TYPE["flash_news"]
    _FUNDAMENTALS_PACKAGE_VENDORS = PACKAGE_VENDORS_BY_TYPE["fundamentals"]
    _DRAGON_TIGER_PACKAGE_VENDORS = PACKAGE_VENDORS_BY_TYPE["dragon_tiger"]
    _MARGIN_PACKAGE_VENDORS = PACKAGE_VENDORS_BY_TYPE["margin"]
    _SHAREHOLDERS_PACKAGE_VENDORS = PACKAGE_VENDORS_BY_TYPE["shareholders"]
    _DIVIDEND_PACKAGE_VENDORS = PACKAGE_VENDORS_BY_TYPE["dividend"]
    _NORTHBOUND_PACKAGE_VENDORS = PACKAGE_VENDORS_BY_TYPE["northbound"]

    async def _test_kline_source(
        self, source: DataSource, test_symbols: list[str]
    ) -> CollectorResult:
        """按 provider 测试 K 线源:走 marketdata 包的单源 Engine(仅该 vendor,不串备份链)。

        测试需要的是"这个 provider 自己工作正常",不是"整条主备链有 fallback 能跑通",
        所以用只含这一个 vendor 的 StaticConfigProvider 隔离测试指定源。
        """
        from marketdata import MarketData, SourceConfig, StaticConfigProvider, Symbol

        if source.provider not in self._KLINE_PACKAGE_VENDORS:
            return CollectorResult(
                success=False,
                error=f"provider {source.provider} 无对应 vendor，包内未实现该 K 线源",
            )

        if source.provider == "mootdx":
            from marketdata.vendors.mootdx import missing_dependency_error

            dep_error = missing_dependency_error()
            if dep_error:
                return CollectorResult(success=False, error=dep_error)

        cfg = source.config or {}
        results = []
        errors: list[dict[str, str]] = []
        first_error = ""

        if source.provider == "mootdx":
            # 直接调 mootdx vendor：既能验证它自己的 m5 取数，也能把
            # 超时/解析错误/空数据等真实原因原样带到测试面板（Engine 会把异常吞成空列表）。
            from marketdata.vendors.mootdx import MootdxKlineVendor, last_failure

            vendor = MootdxKlineVendor()
            for symbol in test_symbols[:_TEST_SYMBOL_LIMIT]:
                try:
                    bars = await asyncio.to_thread(
                        vendor.fetch,
                        [Symbol.parse(symbol)],
                        {**cfg, "period": "m5", "days": 5},
                    )
                except Exception as e:  # noqa: BLE001
                    message = str(e) or type(e).__name__
                    errors.append({"symbol": symbol, "market": "CN", "error": message})
                    if not first_error:
                        first_error = message
                    continue
                if bars:
                    last = bars[-1]
                    results.append(
                        {
                            "symbol": symbol,
                            "last_close": last.close,
                            "last_date": last.date,
                            "count": len(bars),
                        }
                    )
                else:
                    failure = last_failure()
                    message = str(failure) if failure else "空数据：节点未返回分钟 K 线"
                    errors.append({"symbol": symbol, "market": "CN", "error": message})
                    if not first_error:
                        first_error = message
            return CollectorResult(
                success=len(results) > 0,
                data=results,
                count=len(results),
                error="" if results else (first_error or "获取 K 线数据失败"),
                errors=errors,
            )

        md = MarketData(
            config=StaticConfigProvider(
                {"kline": [SourceConfig(vendor=source.provider, config=cfg, enabled=True)]}
            )
        )
        for symbol in test_symbols[:_TEST_SYMBOL_LIMIT]:
            market = Symbol.parse(symbol).market.value
            try:
                # md.klines 是同步阻塞调用(包内 vendor 都是同步的),必须下线程。
                # 直接在协程里调会堵死事件循环:自检跑一次,整个服务在探测期间
                # 失去响应 —— 前端每项 30s 超时全变红,其它接口也一起挂。
                bars = await asyncio.to_thread(md.klines, symbol, market=market, days=30)
                if bars:
                    last = bars[-1]
                    results.append(
                        {
                            "symbol": symbol,
                            "last_close": last.close,
                            "last_date": last.date,
                            "count": len(bars),
                        }
                    )
                elif not first_error:
                    first_error = "无数据"
                if not bars:
                    errors.append({"symbol": symbol, "market": market, "error": "无数据"})
            except Exception as e:
                errors.append({"symbol": symbol, "market": market, "error": str(e)})
                if not first_error:
                    first_error = str(e)

        return CollectorResult(
            success=len(results) > 0,
            data=results,
            count=len(results),
            error="" if results else (first_error or "获取 K 线数据失败"),
            errors=errors,
        )

    async def _test_quote_source(
        self, source: DataSource, test_symbols: list[str]
    ) -> CollectorResult:
        """按 provider 测试行情源:走 marketdata 包的单源 Engine(仅该 vendor,不串备份链)。"""
        from marketdata import MarketData, SourceConfig, StaticConfigProvider, Symbol

        from src.platform.marketdata.marketdata_client import _quote_to_row

        if source.provider not in self._QUOTE_PACKAGE_VENDORS:
            return CollectorResult(
                success=False,
                error=f"provider {source.provider} 无对应 vendor，包内未实现该行情源",
            )

        if source.provider == "mootdx":
            from marketdata.vendors.mootdx import missing_dependency_error

            dep_error = missing_dependency_error()
            if dep_error:
                return CollectorResult(success=False, error=dep_error)

        cfg = source.config or {}
        symbols = [Symbol.parse(s) for s in test_symbols[:_TEST_SYMBOL_LIMIT]]

        if source.provider == "mootdx":
            # 直接调 vendor 保留真实的超时/解析/空数据失败原因（Engine 会吞成空 list）。
            from marketdata.vendors.mootdx import MootdxQuoteVendor, last_failure

            vendor = MootdxQuoteVendor()
            try:
                quotes = await asyncio.to_thread(vendor.fetch, symbols, cfg)
            except Exception as e:  # noqa: BLE001
                message = str(e) or type(e).__name__
                return CollectorResult(
                    success=False,
                    data=[],
                    count=0,
                    error=message,
                    errors=[
                        {"symbol": sym.code, "market": sym.market.value, "error": message}
                        for sym in symbols
                    ],
                )
            rows = [_quote_to_row(q) for q in quotes]
            got = {row["symbol"] for row in rows}
            failure = last_failure()
            missing_reason = str(failure) if failure else "空数据：节点未返回报价"
            errors = [
                {"symbol": sym.code, "market": sym.market.value, "error": missing_reason}
                for sym in symbols
                if sym.code not in got
            ]
            return CollectorResult(
                success=len(rows) > 0,
                data=[
                    {
                        "symbol": row["symbol"],
                        "name": row["name"],
                        "price": row["current_price"],
                        "change_pct": row["change_pct"],
                    }
                    for row in rows
                ],
                count=len(rows),
                error="" if rows else (missing_reason or "获取行情失败"),
                errors=errors,
            )

        md = MarketData(
            config=StaticConfigProvider(
                {"quote": [SourceConfig(vendor=source.provider, config=cfg, enabled=True)]}
            )
        )

        try:
            # 同 _test_kline_source:同步调用下线程,避免堵住事件循环。
            quotes = await asyncio.to_thread(md.quotes, list(test_symbols[:_TEST_SYMBOL_LIMIT]))
        except Exception as e:
            return CollectorResult(success=False, error=str(e))

        rows = [_quote_to_row(q) for q in quotes]
        return CollectorResult(
            success=len(rows) > 0,
            data=[
                {
                    "symbol": row["symbol"],
                    "name": row["name"],
                    "price": row["current_price"],
                    "change_pct": row["change_pct"],
                }
                for row in rows
            ],
            count=len(rows),
            error="" if rows else "获取行情失败",
        )

    async def _test_discovery_source(self, source: DataSource) -> CollectorResult:
        """按 provider 测试板块/榜单源:拉一次行业板块榜单。

        discovery 是市场级、非 symbol 模型,不传测试标的。只验证该 provider 对应的
        vendor 存在且能返回板块数据——这是"板块页是否有真实数据"的直接判据。
        """
        from marketdata.vendors.discovery import DISCOVERY_VENDOR_CLASSES

        from src.platform.marketdata.collectors.discovery_collector import (
            EastMoneyDiscoveryCollector,
        )

        if source.provider not in DISCOVERY_VENDOR_CLASSES:
            return CollectorResult(
                success=False,
                error=f"provider {source.provider} 无对应 vendor，包内未实现该榜单源",
            )

        cfg = source.config or {}
        collector = EastMoneyDiscoveryCollector(
            proxy=cfg.get("proxy"), provider=source.provider
        )
        try:
            boards = await collector.fetch_hot_boards(market="CN", mode="gainers", limit=5)
        except Exception as e:
            return CollectorResult(success=False, error=str(e))

        return CollectorResult(
            success=len(boards) > 0,
            data=[
                {
                    "code": b.code,
                    "name": b.name,
                    "change_pct": b.change_pct,
                }
                for b in boards
            ],
            count=len(boards),
            error="" if boards else "获取板块榜单失败",
        )

    async def _test_news_source(
        self, source: DataSource, test_symbols: list[str]
    ) -> CollectorResult:
        """按 provider 测试新闻源:走 marketdata 包的单源 Engine(仅该 vendor,不聚合其它源)。

        新闻是按 symbol 的数据;eastmoney_news 用股票名称搜索(效果远好于代码搜索),
        所以这里取测试股票的名称映射一并传入。capture_errors 已在 test_source 外层
        包着,失败时会自动透真因（含雪球 WAF 拦截）。
        """
        from marketdata import MarketData, SourceConfig, StaticConfigProvider

        if source.provider not in self._NEWS_PACKAGE_VENDORS:
            return CollectorResult(
                success=False,
                error=f"provider {source.provider} 无对应 vendor，包内未实现该新闻源",
            )

        cfg = source.config or {}
        md = MarketData(
            config=StaticConfigProvider(
                {"news": [SourceConfig(vendor=source.provider, config=cfg, enabled=True)]}
            )
        )

        names = self._get_stock_names(test_symbols)

        try:
            # 包内 news publish_time 是 aware(UTC),now 也须 aware,否则 since 过滤崩
            from datetime import timezone
            news = await asyncio.to_thread(
                md.news, test_symbols, names=names,
                now=datetime.now(timezone.utc),
            )
        except Exception as e:
            return CollectorResult(success=False, error=str(e))

        return CollectorResult(
            success=len(news) > 0,
            data=[
                {
                    "title": n.title[:60],
                    "time": n.publish_time.strftime("%m-%d %H:%M"),
                }
                for n in news[:10]
            ],
            count=len(news),
            error="" if news else "未获取到新闻数据",
        )

    async def _test_flash_news_source(self, source: DataSource) -> CollectorResult:
        """按 provider 测试快讯源:走 marketdata 包的单源 Engine(仅该 vendor,不串备份链)。

        快讯是市场级数据(7×24 电报),不按 symbols 过滤,所以不传 test_symbols。
        """
        from marketdata import MarketData, SourceConfig, StaticConfigProvider

        if source.provider not in self._FLASH_NEWS_PACKAGE_VENDORS:
            return CollectorResult(
                success=False,
                error=f"provider {source.provider} 无对应 vendor，包内未实现该快讯源",
            )

        cfg = source.config or {}
        md = MarketData(
            config=StaticConfigProvider(
                {"flash_news": [SourceConfig(vendor=source.provider, config=cfg, enabled=True)]}
            )
        )

        try:
            items = await asyncio.to_thread(md.flash_news, limit=20)
        except Exception as e:
            return CollectorResult(success=False, error=str(e))

        return CollectorResult(
            success=len(items) > 0,
            data=[
                {
                    "title": i.title[:80],
                    "time": i.publish_time.strftime("%m-%d %H:%M"),
                    "symbols": i.symbols,
                }
                for i in items[:10]
            ],
            count=len(items),
            error="" if items else "未获取到快讯数据",
        )

    async def _test_fundamentals_source(self, source: DataSource) -> CollectorResult:
        """按 provider 测试基本面源:走 marketdata 包的单源 Engine(仅该 vendor,不串备份链)。

        基本面是按 symbol 的数据(与市场级 flash_news 不同),测试必须显式配置
        test_symbols,不套用全局默认股票,配置缺失时直接给出明确 error。
        """
        from marketdata import MarketData, SourceConfig, StaticConfigProvider

        if source.provider not in self._FUNDAMENTALS_PACKAGE_VENDORS:
            return CollectorResult(
                success=False,
                error=f"provider {source.provider} 无对应 vendor，包内未实现该基本面源",
            )

        syms = list(source.test_symbols or [])[:5]
        if not syms:
            return CollectorResult(success=False, error="请配置测试股票代码")

        cfg = source.config or {}
        md = MarketData(
            config=StaticConfigProvider(
                {
                    "fundamentals": [
                        SourceConfig(vendor=source.provider, config=cfg, enabled=True)
                    ]
                }
            )
        )

        try:
            items = await asyncio.to_thread(md.fundamentals, syms)
        except Exception as e:
            return CollectorResult(success=False, error=str(e))

        return CollectorResult(
            success=len(items) > 0,
            data=[
                {
                    "symbol": i.symbol,
                    "name": i.name,
                    "pe_ttm": i.pe_ttm,
                    "pb": i.pb,
                    "roe": i.roe,
                }
                for i in items[:10]
            ],
            count=len(items),
            error="" if items else "未获取到基本面数据",
        )

    async def _test_dragon_tiger_source(self, source: DataSource) -> CollectorResult:
        """测试龙虎榜源:走 marketdata 包的单源 Engine(仅该 vendor,不串备份链)。

        龙虎榜是市场级数据(不按 symbols 过滤),但需要指定交易日。探测取
        ``source.config.test_date``;未配置时从最近交易日往前试几天,任一有数据
        即视为可用 —— 原因见下方注释。
        """
        from marketdata import MarketData, SourceConfig, StaticConfigProvider

        if source.provider not in self._DRAGON_TIGER_PACKAGE_VENDORS:
            return CollectorResult(
                success=False,
                error=f"provider {source.provider} 无对应 vendor，包内未实现该龙虎榜源",
            )

        cfg = source.config or {}
        md = MarketData(
            config=StaticConfigProvider(
                {
                    "dragon_tiger": [
                        SourceConfig(vendor=source.provider, config=cfg, enabled=True)
                    ]
                }
            )
        )

        # 默认不取"今天":龙虎榜只在交易日有数据,周末/节假日跑 today 必然是 0 条,
        # 会把"今天休市"误报成"数据源不可用"。而且仅仅回退到"最近交易日"还不够:
        # ① 交易日历可能不含临时休市(实测 2026-09-25 中秋,日历仍标为交易日);
        # ② 当日榜单要收盘后才发布,盘中探测同样为空。
        # 故从最近交易日往前连试几天,任一有数据即判定该源可用。
        explicit = (cfg.get("test_date") or "").strip()
        candidates = [explicit] if explicit else _recent_trading_days(limit=5)

        items: list = []
        last_error = ""
        for test_date in candidates:
            try:
                items = await asyncio.to_thread(md.dragon_tiger, date=test_date)
            except Exception as e:
                last_error = str(e)
                items = []
            if items:
                break

        if not items and last_error:
            return CollectorResult(success=False, error=last_error)

        tried = "、".join(candidates)
        return CollectorResult(
            success=len(items) > 0,
            data=[
                {
                    "symbol": i.symbol,
                    "name": i.name,
                    "net_buy": i.net_buy,
                }
                for i in items[:10]
            ],
            count=len(items),
            error=""
            if items
            else f"未获取到龙虎榜数据（已试 {tried}；可在 config.test_date 指定交易日）",
        )

    async def _test_margin_source(self, source: DataSource) -> CollectorResult:
        """测试融资融券源:走 marketdata 包的单源 Engine(仅该 vendor,不串备份链)。

        融资融券是按 symbol 的数据,测试必须显式配置 test_symbols。
        """
        from marketdata import MarketData, SourceConfig, StaticConfigProvider

        if source.provider not in self._MARGIN_PACKAGE_VENDORS:
            return CollectorResult(
                success=False,
                error=f"provider {source.provider} 无对应 vendor，包内未实现该融资融券源",
            )

        syms = list(source.test_symbols or [])[:5]
        if not syms:
            return CollectorResult(success=False, error="请配置测试股票代码")

        cfg = source.config or {}
        md = MarketData(
            config=StaticConfigProvider(
                {"margin": [SourceConfig(vendor=source.provider, config=cfg, enabled=True)]}
            )
        )

        try:
            items = await asyncio.to_thread(md.margin, syms)
        except Exception as e:
            return CollectorResult(success=False, error=str(e))

        return CollectorResult(
            success=len(items) > 0,
            data=[
                {
                    "symbol": i.symbol,
                    "date": i.date,
                    "total_balance": i.total_balance,
                }
                for i in items[:10]
            ],
            count=len(items),
            error="" if items else "未获取到融资融券数据",
        )

    async def _test_shareholders_source(self, source: DataSource) -> CollectorResult:
        """测试股东户数源:走 marketdata 包的单源 Engine(仅该 vendor,不串备份链)。

        股东户数是按 symbol 的数据,测试必须显式配置 test_symbols。
        """
        from marketdata import MarketData, SourceConfig, StaticConfigProvider

        if source.provider not in self._SHAREHOLDERS_PACKAGE_VENDORS:
            return CollectorResult(
                success=False,
                error=f"provider {source.provider} 无对应 vendor，包内未实现该股东户数源",
            )

        syms = list(source.test_symbols or [])[:5]
        if not syms:
            return CollectorResult(success=False, error="请配置测试股票代码")

        cfg = source.config or {}
        md = MarketData(
            config=StaticConfigProvider(
                {
                    "shareholders": [
                        SourceConfig(vendor=source.provider, config=cfg, enabled=True)
                    ]
                }
            )
        )

        try:
            items = await asyncio.to_thread(md.shareholders, syms)
        except Exception as e:
            return CollectorResult(success=False, error=str(e))

        return CollectorResult(
            success=len(items) > 0,
            data=[
                {
                    "symbol": i.symbol,
                    "report_date": i.report_date,
                    "holder_num": i.holder_num,
                }
                for i in items[:10]
            ],
            count=len(items),
            error="" if items else "未获取到股东户数数据",
        )

    async def _test_dividend_source(self, source: DataSource) -> CollectorResult:
        """测试分红源:走 marketdata 包的单源 Engine(仅该 vendor,不串备份链)。

        分红是按 symbol 的数据,测试必须显式配置 test_symbols。
        """
        from marketdata import MarketData, SourceConfig, StaticConfigProvider

        if source.provider not in self._DIVIDEND_PACKAGE_VENDORS:
            return CollectorResult(
                success=False,
                error=f"provider {source.provider} 无对应 vendor，包内未实现该分红源",
            )

        syms = list(source.test_symbols or [])[:5]
        if not syms:
            return CollectorResult(success=False, error="请配置测试股票代码")

        cfg = source.config or {}
        md = MarketData(
            config=StaticConfigProvider(
                {"dividend": [SourceConfig(vendor=source.provider, config=cfg, enabled=True)]}
            )
        )

        try:
            items = await asyncio.to_thread(md.dividend, syms)
        except Exception as e:
            return CollectorResult(success=False, error=str(e))

        return CollectorResult(
            success=len(items) > 0,
            data=[
                {
                    "symbol": i.symbol,
                    "ex_date": i.ex_date,
                    "dividend_per_share": i.dividend_per_share,
                }
                for i in items[:10]
            ],
            count=len(items),
            error="" if items else "未获取到分红数据",
        )

    async def _test_northbound_source(self, source: DataSource) -> CollectorResult:
        """测试北向资金源:走 marketdata 包的单源 Engine(仅该 vendor,不串备份链)。

        北向资金是市场级数据(7×24 资金流),不按 symbols 过滤,所以不传 test_symbols。
        """
        from marketdata import MarketData, SourceConfig, StaticConfigProvider

        if source.provider not in self._NORTHBOUND_PACKAGE_VENDORS:
            return CollectorResult(
                success=False,
                error=f"provider {source.provider} 无对应 vendor，包内未实现该北向资金源",
            )

        cfg = source.config or {}
        md = MarketData(
            config=StaticConfigProvider(
                {
                    "northbound": [
                        SourceConfig(vendor=source.provider, config=cfg, enabled=True)
                    ]
                }
            )
        )

        try:
            items = await asyncio.to_thread(md.northbound)
        except Exception as e:
            return CollectorResult(success=False, error=str(e))

        return CollectorResult(
            success=len(items) > 0,
            data=[
                {
                    "date": i.date,
                    "hgt_net": i.hgt_net,
                    "total_net": i.total_net,
                }
                for i in items[:10]
            ],
            count=len(items),
            error="" if items else "未获取到北向资金数据",
        )


# 全局单例
_manager: DataCollectorManager | None = None


def get_collector_manager() -> DataCollectorManager:
    """获取全局数据源管理器"""
    global _manager
    if _manager is None:
        _manager = DataCollectorManager()
    return _manager
