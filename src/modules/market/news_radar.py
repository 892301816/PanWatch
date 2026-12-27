"""重要消息雷达：从新闻流里识别值得立刻知道的政策/地缘/产业催化。

消息页原来的分类是“桶”：美联储归海外、公告归公司，但不会回答“这条消息为什么
值得看、关联什么板块”。本模块用确定性的规则做三件事：

1. 给消息打板块/催化标签，识别跨市场的中美出口管制/反制链条；
2. 判断是否属于值得提醒的重要消息，并给出可解释的理由；
3. 后台增量扫描快讯（默认开启），对重要消息走现有默认通知渠道推送；可选在
   交易时段对相关自选/持仓股触发 ``intraday_monitor`` 分析。

规则只做线索筛选，不预测涨跌，也不构成投资建议。
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import re
from datetime import datetime, timedelta, timezone
from typing import Any

logger = logging.getLogger(__name__)

_SCAN_LOCK: asyncio.Lock | None = None
_SITE_TZ = timezone(timedelta(hours=8))

# ---------------------------------------------------------------------------
# 规则词表
# ---------------------------------------------------------------------------

# 板块识别词。顺序即展示优先级；同一个词可以命中多个板块（例如“稀土永磁”）。
THEME_RULES: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        "稀土永磁",
        (
            "稀土",
            "永磁",
            "磁材",
            "氧化镨钕",
            "镨钕",
            "钕铁硼",
            "中科磁业",
            "金力永磁",
            "北方稀土",
            "中国稀土",
            "英洛华",
            "龙磁科技",
            "正海磁材",
            "银河磁体",
            "宁波韵升",
            "大地熊",
            "包钢股份",
        ),
    ),
    (
        "关键矿产",
        (
            "关键矿产",
            "关键矿物",
            "稀有金属",
            "战略资源",
            "钨",
            "锑",
            "镓",
            "锗",
            "钴",
            "镍",
            "锂矿",
            "铜矿",
            "锡矿",
            "钼",
            "铟",
            "石墨",
        ),
    ),
    (
        "半导体",
        (
            "半导体",
            "芯片",
            "晶圆",
            "光刻",
            "先进封装",
            "存储芯片",
            "HBM",
            "英伟达",
            "台积电",
            "中芯国际",
            "EDA",
            "刻蚀",
            "薄膜沉积",
        ),
    ),
    (
        "AI算力",
        (
            "算力",
            "数据中心",
            "智算",
            "大模型",
            "人工智能",
            "AI应用",
            "服务器",
            "CPO",
            "液冷",
            "光模块",
            "PCB",
        ),
    ),
    (
        "军工",
        (
            "军工",
            "国防",
            "导弹",
            "军演",
            "军贸",
            "无人机",
            "航天",
            "卫星",
            "兵装",
            "航空发动机",
        ),
    ),
    (
        "黄金贵金属",
        ("黄金", "金价", "贵金属", "白银", "避险买盘"),
    ),
    (
        "油气能源",
        ("原油", "油价", "天然气", "OPEC", "油轮", "霍尔木兹", "页岩油", "成品油"),
    ),
    (
        "航运港口",
        ("航运", "集运", "干散货", "港口", "运价", "苏伊士", "红海", "巴拿马运河"),
    ),
    (
        "农业粮食",
        ("农业", "粮食", "种业", "大豆", "玉米", "小麦", "猪肉", "化肥", "农药"),
    ),
    (
        "医药",
        ("医药", "创新药", "CXO", "疫苗", "医疗器械", "生物医药", "中药"),
    ),
    (
        "大消费",
        ("消费", "白酒", "家电", "旅游", "免税", "零售", "食品饮料", "纺织服装"),
    ),
    (
        "新能源",
        ("光伏", "锂电", "储能", "风电", "新能源车", "充电桩", "逆变器", "硅料"),
    ),
    (
        "机器人",
        ("机器人", "人形机器人", "减速器", "伺服", "丝杠", "灵巧手"),
    ),
    (
        "房地产",
        ("房地产", "楼市", "房贷", "保交楼", "房企", "地产"),
    ),
    (
        "金融",
        ("券商", "银行", "保险", "证券", "金融"),
    ),
)

# 中美政策/地缘词。只有同时出现中美双方主体时，才把一条“出口管制/反制”
# 消息关联到默认的博弈板块（稀土、关键矿产、半导体、军工）。
STRATEGIC_TERMS: tuple[str, ...] = (
    "出口管制",
    "出口限制",
    "限制出口",
    "进口管制",
    "反制",
    "制裁",
    "关税",
    "实体清单",
    "不可靠实体清单",
    "断供",
    "禁令",
    "禁运",
    "技术封锁",
    "贸易战",
    "反倾销",
    "反补贴",
    "301调查",
    "国家安全审查",
    "投资限制",
    "长臂管辖",
    "脱钩断链",
    "出口禁令",
    "贸易壁垒",
    "贸易调查",
)
US_MARKERS: tuple[str, ...] = (
    "美国",
    "美方",
    "美拟",
    "美参议院",
    "美众议院",
    "白宫",
    "特朗普",
    "拜登",
    "美联储",
    "华盛顿",
)
CN_MARKERS: tuple[str, ...] = (
    "中国",
    "中方",
    "我国",
    "商务部",
    "海关总署",
    "国务院",
    "发改委",
    "工信部",
    "外交部",
    "财政部",
    "证监会",
)
MACRO_LINKED_SECTORS: tuple[str, ...] = ("稀土永磁", "关键矿产", "半导体", "军工")

# 价格/供给/订单类硬催化。仅“概念涨了”“板块活跃”不算，必须有具体催化。
STRONG_CATALYST_TERMS: tuple[str, ...] = (
    "涨价函",
    "涨价",
    "提价",
    "大幅上调",
    "上调价格",
    "供应中断",
    "停产",
    "减产",
    "复产",
    "获批上市",
    "获批",
    "量产",
    "重大合同",
    "中标",
    "技术突破",
    "收储",
    "出口配额",
    "配额",
    "缺口",
    "短缺",
    "现货走高",
    "价格创新高",
    "涨停潮",
)
WEAK_CATALYST_TERMS: tuple[str, ...] = (
    "订单",
    "签约",
    "投产",
    "扩产",
    "产能",
    "首批",
    "交付",
    "下线",
    "首批",
)
STRONG_POLICY_TERMS: tuple[str, ...] = (
    "降准",
    "降息",
    "印花税",
    "特别国债",
    "平准基金",
    "中长期资金入市",
    "市值管理",
    "房地产新政",
    "放松限购",
    "注册制",
    "T+0",
    "重大政策",
    "政策落地",
    "稳市",
    "稳增长",
    "增量政策",
    "政策组合拳",
    "逆周期调节",
    "国九条",
)
COMPANY_ACTION_TERMS: tuple[str, ...] = (
    "业绩预告",
    "业绩快报",
    "预增",
    "预亏",
    "回购",
    "增持",
    "减持",
    "重组",
    "并购",
    "立案",
    "退市",
    "停牌",
    "复牌",
    "中标",
    "重大合同",
)
HIGH_IMPACT_TERMS: tuple[str, ...] = ("重大", "突发", "重磅", "紧急", "历史性", "首次", "独家")

# 复盘/汇总/策略合集不是单一事件，不进入“重点关注”和推送。
DIGEST_TITLE_TERMS: tuple[str, ...] = (
    "汇总",
    "回顾",
    "早参",
    "晚报",
    "周策略",
    "周报",
    "复盘",
    "研报",
    "策略",
    "一览",
    "盘点",
    "纪要",
    "速递",
    "提醒",
    "解读",
)
# 这几个板块词太宽泛，只认标题里的命中，避免正文里“消费/证券/银行”等
# 泛词把一家公司公告硬贴成消费/金融板块。
BROAD_THEMES = {"大消费", "金融", "房地产", "新能源"}


def _hits(text: str, words: tuple[str, ...]) -> list[str]:
    return [w for w in words if w and w in text]


def analyze_message(
    title: str,
    content: str = "",
    *,
    source_importance: int = 0,
    symbols: list[str] | None = None,
    in_watchlist: bool = False,
    in_position: bool = False,
) -> dict[str, Any]:
    """对单条消息做板块/催化识别，返回可 JSON 化的标签与重要度。

    纯函数，不访问数据库/网络，便于单测。
    """
    title = title or ""
    content = content or ""
    text = f"{title} {content}"
    title_themes = [name for name, words in THEME_RULES if _hits(title, words)]
    direct_themes = [
        name
        for name, words in THEME_RULES
        if _hits(text, words) and (name in title_themes or name not in BROAD_THEMES)
    ]
    strategic_hits = _hits(text, STRATEGIC_TERMS)
    title_strategic_hits = _hits(title, STRATEGIC_TERMS)
    strong_catalyst_hits = _hits(text, STRONG_CATALYST_TERMS)
    title_strong_catalyst_hits = _hits(title, STRONG_CATALYST_TERMS)
    weak_catalyst_hits = _hits(text, WEAK_CATALYST_TERMS)
    title_weak_catalyst_hits = _hits(title, WEAK_CATALYST_TERMS)
    strong_policy_hits = _hits(text, STRONG_POLICY_TERMS)
    title_strong_policy_hits = _hits(title, STRONG_POLICY_TERMS)
    company_hits = _hits(title, COMPANY_ACTION_TERMS)
    high_impact_hits = _hits(text, HIGH_IMPACT_TERMS)
    us = any(k in text for k in US_MARKERS)
    cn = any(k in text for k in CN_MARKERS)
    macro_trade = bool(strategic_hits and us and cn)
    digest = any(k in title for k in DIGEST_TITLE_TERMS)

    sectors = list(direct_themes)
    if macro_trade and not sectors:
        # 类似“商务部回应美方拟签署出口管制法案，中方将坚决反制”的消息本身
        # 不写“稀土”，但中美博弈下稀土/关键矿产是常见反制筹码。这里只是
        # 标记“关联板块线索”，不是断言具体政策落地。
        sectors = list(MACRO_LINKED_SECTORS)
    sectors = list(dict.fromkeys(sectors))

    watch_hit = bool(in_watchlist or in_position)

    if macro_trade:
        event = "出口管制/反制"
    elif title_strong_policy_hits:
        event = "政策强催化"
    elif direct_themes and (title_strong_catalyst_hits or title_weak_catalyst_hits):
        event = "行业催化"
    elif title_strategic_hits:
        event = "政策/地缘"
    elif (in_position or in_watchlist) and company_hits:
        event = "持仓/自选公司事件"
    elif direct_themes and title_strong_catalyst_hits:
        event = "产业催化"
    elif title_strong_catalyst_hits:
        event = "产业动态"
    else:
        event = ""

    score = max(0, min(int(source_importance or 0), 3)) * 8
    score += 8 if title_themes else 0
    score += min(18, 6 * len(title_strategic_hits or strategic_hits))
    if macro_trade:
        score += 30
    score += min(
        26,
        26
        if title_strong_catalyst_hits
        else (10 if title_weak_catalyst_hits else 0),
    )
    if title_strong_catalyst_hits:
        score += min(10, 5 * max(0, len(title_strong_catalyst_hits) - 1))
    if title_strong_policy_hits:
        score += 30
    if in_position:
        score += 15
    elif in_watchlist:
        score += 12
    if watch_hit and (
        company_hits or title_strong_catalyst_hits or title_strategic_hits
    ):
        score += 10
    score = max(0, min(100, score))

    reasons: list[str] = []
    valuable = False
    push_worthy = False
    if macro_trade and not digest:
        valuable = True
        reasons.append("涉及中美出口管制/反制等政策博弈")
    if title_themes and title_strategic_hits and not digest:
        valuable = True
        reasons.append("板块关键词与政策/地缘事件共振")
    if title_themes and title_strong_catalyst_hits and not digest:
        valuable = True
        reasons.append("板块出现供给/价格/订单等实质催化")
    if title_strong_policy_hits and not digest:
        valuable = True
        reasons.append("出现重磅政策催化")
    if watch_hit and (
        company_hits or title_strategic_hits or title_strong_catalyst_hits
    ):
        valuable = True
        reasons.append("直接涉及自选/持仓股的重要事件")

    if digest:
        valuable = False
        reasons = []
        event = ""

    # 推送/触发 Agent 的条件比“重点关注”更严格：只推单一事件，不推公司软文
    # 和泛泛的复盘/周策略；有直接自选/持仓关联时适当放宽。
    if valuable:
        company_specific = bool(
            re.match(r"^[【\[]?[^：:]{2,12}[：:]", title)
        ) and not watch_hit
        if macro_trade:
            push_worthy = True
        elif title_themes and (title_strategic_hits or title_strong_catalyst_hits):
            if not company_specific or watch_hit or source_importance >= 2:
                push_worthy = True
        elif title_themes and title_strong_policy_hits:
            push_worthy = True
        elif title_strong_policy_hits:
            policy_agency = any(
                k in title
                for k in ("央行", "国务院", "证监会", "财政部", "发改委", "工信部", "商务部", "海关总署", "政治局")
            )
            push_worthy = bool(policy_agency or source_importance >= 2)
        elif watch_hit and (
            title_strategic_hits or title_strong_catalyst_hits
        ):
            push_worthy = True
        elif in_position and company_hits and source_importance >= 2:
            push_worthy = True

    if valuable and sectors:
        reasons.append("关联板块：" + "、".join(sectors[:5]))
    elif valuable and event:
        reasons.append(event)

    if valuable and not event:
        event = "重要线索"

    # 去重并保留顺序
    reasons = list(dict.fromkeys(reasons))
    return {
        "sectors": sectors,
        "event": event,
        "radar_score": score,
        "valuable": bool(valuable),
        "push_worthy": bool(push_worthy),
        "digest": bool(digest),
        "valuable_reason": "；".join(reasons),
        "signals": {
            "strategic": strategic_hits[:6],
            "catalysts": (strong_catalyst_hits + weak_catalyst_hits)[:6],
            "policy": strong_policy_hits[:4],
            "high_impact": high_impact_hits[:4],
            "macro_trade": macro_trade,
        },
    }


# ---------------------------------------------------------------------------
# 配置与状态（AppSettings）
# ---------------------------------------------------------------------------

SETTING_ENABLED = "news_radar_enabled"
SETTING_PUSH = "news_radar_push"
SETTING_AGENT = "news_radar_agent"
SETTING_WATERMARK = "news_radar_watermark"
SETTING_LAST_SCAN = "news_radar_last_scan_at"
SETTING_LAST_ALERT = "news_radar_last_alert_at"
SETTING_LAST_ERROR = "news_radar_last_error"
SETTING_LAST_SUMMARY = "news_radar_last_summary"

_CONFIG_DEFAULTS: dict[str, bool] = {
    "enabled": True,
    "push": True,
    "agent": False,
}
_CONFIG_KEYS = {
    "enabled": SETTING_ENABLED,
    "push": SETTING_PUSH,
    "agent": SETTING_AGENT,
}


def _parse_bool(value: Any, default: bool) -> bool:
    if value is None or value == "":
        return default
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in ("1", "true", "yes", "on")


def _as_utc(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (ValueError, TypeError):
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def get_radar_config() -> dict[str, Any]:
    """当前雷达配置 + 最近一次运行状态（供消息页展示）。"""
    from src.platform.persistence.database import SessionLocal
    from src.platform.persistence.models import AppSettings, NotifyChannel

    keys = [
        SETTING_ENABLED,
        SETTING_PUSH,
        SETTING_AGENT,
        SETTING_WATERMARK,
        SETTING_LAST_SCAN,
        SETTING_LAST_ALERT,
        SETTING_LAST_ERROR,
        SETTING_LAST_SUMMARY,
    ]
    db = SessionLocal()
    try:
        rows = db.query(AppSettings).filter(AppSettings.key.in_(keys)).all()
        values = {row.key: row.value for row in rows}
        default_channels = (
            db.query(NotifyChannel)
            .filter(NotifyChannel.enabled == True, NotifyChannel.is_default == True)  # noqa: E712
            .count()
        )
    finally:
        db.close()

    enabled = _parse_bool(values.get(SETTING_ENABLED), _CONFIG_DEFAULTS["enabled"])
    push = _parse_bool(values.get(SETTING_PUSH), _CONFIG_DEFAULTS["push"])
    agent = _parse_bool(values.get(SETTING_AGENT), _CONFIG_DEFAULTS["agent"])
    return {
        "enabled": enabled,
        "push": push,
        "agent": agent,
        "has_default_channel": default_channels > 0,
        "watermark": values.get(SETTING_WATERMARK, ""),
        "last_scan_at": values.get(SETTING_LAST_SCAN, ""),
        "last_alert_at": values.get(SETTING_LAST_ALERT, ""),
        "last_error": values.get(SETTING_LAST_ERROR, ""),
        "last_summary": values.get(SETTING_LAST_SUMMARY, ""),
    }


def _upsert_settings(values: dict[str, str]) -> None:
    from src.platform.persistence.database import SessionLocal
    from src.platform.persistence.models import AppSettings

    db = SessionLocal()
    try:
        for key, value in values.items():
            row = db.query(AppSettings).filter(AppSettings.key == key).first()
            if row:
                row.value = value
            else:
                db.add(AppSettings(key=key, value=value, description="重要消息雷达"))
        db.commit()
    finally:
        db.close()


def update_radar_config(
    *,
    enabled: bool | None = None,
    push: bool | None = None,
    agent: bool | None = None,
) -> dict[str, Any]:
    """保存消息雷达开关。从关闭切到开启时重新建立水位，避免补推历史消息。"""
    current = get_radar_config()
    was_enabled = bool(current["enabled"])
    values: dict[str, str] = {}
    if enabled is not None:
        values[SETTING_ENABLED] = "1" if enabled else "0"
    if push is not None:
        values[SETTING_PUSH] = "1" if push else "0"
    if agent is not None:
        values[SETTING_AGENT] = "1" if agent else "0"
    if enabled and not was_enabled:
        values[SETTING_WATERMARK] = datetime.now(timezone.utc).isoformat()
        values[SETTING_LAST_ERROR] = ""
    if values:
        _upsert_settings(values)
    return get_radar_config()


def _redact_error(message: str) -> str:
    return re.sub(r"\s+", " ", str(message or "")).strip()[:300]


# ---------------------------------------------------------------------------
# 推送与盘中 Agent 触发
# ---------------------------------------------------------------------------

def _format_alert_body(
    item: Any,
    *,
    related_names: list[str],
    agent_note: str = "",
) -> str:
    """把 Message 对象格式化为通知正文。"""
    lines: list[str] = []
    title = re.sub(r"\s+", " ", item.title or "").strip()
    if title:
        lines.append(title)
        lines.append("")
    lines.append(f"来源：{item.source} · {item.time_str}")
    if getattr(item, "valuable_reason", ""):
        lines.append(f"为何重要：{item.valuable_reason}")
    reason = getattr(item, "valuable_reason", "") or ""
    if getattr(item, "sectors", None) and "关联板块" not in reason:
        lines.append("关联板块：" + "、".join(item.sectors[:5]))
    if related_names:
        lines.append("相关自选/持仓：" + "、".join(related_names[:5]))
    if agent_note:
        lines.append(agent_note)
    content = re.sub(r"\s+", " ", getattr(item, "content", "") or "").strip()
    if content and content not in title:
        lines.append("")
        lines.append(content[:220] + ("…" if len(content) > 220 else ""))
    url = getattr(item, "url", "") or ""
    if url:
        lines.append(url)
    lines.append("")
    lines.append("— PanWatch 重要消息雷达（规则筛选，仅供研究参考）")
    return "\n".join(lines)


async def _send_radar_push(item: Any, related_names: list[str], agent_note: str = "") -> tuple[bool, str]:
    """使用现有「已启用且默认」通知渠道发送。不发测试消息。"""
    from src.platform.notifications.notifier import NotifierManager
    from src.platform.persistence.database import SessionLocal
    from src.platform.persistence.models import NotifyChannel

    db = SessionLocal()
    try:
        channels = (
            db.query(NotifyChannel)
            .filter(NotifyChannel.enabled == True, NotifyChannel.is_default == True)  # noqa: E712
            .all()
        )
        channel_specs = [(c.type, dict(c.config or {})) for c in channels]
    finally:
        db.close()
    if not channel_specs:
        return False, "没有启用的默认通知渠道"

    notifier = NotifierManager()
    for channel_type, config in channel_specs:
        try:
            notifier.add_channel(channel_type, config)
        except Exception as e:  # noqa: BLE001
            logger.warning("[消息雷达] 初始化通知渠道失败 %s: %s", channel_type, e)
    if getattr(notifier, "_channel_count", 0) == 0:
        return False, "没有可用的默认通知渠道"

    title = f"【重要消息雷达】{(item.title or '')[:60]}"
    body = _format_alert_body(item, related_names=related_names, agent_note=agent_note)
    try:
        result = await notifier.notify_with_result(title, body)
    except Exception as e:  # noqa: BLE001
        logger.exception("[消息雷达] 推送异常")
        return False, _redact_error(str(e))
    if result.get("skipped"):
        return False, f"通知已跳过：{result.get('skipped')}"
    ok = bool(result.get("success"))
    return ok, "" if ok else _redact_error(str(result.get("error") or "通知发送失败"))


def _load_stock_rows(symbols: list[str]) -> list[Any]:
    from src.platform.persistence.database import SessionLocal
    from src.platform.persistence.models import Stock

    wanted = {str(s).strip() for s in symbols if s}
    if not wanted:
        return []
    db = SessionLocal()
    try:
        rows = db.query(Stock).filter(Stock.symbol.in_(wanted)).all()
    finally:
        db.close()
    # 查询返回的对象在 session 关闭后仍可读取标量属性；按输入顺序排序。
    order = {sym: idx for idx, sym in enumerate(symbols)}
    rows.sort(key=lambda s: order.get(s.symbol, 999))
    return rows


def _related_labels(symbols: list[str]) -> list[str]:
    rows = _load_stock_rows(symbols)
    if not rows:
        return []
    return [f"{row.name}({row.symbol})" for row in rows]


async def _trigger_intraday_for_item(item: Any, *, max_stocks: int = 2) -> tuple[list[str], list[str]]:
    """交易时段内对相关自选/持仓股触发盘中监测 Agent。

    返回 (已触发标签, 错误信息)。非交易时段直接跳过，不算错误。
    """
    from src.platform.notifications.notify_dedupe import check_and_mark_notify
    from src.platform.marketdata.models import MARKETS, MarketCode

    candidates = [
        sym
        for sym in list(getattr(item, "related_symbols", []) or [])
        + list(getattr(item, "symbols", []) or [])
        if sym
    ]
    candidates = list(dict.fromkeys(candidates))
    if not candidates:
        return [], []
    watch, positions = _load_tracked_sets()
    candidates = [s for s in candidates if s in watch or s in positions]
    if not candidates:
        return [], []
    stocks = _load_stock_rows(candidates)[:max_stocks]
    triggered: list[str] = []
    errors: list[str] = []
    for stock in stocks:
        try:
            market_def = MARKETS.get(MarketCode(stock.market))
        except (ValueError, AttributeError):
            market_def = None
        if market_def is not None and not market_def.is_trading_time():
            continue
        allowed = check_and_mark_notify(
            agent_name="news_radar_agent",
            scope=stock.symbol,
            ttl_minutes=60,
            mark=False,
        )
        if not allowed:
            continue
        try:
            from server import trigger_agent_for_stock

            trace_id = f"newsradar-{int(datetime.now(timezone.utc).timestamp())}-{stock.symbol}"
            await trigger_agent_for_stock(
                "intraday_monitor",
                stock,
                suppress_notify=True,
                trace_id=trace_id,
            )
            check_and_mark_notify(
                agent_name="news_radar_agent",
                scope=stock.symbol,
                ttl_minutes=60,
                mark=True,
            )
            triggered.append(f"{stock.name}({stock.symbol})")
        except Exception as e:  # noqa: BLE001
            logger.warning("[消息雷达] 触发盘中分析失败 %s: %s", stock.symbol, e)
            errors.append(f"{stock.symbol}: {_redact_error(str(e))}")
    return triggered, errors


def _load_tracked_sets() -> tuple[set[str], set[str]]:
    from src.modules.market import message_service as ms

    try:
        watch, positions = ms._load_tracked_symbols()
        return set(watch or ()), set(positions or ())
    except Exception:  # noqa: BLE001
        return set(), set()


# ---------------------------------------------------------------------------
# 增量扫描
# ---------------------------------------------------------------------------

def _message_dt(row: dict[str, Any]) -> datetime | None:
    dt = row.get("datetime")
    if isinstance(dt, datetime):
        if dt.tzinfo is None:
            return dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    if isinstance(dt, str):
        try:
            parsed = datetime.fromisoformat(dt.replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            return parsed.astimezone(timezone.utc)
        except ValueError:
            return None
    return None


def _title_scope(title: str) -> str:
    normalized = re.sub(r"[\s\W_]+", "", (title or "").lower())
    return hashlib.sha1(normalized.encode("utf-8")).hexdigest()[:32]


def _parse_saved_summary(text: str) -> dict[str, Any]:
    import json

    if not text:
        return {}
    try:
        data = json.loads(text)
        return data if isinstance(data, dict) else {}
    except (ValueError, TypeError):
        return {}


async def scan_once(now: datetime | None = None) -> dict[str, Any]:
    """拉取最新快讯并扫描新增重要消息；单飞执行，返回本轮摘要。"""
    global _SCAN_LOCK
    if _SCAN_LOCK is None:
        _SCAN_LOCK = asyncio.Lock()

    config = get_radar_config()
    if not config.get("enabled"):
        return {"ok": True, "enabled": False, "new": 0, "valuable": 0, "pushed": 0, "triggered": []}

    async with _SCAN_LOCK:
        now = (now or datetime.now(timezone.utc))
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)
        now = now.astimezone(timezone.utc)

        from src.modules.market import message_service as ms
        from src.platform.notifications.notify_dedupe import check_and_mark_notify

        started_at = now.isoformat()
        errors: list[str] = []
        fresh: list[dict[str, Any]] = []
        try:
            fresh = await ms._collect_flash()
        except Exception as e:  # noqa: BLE001
            logger.exception("[消息雷达] 拉取快讯失败")
            errors.append(_redact_error(str(e)))

        if fresh:
            try:
                await asyncio.to_thread(ms._save_cached_news, fresh)
            except Exception as e:  # noqa: BLE001
                logger.warning("[消息雷达] 保存快讯缓存失败: %s", e)
                errors.append(_redact_error(str(e)))

        # 历史缓存（用于板块→相关自选股的关联）与刚拉取的快讯合并去重。
        try:
            cached = await asyncio.to_thread(ms._cached_news)
        except Exception:  # noqa: BLE001
            cached = []
        merged: dict[str, dict[str, Any]] = {}
        for row in cached or []:
            rid = row.get("id")
            if rid:
                merged[rid] = row
        for row in fresh:
            rid = row.get("id")
            if rid:
                merged[rid] = row

        watch, positions = _load_tracked_sets()
        try:
            all_messages = ms.build_message_objects(
                list(merged.values()), watch=watch, positions=positions, hours=72
            )
        except Exception as e:  # noqa: BLE001
            logger.exception("[消息雷达] 消息解析失败")
            all_messages = []
            errors.append(_redact_error(str(e)))
        by_id = {m.id: m for m in all_messages}

        fresh_times = [dt for dt in (_message_dt(r) for r in fresh) if dt is not None]
        # 允许少量时钟漂移/未来时间戳，避免个别上游时间超前导致永不提醒。
        valid_times = [dt for dt in fresh_times if dt <= now + timedelta(minutes=30)]

        watermark = _as_utc(config.get("watermark"))
        if watermark is None:
            baseline = min(max(valid_times), now) if valid_times else now
            _upsert_settings(
                {
                    SETTING_WATERMARK: baseline.isoformat(),
                    SETTING_LAST_SCAN: started_at,
                    SETTING_LAST_ERROR: "；".join(errors)[:300],
                }
            )
            logger.info("[消息雷达] 首次扫描建立水位 %s（不补推历史消息）", baseline.isoformat())
            return {
                "ok": True,
                "bootstrap": True,
                "enabled": True,
                "new": 0,
                "valuable": 0,
                "pushed": 0,
                "triggered": [],
                "errors": errors,
                "watermark": baseline.isoformat(),
            }

        new_rows = [
            row
            for row in fresh
            if (dt := _message_dt(row)) is not None
            and watermark < dt <= now + timedelta(minutes=30)
        ]
        new_ids = {row.get("id") for row in new_rows}
        candidates = [
            by_id[rid]
            for rid in new_ids
            if rid in by_id and getattr(by_id[rid], "push_worthy", False)
        ]
        candidates.sort(key=lambda m: (-getattr(m, "radar_score", 0), getattr(m, "ts", 0)))

        pushed = 0
        triggered: list[str] = []
        skipped_dedupe = 0
        last_alert_at = config.get("last_alert_at", "")
        last_error = ""
        if config.get("push") or config.get("agent"):
            for item in candidates:
                scope = _title_scope(item.title)
                if not check_and_mark_notify(
                    agent_name="news_radar_alert",
                    scope=scope,
                    ttl_minutes=360,
                    mark=False,
                ):
                    skipped_dedupe += 1
                    continue

                related_syms = list(
                    dict.fromkeys(
                        list(getattr(item, "related_symbols", []) or [])
                        + [s for s in getattr(item, "symbols", []) or [] if s in watch or s in positions]
                    )
                )
                related_names = _related_labels(related_syms)

                item_triggered: list[str] = []
                agent_note = ""
                if config.get("agent"):
                    item_triggered, trigger_errors = await _trigger_intraday_for_item(item)
                    if item_triggered:
                        triggered.extend(item_triggered)
                        agent_note = "已触发盘中分析：" + "、".join(item_triggered)
                    if trigger_errors:
                        errors.extend(trigger_errors)
                    elif not item_triggered and not related_syms:
                        agent_note = "盘中 Agent 已开启；本条未匹配到自选/持仓股"

                push_ok = True
                if config.get("push"):
                    push_ok, push_error = await _send_radar_push(
                        item, related_names, agent_note=agent_note
                    )
                    if push_ok:
                        pushed += 1
                        last_alert_at = now.isoformat()
                    else:
                        last_error = push_error or last_error
                        errors.append(push_error)
                if push_ok or item_triggered:
                    check_and_mark_notify(
                        agent_name="news_radar_alert",
                        scope=scope,
                        ttl_minutes=360,
                        mark=True,
                    )
                else:
                    last_error = last_error or "推送未成功"

        new_watermark = watermark
        if valid_times:
            new_watermark = max([watermark, *[min(dt, now) for dt in valid_times]])
        else:
            new_watermark = max(watermark, now - timedelta(seconds=1))

        summary = {
            "ok": True,
            "enabled": True,
            "new": len(new_rows),
            "valuable": len(candidates),
            "pushed": pushed,
            "triggered": triggered,
            "skipped_duplicate": skipped_dedupe,
            "errors": errors,
            "scanned_at": started_at,
        }
        _upsert_settings(
            {
                SETTING_WATERMARK: new_watermark.isoformat(),
                SETTING_LAST_SCAN: started_at,
                SETTING_LAST_ALERT: last_alert_at or config.get("last_alert_at", ""),
                SETTING_LAST_ERROR: last_error or "；".join(errors)[:300],
                SETTING_LAST_SUMMARY: f"新增 {len(new_rows)} 条，重要线索 {len(candidates)} 条，推送 {pushed} 条"
                + (f"，触发盘中分析 {len(triggered)} 只" if triggered else ""),
            }
        )
        if candidates or errors:
            logger.info(
                "[消息雷达] 新增 %s 条，重要 %s 条，推送 %s 条，触发 %s 只%s",
                len(new_rows),
                len(candidates),
                pushed,
                len(triggered),
                f"，错误：{'; '.join(errors)[:200]}" if errors else "",
            )
        return {**summary, "watermark": new_watermark.isoformat()}


def get_radar_status_text() -> str:
    config = get_radar_config()
    if not config["enabled"]:
        return "雷达已关闭"
    if not config["push"] and not config["agent"]:
        return "仅页面标注"
    parts = []
    if config["push"]:
        parts.append("推送" + ("已开启" if config["has_default_channel"] else "（无默认渠道）"))
    if config["agent"]:
        parts.append("盘中Agent")
    return " · ".join(parts)
