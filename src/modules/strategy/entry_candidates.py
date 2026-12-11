from __future__ import annotations

import asyncio
import logging
import os
from datetime import date, datetime, timedelta

from sqlalchemy import and_, case, func, or_, text

from src.platform.runtime.config import Settings
from src.platform.marketdata.collectors.discovery_collector import (
    DEFAULT_DISCOVERY_PROVIDER,
    EastMoneyDiscoveryCollector,
)
from src.platform.marketdata.collectors.kline_collector import KlineCollector
from src.platform.persistence.json_safe import to_jsonable
from src.platform.marketdata.marketdata_client import md_stock_data
from src.platform.notifications.notifier import get_global_proxy
from src.platform.scheduling.timezone import to_iso_with_tz, utc_now
from src.platform.marketdata.models import MarketCode
from src.platform.persistence.database import SessionLocal
from src.platform.persistence.models import (
    EntryCandidate,
    EntryCandidateFeedback,
    EntryCandidateOutcome,
    MarketScanSnapshot,
    Position,
    Stock,
    StockSuggestion,
)

logger = logging.getLogger(__name__)


ACTION_BASE_SCORE: dict[str, float] = {
    "buy": 78.0,
    "add": 72.0,
    "hold": 58.0,
    "watch": 52.0,
    "alert": 45.0,
    "reduce": 30.0,
    "sell": 20.0,
    "avoid": 15.0,
}

AGENT_LABELS: dict[str, str] = {
    "premarket_outlook": "盘前分析",
    "intraday_monitor": "盘中监测",
    "daily_report": "收盘复盘",
    "market_scan": "市场扫描",
}


CANDIDATE_SOURCE_LABELS: dict[str, str] = {
    "watchlist": "关注池",
    "market_scan": "市场池",
    "mixed": "市场+关注",
}


STRATEGY_LABELS: dict[str, str] = {
    "trend_follow": "趋势延续",
    "macd_golden": "MACD金叉",
    "volume_breakout": "放量突破",
    "momentum": "动量强化",
    "pullback": "回踩确认",
    "rebound": "超跌反弹",
    "watchlist_agent": "Agent建议",
}

# 候选来源标签：前端按这个显示「这只票从哪来」
SOURCE_LABELS: dict[str, str] = {
    "turnover": "成交额榜",
    "gainers": "涨幅榜",
    "limit_up": "涨停池",
    "hot_board": "强势板块",
    "watchlist": "自选",
    "holding": "持仓",
    "agent": "Agent建议",
    "playbook": "我的策略命中",
    "history": "历史回补",
}

# 每市场每个来源的采集配额：避免候选被单一榜单（尤其成交额榜）支配
SOURCE_QUOTAS: dict[str, int] = {
    "turnover": 30,
    "gainers": 30,
    "limit_up": 40,
    "hot_board": 40,
}

# 每市场候选上限（去重后）
MAX_POOL_PER_MARKET = 120

# 来源归类：市场侧与关注侧同时出现才算「融合池」
MARKET_SIDE_SOURCES = {"turnover", "gainers", "limit_up", "hot_board", "history"}
WATCH_SIDE_SOURCES = {"watchlist", "holding", "agent", "playbook"}


def _source_pool_of(sources: list[str] | None) -> str:
    """融合池 = 同一只票命中 2 个及以上来源（例如涨停池 ∩ 强势板块、强势板块 ∩ 自选）。"""
    tags = {str(item) for item in (sources or []) if str(item)}
    if len(tags) >= 2:
        return "mixed"
    if tags & MARKET_SIDE_SOURCES:
        return "market_scan"
    return "watchlist"

MARKET_SCAN_SEED_SYMBOLS: dict[str, list[str]] = {
    "CN": [
        "600519",
        "601318",
        "601127",
        "300750",
        "300308",
        "000333",
        "002594",
        "601899",
        "600036",
        "600900",
        "000858",
        "601288",
        "600276",
        "601888",
        "000651",
    ],
    "HK": [
        "00700",
        "09988",
        "03690",
        "01810",
        "02318",
        "01299",
        "00941",
        "00388",
        "00883",
        "09999",
        "01398",
        "02628",
    ],
    "US": [
        "AAPL",
        "MSFT",
        "NVDA",
        "AMZN",
        "GOOGL",
        "META",
        "TSLA",
        "AMD",
        "NFLX",
        "INTC",
        "BABA",
        "PDD",
        "NIO",
        "TSM",
        "QQQ",
    ],
}


def _clamp(value: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, value))


def _safe_float(value) -> float | None:
    try:
        if value is None:
            return None
        return float(value)
    except Exception:
        return None


def _to_market(value: str | None) -> MarketCode:
    try:
        return MarketCode((value or "CN").strip().upper())
    except Exception:
        return MarketCode.CN


def _resolve_market_scan_proxy() -> str | None:
    try:
        proxy = (get_global_proxy() or "").strip()
        if proxy:
            return proxy
    except Exception:
        pass
    try:
        proxy = (Settings().http_proxy or "").strip()
        if proxy:
            return proxy
    except Exception:
        pass
    return None


def _run_async(coro):
    try:
        return asyncio.run(coro)
    except RuntimeError:
        # In case we're in an already running loop, create an isolated one.
        loop = asyncio.new_event_loop()
        try:
            return loop.run_until_complete(coro)
        finally:
            loop.close()


def _candidate_sort_key(item: dict) -> tuple[int, float, float]:
    meta = item.get("meta") if isinstance(item.get("meta"), dict) else {}
    source = str(meta.get("source") or "")
    source_priority = {
        "market_scan": 0,
        "market_scan_local": 0,
        "market_scan_history": 1,
        "market_scan_seed_universe": 2,
        "market_scan_seed_watchlist": 3,
    }
    quote = item.get("quote_seed") if isinstance(item.get("quote_seed"), dict) else {}
    turnover = _safe_float(quote.get("turnover")) or 0.0
    change_abs = abs(_safe_float(quote.get("change_pct")) or 0.0)
    return (
        source_priority.get(source, 9),
        -float(turnover),
        -float(change_abs),
    )


def _extract_price_from_meta(meta: dict | None) -> dict:
    data = meta if isinstance(meta, dict) else {}
    quote = data.get("quote") if isinstance(data.get("quote"), dict) else {}
    context = data.get("context") if isinstance(data.get("context"), dict) else {}
    context_quote = (
        context.get("quote") if isinstance(context.get("quote"), dict) else {}
    )
    kline = data.get("kline") if isinstance(data.get("kline"), dict) else {}
    context_kline = (
        context.get("kline") if isinstance(context.get("kline"), dict) else {}
    )
    plan = data.get("plan") if isinstance(data.get("plan"), dict) else {}

    price = (
        _safe_float(quote.get("current_price"))
        or _safe_float(context_quote.get("current_price"))
        or _safe_float(data.get("trigger_price"))
        or _safe_float(data.get("current_price"))
        or _safe_float(kline.get("last_close"))
        or _safe_float(kline.get("close"))
        or _safe_float(context_kline.get("last_close"))
        or _safe_float(context_kline.get("close"))
        or _safe_float(plan.get("entry_price"))
    )
    change_pct = (
        _safe_float(quote.get("change_pct"))
        or _safe_float(context_quote.get("change_pct"))
        or _safe_float(data.get("change_pct"))
    )
    result = {}
    if price is not None:
        result["current_price"] = price
    if change_pct is not None:
        result["change_pct"] = change_pct
    return result


def _normalize_kline_summary(data: dict | None) -> dict:
    raw = data if isinstance(data, dict) else {}
    if not raw:
        return {}
    out: dict[str, object] = {}
    text_keys = ("trend", "macd_cross", "rsi_status", "kdj_status")
    num_keys = (
        "volume_ratio",
        "support",
        "resistance",
        "support_m",
        "resistance_m",
        "last_close",
        "close",
    )
    for key in text_keys:
        val = raw.get(key)
        if val is None:
            continue
        text = str(val).strip()
        if text:
            out[key] = text
    for key in num_keys:
        val = _safe_float(raw.get(key))
        if val is not None:
            out[key] = val
    return out


def _extract_kline_from_meta(meta: dict | None) -> dict:
    data = meta if isinstance(meta, dict) else {}
    if not data:
        return {}

    candidates: list[dict] = []
    for key in ("kline", "kline_summary"):
        item = data.get(key)
        if isinstance(item, dict):
            candidates.append(item)
    context = data.get("context")
    if isinstance(context, dict):
        for key in ("kline", "kline_summary"):
            item = context.get(key)
            if isinstance(item, dict):
                candidates.append(item)
    source_meta = data.get("source_meta")
    if isinstance(source_meta, dict):
        for key in ("kline", "kline_summary"):
            item = source_meta.get(key)
            if isinstance(item, dict):
                candidates.append(item)

    for item in candidates:
        normalized = _normalize_kline_summary(item)
        if normalized:
            return normalized
    return {}


def _load_quote_fallbacks(
    keys: set[str], *, lookback_days: int = 2, max_rows: int = 4000
) -> dict[str, dict]:
    if not keys:
        return {}

    symbols = sorted({k.split(":", 1)[1] for k in keys if ":" in k})
    if not symbols:
        return {}

    cutoff = utc_now() - timedelta(days=max(1, int(lookback_days)))
    db = SessionLocal()
    try:
        rows = (
            db.query(StockSuggestion)
            .filter(
                StockSuggestion.stock_symbol.in_(symbols),
                StockSuggestion.agent_name == "intraday_monitor",
                StockSuggestion.created_at >= cutoff,
            )
            .order_by(StockSuggestion.id.desc())
            .limit(max_rows)
            .all()
        )
    finally:
        db.close()

    fallback: dict[str, dict] = {}
    for row in rows:
        key = f"{_to_market(row.stock_market).value}:{row.stock_symbol}"
        if key not in keys or key in fallback:
            continue
        quote = _extract_price_from_meta(row.meta or {})
        if _safe_float(quote.get("current_price")) is not None:
            fallback[key] = quote
        if len(fallback) >= len(keys):
            break
    return fallback


def _load_kline_fallbacks(
    keys: set[str], *, lookback_days: int = 7, max_rows: int = 6000
) -> dict[str, dict]:
    if not keys:
        return {}
    symbols = sorted({k.split(":", 1)[1] for k in keys if ":" in k})
    if not symbols:
        return {}

    cutoff_day = (date.today() - timedelta(days=max(1, int(lookback_days)))).strftime("%Y-%m-%d")
    cutoff_time = utc_now() - timedelta(days=max(1, int(lookback_days)))
    fallback: dict[str, dict] = {}

    db = SessionLocal()
    try:
        rows = (
            db.query(EntryCandidate)
            .filter(
                EntryCandidate.stock_symbol.in_(symbols),
                EntryCandidate.snapshot_date >= cutoff_day,
            )
            .order_by(EntryCandidate.snapshot_date.desc(), EntryCandidate.updated_at.desc())
            .limit(max_rows)
            .all()
        )
        for row in rows:
            key = f"{_to_market(row.stock_market).value}:{row.stock_symbol}"
            if key not in keys or key in fallback:
                continue
            kline = _extract_kline_from_meta(row.meta if isinstance(row.meta, dict) else {})
            if not kline:
                continue
            fallback[key] = kline
            if len(fallback) >= len(keys):
                return fallback

        srows = (
            db.query(StockSuggestion)
            .filter(
                StockSuggestion.stock_symbol.in_(symbols),
                StockSuggestion.created_at >= cutoff_time,
                StockSuggestion.agent_name.in_(("intraday_monitor", "premarket_outlook", "daily_report")),
            )
            .order_by(StockSuggestion.id.desc())
            .limit(max_rows)
            .all()
        )
        for row in srows:
            key = f"{_to_market(row.stock_market).value}:{row.stock_symbol}"
            if key not in keys or key in fallback:
                continue
            kline = _extract_kline_from_meta(row.meta if isinstance(row.meta, dict) else {})
            if not kline:
                continue
            fallback[key] = kline
            if len(fallback) >= len(keys):
                break
    finally:
        db.close()

    return fallback


def _score_suggestion(
    *,
    action: str,
    suggestion: StockSuggestion,
    quote: dict | None,
    kline: dict | None,
) -> tuple[float, list[str]]:
    score = ACTION_BASE_SCORE.get((action or "").strip().lower(), 45.0)
    evidence: list[str] = []

    if suggestion.signal:
        evidence.append(f"建议信号: {suggestion.signal}")
    if suggestion.reason:
        evidence.append(f"建议依据: {suggestion.reason}")

    if quote:
        pct = _safe_float(quote.get("change_pct"))
        if pct is not None:
            if 0.5 <= abs(pct) <= 6:
                score += 2
                evidence.append(f"当日波动适中({pct:+.2f}%)")
            elif abs(pct) >= 10:
                score -= 3
                evidence.append(f"当日波动过大({pct:+.2f}%)")

    if kline:
        trend = (kline.get("trend") or "").strip()
        if trend == "多头排列":
            score += 8
            evidence.append("均线多头排列")
        elif trend == "空头排列":
            score -= 8
            evidence.append("均线空头排列")

        macd = (kline.get("macd_cross") or "").strip()
        if macd == "金叉":
            score += 5
            evidence.append("MACD 金叉")
        elif macd == "死叉":
            score -= 5
            evidence.append("MACD 死叉")

        rsi_status = (kline.get("rsi_status") or "").strip()
        if rsi_status in ("超卖", "偏弱"):
            score += 2
            evidence.append(f"RSI {rsi_status}")
        elif rsi_status in ("超买",):
            score -= 3
            evidence.append(f"RSI {rsi_status}")

        kdj_status = (kline.get("kdj_status") or "").strip()
        if "金叉" in kdj_status:
            score += 3
            evidence.append("KDJ 金叉")
        elif "死叉" in kdj_status:
            score -= 3
            evidence.append("KDJ 死叉")

        vol_ratio = _safe_float(kline.get("volume_ratio"))
        if vol_ratio is not None:
            if vol_ratio >= 2:
                score += 4
                evidence.append(f"量比放大({vol_ratio:.1f}x)")
            elif vol_ratio >= 1.3:
                score += 2
                evidence.append(f"量比温和放大({vol_ratio:.1f}x)")

    q = suggestion.meta or {}
    quality = _safe_float((q.get("context_quality_score") if isinstance(q, dict) else None))
    if quality is not None:
        quality_bonus = _clamp((quality - 60.0) / 10.0, -3.0, 5.0)
        score += quality_bonus
        evidence.append(f"上下文质量分 {quality:.0f}")

    created_at = suggestion.created_at
    if created_at:
        try:
            if created_at.tzinfo is None:
                created_at = created_at.replace(tzinfo=utc_now().tzinfo)
            hours = (utc_now() - created_at).total_seconds() / 3600.0
            if hours <= 6:
                score += 3
                evidence.append("建议新鲜度高(6h内)")
            elif hours >= 48:
                score -= 3
                evidence.append("建议时效偏旧(48h+)")
        except Exception:
            pass

    score = _clamp(score, 0.0, 100.0)
    return score, evidence[:8]


def _build_plan(
    *,
    action: str,
    quote: dict | None,
    kline: dict | None,
    suggestion_meta: dict | None = None,
) -> dict:
    meta = suggestion_meta if isinstance(suggestion_meta, dict) else {}
    meta_quote = meta.get("quote") if isinstance(meta.get("quote"), dict) else {}
    context = meta.get("context") if isinstance(meta.get("context"), dict) else {}
    context_quote = (
        context.get("quote") if isinstance(context.get("quote"), dict) else {}
    )
    meta_plan = meta.get("plan") if isinstance(meta.get("plan"), dict) else {}

    price = (
        _safe_float((quote or {}).get("current_price"))
        or _safe_float(meta_quote.get("current_price"))
        or _safe_float(context_quote.get("current_price"))
        or _safe_float(meta.get("trigger_price"))
        or _safe_float(meta.get("current_price"))
        or _safe_float(meta_plan.get("entry_price"))
        or _safe_float((kline or {}).get("last_close"))
    )
    support = _safe_float((kline or {}).get("support_m")) or _safe_float((kline or {}).get("support"))
    resistance = _safe_float((kline or {}).get("resistance_m")) or _safe_float((kline or {}).get("resistance"))
    trend = (kline or {}).get("trend") or ""

    entry_low = None
    entry_high = None
    stop_loss = None
    target_price = None
    invalidation = ""

    if price is not None:
        if support is None:
            support = price * 0.95
        if resistance is None:
            resistance = price * 1.06

        if action in ("buy", "add"):
            entry_low = price * 0.99
            entry_high = price * 1.01
            stop_loss = (support * 0.985) if support else (price * 0.95)
            if resistance and resistance > price:
                target_price = resistance * 0.99
            else:
                target_price = price * 1.06
            invalidation = f"若跌破 {stop_loss:.2f} 则失效"
        elif action in ("hold", "watch"):
            stop_loss = (support * 0.98) if support else (price * 0.94)
            target_price = (resistance * 0.99) if resistance else (price * 1.04)
            invalidation = f"若跌破 {stop_loss:.2f} 则转防守"
        else:
            invalidation = "当前以风险控制为主，不建议新开仓"

    return {
        "entry_low": entry_low,
        "entry_high": entry_high,
        "stop_loss": stop_loss,
        "target_price": target_price,
        "invalidation": invalidation,
        "trend": trend,
        "support": support,
        "resistance": resistance,
    }


def _candidate_source_label(source: str) -> str:
    return CANDIDATE_SOURCE_LABELS.get((source or "").strip(), source or "")


def _strategy_labels(tags: list[str] | None) -> list[str]:
    out: list[str] = []
    for t in tags or []:
        if not t:
            continue
        out.append(STRATEGY_LABELS.get(t, t))
    return out


def _plan_quality(plan: dict | None) -> int:
    p = plan if isinstance(plan, dict) else {}
    score = 0
    if _safe_float(p.get("entry_low")) is not None or _safe_float(p.get("entry_high")) is not None:
        score += 30
    if _safe_float(p.get("stop_loss")) is not None:
        score += 30
    if _safe_float(p.get("target_price")) is not None:
        score += 30
    if str(p.get("invalidation") or "").strip():
        score += 10
    return int(_clamp(float(score), 0, 100))


def _load_holding_keys() -> set[str]:
    db = SessionLocal()
    try:
        rows = (
            db.query(Stock.market, Stock.symbol)
            .join(Position, Position.stock_id == Stock.id)
            .all()
        )
        return {
            f"{(m or 'CN').strip().upper()}:{(s or '').strip()}"
            for m, s in rows
            if s
        }
    finally:
        db.close()


def _parse_day(value: str | None) -> date | None:
    if not value:
        return None
    text = str(value).strip()
    if not text:
        return None
    for fmt in ("%Y-%m-%d", "%Y/%m/%d"):
        try:
            return datetime.strptime(text[:10], fmt).date()
        except Exception:
            continue
    return None


def _pick_close_on_or_before(klines: list, target: date) -> float | None:
    if not klines:
        return None
    rows: list[tuple[date, float]] = []
    for k in klines:
        d = _parse_day(getattr(k, "date", None))
        c = getattr(k, "close", None)
        if d is None or c is None:
            continue
        try:
            rows.append((d, float(c)))
        except Exception:
            continue
    if not rows:
        return None
    rows.sort(key=lambda x: x[0])
    for d, c in reversed(rows):
        if d <= target:
            return c
    return None


def _derive_market_scan_decision(quote: dict | None, kline: dict | None) -> dict:
    q = quote or {}
    k = kline or {}
    points = 0
    tags: list[str] = []
    reasons: list[str] = []

    trend = (k.get("trend") or "").strip()
    if trend == "多头排列":
        points += 2
        tags.append("trend_follow")
        reasons.append("均线多头排列")
    elif trend == "空头排列":
        points -= 2

    macd = (k.get("macd_cross") or "").strip()
    if macd == "金叉":
        points += 2
        tags.append("macd_golden")
        reasons.append("MACD金叉")
    elif macd == "死叉":
        points -= 2

    vol_ratio = _safe_float(k.get("volume_ratio"))
    if vol_ratio is not None:
        if vol_ratio >= 1.8:
            points += 1
            tags.append("volume_breakout")
            reasons.append(f"放量({vol_ratio:.1f}x)")
        elif vol_ratio <= 0.7:
            points -= 1

    pct = _safe_float(q.get("change_pct"))
    if pct is not None:
        if 1.5 <= pct <= 8.5:
            points += 1
            tags.append("momentum")
            reasons.append(f"涨幅{pct:+.2f}%")
        elif pct >= 10.5:
            points -= 2
        elif pct <= -5.5:
            points += 1
            tags.append("rebound")
            reasons.append("短线超跌")

    support = _safe_float(k.get("support_m")) or _safe_float(k.get("support"))
    last_close = _safe_float(k.get("last_close")) or _safe_float(q.get("current_price"))
    if support and last_close and 0 < support < last_close <= support * 1.03:
        points += 1
        tags.append("pullback")
        reasons.append("回踩支撑附近")

    action = "watch"
    action_label = "观望"
    if points >= 4:
        action = "buy"
        action_label = "建仓"
    elif points >= 3:
        action = "add"
        action_label = "准备加仓"
    elif points <= -3:
        action = "avoid"
        action_label = "回避"

    signal = "，".join(_strategy_labels(tags[:3])) if tags else "暂无明确信号"
    reason = "，".join(reasons[:3]) if reasons else "等待更高确定性信号后介入"
    return {
        "action": action,
        "action_label": action_label,
        "signal": signal,
        "reason": reason,
        "strategy_tags": tags,
        "points": points,
    }


def _score_market_scan_candidate(
    *, action: str, quote: dict | None, kline: dict | None, strategy_tags: list[str] | None
) -> tuple[float, list[str]]:
    score = ACTION_BASE_SCORE.get((action or "").strip().lower(), 45.0)
    evidence: list[str] = []

    q = quote or {}
    k = kline or {}
    tags = strategy_tags or []

    if tags:
        score += min(8, len(tags) * 2)
        evidence.append("策略信号: " + " / ".join(_strategy_labels(tags[:3])))

    pct = _safe_float(q.get("change_pct"))
    if pct is not None:
        if 1 <= pct <= 7:
            score += 2
            evidence.append(f"价格动量({pct:+.2f}%)")
        elif pct >= 10:
            score -= 3
            evidence.append(f"涨幅过热({pct:+.2f}%)")

    turnover = _safe_float(q.get("turnover"))
    if turnover is not None:
        if turnover >= 3e9:
            score += 3
            evidence.append("成交额高")
        elif turnover >= 1e9:
            score += 1

    trend = (k.get("trend") or "").strip()
    if trend == "多头排列":
        score += 5
        evidence.append("均线多头排列")
    elif trend == "空头排列":
        score -= 6
        evidence.append("均线空头排列")

    score = _clamp(score, 0.0, 100.0)
    return score, evidence[:8]


def _derive_decision_cfg(quote: dict | None, kline: dict | None, rules: dict | None = None) -> dict:
    """可配置版档位判定：规则数值来自 scoring_config。"""
    from src.modules.strategy import scoring_config

    cfg = rules if isinstance(rules, dict) else scoring_config.load()
    r = cfg["action_rules"]
    q = quote or {}
    k = kline or {}
    points = 0.0
    tags: list[str] = []
    reasons: list[str] = []

    trend = (k.get("trend") or "").strip()
    if trend == "多头排列":
        points += float(r["ma_bull"])
        tags.append("trend_follow")
        reasons.append("均线多头排列")
    elif trend == "空头排列":
        points += float(r["ma_bear"])

    macd = (k.get("macd_cross") or "").strip()
    if macd == "金叉":
        points += float(r["macd_golden"])
        tags.append("macd_golden")
        reasons.append("MACD金叉")
    elif macd == "死叉":
        points += float(r["macd_dead"])

    vol_ratio = _safe_float(k.get("volume_ratio"))
    if vol_ratio is not None:
        if vol_ratio >= float(r["volume_up_ratio"]):
            points += float(r["volume_up"])
            tags.append("volume_breakout")
            reasons.append(f"放量({vol_ratio:.1f}x)")
        elif vol_ratio <= float(r["volume_down_ratio"]):
            points += float(r["volume_down"])

    pct = _safe_float(q.get("change_pct"))
    if pct is not None:
        if float(r["pct_ok_min"]) <= pct <= float(r["pct_ok_max"]):
            points += float(r["pct_ok"])
            tags.append("momentum")
            reasons.append(f"涨幅{pct:+.2f}%")
        elif pct >= float(r["pct_hot_min"]):
            points += float(r["pct_hot"])
        elif pct <= float(r["pct_rebound_max"]):
            points += float(r["pct_rebound"])
            tags.append("rebound")
            reasons.append("短线超跌")

    support = _safe_float(k.get("support_m")) or _safe_float(k.get("support"))
    last_close = _safe_float(k.get("last_close")) or _safe_float(q.get("current_price"))
    near = float(r["support_near_pct"]) / 100.0
    if support and last_close and 0 < support < last_close <= support * (1 + near):
        points += float(r["support_near"])
        tags.append("pullback")
        reasons.append("回踩支撑附近")

    thresholds = cfg["action_thresholds"]
    action = "watch"
    action_label = "观望"
    if points >= float(thresholds["buy"]):
        action, action_label = "buy", "建仓"
    elif points >= float(thresholds["add"]):
        action, action_label = "add", "准备加仓"
    elif points <= float(thresholds["avoid"]):
        action, action_label = "avoid", "回避"

    signal = "；".join(_strategy_labels(tags[:3])) if tags else "暂无明确信号"
    reason = "；".join(reasons[:3]) if reasons else "等待更高确定性信号后介入"
    return {
        "action": action,
        "action_label": action_label,
        "signal": signal,
        "reason": reason,
        "strategy_tags": tags,
        "points": points,
    }


def _score_candidate_cfg(
    *,
    action: str,
    quote: dict | None,
    kline: dict | None,
    strategy_tags: list[str] | None,
    rules: dict | None = None,
) -> tuple[float, list[str]]:
    """可配置版加减项打分：基础分 + 标签 + 涨幅 + 成交额 + 均线。"""
    from src.modules.strategy import scoring_config

    cfg = rules if isinstance(rules, dict) else scoring_config.load()
    base = cfg["base_scores"]
    sr = cfg["score_rules"]
    score = float(base.get((action or "").strip().lower(), 45.0))
    evidence: list[str] = []
    q = quote or {}
    k = kline or {}
    tags = strategy_tags or []

    if tags:
        score += min(float(sr["tag_cap"]), len(tags) * float(sr["tag_each"]))
        evidence.append("策略信号: " + " / ".join(_strategy_labels(tags[:3])))

    pct = _safe_float(q.get("change_pct"))
    if pct is not None:
        if float(sr["pct_ok_min"]) <= pct <= float(sr["pct_ok_max"]):
            score += float(sr["pct_ok"])
            evidence.append(f"价格动量({pct:+.2f}%)")
        elif pct >= float(sr["pct_hot_min"]):
            score += float(sr["pct_hot"])
            evidence.append(f"涨幅过热({pct:+.2f}%)")

    turnover = _safe_float(q.get("turnover"))
    if turnover is not None:
        if turnover >= float(sr["turnover_high_amount"]):
            score += float(sr["turnover_high"])
            evidence.append("成交额高")
        elif turnover >= float(sr["turnover_mid_amount"]):
            score += float(sr["turnover_mid"])

    trend = (k.get("trend") or "").strip()
    if trend == "多头排列":
        score += float(sr["ma_bull"])
        evidence.append("均线多头排列")
    elif trend == "空头排列":
        score += float(sr["ma_bear"])
        evidence.append("均线空头排列")

    return _clamp(score, 0.0, 100.0), evidence[:8]


def _score_suggestion_cfg(
    *, action: str, suggestion, quote: dict | None, kline: dict | None, rules: dict | None = None
) -> tuple[float, list[str]]:
    """可配置版：自选 / Agent 建议的加减项。"""
    from src.modules.strategy import scoring_config

    cfg = rules if isinstance(rules, dict) else scoring_config.load()
    base = cfg["base_scores"]
    sr = cfg["suggestion_rules"]
    score = float(base.get((action or "").strip().lower(), 45.0))
    evidence: list[str] = []
    q = quote or {}
    k = kline or {}

    if getattr(suggestion, "signal", None):
        evidence.append(f"建议信号: {suggestion.signal}")
    if getattr(suggestion, "reason", None):
        evidence.append(f"建议依据: {suggestion.reason}")

    pct = _safe_float(q.get("change_pct"))
    if pct is not None:
        if float(sr["pct_ok_min"]) <= abs(pct) <= float(sr["pct_ok_max"]):
            score += float(sr["pct_ok"])
            evidence.append(f"当日波动适中({pct:+.2f}%)")
        elif abs(pct) >= float(sr["pct_hot_min"]):
            score += float(sr["pct_hot"])
            evidence.append(f"当日波动过大({pct:+.2f}%)")

    trend = (k.get("trend") or "").strip()
    if trend == "多头排列":
        score += float(sr["ma_bull"])
        evidence.append("均线多头排列")
    elif trend == "空头排列":
        score += float(sr["ma_bear"])
        evidence.append("均线空头排列")

    macd = (k.get("macd_cross") or "").strip()
    if macd == "金叉":
        score += float(sr["macd_golden"])
        evidence.append("MACD 金叉")
    elif macd == "死叉":
        score += float(sr["macd_dead"])
        evidence.append("MACD 死叉")

    rsi_status = (k.get("rsi_status") or "").strip()
    if rsi_status in ("超卖", "偏弱"):
        score += float(sr["rsi_oversold"])
        evidence.append(f"RSI {rsi_status}")
    elif rsi_status == "超买":
        score += float(sr["rsi_overbought"])
        evidence.append("RSI 超买")

    kdj_status = (k.get("kdj_status") or "").strip()
    if "金叉" in kdj_status:
        score += float(sr["kdj_golden"])
        evidence.append("KDJ 金叉")
    elif "死叉" in kdj_status:
        score += float(sr["kdj_dead"])
        evidence.append("KDJ 死叉")

    vol_ratio = _safe_float(k.get("volume_ratio"))
    if vol_ratio is not None:
        if vol_ratio >= float(sr["volume_high_ratio"]):
            score += float(sr["volume_high"])
            evidence.append(f"量比放大({vol_ratio:.1f}x)")
        elif vol_ratio >= float(sr["volume_mid_ratio"]):
            score += float(sr["volume_mid"])
            evidence.append(f"量比温和放大({vol_ratio:.1f}x)")

    meta = getattr(suggestion, "meta", None) or {}
    quality = _safe_float(meta.get("context_quality_score") if isinstance(meta, dict) else None)
    if quality is not None:
        bonus = _clamp((quality - 60.0) / 10.0, float(sr["context_penalty_min"]), float(sr["context_bonus_max"]))
        score += bonus
        evidence.append(f"上下文质量分 {quality:.0f}")

    created_at = getattr(suggestion, "created_at", None)
    if created_at:
        try:
            if created_at.tzinfo is None:
                created_at = created_at.replace(tzinfo=utc_now().tzinfo)
            hours = (utc_now() - created_at).total_seconds() / 3600.0
            if hours <= float(sr["fresh_hours"]):
                score += float(sr["fresh_bonus"])
                evidence.append("建议新鲜度高(6h内)")
            elif hours >= float(sr["stale_hours"]):
                score += float(sr["stale_penalty"])
                evidence.append("建议时效偏旧(48h+)")
        except Exception:  # noqa: BLE001
            pass

    return _clamp(score, 0.0, 100.0), evidence[:8]


def _load_market_scan_history_inputs(
    *, market: str, limit: int, max_days: int = 7
) -> dict[str, dict]:
    if limit <= 0:
        return {}

    mkt = (market or "CN").strip().upper()
    cutoff = (date.today() - timedelta(days=max(1, int(max_days)))).strftime("%Y-%m-%d")
    db = SessionLocal()
    try:
        rows = (
            db.query(EntryCandidate)
            .filter(
                EntryCandidate.candidate_source.in_(("market_scan", "mixed")),
                EntryCandidate.stock_market == mkt,
                EntryCandidate.snapshot_date >= cutoff,
            )
            .order_by(
                case((EntryCandidate.status == "active", 0), else_=1),
                EntryCandidate.snapshot_date.desc(),
                EntryCandidate.score.desc(),
                EntryCandidate.updated_at.desc(),
            )
            .limit(max(1, int(limit)) * 8)
            .all()
        )
    finally:
        db.close()

    out: dict[str, dict] = {}
    for row in rows:
        symbol = (row.stock_symbol or "").strip()
        if not symbol:
            continue
        key = f"{mkt}:{symbol}"
        if key in out:
            continue

        meta = row.meta if isinstance(row.meta, dict) else {}
        quote = meta.get("quote") if isinstance(meta.get("quote"), dict) else {}
        quote_seed = {
            "current_price": _safe_float(quote.get("current_price")),
            "change_pct": _safe_float(quote.get("change_pct")),
            "turnover": _safe_float(quote.get("turnover")),
            "volume": _safe_float(quote.get("volume")),
        }
        if quote_seed["current_price"] is None:
            if row.entry_low is not None and row.entry_high is not None:
                quote_seed["current_price"] = (float(row.entry_low) + float(row.entry_high)) / 2
            elif row.entry_high is not None:
                quote_seed["current_price"] = float(row.entry_high)
            elif row.entry_low is not None:
                quote_seed["current_price"] = float(row.entry_low)

        out[key] = {
            "symbol": symbol,
            "market": mkt,
            "stock_name": (row.stock_name or symbol).strip(),
            "candidate_source": "market_scan",
            "source_agent": (row.source_agent or "market_scan"),
            "source_suggestion_id": row.source_suggestion_id,
            "source_trace_id": row.source_trace_id or "",
            "quote_seed": quote_seed,
            "action": (row.action or "").strip().lower(),
            "action_label": (row.action_label or "").strip(),
            "signal": (row.signal or "").strip(),
            "reason": (row.reason or "").strip(),
            "strategy_tags_seed": list(row.strategy_tags or []),
            "plan_seed": row.plan if isinstance(row.plan, dict) else {},
            "meta": {
                "source": "market_scan_history",
                "fallback_snapshot_date": row.snapshot_date,
                "fallback_candidate_id": row.id,
                "fallback_status": row.status or "",
            },
        }
        if len(out) >= int(limit):
            break

    return out


def _load_market_scan_snapshot_inputs(
    *, market: str, limit: int, max_days: int = 7
) -> dict[str, dict]:
    if limit <= 0:
        return {}

    mkt = (market or "CN").strip().upper()
    cutoff = (date.today() - timedelta(days=max(1, int(max_days)))).strftime("%Y-%m-%d")
    db = SessionLocal()
    try:
        rows = (
            db.query(MarketScanSnapshot)
            .filter(
                MarketScanSnapshot.stock_market == mkt,
                MarketScanSnapshot.snapshot_date >= cutoff,
            )
            .order_by(
                MarketScanSnapshot.snapshot_date.desc(),
                MarketScanSnapshot.score_seed.desc(),
                MarketScanSnapshot.updated_at.desc(),
            )
            .limit(max(1, int(limit)) * 8)
            .all()
        )
    finally:
        db.close()

    out: dict[str, dict] = {}
    for row in rows:
        symbol = (row.stock_symbol or "").strip()
        if not symbol:
            continue
        key = f"{mkt}:{symbol}"
        if key in out:
            continue
        quote_seed = row.quote if isinstance(row.quote, dict) else {}
        out[key] = {
            "symbol": symbol,
            "market": mkt,
            "stock_name": (row.stock_name or symbol).strip(),
            "candidate_source": "market_scan",
            "source_agent": "market_scan",
            "source_suggestion_id": None,
            "source_trace_id": "",
            "quote_seed": quote_seed,
            "meta": {
                "source": "market_scan_snapshot",
                "fallback_snapshot_date": row.snapshot_date,
                "fallback_score_seed": _safe_float(row.score_seed),
                "fallback_source": row.source or "market_scan",
            },
        }
        if len(out) >= int(limit):
            break

    return out


def _make_seed(
    *,
    symbol: str,
    market: str,
    name: str,
    sources: list[str],
    source_agent: str,
    quote: dict | None = None,
    meta: dict | None = None,
) -> dict:
    """统一来源种子结构：sources 记录「这只票从哪来」，供去重与展示。"""
    tags = [item for item in dict.fromkeys(sources) if item]
    merged_meta = {
        "sources": tags,
        "collected_at": to_iso_with_tz(utc_now()),
    }
    if meta:
        merged_meta.update(meta)
    return {
        "symbol": symbol,
        "market": market,
        "stock_name": name,
        "candidate_source": (
            "watchlist"
            if set(tags) & {"watchlist", "holding", "agent", "playbook"}
            else "market_scan"
        ),
        "source_agent": source_agent,
        "source_suggestion_id": None,
        "source_trace_id": "",
        "quote_seed": quote or {},
        "meta": merged_meta,
    }


def _load_watchlist_inputs() -> dict[str, dict]:
    """自选 + 持仓：关注池里最该看的票，不依赖 Agent 是否有产出。"""
    db = SessionLocal()
    try:
        stocks = db.query(Stock).all()
        held_ids = {
            int(row.stock_id)
            for row in db.query(Position).all()
            if row.stock_id is not None and int(row.quantity or 0) > 0
        }
        rows = [
            {
                "id": int(row.id),
                "symbol": (row.symbol or "").strip(),
                "name": (row.name or "").strip(),
                "market": (row.market or "CN").strip().upper(),
            }
            for row in stocks
        ]
    finally:
        db.close()

    out: dict[str, dict] = {}
    for row in rows:
        symbol = row["symbol"]
        if not symbol:
            continue
        sources = ["watchlist"]
        if row["id"] in held_ids:
            sources.insert(0, "holding")
        key = f"{row['market']}:{symbol}"
        out[key] = _make_seed(
            symbol=symbol,
            market=row["market"],
            name=row["name"] or symbol,
            sources=sources,
            source_agent="watchlist",
        )
    return out


def _load_limit_up_inputs(snapshot: str) -> dict[str, dict]:
    """涨停池 / 连板梯队：短线最核心的来源（A 股）。"""
    try:
        from src.modules.screener import engine

        rows = engine.get_zt_pool(snapshot)
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"涨停池候选拉取失败: {exc}")
        return {}

    out: dict[str, dict] = {}
    for rank, item in enumerate(rows or [], start=1):
        symbol = str(item.get("symbol") or "").strip()
        if not symbol:
            continue
        try:
            change_pct = _safe_float(item.get("change_pct"))
            amount = _safe_float(item.get("amount"))
        except Exception:  # noqa: BLE001
            change_pct, amount = None, None
        out[f"CN:{symbol}"] = _make_seed(
            symbol=symbol,
            market="CN",
            name=str(item.get("name") or symbol),
            sources=["limit_up"],
            source_agent="limit_up",
            quote={"current_price": None, "change_pct": change_pct, "turnover": amount},
            meta={
                "limit_up_days": item.get("limit_up_days"),
                "first_seal_time": item.get("first_seal_time") or "",
                "industry": item.get("industry") or "",
                "board": item.get("board") or "",
                "rank": rank,
            },
        )
    return out


def _load_hot_board_inputs(snapshot: str, *, board_limit: int = 8, per_board: int = 5) -> dict[str, dict]:
    """今日强势板块 → 板块内涨幅靠前的成分股（抓题材轮动，不限涨停）。"""
    try:
        from src.modules.screener import concepts, engine

        items = (engine.get_boards(snapshot, limit=board_limit) or {}).get("items") or []
        mapping = concepts.get_concept_map(snapshot) or {}
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"强势板块候选拉取失败: {exc}")
        return {}
    if not items or not mapping:
        return {}

    change_map: dict[str, float] = {}
    db = SessionLocal()
    try:
        rows = db.execute(
            text(
                """
SELECT a.symbol, (a.close / b.close - 1) * 100
FROM daily_bars a
JOIN daily_bars b ON a.symbol = b.symbol
WHERE a.trade_date = :day AND b.trade_date = (
  SELECT MAX(trade_date) FROM daily_bars WHERE trade_date < :day
) AND b.close > 0
"""
            ),
            {"day": snapshot},
        ).fetchall()
        change_map = {str(symbol): float(pct) for symbol, pct in rows}
    except Exception:  # noqa: BLE001
        change_map = {}
    finally:
        db.close()

    out: dict[str, dict] = {}
    for rank, board in enumerate(items[:board_limit], start=1):
        code = str(board.get("code") or "")
        name = str(board.get("name") or code)
        if not code:
            continue
        members = [
            symbol
            for symbol, themes in mapping.items()
            if any(str((theme or {}).get("code") or "") == code for theme in (themes or []))
        ]
        ranked = sorted(
            [
                (symbol, change_map[symbol])
                for symbol in members
                if change_map.get(symbol) is not None and change_map[symbol] >= 1.0
            ],
            key=lambda pair: -pair[1],
        )[:per_board]
        for pos, (symbol, pct) in enumerate(ranked, start=1):
            key = f"CN:{symbol}"
            if key in out:
                continue
            out[key] = _make_seed(
                symbol=symbol,
                market="CN",
                name=symbol,
                sources=["hot_board"],
                source_agent="hot_board",
                quote={"current_price": None, "change_pct": pct, "turnover": None},
                meta={"board": name, "board_code": code, "board_rank": rank, "rank": pos},
            )
    return out


def _load_playbook_hit_inputs(symbols: list[str]) -> dict[str, dict]:
    """我的策略卡命中（买入/接近买入）→ 并入关注池。"""
    wanted = [str(item).strip() for item in symbols if str(item).strip()]
    if not wanted:
        return {}
    db = SessionLocal()
    try:
        from src.modules.strategy import playbooks

        result = playbooks.board(wanted, db)
    except Exception:  # noqa: BLE001
        logger.exception("策略命中候选检查失败")
        return {}
    finally:
        db.close()

    out: dict[str, dict] = {}
    for item in (result or {}).get("items") or []:
        symbol = str(item.get("symbol") or "").strip()
        verdict = str(item.get("verdict") or "")
        if not symbol or not item.get("has_playbook") or "买" not in verdict:
            continue
        out[f"CN:{symbol}"] = _make_seed(
            symbol=symbol,
            market="CN",
            name=symbol,
            sources=["playbook"],
            source_agent="playbook",
            meta={
                "playbook_name": item.get("name") or "我的策略",
                "verdict": verdict,
                "buy_hits": item.get("buy_hits"),
                "buy_total": item.get("buy_total"),
            },
        )
    return out


def _merge_market_scan_seed(
    base: dict[str, dict],
    incoming: dict[str, dict],
    *,
    market: str,
    limit_per_market: int,
) -> int:
    if not incoming:
        return 0
    mkt = (market or "CN").strip().upper()
    added = 0
    for key, item in incoming.items():
        if not key.startswith(f"{mkt}:"):
            continue
        if key in base:
            exist = base[key]
            exist_meta = exist.get("meta") if isinstance(exist.get("meta"), dict) else {}
            item_meta = item.get("meta") if isinstance(item.get("meta"), dict) else {}
            merged_meta = dict(exist_meta)
            merged_meta["sources"] = list(
                dict.fromkeys(
                    [*(exist_meta.get("sources") or []), *(item_meta.get("sources") or [])]
                )
            )
            if item_meta.get("fallback"):
                merged_meta["fallback"] = True
            for field in ("limit_up_days", "first_seal_time", "industry", "board", "board_code", "board_rank", "rank"):
                if item_meta.get(field) not in (None, "") and merged_meta.get(field) in (None, ""):
                    merged_meta[field] = item_meta.get(field)
            exist_quote = exist.get("quote_seed") if isinstance(exist.get("quote_seed"), dict) else {}
            item_quote = item.get("quote_seed") if isinstance(item.get("quote_seed"), dict) else {}
            merged_quote = dict(exist_quote)
            for field in ("current_price", "change_pct", "turnover", "volume"):
                if merged_quote.get(field) is None and item_quote.get(field) is not None:
                    merged_quote[field] = item_quote[field]
            exist["meta"] = merged_meta
            exist["quote_seed"] = merged_quote
            continue
        base[key] = item
        added += 1
    keys = [k for k in base.keys() if k.startswith(f"{mkt}:")]
    if len(keys) > int(limit_per_market):
        keys_sorted = sorted(keys, key=lambda k: _candidate_sort_key(base.get(k) or {}))
        keep = set(keys_sorted[: int(limit_per_market)])
        for k in keys:
            if k not in keep:
                base.pop(k, None)
    return added


def _load_local_rank_inputs(snapshot: str, *, mode: str, limit: int) -> dict[str, dict]:
    """用本地日线（daily_bars）算成交额榜/涨幅榜：网络榜单不可达时的兜底。

    口径与榜单一致：成交额榜按当日成交额降序，涨幅榜按相对上一交易日收盘涨幅降序；
    只取 A 股主板/创业板/科创板，停牌（成交量为 0）不参与。
    """
    if limit <= 0:
        return {}
    db = SessionLocal()
    try:
        day_row = db.execute(
            text("SELECT MAX(trade_date) FROM daily_bars WHERE trade_date <= :day"),
            {"day": snapshot},
        ).fetchone()
        day = str(day_row[0]) if day_row and day_row[0] else ""
        if not day:
            return {}
        prev_row = db.execute(
            text("SELECT MAX(trade_date) FROM daily_bars WHERE trade_date < :day"),
            {"day": day},
        ).fetchone()
        prev = str(prev_row[0]) if prev_row and prev_row[0] else ""
        if not prev:
            return {}
        order = "a.amount" if mode == "turnover" else "(a.close / b.close - 1)"
        rows = db.execute(
            text(
                f"""
SELECT a.symbol, s.name, a.close, a.volume, a.amount,
       (a.close / b.close - 1) * 100 AS pct
FROM daily_bars a
JOIN daily_bars b ON b.symbol = a.symbol AND b.trade_date = :prev
LEFT JOIN stocks s ON s.symbol = a.symbol AND s.market = 'CN'
WHERE a.trade_date = :day AND a.close > 0 AND b.close > 0
  AND COALESCE(a.volume, 0) > 0
  AND (a.symbol LIKE '60%' OR a.symbol LIKE '00%' OR a.symbol LIKE '30%' OR a.symbol LIKE '68%')
ORDER BY {order} DESC
LIMIT :limit
"""
            ),
            {"day": day, "prev": prev, "limit": max(1, int(limit))},
        ).fetchall()
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"本地榜单计算失败({mode}): {exc}")
        return {}
    finally:
        db.close()

    out: dict[str, dict] = {}
    for rank, (symbol, name, close, volume, amount, pct) in enumerate(rows, start=1):
        out[f"CN:{symbol}"] = _make_seed(
            symbol=str(symbol),
            market="CN",
            name=str(name or symbol),
            sources=[mode],
            source_agent="local_bars",
            quote={
                "current_price": float(close) if close else None,
                "change_pct": float(pct) if pct is not None else None,
                "turnover": float(amount) if amount else None,
                "volume": float(volume) if volume else None,
            },
            meta={"provider": "local_bars", "local": True, "rank": rank, "source": "market_scan_local"},
        )
    return out


def _load_market_scan_inputs(
    limit_per_market: int = 60, *, snapshot_date: str | None = None
) -> dict[str, dict]:
    """市场类候选：榜单按来源配额采集，再并入涨停池/强势板块；历史只做兜底且打标。

    push2(push2delay) 在部分网络出口会被断开，这里按 provider 链依次尝试：
    ``eastmoney`` → ``eastmoney_bkzj``（data.eastmoney.com），可用环境变量
    ``PANWATCH_DISCOVERY_PROVIDER`` 指定优先使用的 provider。
    """
    proxy = _resolve_market_scan_proxy()
    provider_chain: list[str] = []
    preferred = (os.getenv("PANWATCH_DISCOVERY_PROVIDER") or "").strip()
    if preferred:
        provider_chain.append(preferred)
    provider_chain += [DEFAULT_DISCOVERY_PROVIDER, "eastmoney_bkzj"]
    collectors = [
        (name, EastMoneyDiscoveryCollector(proxy=proxy, provider=name))
        for name in dict.fromkeys(provider_chain)
    ]
    snapshot = (snapshot_date or date.today().strftime("%Y-%m-%d")).strip()
    result: dict[str, dict] = {}
    safe_limit = max(20, min(int(limit_per_market), MAX_POOL_PER_MARKET))
    min_required = min(max(12, int(safe_limit * 0.55)), safe_limit)

    for market in ("CN", "HK", "US"):
        for mode in ("turnover", "gainers"):
            quota = SOURCE_QUOTAS.get(mode, 30)
            taken = 0
            rows: list = []
            used_provider = ""
            for name, collector in collectors:
                try:
                    rows = _run_async(
                        collector.fetch_hot_stocks(
                            market=market,
                            mode=mode,
                            limit=max(quota, 20),
                        )
                    )
                except Exception as exc:  # noqa: BLE001
                    logger.warning(f"市场扫描{mode}榜失败({market}/{name}): {exc}")
                    rows = []
                if rows:
                    used_provider = name
                    break
            for row in rows or []:
                if taken >= quota:
                    break
                symbol = (getattr(row, "symbol", "") or "").strip()
                if not symbol:
                    continue
                key = f"{market}:{symbol}"
                quote = {
                    "current_price": _safe_float(getattr(row, "price", None)),
                    "change_pct": _safe_float(getattr(row, "change_pct", None)),
                    "turnover": _safe_float(getattr(row, "turnover", None)),
                    "volume": _safe_float(getattr(row, "volume", None)),
                }
                taken += 1
                if key in result:
                    merged_meta = result[key].setdefault("meta", {})
                    merged_meta["sources"] = list(
                        dict.fromkeys([*(merged_meta.get("sources") or []), mode])
                    )
                    exist_quote = result[key].get("quote_seed") or {}
                    if exist_quote.get("turnover") is None and quote.get("turnover") is not None:
                        result[key]["quote_seed"] = quote
                    continue
                result[key] = _make_seed(
                    symbol=symbol,
                    market=market,
                    name=(getattr(row, "name", "") or symbol).strip(),
                    sources=[mode],
                    source_agent="market_scan",
                    quote=quote,
                    meta={"provider": used_provider} if used_provider else None,
                )

        # 本地日线补足：网络榜单给不够配额时，用 daily_bars 自己算成交额/涨幅榜补齐
        if market == "CN":
            for mode in ("turnover", "gainers"):
                quota = SOURCE_QUOTAS.get(mode, 30)
                existing = sum(
                    1
                    for item in result.values()
                    if mode in ((item.get("meta") or {}).get("sources") or [])
                )
                need = max(0, quota - existing)
                if need <= 0:
                    continue
                local_map = _load_local_rank_inputs(snapshot, mode=mode, limit=max(quota, need))
                picked = {key: value for key, value in local_map.items() if key not in result}
                for key in list(picked)[need:]:
                    picked.pop(key)
                if picked:
                    _merge_market_scan_seed(
                        result,
                        picked,
                        market=market,
                        limit_per_market=MAX_POOL_PER_MARKET,
                    )
                    logger.info("市场扫描%s榜用本地日线补足: added=%s", mode, len(picked))

        # A 股额外并入涨停池与强势板块成分股（港股/美股不适用）
        if market == "CN":
            for extra_map in (
                _load_limit_up_inputs(snapshot),
                _load_hot_board_inputs(snapshot),
            ):
                _merge_market_scan_seed(
                    result,
                    extra_map,
                    market=market,
                    limit_per_market=MAX_POOL_PER_MARKET,
                )

        market_count = len([k for k in result if k.startswith(f"{market}:")])
        if market_count < min_required:
            fallback_map = _load_market_scan_history_inputs(
                market=market,
                limit=max(0, safe_limit - market_count),
                max_days=7,
            )
            for item in fallback_map.values():
                meta = item.setdefault("meta", {})
                meta["fallback"] = True
                meta["sources"] = list(dict.fromkeys([*(meta.get("sources") or []), "history"]))
            added = _merge_market_scan_seed(
                result,
                fallback_map,
                market=market,
                limit_per_market=safe_limit,
            )
            if added > 0:
                logger.info(
                    "市场扫描历史兜底(已标记): market=%s added=%s",
                    market,
                    added,
                )

    # Final per-market cap and stable ordering.
    for market in ("CN", "HK", "US"):
        keys = [k for k in result.keys() if k.startswith(f"{market}:")]
        if len(keys) <= MAX_POOL_PER_MARKET:
            continue
        keys_sorted = sorted(keys, key=lambda k: _candidate_sort_key(result.get(k) or {}))
        keep = set(keys_sorted[:MAX_POOL_PER_MARKET])
        for key in keys:
            if key not in keep:
                result.pop(key, None)

    return result


def _persist_market_scan_snapshot(snapshot: str, market_scan_map: dict[str, dict]) -> None:
    if not snapshot:
        return
    db = SessionLocal()
    try:
        db.query(MarketScanSnapshot).filter(
            MarketScanSnapshot.snapshot_date == snapshot
        ).delete(synchronize_session=False)
        rows = sorted(
            market_scan_map.values(),
            key=lambda x: (
                str(x.get("market") or ""),
                _candidate_sort_key(x),
            ),
        )
        for item in rows:
            symbol = str(item.get("symbol") or "").strip()
            market = str(item.get("market") or "CN").strip().upper() or "CN"
            if not symbol:
                continue
            quote = item.get("quote_seed") if isinstance(item.get("quote_seed"), dict) else {}
            meta = item.get("meta") if isinstance(item.get("meta"), dict) else {}
            db.add(
                MarketScanSnapshot(
                    snapshot_date=snapshot,
                    stock_symbol=symbol,
                    stock_market=market,
                    stock_name=str(item.get("stock_name") or symbol).strip(),
                    source=str(meta.get("source") or "market_scan"),
                    score_seed=float(_safe_float(item.get("score_seed")) or 0.0),
                    quote=to_jsonable(quote),
                    meta=to_jsonable(meta),
                )
            )
        db.commit()
    except Exception as e:
        db.rollback()
        logger.warning(f"写入市场池快照失败: {e}")
    finally:
        db.close()


def _format_candidate_row(row: EntryCandidate) -> dict:
    def _fmt(dt):
        if not dt:
            return ""
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=utc_now().tzinfo)
        return to_iso_with_tz(dt)

    plan_data = row.plan if isinstance(row.plan, dict) else {}
    meta_data = row.meta if isinstance(row.meta, dict) else {}
    source_meta = meta_data.get("source_meta") if isinstance(meta_data.get("source_meta"), dict) else {}
    sources = [str(item) for item in (source_meta.get("sources") or []) if str(item)]
    source_detail = {
        key: source_meta.get(key)
        for key in (
            "board",
            "board_code",
            "board_rank",
            "limit_up_days",
            "first_seal_time",
            "industry",
            "rank",
            "playbook",
        )
        if source_meta.get(key) not in (None, "", {}, [])
    }
    entry_low = row.entry_low if row.entry_low is not None else _safe_float(plan_data.get("entry_low"))
    entry_high = row.entry_high if row.entry_high is not None else _safe_float(plan_data.get("entry_high"))
    stop_loss = row.stop_loss if row.stop_loss is not None else _safe_float(plan_data.get("stop_loss"))
    target_price = row.target_price if row.target_price is not None else _safe_float(plan_data.get("target_price"))

    return {
        "id": row.id,
        "stock_symbol": row.stock_symbol,
        "stock_market": row.stock_market,
        "stock_name": row.stock_name,
        "snapshot_date": row.snapshot_date,
        "status": row.status,
        "score": round(float(row.score or 0), 2),
        "confidence": round(float(row.confidence or 0), 3) if row.confidence is not None else None,
        "action": row.action,
        "action_label": row.action_label,
        "candidate_source": row.candidate_source or "watchlist",
        "candidate_source_label": _candidate_source_label(row.candidate_source or "watchlist"),
        "sources": sources,
        "source_labels": [SOURCE_LABELS.get(item, item) for item in sources],
        "source_detail": source_detail,
        "fallback": bool(source_meta.get("fallback")),
        "strategy_tags": row.strategy_tags or [],
        "strategy_labels": _strategy_labels(row.strategy_tags or []),
        "is_holding_snapshot": bool(row.is_holding_snapshot),
        "plan_quality": int(row.plan_quality or 0),
        "signal": row.signal or "",
        "reason": row.reason or "",
        "entry_low": entry_low,
        "entry_high": entry_high,
        "stop_loss": stop_loss,
        "target_price": target_price,
        "invalidation": row.invalidation or "",
        "source_agent": row.source_agent or "",
        "source_agent_label": AGENT_LABELS.get(
            (row.source_agent or "").strip(), row.source_agent or ""
        ),
        "source_suggestion_id": row.source_suggestion_id,
        "source_trace_id": row.source_trace_id or "",
        "evidence": row.evidence or [],
        "plan": row.plan or {},
        "meta": row.meta or {},
        "created_at": _fmt(row.created_at),
        "updated_at": _fmt(row.updated_at),
    }


def _load_latest_suggestions(limit: int = 300) -> list[StockSuggestion]:
    db = SessionLocal()
    try:
        now = utc_now()
        subquery = (
            db.query(
                StockSuggestion.stock_symbol,
                StockSuggestion.stock_market,
                func.max(StockSuggestion.id).label("max_id"),
            )
            .filter(StockSuggestion.agent_name != "news_digest")
            .group_by(StockSuggestion.stock_symbol, StockSuggestion.stock_market)
            .subquery()
        )
        rows = (
            db.query(StockSuggestion)
            .join(
                subquery,
                and_(
                    StockSuggestion.id == subquery.c.max_id,
                    StockSuggestion.stock_symbol == subquery.c.stock_symbol,
                    StockSuggestion.stock_market == subquery.c.stock_market,
                ),
            )
            .filter(
                or_(
                    StockSuggestion.expires_at.is_(None),
                    StockSuggestion.expires_at > now,
                )
            )
            .order_by(StockSuggestion.created_at.desc(), StockSuggestion.id.desc())
            .limit(max(1, limit))
            .all()
        )
        return rows
    finally:
        db.close()


def refresh_entry_candidates(
    *,
    max_inputs: int = 300,
    snapshot_date: str | None = None,
    market_scan_limit: int = 60,
    max_kline_symbols: int = 72,
) -> dict:
    snapshot = (snapshot_date or date.today().strftime("%Y-%m-%d")).strip()
    suggestions = _load_latest_suggestions(limit=max_inputs)
    market_scan_map = _load_market_scan_inputs(
        limit_per_market=max(20, int(market_scan_limit)),
        snapshot_date=snapshot,
    )
    watchlist_map = _load_watchlist_inputs()
    _persist_market_scan_snapshot(snapshot, market_scan_map)
    holding_keys = _load_holding_keys()

    input_map: dict[str, dict] = dict(market_scan_map)
    for key, seed in watchlist_map.items():
        if key in input_map:
            exist_meta = input_map[key].setdefault("meta", {})
            exist_meta["sources"] = list(
                dict.fromkeys(
                    [
                        *(exist_meta.get("sources") or []),
                        *((seed.get("meta") or {}).get("sources") or []),
                    ]
                )
            )
            if input_map[key].get("candidate_source") == "market_scan":
                input_map[key]["candidate_source"] = "mixed"
            continue
        input_map[key] = seed
    for s in suggestions:
        market = _to_market(s.stock_market).value
        symbol = (s.stock_symbol or "").strip()
        if not symbol:
            continue
        key = f"{market}:{symbol}"
        seed_quote = _extract_price_from_meta(s.meta or {})
        seed = {
            "symbol": symbol,
            "market": market,
            "stock_name": (s.stock_name or symbol).strip(),
            "candidate_source": "mixed" if key in market_scan_map else "watchlist",
            "source_agent": s.agent_name or "",
            "source_suggestion_id": s.id,
            "source_trace_id": str((s.meta or {}).get("trace_id") or ""),
            "quote_seed": seed_quote,
            "action": (s.action or "watch").strip().lower(),
            "action_label": (s.action_label or "观望").strip(),
            "signal": (s.signal or "").strip(),
            "reason": (s.reason or "").strip(),
            "meta": {
                **to_jsonable(s.meta or {}),
                "sources": ["agent"],
            },
            "suggestion_obj": s,
            "strategy_tags_seed": ["watchlist_agent"],
        }
        if key in input_map:
            base = input_map[key]
            if _safe_float((seed_quote or {}).get("current_price")) is None:
                seed["quote_seed"] = base.get("quote_seed") or seed_quote
            seed["candidate_source"] = "mixed"
            if not seed.get("plan_seed") and isinstance(base.get("plan_seed"), dict):
                seed["plan_seed"] = base.get("plan_seed")
            seed["meta"] = to_jsonable(
                {
                    **(
                        base.get("meta")
                        if isinstance(base.get("meta"), dict)
                        else {}
                    ),
                    **(seed.get("meta") or {}),
                    "source_mix": ["market_scan", "watchlist"],
                    "sources": list(
                        dict.fromkeys(
                            [
                                *((base.get("meta") or {}).get("sources") or []),
                                "agent",
                            ]
                        )
                    ),
                }
            )
        input_map[key] = seed

    # 我的策略卡命中 → 关注池（对已收集候选做一次批量检查，不联网）
    playbook_hits = _load_playbook_hit_inputs([item["symbol"] for item in input_map.values()])
    for key, hit in playbook_hits.items():
        if key in input_map:
            base = input_map[key]
            meta = base.setdefault("meta", {})
            meta["sources"] = list(dict.fromkeys([*(meta.get("sources") or []), "playbook"]))
            meta["playbook"] = {
                "name": (hit.get("meta") or {}).get("playbook_name") or "我的策略",
                "verdict": (hit.get("meta") or {}).get("verdict") or "",
            }
            if base.get("candidate_source") == "market_scan":
                base["candidate_source"] = "mixed"
        else:
            input_map[key] = hit

    if not input_map:
        return {"snapshot_date": snapshot, "count": 0, "items": []}

    # 按来源重新归类：市场侧 + 关注侧同时命中才算「融合池」
    for item in input_map.values():
        meta = item.get("meta") if isinstance(item.get("meta"), dict) else {}
        item["candidate_source"] = _source_pool_of(meta.get("sources") or [])

    key_set = set(input_map.keys())
    by_market: dict[MarketCode, list[str]] = {}
    for key in key_set:
        market, symbol = key.split(":", 1)
        by_market.setdefault(_to_market(market), []).append(symbol)

    quotes: dict[str, dict] = {}
    for market, symbols in by_market.items():
        uniq = sorted(set([x for x in symbols if x]))
        if not uniq:
            continue
        try:
            rows = md_stock_data(uniq, market.value)
        except Exception as e:
            logger.warning(f"入场候选行情采集失败({market.value}): {e}")
            rows = []
        for q in rows or []:
            quotes[f"{market.value}:{q.symbol}"] = {
                "current_price": getattr(q, "current_price", None),
                "change_pct": getattr(q, "change_pct", None),
                "turnover": getattr(q, "turnover", None),
            }

    quote_fallbacks = _load_quote_fallbacks(key_set)
    for key, value in quote_fallbacks.items():
        current = quotes.get(key) or {}
        if _safe_float(current.get("current_price")) is None:
            quotes[key] = value

    for key, seed in input_map.items():
        current = quotes.get(key) or {}
        if _safe_float(current.get("current_price")) is None:
            seed_quote = seed.get("quote_seed") if isinstance(seed.get("quote_seed"), dict) else {}
            if _safe_float(seed_quote.get("current_price")) is not None:
                quotes[key] = dict(seed_quote)

    kline_summary_map: dict[str, dict] = _load_kline_fallbacks(
        key_set,
        lookback_days=7,
        max_rows=8000,
    )
    fetch_candidates = [k for k in key_set if k not in kline_summary_map]
    if fetch_candidates:
        safe_cap = max(0, int(max_kline_symbols))
        fetch_candidates.sort(
            key=lambda k: (
                0 if input_map.get(k, {}).get("source_suggestion_id") else 1,
                _candidate_sort_key(input_map.get(k) or {}),
                k,
            )
        )
        if safe_cap > 0:
            fetch_candidates = fetch_candidates[:safe_cap]
        for key in fetch_candidates:
            market, symbol = key.split(":", 1)
            try:
                kline_summary_map[key] = KlineCollector(_to_market(market)).get_kline_summary(symbol)
            except Exception:
                kline_summary_map[key] = {}
    for key in key_set:
        if key not in kline_summary_map:
            kline_summary_map[key] = {}

    db = SessionLocal()
    items: list[dict] = []
    try:
        db.query(EntryCandidate).filter(
            EntryCandidate.snapshot_date == snapshot
        ).delete(synchronize_session=False)

        from src.modules.strategy import scoring_config

        scoring = scoring_config.load()

        for key, inp in input_map.items():
            market, symbol = key.split(":", 1)
            quote = dict(quotes.get(key, {}) or {})
            if _safe_float(quote.get("current_price")) is None:
                quote.update(
                    {
                        k: v
                        for k, v in _extract_price_from_meta(inp.get("meta") or {}).items()
                        if v is not None and quote.get(k) is None
                    }
                )
            kline = kline_summary_map.get(key, {}) or {}
            candidate_source = (inp.get("candidate_source") or "watchlist").strip()
            is_holding = key in holding_keys

            suggestion_obj = inp.get("suggestion_obj")
            strategy_tags: list[str] = list(inp.get("strategy_tags_seed") or [])
            if suggestion_obj is not None:
                action = (inp.get("action") or "watch").strip().lower()
                action_label = (inp.get("action_label") or "观望").strip()
                signal = (inp.get("signal") or "").strip()
                reason = (inp.get("reason") or "").strip()
                score, evidence = _score_suggestion_cfg(
                    action=action,
                    suggestion=suggestion_obj,
                    quote=quote,
                    kline=kline,
                    rules=scoring,
                )
                if (kline.get("trend") or "").strip() == "多头排列":
                    strategy_tags.append("trend_follow")
                if (kline.get("macd_cross") or "").strip() == "金叉":
                    strategy_tags.append("macd_golden")
                if (_safe_float(kline.get("volume_ratio")) or 0) >= 1.8:
                    strategy_tags.append("volume_breakout")
            else:
                seeded_action = (inp.get("action") or "").strip().lower()
                decision = _derive_decision_cfg(quote=quote, kline=kline, rules=scoring)
                if seeded_action in scoring["base_scores"]:
                    action = seeded_action
                    action_label = (inp.get("action_label") or decision.get("action_label") or "观望").strip()
                    signal = (inp.get("signal") or decision.get("signal") or "").strip()
                    reason = (inp.get("reason") or decision.get("reason") or "").strip()
                    strategy_tags = list(
                        dict.fromkeys(
                            [
                                x
                                for x in (
                                    inp.get("strategy_tags_seed")
                                    or decision.get("strategy_tags")
                                    or []
                                )
                                if x
                            ]
                        )
                    )
                else:
                    action = decision["action"]
                    action_label = decision["action_label"]
                    signal = decision["signal"]
                    reason = decision["reason"]
                    strategy_tags = list(decision.get("strategy_tags") or [])
                score, evidence = _score_candidate_cfg(
                    action=action,
                    quote=quote,
                    kline=kline,
                    strategy_tags=strategy_tags,
                    rules=scoring,
                )

            if is_holding and action == "buy":
                action = "add"
                action_label = "准备加仓"
            if (not is_holding) and action == "add":
                action = "buy"
                action_label = "建仓"

            strategy_tags = list(dict.fromkeys([x for x in strategy_tags if x]))
            plan = _build_plan(
                action=action,
                quote=quote,
                kline=kline,
                suggestion_meta=(inp.get("meta") or {}),
            )
            seed_plan = inp.get("plan_seed") if isinstance(inp.get("plan_seed"), dict) else {}
            if seed_plan and _plan_quality(plan) < 90:
                merged = dict(seed_plan)
                for k, v in (plan or {}).items():
                    if v is None:
                        continue
                    if isinstance(v, str) and not v.strip():
                        continue
                    merged[k] = v
                plan = merged
            quality = _plan_quality(plan)
            confidence = round(score / 100.0, 3)

            status = "inactive"
            validity = scoring["validity"]
            threshold = float(
                validity["market_min_score"]
                if candidate_source in ("market_scan", "mixed")
                else validity["watch_min_score"]
            )
            if (
                action in set(validity["actions"])
                and quality >= int(validity["min_plan_quality"])
                and score >= threshold
            ):
                status = "active"
            row_meta = inp.get("meta") if isinstance(inp.get("meta"), dict) else {}
            row_sources = [str(item) for item in (row_meta.get("sources") or []) if str(item)]
            if row_meta.get("fallback") and not [item for item in row_sources if item != "history"]:
                # 纯历史回补的票不参与「有效候选」，避免旧票冒充今天新扫到的
                status = "inactive"

            row = EntryCandidate(
                stock_symbol=symbol,
                stock_market=market,
                stock_name=(inp.get("stock_name") or symbol).strip(),
                snapshot_date=snapshot,
                status=status,
                score=score,
                confidence=confidence,
                action=action,
                action_label=action_label,
                signal=signal,
                reason=reason,
                candidate_source=candidate_source,
                strategy_tags=to_jsonable(strategy_tags),
                is_holding_snapshot=bool(is_holding),
                plan_quality=quality,
                entry_low=_safe_float(plan.get("entry_low")),
                entry_high=_safe_float(plan.get("entry_high")),
                stop_loss=_safe_float(plan.get("stop_loss")),
                target_price=_safe_float(plan.get("target_price")),
                invalidation=str(plan.get("invalidation") or ""),
                source_agent=(inp.get("source_agent") or ""),
                source_suggestion_id=inp.get("source_suggestion_id"),
                source_trace_id=str(inp.get("source_trace_id") or ""),
                evidence=to_jsonable(evidence),
                plan=to_jsonable(plan),
                meta=to_jsonable(
                    {
                        "candidate_source": candidate_source,
                        "quote": quote,
                        "kline": {
                            "trend": kline.get("trend"),
                            "macd_cross": kline.get("macd_cross"),
                            "rsi_status": kline.get("rsi_status"),
                            "kdj_status": kline.get("kdj_status"),
                            "volume_ratio": kline.get("volume_ratio"),
                            "support": kline.get("support"),
                            "resistance": kline.get("resistance"),
                        },
                        "strategy_tags": strategy_tags,
                        "is_holding_snapshot": bool(is_holding),
                        "source_meta": inp.get("meta") or {},
                    }
                ),
            )
            db.add(row)
            items.append(_format_candidate_row(row))

        db.commit()
    except Exception as e:
        db.rollback()
        logger.error(f"刷新入场候选失败: {e}")
        raise
    finally:
        db.close()

    items.sort(
        key=lambda x: (
            0
            if x.get("candidate_source") == "market_scan"
            else 1
            if x.get("candidate_source") == "mixed"
            else 2,
            -(x.get("score") or 0),
            x.get("stock_market") or "",
            x.get("stock_symbol") or "",
        )
    )
    return {"snapshot_date": snapshot, "count": len(items), "items": items}


def list_entry_candidates(
    *,
    market: str = "",
    status: str = "active",
    min_score: float = 0,
    limit: int = 20,
    snapshot_date: str = "",
    source: str = "",
    holding: str = "",
    strategy: str = "",
) -> dict:
    def _query_rows():
        db = SessionLocal()
        try:
            snapshot = (snapshot_date or "").strip()
            if not snapshot:
                latest = (
                    db.query(EntryCandidate.snapshot_date)
                    .order_by(EntryCandidate.snapshot_date.desc())
                    .first()
                )
                snapshot = latest[0] if latest else ""
            if not snapshot:
                return "", []

            q = db.query(EntryCandidate).filter(EntryCandidate.snapshot_date == snapshot)
            mkt = (market or "").strip().upper()
            if mkt:
                q = q.filter(EntryCandidate.stock_market == mkt)
            st = (status or "").strip().lower()
            if st and st != "all":
                q = q.filter(EntryCandidate.status == st)
            src = (source or "").strip().lower()
            if src and src != "all":
                if src == "market_scan":
                    q = q.filter(EntryCandidate.candidate_source.in_(("market_scan", "mixed")))
                elif src == "watchlist":
                    q = q.filter(EntryCandidate.candidate_source == "watchlist")
                else:
                    q = q.filter(EntryCandidate.candidate_source == src)
            h = (holding or "").strip().lower()
            if h == "held":
                q = q.filter(EntryCandidate.is_holding_snapshot.is_(True))
            elif h == "unheld":
                q = q.filter(EntryCandidate.is_holding_snapshot.is_(False))
            q = q.filter(EntryCandidate.score >= float(min_score or 0))
            rows = (
                q.order_by(
                    case(
                        (EntryCandidate.candidate_source == "market_scan", 0),
                        (EntryCandidate.candidate_source == "mixed", 1),
                        else_=2,
                    ),
                    EntryCandidate.score.desc(),
                    EntryCandidate.updated_at.desc(),
                )
                .limit(max(20, int(limit) * 4))
                .all()
            )
            return snapshot, rows
        finally:
            db.close()

    snapshot, rows = _query_rows()

    tag = (strategy or "").strip()
    if tag:
        rows = [r for r in rows if tag in (r.strategy_tags or [])]

    rows = rows[: max(1, int(limit))]
    items = [_format_candidate_row(r) for r in rows]
    return {"snapshot_date": snapshot, "count": len(items), "items": items}


def save_entry_candidate_feedback(
    *,
    snapshot_date: str,
    stock_symbol: str,
    stock_market: str,
    useful: bool,
    candidate_source: str = "watchlist",
    strategy_tags: list[str] | None = None,
    reason: str = "",
) -> bool:
    symbol = (stock_symbol or "").strip().upper()
    market = (stock_market or "CN").strip().upper() or "CN"
    if not symbol:
        return False
    snap = (snapshot_date or "").strip() or date.today().strftime("%Y-%m-%d")

    db = SessionLocal()
    try:
        row = EntryCandidateFeedback(
            snapshot_date=snap,
            stock_symbol=symbol,
            stock_market=market,
            candidate_source=(candidate_source or "watchlist").strip(),
            strategy_tags=to_jsonable(strategy_tags or []),
            useful=bool(useful),
            reason=(reason or "").strip()[:200],
        )
        db.add(row)
        db.commit()
        return True
    except Exception as e:
        db.rollback()
        logger.warning(f"保存候选反馈失败: {e}")
        return False
    finally:
        db.close()


def evaluate_entry_candidate_outcomes(
    *,
    horizons: tuple[int, ...] = (1, 3, 5, 10),
    snapshot_days: int = 45,
    limit: int = 400,
) -> dict:
    stats = {
        "total_candidates": 0,
        "eligible": 0,
        "evaluated": 0,
        "skipped_not_due": 0,
        "skipped_no_price": 0,
        "skipped_no_base_price": 0,
    }
    safe_horizons = sorted({max(1, int(h)) for h in horizons if int(h) > 0})
    if not safe_horizons:
        safe_horizons = [1, 3, 5]

    db = SessionLocal()
    try:
        cutoff = date.today() - timedelta(days=max(7, int(snapshot_days)))
        candidates = (
            db.query(EntryCandidate)
            .filter(
                EntryCandidate.status == "active",
                EntryCandidate.snapshot_date >= cutoff.strftime("%Y-%m-%d"),
            )
            .order_by(EntryCandidate.snapshot_date.desc(), EntryCandidate.score.desc())
            .limit(max(1, int(limit)))
            .all()
        )
        stats["total_candidates"] = len(candidates)
        if not candidates:
            return stats

        existing_rows = (
            db.query(EntryCandidateOutcome.candidate_id, EntryCandidateOutcome.horizon_days)
            .filter(EntryCandidateOutcome.candidate_id.in_([c.id for c in candidates]))
            .all()
        )
        existing = {(int(cid), int(h)) for cid, h in existing_rows}

        today = date.today()
        kline_cache: dict[tuple[str, str], list] = {}
        pending = 0  # 分批提交计数,缩短写事务窗口

        for c in candidates:
            snap_day = _parse_day(c.snapshot_date)
            if snap_day is None:
                continue

            key = ((c.stock_symbol or "").strip(), (c.stock_market or "CN").strip().upper())
            if key not in kline_cache:
                try:
                    lookback = max(120, (today - snap_day).days + 30)
                    kline_cache[key] = KlineCollector(_to_market(key[1])).get_klines(
                        key[0], days=min(lookback, 600)
                    )
                except Exception:
                    kline_cache[key] = []
            klines = kline_cache[key]

            for horizon in safe_horizons:
                if (c.id, horizon) in existing:
                    continue
                target_day = snap_day + timedelta(days=horizon)
                if target_day > today:
                    stats["skipped_not_due"] += 1
                    continue

                stats["eligible"] += 1
                outcome_price = _pick_close_on_or_before(klines, target_day)
                if outcome_price is None:
                    stats["skipped_no_price"] += 1
                    continue

                base_price = None
                if c.entry_low is not None and c.entry_high is not None:
                    base_price = (float(c.entry_low) + float(c.entry_high)) / 2
                elif c.entry_high is not None:
                    base_price = float(c.entry_high)
                elif c.entry_low is not None:
                    base_price = float(c.entry_low)
                if base_price is None:
                    meta = c.meta if isinstance(c.meta, dict) else {}
                    quote = meta.get("quote") if isinstance(meta.get("quote"), dict) else {}
                    base_price = _safe_float(quote.get("current_price"))
                if base_price is None:
                    base_price = _pick_close_on_or_before(klines, snap_day)
                if base_price is None or base_price <= 0:
                    stats["skipped_no_base_price"] += 1
                    status = "no_base_price"
                    ret = None
                else:
                    ret = (outcome_price - base_price) / base_price * 100.0
                    if c.target_price is not None and outcome_price >= float(c.target_price):
                        status = "hit_target"
                    elif c.stop_loss is not None and outcome_price <= float(c.stop_loss):
                        status = "hit_stop"
                    else:
                        status = "evaluated"

                hit_target = (
                    bool(c.target_price is not None and outcome_price >= float(c.target_price))
                    if status != "no_base_price"
                    else None
                )
                hit_stop = (
                    bool(c.stop_loss is not None and outcome_price <= float(c.stop_loss))
                    if status != "no_base_price"
                    else None
                )

                row = EntryCandidateOutcome(
                    candidate_id=c.id,
                    snapshot_date=c.snapshot_date,
                    stock_symbol=c.stock_symbol,
                    stock_market=c.stock_market,
                    candidate_source=c.candidate_source or "watchlist",
                    strategy_tags=to_jsonable(c.strategy_tags or []),
                    horizon_days=horizon,
                    target_date=target_day.strftime("%Y-%m-%d"),
                    base_price=base_price,
                    outcome_price=outcome_price,
                    outcome_return_pct=ret,
                    hit_target=hit_target,
                    hit_stop=hit_stop,
                    outcome_status=status,
                    meta=to_jsonable(
                        {
                            "candidate_score": float(c.score or 0),
                            "action": c.action or "",
                            "action_label": c.action_label or "",
                        }
                    ),
                    evaluated_at=utc_now(),
                )
                db.add(row)
                stats["evaluated"] += 1
                existing.add((c.id, horizon))
                pending += 1

            # 分批提交:累计到阈值即落盘,缩短写事务,避免与 60s 调度器并发写长时间持锁
            if pending >= 50:
                db.commit()
                pending = 0

        db.commit()
        return stats
    except Exception as e:
        db.rollback()
        logger.warning(f"候选后验评估失败: {e}")
        return stats
    finally:
        db.close()


def get_entry_candidate_stats(*, days: int = 30) -> dict:
    days = max(1, min(int(days or 30), 365))
    since = utc_now() - timedelta(days=days)
    db = SessionLocal()
    try:
        total, useful = (
            db.query(
                func.count(EntryCandidateFeedback.id),
                func.sum(case((EntryCandidateFeedback.useful.is_(True), 1), else_=0)),
            )
            .filter(EntryCandidateFeedback.created_at >= since)
            .first()
        )
        total = int(total or 0)
        useful = int(useful or 0)
        useless = max(0, total - useful)
        useful_rate = round((useful / total * 100.0), 2) if total > 0 else 0.0

        by_source_rows = (
            db.query(
                EntryCandidateFeedback.candidate_source,
                func.count(EntryCandidateFeedback.id).label("total"),
                func.sum(case((EntryCandidateFeedback.useful.is_(True), 1), else_=0)).label("useful"),
            )
            .filter(EntryCandidateFeedback.created_at >= since)
            .group_by(EntryCandidateFeedback.candidate_source)
            .all()
        )
        by_market_rows = (
            db.query(
                EntryCandidateFeedback.stock_market,
                func.count(EntryCandidateFeedback.id).label("total"),
                func.sum(case((EntryCandidateFeedback.useful.is_(True), 1), else_=0)).label("useful"),
            )
            .filter(EntryCandidateFeedback.created_at >= since)
            .group_by(EntryCandidateFeedback.stock_market)
            .all()
        )

        by_strategy_map: dict[str, dict] = {}
        strat_rows = (
            db.query(EntryCandidateFeedback.strategy_tags, EntryCandidateFeedback.useful)
            .filter(EntryCandidateFeedback.created_at >= since)
            .all()
        )
        for tags, is_useful in strat_rows:
            for t in (tags or []):
                item = by_strategy_map.setdefault(t, {"strategy": t, "strategy_label": STRATEGY_LABELS.get(t, t), "total": 0, "useful": 0})
                item["total"] += 1
                if is_useful:
                    item["useful"] += 1

        latest_snapshot_row = (
            db.query(EntryCandidate.snapshot_date)
            .order_by(EntryCandidate.snapshot_date.desc())
            .first()
        )
        latest_snapshot = latest_snapshot_row[0] if latest_snapshot_row else ""
        coverage = {
            "snapshot_date": latest_snapshot,
            "total_snapshot_candidates": 0,
            "total_active": 0,
            "market_scan_active": 0,
            "watchlist_active": 0,
            "held_active": 0,
            "unheld_active": 0,
            "new_active_from_prev": 0,
            "dropped_from_prev": 0,
            "previous_snapshot_date": "",
            "observing_candidates": 0,
        }
        if latest_snapshot:
            snapshot_rows = (
                db.query(EntryCandidate.snapshot_date)
                .distinct()
                .order_by(EntryCandidate.snapshot_date.desc())
                .limit(2)
                .all()
            )
            previous_snapshot = (
                str(snapshot_rows[1][0])
                if len(snapshot_rows) > 1 and snapshot_rows[1] and snapshot_rows[1][0]
                else ""
            )
            total_active = (
                db.query(func.count(EntryCandidate.id))
                .filter(
                    EntryCandidate.snapshot_date == latest_snapshot,
                    EntryCandidate.status == "active",
                )
                .scalar()
            ) or 0
            total_snapshot_candidates = (
                db.query(func.count(EntryCandidate.id))
                .filter(EntryCandidate.snapshot_date == latest_snapshot)
                .scalar()
            ) or 0
            market_active = (
                db.query(func.count(EntryCandidate.id))
                .filter(
                    EntryCandidate.snapshot_date == latest_snapshot,
                    EntryCandidate.status == "active",
                    EntryCandidate.candidate_source.in_(("market_scan", "mixed")),
                )
                .scalar()
            ) or 0
            held_active = (
                db.query(func.count(EntryCandidate.id))
                .filter(
                    EntryCandidate.snapshot_date == latest_snapshot,
                    EntryCandidate.status == "active",
                    EntryCandidate.is_holding_snapshot.is_(True),
                )
                .scalar()
            ) or 0
            unheld_active = (
                db.query(func.count(EntryCandidate.id))
                .filter(
                    EntryCandidate.snapshot_date == latest_snapshot,
                    EntryCandidate.status == "active",
                    EntryCandidate.is_holding_snapshot.is_(False),
                )
                .scalar()
            ) or 0
            new_active_from_prev = 0
            dropped_from_prev = 0
            if previous_snapshot:
                latest_keys = set(
                    db.query(EntryCandidate.stock_market, EntryCandidate.stock_symbol)
                    .filter(
                        EntryCandidate.snapshot_date == latest_snapshot,
                        EntryCandidate.status == "active",
                    )
                    .all()
                )
                prev_keys = set(
                    db.query(EntryCandidate.stock_market, EntryCandidate.stock_symbol)
                    .filter(
                        EntryCandidate.snapshot_date == previous_snapshot,
                        EntryCandidate.status == "active",
                    )
                    .all()
                )
                new_active_from_prev = len(latest_keys - prev_keys)
                dropped_from_prev = len(prev_keys - latest_keys)
            watch_active = max(0, int(total_active) - int(market_active))
            coverage = {
                "snapshot_date": latest_snapshot,
                "total_snapshot_candidates": int(total_snapshot_candidates),
                "total_active": int(total_active),
                "market_scan_active": int(market_active),
                "watchlist_active": int(watch_active),
                "held_active": int(held_active),
                "unheld_active": int(unheld_active),
                "new_active_from_prev": int(new_active_from_prev),
                "dropped_from_prev": int(dropped_from_prev),
                "previous_snapshot_date": previous_snapshot,
                "observing_candidates": max(
                    0, int(total_snapshot_candidates) - int(total_active)
                ),
                "market_scan_share_pct": round((market_active / total_active * 100.0), 2)
                if total_active
                else 0.0,
            }

        by_source = []
        for source_name, cnt, u in by_source_rows:
            cnt = int(cnt or 0)
            u = int(u or 0)
            by_source.append(
                {
                    "source": source_name or "watchlist",
                    "source_label": _candidate_source_label(source_name or "watchlist"),
                    "total": cnt,
                    "useful": u,
                    "useful_rate": round((u / cnt * 100.0), 2) if cnt > 0 else 0.0,
                }
            )
        by_market = []
        for m, cnt, u in by_market_rows:
            cnt = int(cnt or 0)
            u = int(u or 0)
            by_market.append(
                {
                    "market": (m or "CN").strip().upper(),
                    "total": cnt,
                    "useful": u,
                    "useful_rate": round((u / cnt * 100.0), 2) if cnt > 0 else 0.0,
                }
            )

        by_strategy = sorted(
            [
                {
                    **v,
                    "useless": max(0, v["total"] - v["useful"]),
                    "useful_rate": round((v["useful"] / v["total"] * 100.0), 2)
                    if v["total"] > 0
                    else 0.0,
                }
                for v in by_strategy_map.values()
            ],
            key=lambda x: (x["total"], x["useful"]),
            reverse=True,
        )

        outcome_rows = (
            db.query(
                EntryCandidateOutcome.horizon_days,
                EntryCandidateOutcome.candidate_source,
                func.count(EntryCandidateOutcome.id).label("total"),
                func.sum(case((EntryCandidateOutcome.outcome_return_pct > 0, 1), else_=0)).label("wins"),
                func.avg(EntryCandidateOutcome.outcome_return_pct).label("avg_ret"),
            )
            .filter(
                EntryCandidateOutcome.created_at >= since,
                EntryCandidateOutcome.outcome_status.in_(("evaluated", "hit_target", "hit_stop")),
            )
            .group_by(EntryCandidateOutcome.horizon_days, EntryCandidateOutcome.candidate_source)
            .all()
        )
        outcome_summary = []
        for h, src, total_eval, wins, avg_ret in outcome_rows:
            total_eval = int(total_eval or 0)
            wins = int(wins or 0)
            outcome_summary.append(
                {
                    "horizon_days": int(h or 0),
                    "source": src or "watchlist",
                    "source_label": _candidate_source_label(src or "watchlist"),
                    "total": total_eval,
                    "wins": wins,
                    "win_rate": round((wins / total_eval * 100.0), 2) if total_eval > 0 else 0.0,
                    "avg_return_pct": round(float(avg_ret or 0.0), 3),
                }
            )
        outcome_summary.sort(key=lambda x: (x["horizon_days"], x["total"]), reverse=True)

        return {
            "window_days": days,
            "feedback": {
                "total": total,
                "useful": useful,
                "useless": useless,
                "useful_rate": useful_rate,
            },
            "by_source": by_source,
            "by_market": by_market,
            "by_strategy": by_strategy[:20],
            "coverage": coverage,
            "outcomes": outcome_summary,
        }
    finally:
        db.close()
