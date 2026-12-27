"""消息聚合服务 —— 收集、分类，并用可解释规则标出重要线索（不产出交易信号）。

这个页面的用途是"观察最近发生了什么"，不是找买卖点。所以这里不做评分、不建议、
不排成"机会榜"，只把信息按用户的四个维度摆清楚：

1. **源自带标签** —— 快讯源自带的分类（同花顺的 tags、新浪的 tag 等）。
   ⚠️ 目前 PanWatch 的数据结构没有保留这些字段（``FlashNews`` 只有 importance），
   所以这一层暂时是空的，见文件末尾"待补"。
2. **关键词规则** —— 按词表把消息分进 政策监管/宏观数据/公司事件/行业催化/海外地缘 五个桶。
3. **关联标的** —— 命中自选股(★)与持仓股(◆)的消息单独拎出来置顶，持仓优先、其次自选。
4. **重要性排序** —— 源自带的 level/important + 关键词加权。

关于"会漏"：关键词表需要维护，政策新提法不加进去就漏。这是规则方案的固定成本。
对"扫一眼最近发生了什么"这个用途，漏几条不致命（用户还能自己翻），故可接受。
"""
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field

logger = logging.getLogger(__name__)

CATEGORY_OTHER = "其他"

# 分类规则:**顺序即优先级**，先匹配到的桶胜出。
# 海外地缘排最前，因为"美联储降息"这类消息同时含"降息"(政策词)，但它讲的是海外的事 ——
# 按地理词的优先级更高才不会归错桶。
CATEGORY_RULES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("海外地缘", (
        "美联储", "美股", "纳斯达克", "标普", "道指", "欧洲央行", "日本央行",
        "俄乌", "乌克兰", "俄罗斯", "中东", "以色列", "伊朗", "巴勒斯坦", "哈马斯",
        "沙特", "阿联酋", "卡塔尔", "巴基斯坦", "印度", "韩国", "朝鲜", "日本",
        "德国", "法国", "英国", "意大利", "土耳其", "埃及", "巴西", "澳大利亚",
        "加拿大", "墨西哥", "波兰", "泰国", "越南", "新加坡",
        "关税", "制裁", "袭击", "空袭", "地缘", "北约", "特朗普", "白宫", "欧盟",
        "美军", "五角大楼", "联合国",
    )),
    ("政策监管", (
        "国务院", "发改委", "央行", "证监会", "财政部", "工信部", "商务部", "住建部",
        "银保监", "市场监管总局", "政治局", "水利部", "交通运输部", "农业农村部",
        "教育部", "科技部", "能源局", "医保局", "自然资源部", "生态环境部",
        "人社部", "审计署", "海关总署", "统计局", "交易所",
        "降准", "降息", "补贴", "新政", "意见", "规划", "试点", "监管", "处罚",
        "反垄断", "利好政策", "印发", "条例", "办法", "征求意见", "工作会议", "部署",
    )),
    ("宏观数据", (
        "CPI", "PPI", "GDP", "PMI", "社融", "非农", "失业率", "进出口", "贸易顺差",
        "贸易逆差", "外汇储备", "利率决议", "LPR", "M2", "工业增加值", "社会消费品零售",
        "同比", "环比", "统计", "前三季度", "上半年", "全年",
    )),
    ("公司事件", (
        "公告", "业绩", "年报", "半年报", "季报", "预增", "预减", "预亏", "扭亏",
        "回购", "增持", "减持", "重组", "并购", "收购", "停牌", "复牌", "退市",
        "股权转让", "解禁", "分红", "担保", "问询", "澄清", "致歉", "异动",
        "立案", "留置", "监管函", "立案调查",
    )),
    ("行业催化", (
        "涨价", "提价", "涨价函", "量产", "技术突破", "投产", "扩产", "产能",
        "专利", "中标", "供货", "商业化", "订单", "产能利用率", "新产线",
        "签约", "开工", "下线", "交付", "首批", "量产", "上市申请", "获批",
        "稀土", "永磁", "氧化镨钕", "镨钕", "现货走高", "供需缺口",
    )),
)

# 重要性关键词：命中即提档(源自带的 level/important 之外再加一层)
_HIGH_IMPACT_WORDS = ("重大", "突发", "紧急", "独家", "重磅", "首次", "历史性", "紧急")
_MID_IMPACT_WORDS = ("公告", "快讯", "研报", "业绩", "发布", "宣布")


@dataclass
class Message:
    """一条已分类的消息。字段刻意保持扁平,便于前端直接用。"""

    id: str
    source: str
    title: str
    content: str
    time: str          # 展示用 "MM-DD HH:MM"
    ts: float          # 排序用(unix 秒)
    url: str
    category: str
    importance: int    # 0~3
    symbols: list[str] = field(default_factory=list)   # 消息提到/关联的股票
    in_watchlist: bool = False                          # 是否命中自选股
    in_position: bool = False                           # 是否命中持仓股
    # 重要消息雷达（规则标签，仅提示研究线索）
    event: str = ""
    sectors: list[str] = field(default_factory=list)
    valuable: bool = False
    push_worthy: bool = False
    digest: bool = False
    valuable_reason: str = ""
    radar_score: int = 0
    related_symbols: list[str] = field(default_factory=list)

    @property
    def time_str(self) -> str:
        return self.time


def classify_category(title: str, content: str = "") -> str:
    """按关键词把消息分桶。先看标题再看正文，先匹配到的桶胜出。

    标题通常点明主体（如“商务部就美方…”应归政策监管，而不是因为正文出现
    “美国总统”就被归到海外地缘）；标题没有任何规则命中时再回退到全文。
    """
    title_text = (title or "").strip()
    full_text = f"{title_text} {content or ''}".strip()
    if not full_text:
        return CATEGORY_OTHER
    for text in (title_text, full_text):
        if not text:
            continue
        for name, words in CATEGORY_RULES:
            if any(w in text for w in words):
                return name
    return CATEGORY_OTHER


def compute_importance(title: str, source_importance: int = 0) -> int:
    """综合源自带重要性与关键词的最终重要性(0~3)。"""
    base = max(0, min(int(source_importance or 0), 3))
    text = title or ""
    if any(w in text for w in _HIGH_IMPACT_WORDS):
        return 3
    if base >= 2:
        return base
    if any(w in text for w in _MID_IMPACT_WORDS):
        return max(base, 1)
    return base


def _load_tracked_symbols() -> tuple[set[str], set[str]]:
    """返回 (自选股集合, 持仓股集合)。读取失败返回空集，不影响消息本身。

    自选取 Stock 全表（不再要求绑定 Agent，否则没绑 Agent 的自选股会既抓不到新闻也不打标记）；
    持仓通过 Position.stock_id 关联 Stock 取代码。
    """
    watch: set[str] = set()
    positions: set[str] = set()
    try:
        from src.platform.persistence.database import SessionLocal
        from src.platform.persistence.models import Position, Stock

        db = SessionLocal()
        try:
            watch = {
                str(s.symbol).strip()
                for s in db.query(Stock).all()
                if s.symbol
            }
            position_ids = {p.stock_id for p in db.query(Position.stock_id).all() if p.stock_id}
            if position_ids:
                positions = {
                    str(s.symbol).strip()
                    for s in db.query(Stock).filter(Stock.id.in_(position_ids)).all()
                    if s.symbol
                }
        finally:
            db.close()
    except Exception as e:
        logger.warning(f"[消息] 自选/持仓读取失败(关联标记将为空): {e}")
    return watch, positions


async def _collect_flash() -> list[dict]:
    """快讯池(已聚合去重)。"""
    try:
        from src.platform.marketdata.marketdata_client import get_market_data

        md = get_market_data()
        rows = await asyncio.to_thread(md.flash_news, limit=300)
        return [
            {
                "id": f"{x.source}:{x.external_id}",
                "source": x.source,
                "title": x.title or "",
                "content": x.content or "",
                "datetime": x.publish_time,
                "url": x.url or "",
                "importance": x.importance or 0,
                "symbols": list(getattr(x, "symbols", []) or []),
            }
            for x in rows
        ]
    except Exception as e:
        logger.warning(f"[消息] 快讯获取失败: {e}")
        return []


async def _collect_stock_news(symbols: list[str], *, hours: int = 24) -> list[dict]:
    """自选股的个股新闻(按 symbol)。symbols 为空则跳过。"""
    if not symbols:
        return []
    try:
        from src.platform.marketdata.collectors.news_collector import NewsCollector

        collector = NewsCollector.from_database()
        rows = await collector.fetch_all(symbols=symbols[:20], since_hours=hours)
        return [
            {
                "id": f"{r.source}:{r.external_id}",
                "source": r.source,
                "title": r.title or "",
                "content": r.content or "",
                "datetime": r.publish_time,
                "url": r.url or "",
                "importance": r.importance or 0,
                "symbols": list(r.symbols or []),
            }
            for r in rows
        ]
    except Exception as e:
        logger.warning(f"[消息] 个股新闻获取失败: {e}")
        return []


_RAW_CACHE = {"rows": None, "ts": 0.0, "updated_at": "", "error": "", "task": None}


def _cached_news() -> list[dict]:
    from datetime import datetime, timedelta, timezone
    from src.platform.persistence.database import SessionLocal
    from src.platform.persistence.models import NewsCache
    db = SessionLocal()
    try:
        rows = db.query(NewsCache).filter(NewsCache.publish_time >= datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=7)).order_by(NewsCache.publish_time.desc()).limit(2000).all()
        return [{"id": f"{r.source}:{r.external_id}", "source": r.source, "title": r.title,
                 "content": r.content or "", "datetime": r.publish_time, "url": "",
                 "importance": r.importance or 0, "symbols": r.symbols or []} for r in rows]
    finally:
        db.close()


def _save_cached_news(rows: list[dict]) -> None:
    from sqlalchemy.dialects.sqlite import insert
    from src.platform.persistence.database import SessionLocal
    from src.platform.persistence.models import NewsCache
    db = SessionLocal()
    try:
        for row in rows:
            dt = row.get("datetime")
            if dt is None:
                continue
            from datetime import timezone
            if dt.tzinfo:
                dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
            values = {"source": row["source"], "external_id": row["id"].removeprefix(row["source"] + ":"),
                      "title": row["title"], "content": row["content"], "publish_time": dt,
                      "importance": row["importance"], "symbols": row.get("symbols") or []}
            statement = insert(NewsCache).values(**values)
            db.execute(statement.on_conflict_do_update(index_elements=["source", "external_id"], set_=values))
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


async def _refresh_cached_news(tracked: list[str]) -> None:
    import time
    from datetime import datetime, timezone
    failures = []
    fresh_count = 0
    def ts(row):
        dt = row["datetime"]
        return dt.replace(tzinfo=timezone.utc).timestamp() if dt.tzinfo is None else dt.timestamp()
    try:
        tasks = [asyncio.wait_for(_collect_flash(), timeout=25),
                 asyncio.wait_for(_collect_stock_news(tracked, hours=168), timeout=25)]
        for completed in asyncio.as_completed(tasks):
            try:
                fresh = await completed
            except Exception as exc:
                failures.append(str(exc) or "新闻源刷新超时")
                continue
            if not fresh:
                continue
            merged = {r["id"]: r for r in (_RAW_CACHE["rows"] or [])}
            merged.update({r["id"]: r for r in fresh})
            _RAW_CACHE["rows"] = sorted(merged.values(), key=ts, reverse=True)[:2000]
            _RAW_CACHE["updated_at"] = datetime.now(timezone.utc).isoformat()
            fresh_count += len(fresh)
            # 一个源完成就立即可见，不等待较慢的另一个源。
            await asyncio.to_thread(_save_cached_news, fresh)
        _RAW_CACHE["error"] = "；".join(failures) or ("本次未获取到新消息，保留缓存" if not fresh_count else "")
    except Exception as exc:
        _RAW_CACHE["error"] = str(exc)[:160]
        logger.warning("[消息] 后台刷新失败: %s", exc)
    finally:
        _RAW_CACHE["ts"] = time.monotonic()


def _start_news_refresh(tracked: list[str], *, force: bool = False) -> None:
    import time
    task = _RAW_CACHE["task"]
    if task is not None and not task.done():
        return
    if not force and time.monotonic() - _RAW_CACHE["ts"] < 60:
        return
    _RAW_CACHE["task"] = asyncio.create_task(_refresh_cached_news(tracked))


def build_message_objects(
    raw_rows: list[dict],
    *,
    watch: set[str],
    positions: set[str],
    hours: int = 24,
    now=None,
) -> list[Message]:
    """把原始新闻行转换成带分类/雷达标签的 Message 列表。

    消息页（collect_messages）与重要消息雷达（news_radar）共用这一层，保证
    页面看到的标签与推送/触发 Agent 使用的判断完全一致。
    """
    from datetime import datetime, timedelta, timezone
    from zoneinfo import ZoneInfo
    from src.modules.market import news_radar

    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    cutoff = current.astimezone(timezone.utc) - timedelta(hours=max(1, hours))
    messages: list[Message] = []
    seen: set[str] = set()
    for raw in raw_rows or []:
        dt = raw.get("datetime")
        if dt is None:
            continue
        # publish_time 是 aware(UTC)；naive 的按 UTC 处理
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        if dt < cutoff:
            continue
        mid = raw.get("id") or ""
        if not mid or mid in seen:
            continue
        seen.add(mid)

        title = raw.get("title") or ""
        content = raw.get("content") or ""
        symbols = [str(s).strip() for s in (raw.get("symbols") or []) if s]
        hit_watch = bool(watch and any(s in watch for s in symbols))
        hit_position = bool(positions and any(s in positions for s in symbols))
        base_importance = raw.get("importance") or 0
        importance = compute_importance(title, base_importance)
        analysis = news_radar.analyze_message(
            title,
            content,
            source_importance=importance,
            symbols=symbols,
            in_watchlist=hit_watch,
            in_position=hit_position,
        )
        messages.append(
            Message(
                id=mid,
                source=raw.get("source") or "",
                title=title,
                content=content,
                time=dt.astimezone(ZoneInfo("Asia/Shanghai")).strftime("%m-%d %H:%M"),
                ts=dt.timestamp(),
                url=raw.get("url") or "",
                category=classify_category(title, content),
                importance=importance,
                symbols=symbols,
                in_watchlist=hit_watch,
                in_position=hit_position,
                event=analysis["event"],
                sectors=analysis["sectors"],
                valuable=analysis["valuable"],
                push_worthy=analysis["push_worthy"],
                digest=analysis["digest"],
                valuable_reason=analysis["valuable_reason"],
                radar_score=analysis["radar_score"],
            )
        )

    # 板块 → 关联股票池（只取自选/持仓，避免把全市场蹭热点标的都列出来）。
    sector_symbols: dict[str, list[str]] = {}
    for m in messages:
        if m.digest:
            continue
        for sector in m.sectors[:2]:
            for sym in m.symbols:
                if sym in watch or sym in positions:
                    bucket = sector_symbols.setdefault(sector, [])
                    if sym not in bucket:
                        bucket.append(sym)
    for m in messages:
        related: list[str] = []
        for sector in m.sectors[:2]:
            for sym in sector_symbols.get(sector, []):
                if sym not in related:
                    related.append(sym)
        for sym in m.symbols:
            if (sym in watch or sym in positions) and sym not in related:
                related.append(sym)
        m.related_symbols = related[:8]

    # 命中持仓(◆)最优先，其次自选(★)，再是重要线索、评分、重要性、时间
    messages.sort(
        key=lambda m: (
            not m.in_position,
            not m.in_watchlist,
            not m.valuable,
            -m.radar_score,
            -m.importance,
            -m.ts,
        )
    )
    return messages


async def collect_messages(
    *,
    hours: int = 24,
    category: str | None = None,
    source: str | None = None,
    watchlist_only: bool = False,
    position_only: bool = False,
    limit: int = 200,
    refresh: bool = False,
) -> dict:
    """收集并分类最近的消息。

    Args:
        hours: 时间窗(小时)。个股新闻按此窗口取;快讯本身是实时的,只做窗口过滤。
        category: 只要某个分类(如"政策监管");None 表示全部。
        source: 只要某个来源(如"jin10")。
        watchlist_only: 只保留命中自选股的消息。
    position_only: 只保留命中持仓股的消息。
        limit: 返回上限(按重要性+时间排序后截断)。
    """
    watch, positions = _load_tracked_symbols()
    tracked = watch | positions
    if _RAW_CACHE["rows"] is None:
        _RAW_CACHE["rows"] = await asyncio.to_thread(_cached_news)
    _start_news_refresh(sorted(tracked), force=refresh)
    flash, stock_news = list(_RAW_CACHE["rows"] or []), []

    messages = build_message_objects(
        flash + stock_news, watch=watch, positions=positions, hours=hours
    )

    # 分类统计在过滤前算,这样切到某个分类时还能看到全貌
    counts: dict[str, int] = {}
    for m in messages:
        counts[m.category] = counts.get(m.category, 0) + 1
    watch_count = sum(1 for m in messages if m.in_watchlist)
    position_count = sum(1 for m in messages if m.in_position)
    valuable_count = sum(1 for m in messages if m.valuable)
    source_counts: dict[str, int] = {}
    for m in messages:
        source_counts[m.source] = source_counts.get(m.source, 0) + 1

    if category:
        messages = [m for m in messages if m.category == category]
    if source:
        messages = [m for m in messages if m.source == source]
    if watchlist_only:
        messages = [m for m in messages if m.in_watchlist]
    if position_only:
        messages = [m for m in messages if m.in_position]

    total = len(messages)
    messages = messages[: max(1, limit)]

    return {
        "refreshing": bool(_RAW_CACHE["task"] and not _RAW_CACHE["task"].done()),
        "updated_at": _RAW_CACHE["updated_at"],
        "refresh_error": _RAW_CACHE["error"],
        "total": total,
        "returned": len(messages),
        "hours": hours,
        "watchlist_size": len(watch),
        "watchlist_hits": watch_count,
        "position_size": len(positions),
        "position_hits": position_count,
        "valuable_count": valuable_count,
        "category_counts": counts,
        "source_counts": source_counts,
        "items": [
            {
                "id": m.id,
                "source": m.source,
                "title": m.title,
                "content": m.content[:200],
                "time": m.time,
                "url": m.url,
                "category": m.category,
                "importance": m.importance,
                "symbols": m.symbols,
                "in_watchlist": m.in_watchlist,
                "in_position": m.in_position,
                "event": m.event,
                "sectors": m.sectors,
                "valuable": m.valuable,
                "push_worthy": m.push_worthy,
                "valuable_reason": m.valuable_reason,
                "radar_score": m.radar_score,
                "related_symbols": m.related_symbols,
            }
            for m in messages
        ],
    }


# ---------------------------------------------------------------------------
# AI 建议
# ---------------------------------------------------------------------------

def _brief_prompt_path():
    from pathlib import Path

    return Path(__file__).parent.parent.parent.parent / "prompts" / "message_brief.txt"


def _symbol_names(symbols: set[str]) -> dict[str, str]:
    """代码 → 名称。汇总里要写公司名，模型自己编名字比漏写更糟。"""
    if not symbols:
        return {}
    try:
        from src.platform.persistence.database import SessionLocal
        from src.platform.persistence.models import Stock

        db = SessionLocal()
        try:
            rows = (
                db.query(Stock.symbol, Stock.name)
                .filter(Stock.symbol.in_(list(symbols)))
                .all()
            )
        finally:
            db.close()
        return {str(sym): (name or "") for sym, name in rows}
    except Exception:  # noqa: BLE001 — 名称缺失只影响提示,不阻断汇总
        return {}


def _build_brief_payload(messages: list[dict], category_counts: dict) -> str:
    """把消息喂给 AI 的紧凑文本。按分类分组，每组最多 8 条，带来源便于引用。"""
    from collections import defaultdict

    tracked = {
        str(s)
        for m in messages
        if m.get("in_position") or m.get("in_watchlist")
        for s in (m.get("symbols") or [])
    }
    names = _symbol_names(tracked)

    grouped: dict[str, list[dict]] = defaultdict(list)
    for m in messages:
        grouped[m["category"]].append(m)

    lines = [
        "分类统计: " + "、".join(f"{k}{v}条" for k, v in sorted(category_counts.items())),
        "",
    ]
    for cat, items in grouped.items():
        lines.append(f"## {cat}")
        for m in items[:8]:
            marks = ("◆" if m.get("in_position") else "") + ("★" if m.get("in_watchlist") else "")
            hint = ""
            if marks:
                # 把命中的标的写清楚,模型才有名字可写,不会只输出符号
                labels = []
                for sym in (m.get("symbols") or []):
                    sym = str(sym)
                    if sym not in tracked:
                        continue
                    nm = names.get(sym) or ""
                    labels.append(f"{nm}({sym})" if nm else sym)
                    if len(labels) >= 3:
                        break
                if labels:
                    hint = f"〔标的: {'、'.join(labels)}〕"
            extras: list[str] = []
            if m.get("valuable"):
                extras.append("重要线索")
            if m.get("sectors"):
                extras.append("板块:" + "/".join(m["sectors"][:4]))
            if m.get("valuable_reason"):
                extras.append("理由:" + m["valuable_reason"][:80])
            content = str(m.get("content") or "").replace("\n", " ").strip()
            if content and content not in str(m.get("title") or ""):
                extras.append("正文:" + content[:80])
            extra = (" ｜ " + "；".join(extras)) if extras else ""
            lines.append(f"- [{m['time']}][{m['source']}]{marks}{hint} {m['title']}{extra}")
        lines.append("")
    return "\n".join(lines)


async def write_ai_brief(messages: list[dict], category_counts: dict) -> str:
    """对分类后的消息做一次 AI 汇总。失败返回空串(fail-soft)。"""
    if not messages:
        return ""
    try:
        from src.platform.ai.ai_failover import get_configured_failover_client
        from src.platform.persistence.database import SessionLocal

        system_prompt = _brief_prompt_path().read_text(encoding="utf-8")
    except Exception as e:
        logger.warning(f"[消息] AI 建议依赖/prompt 不可用,跳过: {e}")
        return ""

    db = SessionLocal()
    try:
        client = get_configured_failover_client(db)
        raw = await client.chat(
            system_prompt, _build_brief_payload(messages, category_counts), temperature=0.3
        )
        text = (raw or "").strip()[:1200]
        # 模型偶尔把 ◆/★ 当占位符直接写进正文("与◆★相关的…"),这里清掉残留符号
        text = text.replace("◆★", "").replace("★◆", "").replace("◆", "").replace("★", "")
        return text
    except Exception as e:
        logger.warning(f"[消息] AI 建议失败(留空继续): {e}")
        return ""
    finally:
        db.close()
