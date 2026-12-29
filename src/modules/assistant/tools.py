"""PanWatch business adapters for the framework-free PanAgent runtime."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import asdict, is_dataclass
from datetime import UTC, datetime
from typing import Any

from pan_agent import (
    RunRequest,
    ToolExposure,
    ToolRegistry,
    ToolResult,
    ToolRisk,
    ToolSpec,
)
from sqlalchemy.orm import Session

from src.modules.market.price_alert_service import (
    compact_alert_rule,
    create_alert_rule,
    delete_alert_rule,
    get_alert_rule,
    list_alert_rules,
    update_alert_rule,
)
from src.modules.market.market_overview import build_market_overview
from src.modules.portfolio import build_portfolio_service
from src.modules.strategy.sell_discipline import evaluate_sell_discipline
from src.modules.strategy.strategy_engine import list_strategy_signals
from src.platform.marketdata.collectors.discovery_collector import (
    DEFAULT_DISCOVERY_PROVIDER,
    EastMoneyDiscoveryCollector,
)
from src.platform.marketdata.collectors.kline_collector import KlineCollector
from src.platform.marketdata.marketdata_client import (
    get_market_data,
    md_news,
    md_quote_rows,
)
from src.platform.marketdata.models import MARKETS, MarketCode
from src.platform.marketdata.stock_list import search_stocks
from src.platform.persistence.models import DataSource, Stock, StockName
from src.platform.runtime.config import Settings

logger = logging.getLogger(__name__)


def _symbol_and_market(arguments: dict[str, Any]) -> tuple[str, MarketCode] | None:
    """Validate the small symbol contract shared by all market tools."""
    symbol = str(arguments.get("symbol") or "").strip().upper()
    try:
        market = MarketCode(str(arguments.get("market") or "CN").strip().upper())
    except ValueError:
        return None
    return (symbol, market) if symbol else None


def _failure_for_symbol(arguments: dict[str, Any]) -> ToolResult:
    if not str(arguments.get("symbol") or "").strip():
        return ToolResult.failure(
            summary="请提供要查询的股票代码。", error_code="symbol_required"
        )
    return ToolResult.failure(summary="不支持的市场代码。", error_code="market_invalid")


def _optional_market(arguments: dict[str, Any]) -> MarketCode | None:
    """Parse an optional market filter without forcing queries to one market."""
    raw = str(arguments.get("market") or "").strip().upper()
    if not raw:
        return None
    try:
        return MarketCode(raw)
    except ValueError:
        return None


def _alert_condition_summary(item: dict[str, Any]) -> str:
    direction = "≥" if item.get("direction") == "above" else "≤"
    target = item.get("target_price")
    if target is None:
        return "条件未知"
    return f"价格 {direction} {target:g}"


def _published_at(value: object) -> str:
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return str(value or "")


def _json_safe(value: object) -> object:
    if isinstance(value, datetime):
        return value.isoformat()
    if is_dataclass(value):
        return {key: _json_safe(item) for key, item in asdict(value).items()}
    if isinstance(value, dict):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    return value


def _market_argument(arguments: dict[str, Any]) -> MarketCode | None:
    raw = str(arguments.get("market") or "CN").strip().upper()
    try:
        return MarketCode(raw)
    except ValueError:
        return None


def _discovery_collector() -> EastMoneyDiscoveryCollector:
    return EastMoneyDiscoveryCollector(proxy=Settings().http_proxy.strip() or None)


def _discovery_providers(session: Session) -> list[str]:
    """按 DataSource 优先级读取启用的发现榜单源；无配置时回落历史默认源。"""
    try:
        rows = (
            session.query(DataSource.provider)
            .filter(DataSource.type == "discovery", DataSource.enabled.is_(True))
            .order_by(DataSource.priority.asc(), DataSource.id.asc())
            .all()
        )
        ordered = list(
            dict.fromkeys(
                str(row[0] or "").strip() for row in rows if str(row[0] or "").strip()
            )
        )
        if ordered:
            return ordered
    except Exception:  # noqa: BLE001
        logger.debug("读取 discovery 数据源优先级失败", exc_info=True)
    return [DEFAULT_DISCOVERY_PROVIDER]


async def _first_discovery_items(session: Session, build):
    """按数据源优先级依次尝试，返回首个非空结果及使用的 provider。"""
    proxy = Settings().http_proxy.strip() or None
    for provider in _discovery_providers(session):
        collector = EastMoneyDiscoveryCollector(proxy=proxy, provider=provider)
        try:
            items = await build(collector)
        except Exception as exc:  # noqa: BLE001
            logger.debug("discovery provider=%s 获取失败: %s", provider, exc)
            continue
        if items:
            return items, provider
    return [], ""


async def _enrich_discovery_quotes(rows: list[dict[str, object]]) -> list[dict[str, object]]:
    """bkzj 榜单只返回名称/代码/部分涨跌幅，用行情层补齐价格、量额和缺失涨跌幅。"""
    symbols = [
        str(row.get("symbol") or "")
        for row in rows
        if str(row.get("symbol") or "")
        and str(row.get("market") or "CN") == "CN"
        and any(row.get(key) is None for key in ("price", "change_pct", "turnover"))
    ]
    if not symbols:
        return rows
    try:
        quotes = {
            str(q.get("symbol") or ""): q
            for q in await asyncio.to_thread(md_quote_rows, symbols, "CN")
        }
    except Exception:  # noqa: BLE001
        return rows
    for row in rows:
        quote = quotes.get(str(row.get("symbol") or ""))
        if not quote:
            continue
        for field, key in (
            ("price", "current_price"),
            ("change_pct", "change_pct"),
            ("turnover", "turnover"),
            ("volume", "volume"),
        ):
            if quote.get(key) is not None:
                row[field] = quote[key]
    return rows


def _stock_name(session: Session, symbol: str, fallback: str = "") -> str:
    if fallback:
        return fallback
    try:
        row = session.query(Stock.name).filter(Stock.symbol == symbol).first()
        if row and row[0]:
            return str(row[0])
        row = session.query(StockName.name).filter(StockName.symbol == symbol).first()
        if row and row[0]:
            return str(row[0])
    except Exception:  # noqa: BLE001
        pass
    return symbol


def _hot_stock_payload(item: object) -> dict[str, object]:
    return {
        "symbol": str(getattr(item, "symbol", "") or ""),
        "market": str(getattr(item, "market", "") or ""),
        "name": str(getattr(item, "name", "") or ""),
        "price": getattr(item, "price", None),
        "change_pct": getattr(item, "change_pct", None),
        "turnover": getattr(item, "turnover", None),
        "volume": getattr(item, "volume", None),
    }


def _hot_board_payload(item: object) -> dict[str, object]:
    return {
        "code": str(getattr(item, "code", "") or ""),
        "name": str(getattr(item, "name", "") or ""),
        "change_pct": getattr(item, "change_pct", None),
        "change_amount": getattr(item, "change_amount", None),
        "turnover": getattr(item, "turnover", None),
    }


def _format_candidate_price(value: object) -> str:
    if value is None:
        return ""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return str(value)
    if number.is_integer():
        return str(int(number))
    return f"{number:.4f}".rstrip("0").rstrip(".")


def _compact_research_candidate(item: dict[str, Any]) -> dict[str, Any]:
    entry_low = item.get("entry_low")
    entry_high = item.get("entry_high")
    if entry_low is not None or entry_high is not None:
        entry_range = f"{_format_candidate_price(entry_low) or '--'} ~ {_format_candidate_price(entry_high) or '--'}"
    else:
        entry_range = ""
    payload = item.get("payload") if isinstance(item.get("payload"), dict) else {}
    source_meta = payload.get("source_meta") if isinstance(payload.get("source_meta"), dict) else {}
    quote = source_meta.get("quote") if isinstance(source_meta.get("quote"), dict) else {}
    return {
        "symbol": str(item.get("stock_symbol") or ""),
        "market": str(item.get("stock_market") or "CN"),
        "name": str(item.get("stock_name") or item.get("stock_symbol") or ""),
        "score": item.get("rank_score", item.get("score")),
        "action": item.get("action_label") or item.get("action") or "观望",
        "risk": item.get("risk_level_label") or item.get("risk_level") or "未知",
        "source": item.get("source_pool_label") or item.get("source_pool") or "未知",
        "signal": item.get("signal") or "",
        "reason": item.get("reason") or "",
        "entry_range": entry_range,
        "target_price": item.get("target_price"),
        "stop_loss": item.get("stop_loss"),
        "invalidation": item.get("invalidation") or "",
        "current_price": quote.get("current_price"),
        "change_pct": quote.get("change_pct"),
    }


def build_panwatch_tool_registry(session: Session) -> ToolRegistry:
    """Register the host-owned market and portfolio tools for an assistant run."""
    registry = ToolRegistry()
    portfolio_service = build_portfolio_service(session)

    async def get_portfolio(_request: RunRequest, _arguments: dict) -> ToolResult:
        summary = portfolio_service.build_assistant_summary() or "用户暂无持仓。"
        return ToolResult.success(
            summary=summary,
            data={"has_positions": summary != "用户暂无持仓。"},
            sources=[{"name": "PanWatch 持仓"}],
            observed_at=datetime.now(UTC),
        )

    async def find_research_candidates(_request: RunRequest, arguments: dict) -> ToolResult:
        market = str(arguments.get("market") or "").strip().upper()
        holding = str(arguments.get("holding") or "unheld").strip().lower()
        risk_level = str(arguments.get("risk_level") or "").strip().lower()
        try:
            min_score = float(arguments.get("min_score", 70))
            limit = int(arguments.get("limit", 5))
        except (TypeError, ValueError):
            return ToolResult.failure(
                summary="机会筛选参数无效。",
                error_code="candidate_filter_invalid",
            )
        if (
            (market and market not in {"CN", "HK", "US"})
            or holding not in {"all", "held", "unheld"}
            or (risk_level and risk_level not in {"all", "low", "medium", "high"})
            or not 0 <= min_score <= 100
            or not 1 <= limit <= 10
        ):
            return ToolResult.failure(
                summary="机会筛选参数无效。",
                error_code="candidate_filter_invalid",
            )

        try:
            result = await asyncio.to_thread(
                list_strategy_signals,
                market=market,
                status="active",
                min_score=min_score,
                limit=limit,
                source_pool="all",
                holding=holding,
                risk_level=risk_level,
                include_payload=True,
            )
        except Exception:  # noqa: BLE001 - provider/database failures become controlled tool results
            return ToolResult.failure(
                summary="机会数据暂时不可用。",
                error_code="candidate_data_unavailable",
            )

        items = [_compact_research_candidate(item) for item in result.get("items", [])]
        names = "、".join(item["name"] for item in items[:3])
        summary = (
            f"找到 {len(items)} 个研究候选：{names}。"
            if items
            else "暂无符合条件的研究候选。"
        )
        return ToolResult.success(
            summary=summary,
            data={
                "snapshot_date": result.get("snapshot_date") or "",
                "count": len(items),
                "items": items,
            },
            sources=[{"name": "PanWatch 机会信号"}],
            observed_at=datetime.now(UTC),
        )

    async def get_stock_quote(_request: RunRequest, arguments: dict) -> ToolResult:
        parsed = _symbol_and_market(arguments)
        if parsed is None:
            return _failure_for_symbol(arguments)
        symbol, market = parsed
        try:
            rows = await asyncio.to_thread(md_quote_rows, [symbol], market.value)
        except Exception:  # noqa: BLE001 - provider failures become controlled tool results
            return ToolResult.failure(
                summary="行情数据暂时不可用。", error_code="quote_unavailable"
            )
        quote = next(
            (row for row in rows if str(row.get("symbol") or "") == symbol), None
        )
        if quote is None:
            return ToolResult.failure(
                summary=f"未找到 {market.value}:{symbol} 的行情。",
                error_code="quote_unavailable",
            )
        data = {
            key: quote.get(key)
            for key in (
                "symbol",
                "name",
                "market",
                "current_price",
                "change_pct",
                "change_amount",
                "prev_close",
                "open_price",
                "high_price",
                "low_price",
                "volume",
                "turnover",
                "turnover_rate",
                "pe_ratio",
                "total_market_value",
                "circulating_market_value",
            )
        }
        name = _stock_name(session, symbol, str(data.get("name") or "").strip())
        data["name"] = name
        change_pct = data.get("change_pct")
        try:
            change_text = f"{float(change_pct):+.2f}%" if change_pct is not None else "--"
        except (TypeError, ValueError):
            change_text = str(change_pct)
        return ToolResult.success(
            summary=(
                f"{name}（{market.value}:{symbol}）最新价 {data.get('current_price')}，"
                f"涨跌幅 {change_text}。"
            ),
            data=data,
            sources=[{"name": "PanWatch 行情数据"}],
            observed_at=datetime.now(UTC),
        )

    async def check_trade_strategy(_request: RunRequest, arguments: dict) -> ToolResult:
        """按用户的交易策略卡检查当前是否满足买入/卖出条件。"""
        parsed = _symbol_and_market(arguments)
        if parsed is None:
            return _failure_for_symbol(arguments)
        symbol, market = parsed
        try:
            from src.modules.strategy import playbooks as strategy_playbooks

            data = await asyncio.to_thread(
                strategy_playbooks.check_symbol, symbol, None, market=market
            )
        except Exception:  # noqa: BLE001
            return ToolResult.failure(
                summary="策略检查暂时不可用。", error_code="strategy_unavailable"
            )
        if not data.get("has_playbook"):
            return ToolResult.success(
                summary=f"{symbol} 还没有配置交易策略。",
                data=data,
                sources=[{"name": "PanWatch 策略卡"}],
                observed_at=datetime.now(UTC),
            )
        lines = []
        for item in data.get("buy_checks") or []:
            lines.append(
                f"买入{'✓' if item['ok'] else '✗'} {item['label']} {item['actual']}（要求 {item['expect']}）"
            )
        for item in data.get("sell_checks") or []:
            if item.get("ok"):
                lines.append(
                    f"卖出✓ {item['label']} {item['actual']}（要求 {item['expect']}）"
                )
        avoid_hits = [c for c in data.get("avoid_checks") or [] if c.get("ok")]
        if avoid_hits:
            lines.append(
                "禁买命中："
                + "；".join(f"{c['label']} {c['actual']}" for c in avoid_hits)
            )
        pattern = data.get("pattern") or {}
        if pattern.get("tags"):
            lines.append("形态：" + "、".join(pattern["tags"]))
        if pattern.get("risk_hint"):
            lines.append("风险：" + pattern["risk_hint"])
        summary = f"{symbol} 当前：{data.get('verdict')}。" + ("；".join(lines) if lines else "")
        return ToolResult.success(
            summary=summary,
            data=data,
            sources=[{"name": "PanWatch 策略卡"}],
            observed_at=datetime.now(UTC),
        )

    async def record_trade(_request: RunRequest, arguments: dict) -> ToolResult:
        """把口述/结构化的一笔成交记入账本（需要用户批准）。"""
        from src.modules.portfolio import trade_ingest
        from src.modules.portfolio.trade_text import parse_trade_text

        text = str(arguments.get("text") or "").strip()
        market = str(arguments.get("market") or "CN").upper()
        if text:
            parsed = parse_trade_text(text)
            if not parsed.get("ok"):
                return ToolResult.failure(
                    summary=f"没从这句话里解析出成交：{parsed.get('reason') or '信息不足'}。"
                    "请补充代码/名称、买卖方向、数量、价格，或直接告诉我结构化字段。",
                    error_code="trade_parse_failed",
                )
            data = parsed
        else:
            action = str(arguments.get("action") or "").strip().lower()
            if action not in ("buy", "sell"):
                return ToolResult.failure(
                    summary="需要 action=buy 或 sell。", error_code="action_invalid"
                )
            try:
                quantity = int(arguments.get("quantity"))
                price = float(arguments.get("price"))
            except (TypeError, ValueError):
                return ToolResult.failure(
                    summary="数量和价格必须是数字。", error_code="quantity_price_invalid"
                )
            data = {
                "action": action,
                "symbol": str(arguments.get("symbol") or "").strip(),
                "name": str(arguments.get("name") or "").strip(),
                "quantity": quantity,
                "price": price,
                "trade_date": arguments.get("trade_date"),
                "fees": {"total": float(arguments.get("fee") or 0)},
                "external_id": str(arguments.get("external_id") or ""),
                "note": str(arguments.get("note") or ""),
            }

        result = trade_ingest.ingest_trade(
            session,
            {
                **data,
                "account_id": arguments.get("account_id") or None,
                "account_name": str(arguments.get("account_name") or ""),
                "market": market,
            },
            source="assistant",
        )
        if not result.get("ok"):
            return ToolResult.failure(
                summary=f"记账失败：{result.get('error') or '未知错误'}",
                error_code="trade_record_failed",
            )
        if result.get("duplicate"):
            return ToolResult.success(
                summary=f"这笔成交之前已经记过（#{result.get('trade', {}).get('id')}），没有重复写入。",
                data=result,
                sources=[{"name": "PanWatch 账本"}],
                observed_at=datetime.now(UTC),
            )
        trade = result.get("trade") or {}
        account = result.get("account") or {}
        label = "买入" if trade.get("action") == "buy" else "卖出"
        amount = float(trade.get("amount") or 0)
        fee = float(trade.get("total_fee") or 0)
        return ToolResult.success(
            summary=(
                f"已记录{label}：{trade.get('name') or ''}（{trade.get('symbol') or ''}）"
                f"{trade.get('quantity')} 股 @ {trade.get('price')}，"
                f"成交额 {amount:.2f}，费用 {fee:.2f}；账户「{account.get('name') or ''}」。"
            ),
            data=result,
            sources=[{"name": "PanWatch 账本"}],
            observed_at=datetime.now(UTC),
        )

    async def get_kline_summary(_request: RunRequest, arguments: dict) -> ToolResult:
        parsed = _symbol_and_market(arguments)
        if parsed is None:
            return _failure_for_symbol(arguments)
        symbol, market = parsed
        try:
            summary = await asyncio.to_thread(
                KlineCollector(market).get_kline_summary, symbol
            )
        except Exception:  # noqa: BLE001 - source issues must not abort an agent run
            return ToolResult.failure(
                summary="K 线数据暂时不可用。", error_code="kline_unavailable"
            )
        if not isinstance(summary, dict) or not summary or summary.get("error"):
            return ToolResult.failure(
                summary=(
                    f"未找到 {market.value}:{symbol} 的 K 线摘要"
                    + (f"：{summary.get('error')}" if isinstance(summary, dict) and summary.get("error") else "。")
                ),
                error_code="kline_unavailable",
            )
        def _fmt(value: object, digits: int = 2) -> str:
            if value is None or value == "":
                return "--"
            if isinstance(value, (int, float)):
                return f"{float(value):.{digits}f}"
            return str(value)

        trend = summary.get("trend") or "--"
        macd = summary.get("macd_status") or summary.get("macd_cross") or "--"
        rsi_text = (
            f"{_fmt(summary.get('rsi6'))}（{summary.get('rsi_status') or '--'}）"
            if summary.get("rsi6") is not None
            else "--"
        )
        kdj = summary.get("kdj_status") or _fmt(summary.get("kdj_k"))
        boll = summary.get("boll_status") or "--"
        volume_ratio = _fmt(summary.get("volume_ratio"))
        volume_trend = summary.get("volume_trend") or ""
        ma_text = " / ".join(
            f"{name} {_fmt(summary.get(key))}" for name, key in (("MA5", "ma5"), ("MA10", "ma10"), ("MA20", "ma20"), ("MA60", "ma60"))
        )
        change_text = f"5日 {_fmt(summary.get('change_5d'))}% / 20日 {_fmt(summary.get('change_20d'))}%"
        support = summary.get("support") if summary.get("support") is not None else summary.get("support_s")
        resistance = summary.get("resistance") if summary.get("resistance") is not None else summary.get("resistance_s")
        parts = [
            f"截至 {summary.get('asof') or '--'}，收盘 {_fmt(summary.get('last_close'))}",
            f"趋势：{trend}（{ma_text}）",
            f"MACD：{macd}，RSI：{rsi_text}，KDJ：{kdj}，BOLL：{boll}",
            f"量能：量比 {volume_ratio} {volume_trend}".strip(),
            change_text,
            f"支撑 {_fmt(support)} / 压力 {_fmt(resistance)}",
        ]
        if summary.get("kline_pattern"):
            parts.append(f"形态：{summary['kline_pattern']}")
        return ToolResult.success(
            summary=f"{market.value}:{symbol} 日线技术摘要：" + "；".join(parts) + "。",
            data=summary,
            sources=[{"name": "PanWatch K 线数据"}],
            observed_at=datetime.now(UTC),
        )

    async def get_stock_news(_request: RunRequest, arguments: dict) -> ToolResult:
        parsed = _symbol_and_market(arguments)
        if parsed is None:
            return _failure_for_symbol(arguments)
        symbol, market = parsed
        try:
            limit = max(1, min(int(arguments.get("limit") or 5), 10))
        except (TypeError, ValueError):
            return ToolResult.failure(
                summary="新闻条数必须是数字。", error_code="limit_invalid"
            )
        try:
            articles = await asyncio.to_thread(
                md_news, [symbol], since_hours=168, names=None
            )
        except Exception:  # noqa: BLE001 - data-source failures stay within the tool result
            return ToolResult.failure(
                summary="新闻数据暂时不可用。", error_code="news_unavailable"
            )
        items = [
            {
                "title": str(getattr(article, "title", "") or ""),
                "source": str(getattr(article, "source", "") or ""),
                "published_at": _published_at(getattr(article, "publish_time", None)),
                "url": str(getattr(article, "url", "") or ""),
                "importance": int(getattr(article, "importance", 0) or 0),
            }
            for article in articles[:limit]
        ]
        return ToolResult.success(
            summary=f"{market.value}:{symbol} 近 7 天相关新闻 {len(items)} 条。",
            data={"symbol": symbol, "market": market.value, "items": items},
            sources=[{"name": "PanWatch 新闻数据"}],
            observed_at=datetime.now(UTC),
        )

    async def search_stocks_tool(_request: RunRequest, arguments: dict) -> ToolResult:
        query = str(arguments.get("query") or "").strip()
        if not query:
            return ToolResult.failure(
                summary="请提供股票代码或名称。", error_code="search_query_required"
            )
        raw_market = str(arguments.get("market") or "").strip().upper()
        if raw_market:
            try:
                market = MarketCode(raw_market)
            except ValueError:
                return ToolResult.failure(
                    summary="不支持的市场代码。", error_code="market_invalid"
                )
            market_value = market.value
        else:
            market_value = ""
        try:
            limit = max(1, min(int(arguments.get("limit") or 10), 20))
        except (TypeError, ValueError):
            return ToolResult.failure(
                summary="搜索条数必须是数字。", error_code="limit_invalid"
            )
        try:
            items = await asyncio.to_thread(search_stocks, query, market_value, limit)
        except Exception:  # noqa: BLE001 - search providers become controlled results
            return ToolResult.failure(
                summary="股票搜索暂时不可用。", error_code="stock_search_unavailable"
            )
        data = [
            {
                "symbol": str(item.get("symbol") or ""),
                "name": str(item.get("name") or ""),
                "market": str(item.get("market") or ""),
            }
            for item in items
        ]
        return ToolResult.success(
            summary=(f"找到 {len(data)} 个股票标的。" if data else "没有找到匹配的股票标的。"),
            data={"query": query, "count": len(data), "items": data},
            sources=[{"name": "PanWatch 股票清单"}],
            observed_at=datetime.now(UTC),
        )

    async def get_market_status(_request: RunRequest, _arguments: dict) -> ToolResult:
        markets = []
        for code, definition in MARKETS.items():
            try:
                is_trading = definition.is_trading_time()
            except Exception:  # noqa: BLE001 - calendar failures stay in the result
                is_trading = None
            sessions = [
                f"{item.start.strftime('%H:%M')}-{item.end.strftime('%H:%M')}"
                for item in definition.sessions
            ]
            markets.append(
                {
                    "market": code.value,
                    "name": definition.name,
                    "timezone": definition.timezone,
                    "status": (
                        "trading"
                        if is_trading is True
                        else "closed"
                        if is_trading is False
                        else "unknown"
                    ),
                    "is_trading": is_trading,
                    "sessions": sessions,
                }
            )
        return ToolResult.success(
            summary="；".join(
                f"{item['name']}"
                f"{'交易中' if item['is_trading'] is True else '已休市' if item['is_trading'] is False else '状态未知'}"
                for item in markets
            ),
            data={"markets": markets},
            sources=[{"name": "PanWatch 市场日历"}],
            observed_at=datetime.now(UTC),
        )

    async def get_market_overview(_request: RunRequest, _arguments: dict) -> ToolResult:
        """A 股主要指数、涨跌家数、涨跌停与成交额概览。"""
        try:
            data = await asyncio.to_thread(build_market_overview)
        except Exception:  # noqa: BLE001
            logger.exception("[助手] 大盘概览生成失败")
            return ToolResult.failure(
                summary="大盘概览数据暂时不可用。", error_code="market_overview_unavailable"
            )
        indices = [item for item in data.get("indices") or [] if item.get("available")]
        parts: list[str] = []
        if indices:
            parts.append(
                "，".join(
                    f"{item['name']} {item['current_price']}（{float(item['change_pct']):+.2f}%）"
                    if item.get("current_price") is not None and item.get("change_pct") is not None
                    else f"{item['name']} 暂无行情"
                    for item in indices
                )
            )
        breadth = data.get("breadth")
        if breadth:
            parts.append(
                f"A股上涨 {breadth.get('up')} 家 / 下跌 {breadth.get('down')} 家 / 平盘 {breadth.get('flat')} 家，"
                f"涨停约 {breadth.get('limit_up')} 家 / 跌停约 {breadth.get('limit_down')} 家，"
                f"成交额约 {breadth.get('total_amount_yi')} 亿元"
                + (f"（涨跌家数来源：{data.get('breadth_source')}）" if data.get("breadth_source") else "")
            )
        issues = data.get("data_issues") or []
        summary = (
            f"{data.get('trade_date') or '最新交易日'} A股概览："
            + ("；".join(parts) if parts else "暂无可用行情数据。")
            + ("；数据缺口：" + "；".join(issues) if issues else "")
        )
        return ToolResult.success(
            summary=summary,
            data=data,
            sources=[{"name": "PanWatch 大盘概览"}],
            observed_at=datetime.now(UTC),
        )

    async def check_sell_discipline(_request: RunRequest, arguments: dict) -> ToolResult:
        """按六条超短线撤退纪律检查个股。"""
        parsed = _symbol_and_market(arguments)
        if parsed is None:
            return _failure_for_symbol(arguments)
        symbol, market = parsed
        if market is not MarketCode.CN:
            return ToolResult.failure(
                summary="六条超短线撤退纪律目前只支持 A 股。",
                error_code="market_unsupported",
            )
        sector = str(arguments.get("sector") or "").strip() or None
        try:
            data = await asyncio.to_thread(
                evaluate_sell_discipline,
                symbol,
                market=market.value,
                sector_name=sector,
            )
        except ValueError as exc:
            return ToolResult.failure(
                summary=str(exc), error_code="sell_discipline_invalid"
            )
        except Exception:  # noqa: BLE001
            logger.exception("[助手] 卖出纪律检查失败 symbol=%s", symbol)
            return ToolResult.failure(
                summary="卖出纪律检查暂时不可用。",
                error_code="sell_discipline_unavailable",
            )
        signals = data.get("signals") or []
        triggered = [item for item in signals if item.get("status") == "triggered"]
        watches = [item for item in signals if item.get("status") == "watch"]
        unavailable = [item for item in signals if item.get("status") == "unavailable"]
        lines = [str(data.get("headline") or "六条撤退信号检查")]
        for item in triggered:
            lines.append(f"触发 · {item['label']}：{item['evidence']}")
        if watches:
            lines.append("观察：" + "、".join(str(item["label"]) for item in watches))
        if unavailable:
            lines.append("数据不足：" + "、".join(str(item["label"]) for item in unavailable))
        if data.get("missing_data"):
            lines.append("缺口：" + "；".join(str(item) for item in data["missing_data"]))
        lines.append(
            f"纪律自问：{data.get('discipline_question') or '当初买入的理由现在还成立吗？'}"
            "（规则检查，不构成投资建议）"
        )
        return ToolResult.success(
            summary="\n".join(lines)[:4000],
            data=data,
            sources=[{"name": "PanWatch 卖出纪律检查"}],
            observed_at=datetime.now(UTC),
        )

    async def get_hot_stocks(_request: RunRequest, arguments: dict) -> ToolResult:
        market = _market_argument(arguments)
        if market is None:
            return ToolResult.failure(
                summary="不支持的市场代码。", error_code="market_invalid"
            )
        mode = str(arguments.get("mode") or "turnover").strip().lower()
        if mode not in {"turnover", "gainers"}:
            return ToolResult.failure(
                summary="热门股票排序只能是 turnover 或 gainers。",
                error_code="discovery_mode_invalid",
            )
        try:
            limit = max(1, min(int(arguments.get("limit") or 10), 30))
        except (TypeError, ValueError):
            return ToolResult.failure(
                summary="热门股票条数必须是数字。", error_code="limit_invalid"
            )
        try:
            items, provider = await _first_discovery_items(
                session,
                lambda collector: collector.fetch_hot_stocks(
                    market=market.value, mode=mode, limit=limit
                ),
            )
        except Exception:  # noqa: BLE001
            logger.debug("热门股票获取异常", exc_info=True)
            items, provider = [], ""
        if not items:
            return ToolResult.failure(
                summary="热门股票数据暂时不可用：已启用的实时发现源均未返回数据。",
                error_code="hot_stocks_unavailable",
            )
        data = [_hot_stock_payload(item) for item in items]
        data = await _enrich_discovery_quotes(data)
        preview = "、".join(
            f"{item.get('name') or item.get('symbol')}"
            + (
                f" {float(item['change_pct']):+.2f}%"
                if isinstance(item.get("change_pct"), (int, float))
                else ""
            )
            for item in data[:5]
        )
        return ToolResult.success(
            summary=f"找到 {len(data)} 个热门股票（来源 {provider}）"
            + (f"：{preview}" if preview else "。"),
            data={
                "market": market.value,
                "mode": mode,
                "count": len(data),
                "items": data,
                "provider": provider,
            },
            sources=[{"name": "PanWatch 热门股票"}],
            observed_at=datetime.now(UTC),
        )

    async def get_hot_boards(_request: RunRequest, arguments: dict) -> ToolResult:
        market = _market_argument(arguments)
        if market is None:
            return ToolResult.failure(
                summary="不支持的市场代码。", error_code="market_invalid"
            )
        mode = str(arguments.get("mode") or "gainers").strip().lower()
        if mode not in {"gainers", "turnover", "hot"}:
            return ToolResult.failure(
                summary="热门板块排序只能是 gainers、turnover 或 hot。",
                error_code="discovery_mode_invalid",
            )
        try:
            limit = max(1, min(int(arguments.get("limit") or 10), 20))
        except (TypeError, ValueError):
            return ToolResult.failure(
                summary="热门板块条数必须是数字。", error_code="limit_invalid"
            )
        try:
            items, provider = await _first_discovery_items(
                session,
                lambda collector: collector.fetch_hot_boards(
                    market=market.value, mode=mode, limit=limit
                ),
            )
        except Exception:  # noqa: BLE001
            logger.debug("热门板块获取异常", exc_info=True)
            items, provider = [], ""
        if not items:
            return ToolResult.failure(
                summary="热门板块数据暂时不可用：已启用的实时发现源均未返回数据。",
                error_code="hot_boards_unavailable",
            )
        data = [_hot_board_payload(item) for item in items]
        preview = "、".join(
            f"{item.get('name') or item.get('code')}"
            + (
                f" {float(item['change_pct']):+.2f}%"
                if isinstance(item.get("change_pct"), (int, float))
                else ""
            )
            for item in data[:5]
        )
        return ToolResult.success(
            summary=f"找到 {len(data)} 个热门板块（来源 {provider}）"
            + (f"：{preview}" if preview else "。"),
            data={
                "market": market.value,
                "mode": mode,
                "count": len(data),
                "items": data,
                "provider": provider,
            },
            sources=[{"name": "PanWatch 热门板块"}],
            observed_at=datetime.now(UTC),
        )

    async def get_board_stocks(_request: RunRequest, arguments: dict) -> ToolResult:
        board_code = str(arguments.get("board_code") or "").strip()
        if not board_code:
            return ToolResult.failure(
                summary="请提供板块代码。", error_code="board_code_required"
            )
        mode = str(arguments.get("mode") or "gainers").strip().lower()
        if mode not in {"gainers", "turnover", "hot"}:
            return ToolResult.failure(
                summary="板块股票排序只能是 gainers、turnover 或 hot。",
                error_code="discovery_mode_invalid",
            )
        try:
            limit = max(1, min(int(arguments.get("limit") or 10), 50))
        except (TypeError, ValueError):
            return ToolResult.failure(
                summary="板块股票条数必须是数字。", error_code="limit_invalid"
            )
        try:
            items, provider = await _first_discovery_items(
                session,
                lambda collector: collector.fetch_board_stocks(
                    board_code=board_code, mode=mode, limit=limit
                ),
            )
        except Exception:  # noqa: BLE001
            logger.debug("板块成分股获取异常", exc_info=True)
            items, provider = [], ""
        if not items:
            return ToolResult.failure(
                summary="板块成分股数据暂时不可用：已启用的实时发现源均未返回数据。",
                error_code="board_stocks_unavailable",
            )
        data = [_hot_stock_payload(item) for item in items]
        data = await _enrich_discovery_quotes(data)
        return ToolResult.success(
            summary=f"找到 {len(data)} 个板块成分股（来源 {provider}）。",
            data={
                "board_code": board_code,
                "mode": mode,
                "count": len(data),
                "items": data,
                "provider": provider,
            },
            sources=[{"name": "PanWatch 板块成分股"}],
            observed_at=datetime.now(UTC),
        )

    async def get_stock_fundamentals(_request: RunRequest, arguments: dict) -> ToolResult:
        parsed = _symbol_and_market(arguments)
        if parsed is None:
            return _failure_for_symbol(arguments)
        symbol, market = parsed
        try:
            items = await asyncio.to_thread(
                lambda: get_market_data().fundamentals([symbol], market=market.value)
            )
        except Exception:  # noqa: BLE001 - provider failures become controlled results
            return ToolResult.failure(
                summary="基本面数据暂时不可用。", error_code="fundamentals_unavailable"
            )
        if not items:
            return ToolResult.failure(
                summary=f"未找到 {market.value}:{symbol} 的基本面数据。",
                error_code="fundamentals_unavailable",
            )
        data = _json_safe(items[0])
        return ToolResult.success(
            summary=f"已获取 {market.value}:{symbol} 的基本面摘要。",
            data=data,
            sources=[{"name": "PanWatch 基本面数据"}],
            observed_at=datetime.now(UTC),
        )

    async def get_capital_flow(_request: RunRequest, arguments: dict) -> ToolResult:
        parsed = _symbol_and_market(arguments)
        if parsed is None:
            return _failure_for_symbol(arguments)
        symbol, market = parsed
        try:
            item = await asyncio.to_thread(
                lambda: get_market_data().capital_flow(symbol, market=market.value)
            )
        except Exception:  # noqa: BLE001 - provider failures become controlled results
            return ToolResult.failure(
                summary="资金流向数据暂时不可用。", error_code="capital_flow_unavailable"
            )
        if item is None:
            return ToolResult.failure(
                summary=f"未找到 {market.value}:{symbol} 的资金流向数据。",
                error_code="capital_flow_unavailable",
            )
        data = _json_safe(item)
        if isinstance(data, dict):
            name = _stock_name(session, symbol, str(data.get("name") or "").strip())
            data["name"] = name
        else:
            name = symbol
        return ToolResult.success(
            summary=f"已获取 {name}（{market.value}:{symbol}）的资金流向摘要。",
            data=data,
            sources=[{"name": "PanWatch 资金流向"}],
            observed_at=datetime.now(UTC),
        )

    async def get_dragon_tiger(_request: RunRequest, arguments: dict) -> ToolResult:
        trade_date = str(arguments.get("date") or "").strip()
        if not trade_date:
            return ToolResult.failure(
                summary="请提供龙虎榜日期，格式为 YYYY-MM-DD。",
                error_code="trade_date_required",
            )
        try:
            datetime.strptime(trade_date, "%Y-%m-%d").replace(tzinfo=UTC)
        except ValueError:
            return ToolResult.failure(
                summary="龙虎榜日期格式必须是 YYYY-MM-DD。",
                error_code="trade_date_invalid",
            )
        market = _market_argument(arguments)
        if market is None:
            return ToolResult.failure(
                summary="不支持的市场代码。", error_code="market_invalid"
            )
        try:
            items = await asyncio.to_thread(
                lambda: get_market_data().dragon_tiger(
                    date=trade_date, market=market.value
                )
            )
        except Exception:  # noqa: BLE001 - provider failures become controlled results
            return ToolResult.failure(
                summary="龙虎榜数据暂时不可用。", error_code="dragon_tiger_unavailable"
            )
        data = [_json_safe(item) for item in items]
        return ToolResult.success(
            summary=f"{trade_date} 找到 {len(data)} 条龙虎榜记录。",
            data={"market": market.value, "date": trade_date, "count": len(data), "items": data},
            sources=[{"name": "PanWatch 龙虎榜"}],
            observed_at=datetime.now(UTC),
        )

    async def _find_or_register_stock(
        symbol: str, market: MarketCode
    ) -> tuple[Stock | None, bool]:
        """Resolve a stock id for write tools without requiring watchlist setup.

        Price-alert rules reference the local ``stocks`` table, while research
        tools can operate on any symbol returned by the market-data providers.
        A verified quote is enough to create the lightweight stock directory
        record; an unverified symbol remains a controlled ``stock_not_found``
        result and never produces a dangling alert rule.
        """
        stock = (
            session.query(Stock)
            .filter(Stock.symbol == symbol, Stock.market == market.value)
            .first()
        )
        if stock is not None:
            return stock, False

        try:
            rows = await asyncio.to_thread(md_quote_rows, [symbol], market.value)
        except Exception:  # noqa: BLE001 - quote failures become a controlled write failure
            return None, False

        def matches(row: dict[str, Any]) -> bool:
            row_symbol = str(row.get("symbol") or "").strip().upper()
            if market is MarketCode.HK and row_symbol.isdigit():
                row_symbol = row_symbol.zfill(5)
            return row_symbol == symbol

        quote = next((row for row in rows if matches(row)), None)
        if quote is None:
            return None, False

        stock = Stock(
            symbol=symbol,
            name=str(quote.get("name") or symbol).strip() or symbol,
            market=market.value,
        )
        session.add(stock)
        # 规则通过外键引用新登记的股票；先 flush 获取主键，仍由下方
        # 的单次 commit 保证股票目录和提醒规则一起成功或一起回滚。
        session.flush()
        return stock, True

    async def create_price_alert(_request: RunRequest, arguments: dict) -> ToolResult:
        parsed = _symbol_and_market(arguments)
        if parsed is None:
            return _failure_for_symbol(arguments)
        symbol, market = parsed
        direction = str(arguments.get("direction") or "").strip().lower()
        if direction not in {"above", "below"}:
            return ToolResult.failure(
                summary="提醒方向只能是 above 或 below。",
                error_code="direction_invalid",
            )
        try:
            target_price = float(arguments.get("target_price"))
        except (TypeError, ValueError):
            return ToolResult.failure(
                summary="提醒价格必须是大于零的数字。",
                error_code="target_price_invalid",
            )
        if target_price <= 0:
            return ToolResult.failure(
                summary="提醒价格必须大于零。", error_code="target_price_invalid"
            )
        try:
            cooldown_minutes = max(0, int(arguments.get("cooldown_minutes") or 30))
        except (TypeError, ValueError):
            return ToolResult.failure(
                summary="冷却时间必须是非负整数。", error_code="cooldown_invalid"
            )

        stock, stock_registered = await _find_or_register_stock(symbol, market)
        if stock is None:
            return ToolResult.failure(
                summary=f"PanWatch 股票库中未找到 {market.value}:{symbol}，未创建提醒。",
                error_code="stock_not_found",
            )
        direction_label = "≥" if direction == "above" else "≤"
        display_price = f"{target_price:g}"
        name = (
            str(arguments.get("name") or "").strip()
            or f"{stock.name} 价格 {direction_label} {display_price}"
        )
        rule = create_alert_rule(
            session,
            stock_id=stock.id,
            name=name,
            enabled=True,
            condition_group={
                "op": "and",
                "items": [
                    {
                        "type": "price",
                        "op": ">=" if direction == "above" else "<=",
                        "value": target_price,
                    }
                ],
            },
            market_hours_mode="trading_only",
            cooldown_minutes=cooldown_minutes,
            max_triggers_per_day=3,
            repeat_mode="repeat",
            notify_channel_ids=[],
        )
        return ToolResult.success(
            summary=(
                f"已为 {stock.name}（{market.value}:{symbol}）创建价格 {direction_label} {display_price} "
                f"的盘中提醒，冷却 {cooldown_minutes} 分钟。"
            ),
            data={
                "rule_id": rule.id,
                "symbol": symbol,
                "market": market.value,
                "direction": direction,
                "target_price": target_price,
                "stock_registered": stock_registered,
            },
            sources=[{"name": "PanWatch 价格提醒"}],
            observed_at=datetime.now(UTC),
        )

    async def get_price_alerts(_request: RunRequest, arguments: dict) -> ToolResult:
        """Return compact alert facts so the model can reference a rule ID."""
        symbol = str(arguments.get("symbol") or "").strip().upper() or None
        market = _optional_market(arguments)
        if arguments.get("market") and market is None:
            return ToolResult.failure(
                summary="不支持的市场代码。", error_code="market_invalid"
            )
        if symbol and market is MarketCode.HK and symbol.isdigit():
            symbol = symbol.zfill(5)
        try:
            limit = max(1, min(int(arguments.get("limit") or 20), 50))
        except (TypeError, ValueError):
            return ToolResult.failure(
                summary="查询条数必须是数字。", error_code="limit_invalid"
            )
        enabled = arguments.get("enabled")
        if enabled is not None and not isinstance(enabled, bool):
            return ToolResult.failure(
                summary="enabled 必须是布尔值。", error_code="enabled_invalid"
            )

        rows = list_alert_rules(
            session,
            symbol=symbol,
            market=market.value if market else None,
            enabled=enabled,
            limit=limit,
        )
        items = [compact_alert_rule(row) for row in rows]
        if not items:
            return ToolResult.success(
                summary="没有找到符合条件的价格提醒。",
                data={"count": 0, "items": []},
                sources=[{"name": "PanWatch 价格提醒"}],
                observed_at=datetime.now(UTC),
            )
        summary = "；".join(
            f"#{item['rule_id']} {item['stock_name'] or item['symbol']}（{item['market']}:{item['symbol']}，"
            f"{_alert_condition_summary(item)}，{'启用' if item['enabled'] else '停用'}）"
            for item in items[:5]
        )
        if len(items) > 5:
            summary += f"；另有 {len(items) - 5} 条"
        return ToolResult.success(
            summary=f"找到 {len(items)} 条价格提醒：{summary}",
            data={"count": len(items), "items": items},
            sources=[{"name": "PanWatch 价格提醒"}],
            observed_at=datetime.now(UTC),
        )

    async def update_price_alert(_request: RunRequest, arguments: dict) -> ToolResult:
        """Update one rule after the runtime's human approval gate."""
        try:
            rule_id = int(arguments.get("rule_id"))
        except (TypeError, ValueError):
            return ToolResult.failure(
                summary="请提供有效的提醒 ID。", error_code="rule_id_invalid"
            )
        updates = {
            key: arguments[key]
            for key in (
                "name",
                "enabled",
                "direction",
                "target_price",
                "cooldown_minutes",
                "max_triggers_per_day",
                "repeat_mode",
                "market_hours_mode",
                "expire_at",
            )
            if key in arguments
        }
        try:
            rule = update_alert_rule(session, rule_id, updates)
        except LookupError:
            return ToolResult.failure(
                summary=f"未找到价格提醒 #{rule_id}。",
                error_code="price_alert_not_found",
            )
        except ValueError as exc:
            return ToolResult.failure(
                summary=str(exc), error_code="price_alert_invalid"
            )
        item = compact_alert_rule(rule)
        return ToolResult.success(
            summary=(
                f"已更新价格提醒 #{rule_id}：{item['stock_name'] or item['symbol']}，"
                f"{_alert_condition_summary(item)}，{'启用' if item['enabled'] else '停用'}。"
            ),
            data=item,
            sources=[{"name": "PanWatch 价格提醒"}],
            observed_at=datetime.now(UTC),
        )

    async def delete_price_alert(_request: RunRequest, arguments: dict) -> ToolResult:
        """Delete one rule and its hit history after human approval."""
        try:
            rule_id = int(arguments.get("rule_id"))
        except (TypeError, ValueError):
            return ToolResult.failure(
                summary="请提供有效的提醒 ID。", error_code="rule_id_invalid"
            )
        rule = get_alert_rule(session, rule_id)
        if rule is None:
            return ToolResult.failure(
                summary=f"未找到价格提醒 #{rule_id}。",
                error_code="price_alert_not_found",
            )
        item = compact_alert_rule(rule)
        try:
            delete_alert_rule(session, rule_id)
        except LookupError:
            return ToolResult.failure(
                summary=f"未找到价格提醒 #{rule_id}。",
                error_code="price_alert_not_found",
            )
        return ToolResult.success(
            summary=f"已删除价格提醒 #{rule_id}：{item['stock_name'] or item['symbol']}。",
            data={"rule_id": rule_id, "deleted": True},
            sources=[{"name": "PanWatch 价格提醒"}],
            observed_at=datetime.now(UTC),
        )

    registry.register(
        ToolSpec(
            name="get_portfolio",
            title="查询持仓",
            description="查询用户的实盘和模拟盘持仓摘要。",
            risk=ToolRisk.READ,
            input_schema={"type": "object", "properties": {}},
        ),
        get_portfolio,
    )
    registry.register(
        ToolSpec(
            name="get_stock_quote",
            title="查询实时行情",
            description="查询一只股票的最新价、涨跌幅和日内交易数据。",
            risk=ToolRisk.READ,
            input_schema={
                "type": "object",
                "required": ["symbol"],
                "properties": {
                    "symbol": {
                        "type": "string",
                        "description": "股票代码，例如 600519",
                    },
                    "market": {
                        "type": "string",
                        "default": "CN",
                        "description": "市场代码",
                    },
                },
            },
        ),
        get_stock_quote,
    )
    registry.register(
        ToolSpec(
            name="find_research_candidates",
            title="发现研究候选",
            description="查询 PanWatch 最新机会信号，返回适合进一步研究的候选标的及其评分、风险和入场计划。只读，不会刷新策略或执行交易。",
            risk=ToolRisk.READ,
            input_schema={
                "type": "object",
                "properties": {
                    "market": {
                        "type": "string",
                        "enum": ["CN", "HK", "US"],
                        "description": "可选市场代码；不填表示全部市场",
                    },
                    "holding": {
                        "type": "string",
                        "enum": ["all", "held", "unheld"],
                        "default": "unheld",
                        "description": "持仓过滤；默认只看未持仓标的",
                    },
                    "risk_level": {
                        "type": "string",
                        "enum": ["all", "low", "medium", "high"],
                        "default": "all",
                        "description": "可选风险等级过滤",
                    },
                    "min_score": {
                        "type": "number",
                        "minimum": 0,
                        "maximum": 100,
                        "default": 70,
                        "description": "最低机会分数",
                    },
                    "limit": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 10,
                        "default": 5,
                        "description": "最多返回候选数量",
                    },
                },
            },
        ),
        find_research_candidates,
    )
    registry.register(
        ToolSpec(
            name="check_trade_strategy",
            title="检查交易策略",
            description=(
                "按用户配置的买入/卖出/禁买条件检查一只股票当前是否满足，"
                "返回逐条对照、形态诊断（高开低走、放量、是否修复等）与结论。"
                "用户问『能不能买/该不该卖/符合我的策略吗』时优先用这个工具；"
                "问卖出、减仓或撤退形态时同时调用 check_sell_discipline 检查六条超短线撤退纪律。"
            ),
            risk=ToolRisk.READ,
            input_schema={
                "type": "object",
                "required": ["symbol"],
                "properties": {
                    "symbol": {"type": "string", "description": "股票代码，例如 600519"},
                    "market": {"type": "string", "default": "CN", "description": "市场代码"},
                },
            },
        ),
        check_trade_strategy,
    )
    registry.register(
        ToolSpec(
            name="check_sell_discipline",
            title="检查超短线撤退信号",
            description=(
                "按超短线六条撤退纪律检查一只 A 股：冲高回落、炸板未封、个股掉队、跌破前低、板块退潮、高开低走。"
                "返回逐条触发/观察/数据不足、证据和需要自问的『当初买入的理由现在还成立吗』。"
                "用户问该不该卖、要不要减仓、是不是该走、冲高回落/炸板/掉队/破前低/板块退潮/高开低走时使用；"
                "这是规则检查，不构成确定性买卖指令。"
            ),
            risk=ToolRisk.READ,
            input_schema={
                "type": "object",
                "required": ["symbol"],
                "properties": {
                    "symbol": {"type": "string", "description": "A 股代码，例如 603626"},
                    "market": {"type": "string", "default": "CN", "description": "目前仅支持 CN"},
                    "sector": {
                        "type": "string",
                        "description": "可选：指定关注的题材/板块名称；不填自动取该股所属题材",
                    },
                },
            },
        ),
        check_sell_discipline,
    )
    registry.register(
        ToolSpec(
            name="record_trade",
            title="记录一笔成交",
            description=(
                "把用户口述或结构化的一笔成交记入 PanWatch 账本（加仓/减仓），需要用户批准。"
                "最省事的方式是把用户原话放进 text，例如『29.5 买入宇晶股份 200 股』；"
                "也可以给 symbol/action/quantity/price。不要用于修改历史交易或银证转账。"
            ),
            risk=ToolRisk.WRITE,
            confirmation_required=True,
            input_schema={
                "type": "object",
                "properties": {
                    "text": {
                        "type": "string",
                        "description": "成交原文/口述，如「今天 29.5 买入 002943 200股，手续费5元」",
                    },
                    "symbol": {"type": "string", "description": "股票代码，例如 002943"},
                    "name": {"type": "string", "description": "股票名称，可选"},
                    "action": {"type": "string", "enum": ["buy", "sell"]},
                    "quantity": {"type": "integer", "exclusiveMinimum": 0},
                    "price": {"type": "number", "exclusiveMinimum": 0},
                    "trade_date": {"type": "string", "description": "YYYY-MM-DD，默认今天"},
                    "fee": {"type": "number", "description": "费用合计，可选"},
                    "external_id": {"type": "string", "description": "券商成交编号，可选（用于去重）"},
                    "account_id": {"type": "integer", "description": "账户 id，只有一个账户时可不填"},
                    "account_name": {"type": "string", "description": "账户名称，可选"},
                    "market": {"type": "string", "default": "CN"},
                },
            },
        ),
        record_trade,
    )
    registry.register(
        ToolSpec(
            name="get_kline_summary",
            title="分析 K 线走势",
            description="获取一只股票的均线、动量和近期 K 线指标摘要。",
            risk=ToolRisk.READ,
            input_schema={
                "type": "object",
                "required": ["symbol"],
                "properties": {
                    "symbol": {
                        "type": "string",
                        "description": "股票代码，例如 600519",
                    },
                    "market": {
                        "type": "string",
                        "default": "CN",
                        "description": "市场代码",
                    },
                },
            },
        ),
        get_kline_summary,
    )
    registry.register(
        ToolSpec(
            name="get_stock_news",
            title="检索股票新闻",
            description="检索一只股票最近七天的相关新闻并返回精简摘要。",
            risk=ToolRisk.READ,
            input_schema={
                "type": "object",
                "required": ["symbol"],
                "properties": {
                    "symbol": {
                        "type": "string",
                        "description": "股票代码，例如 600519",
                    },
                    "market": {
                        "type": "string",
                        "default": "CN",
                        "description": "市场代码",
                    },
                    "limit": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 10,
                        "default": 5,
                    },
                },
            },
        ),
        get_stock_news,
    )
    registry.register(
        ToolSpec(
            name="search_stocks",
            title="搜索股票标的",
            description="按股票代码或名称搜索 PanWatch 股票清单，用于确认标的代码和市场。",
            risk=ToolRisk.READ,
            input_schema={
                "type": "object",
                "required": ["query"],
                "properties": {
                    "query": {"type": "string", "description": "股票代码或名称"},
                    "market": {
                        "type": "string",
                        "enum": ["CN", "HK", "US"],
                        "description": "可选市场代码；不填表示全部市场",
                    },
                    "limit": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 20,
                        "default": 10,
                    },
                },
            },
        ),
        search_stocks_tool,
    )
    registry.register(
        ToolSpec(
            name="get_market_status",
            title="查询市场状态",
            description="查询 A 股、港股和美股当前是否处于交易时段及交易时间安排。",
            risk=ToolRisk.READ,
            input_schema={"type": "object", "properties": {}},
        ),
        get_market_status,
    )
    registry.register(
        ToolSpec(
            name="get_market_overview",
            title="查询大盘概览",
            description=(
                "查询 A 股主要指数（上证指数、深证成指、创业板指）、全市场涨跌家数、涨跌停家数和成交额。"
                "用户问大盘、指数、涨跌家数、市场情绪时优先使用；指数不要用 ETF 或单只股票代码代替。"
            ),
            risk=ToolRisk.READ,
            input_schema={"type": "object", "properties": {}},
        ),
        get_market_overview,
    )
    registry.register(
        ToolSpec(
            name="get_hot_stocks",
            title="查询热门股票",
            description="按成交额或涨幅查询指定市场的热门股票榜单。",
            risk=ToolRisk.READ,
            input_schema={
                "type": "object",
                "properties": {
                    "market": {
                        "type": "string",
                        "enum": ["CN", "HK", "US"],
                        "default": "CN",
                    },
                    "mode": {
                        "type": "string",
                        "enum": ["turnover", "gainers"],
                        "default": "turnover",
                    },
                    "limit": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 30,
                        "default": 10,
                    },
                },
            },
        ),
        get_hot_stocks,
    )
    registry.register(
        ToolSpec(
            name="get_hot_boards",
            title="查询热门板块",
            description="按涨幅、成交额或热度查询指定市场的热门板块和主题。",
            risk=ToolRisk.READ,
            input_schema={
                "type": "object",
                "properties": {
                    "market": {
                        "type": "string",
                        "enum": ["CN", "HK", "US"],
                        "default": "CN",
                    },
                    "mode": {
                        "type": "string",
                        "enum": ["gainers", "turnover", "hot"],
                        "default": "gainers",
                    },
                    "limit": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 20,
                        "default": 10,
                    },
                },
            },
        ),
        get_hot_boards,
    )
    registry.register(
        ToolSpec(
            name="get_board_stocks",
            title="查询板块成分股",
            description="查询指定板块中按涨幅、成交额或热度排序的成分股。",
            risk=ToolRisk.READ,
            input_schema={
                "type": "object",
                "required": ["board_code"],
                "properties": {
                    "board_code": {"type": "string", "description": "板块代码"},
                    "mode": {
                        "type": "string",
                        "enum": ["gainers", "turnover", "hot"],
                        "default": "gainers",
                    },
                    "limit": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 50,
                        "default": 10,
                    },
                },
            },
        ),
        get_board_stocks,
    )
    registry.register(
        ToolSpec(
            name="get_stock_fundamentals",
            title="查询股票基本面",
            description="查询一只股票的估值、盈利、成长和财报期等基本面摘要。",
            risk=ToolRisk.READ,
            input_schema={
                "type": "object",
                "required": ["symbol"],
                "properties": {
                    "symbol": {"type": "string", "description": "股票代码，例如 600519"},
                    "market": {"type": "string", "default": "CN"},
                },
            },
        ),
        get_stock_fundamentals,
    )
    registry.register(
        ToolSpec(
            name="get_capital_flow",
            title="查询资金流向",
            description="查询一只股票的主力、超大单和大单等资金流向摘要。",
            risk=ToolRisk.READ,
            input_schema={
                "type": "object",
                "required": ["symbol"],
                "properties": {
                    "symbol": {"type": "string", "description": "股票代码，例如 600519"},
                    "market": {"type": "string", "default": "CN"},
                },
            },
        ),
        get_capital_flow,
    )
    registry.register(
        ToolSpec(
            name="get_dragon_tiger",
            title="查询龙虎榜",
            description="查询指定交易日的龙虎榜上榜股票、上榜原因和买卖金额。",
            risk=ToolRisk.READ,
            input_schema={
                "type": "object",
                "required": ["date"],
                "properties": {
                    "date": {
                        "type": "string",
                        "description": "交易日期，格式 YYYY-MM-DD",
                    },
                    "market": {"type": "string", "default": "CN"},
                },
            },
        ),
        get_dragon_tiger,
    )
    registry.register(
        ToolSpec(
            name="get_price_alerts",
            title="查询价格提醒",
            description="查询用户已创建的价格提醒，返回提醒 ID、标的、条件和启用状态。",
            risk=ToolRisk.READ,
            input_schema={
                "type": "object",
                "properties": {
                    "symbol": {
                        "type": "string",
                        "description": "可选股票代码；不填则查询所有标的",
                    },
                    "market": {
                        "type": "string",
                        "enum": ["CN", "HK", "US"],
                        "description": "可选市场代码",
                    },
                    "enabled": {
                        "type": "boolean",
                        "description": "可选，仅返回启用或停用的提醒",
                    },
                    "limit": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 50,
                        "default": 20,
                    },
                },
            },
        ),
        get_price_alerts,
    )
    registry.register(
        ToolSpec(
            name="update_price_alert",
            title="修改价格提醒",
            description="修改一条价格提醒的名称、目标价、方向或启用状态，需要用户批准。",
            risk=ToolRisk.WRITE,
            confirmation_required=True,
            input_schema={
                "type": "object",
                "required": ["rule_id"],
                "properties": {
                    "rule_id": {
                        "type": "integer",
                        "description": "查询价格提醒得到的提醒 ID",
                    },
                    "name": {"type": "string", "description": "新的提醒名称"},
                    "enabled": {"type": "boolean", "description": "是否启用"},
                    "direction": {
                        "type": "string",
                        "enum": ["above", "below"],
                        "description": "价格触发方向",
                    },
                    "target_price": {
                        "type": "number",
                        "exclusiveMinimum": 0,
                        "description": "新的目标价格",
                    },
                    "cooldown_minutes": {
                        "type": "integer",
                        "minimum": 0,
                        "description": "触发后的冷却分钟数",
                    },
                    "max_triggers_per_day": {
                        "type": "integer",
                        "minimum": 0,
                        "description": "每日最大触发次数，0 表示不限制",
                    },
                    "repeat_mode": {
                        "type": "string",
                        "enum": ["once", "repeat"],
                    },
                    "market_hours_mode": {
                        "type": "string",
                        "enum": ["trading_only", "always"],
                    },
                    "expire_at": {
                        "type": ["string", "null"],
                        "description": "ISO-8601 到期时间；传 null 清除到期时间",
                    },
                },
            },
        ),
        update_price_alert,
    )
    registry.register(
        ToolSpec(
            name="delete_price_alert",
            title="删除价格提醒",
            description="删除一条价格提醒及其历史命中记录，需要用户批准。",
            risk=ToolRisk.WRITE,
            confirmation_required=True,
            input_schema={
                "type": "object",
                "required": ["rule_id"],
                "properties": {
                    "rule_id": {
                        "type": "integer",
                        "description": "查询价格提醒得到的提醒 ID",
                    }
                },
            },
        ),
        delete_price_alert,
    )
    registry.register(
        ToolSpec(
            name="create_price_alert",
            title="创建价格提醒",
            description="为已收录的股票创建盘中价格提醒，需要用户批准。",
            risk=ToolRisk.WRITE,
            confirmation_required=True,
            input_schema={
                "type": "object",
                "required": ["symbol", "direction", "target_price"],
                "properties": {
                    "symbol": {
                        "type": "string",
                        "description": "股票代码，例如 600519",
                    },
                    "market": {
                        "type": "string",
                        "default": "CN",
                        "description": "市场代码",
                    },
                    "direction": {
                        "type": "string",
                        "enum": ["above", "below"],
                        "description": "价格向上或向下触及目标价",
                    },
                    "target_price": {"type": "number", "exclusiveMinimum": 0},
                    "cooldown_minutes": {
                        "type": "integer",
                        "minimum": 0,
                        "default": 30,
                    },
                    "name": {"type": "string", "description": "可选的提醒名称"},
                },
            },
        ),
        create_price_alert,
    )
    for name in (
        "find_research_candidates",
        "get_kline_summary",
        "get_hot_stocks",
        "get_hot_boards",
        "get_board_stocks",
        "get_stock_fundamentals",
        "get_capital_flow",
        "get_dragon_tiger",
        "update_price_alert",
        "delete_price_alert",
        "create_price_alert",
    ):
        registry.set_exposure(name, ToolExposure.DEFERRED)
    return registry
