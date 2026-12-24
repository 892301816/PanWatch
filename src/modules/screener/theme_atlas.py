"""题材版图：同花顺官方 API 的题材目录 + 涨停池 + 连板天梯 + 热榜。

数据全部来自同花顺金融数据官方 API（fuyao.aicubes.cn），不做题材评分：

- 题材目录：``/api/a-share-index/catalog/ths-index-list``（``tag=cn_concept``）
- 个股所属题材：``/api/a-share-index/constituents/ths-index-list-by-stock``
- 涨停池：``/api/a-share/special-data/limit-up-pool``
- 连板天梯：``/api/a-share/special-data/limit-up-ladder``
- 热榜：``/api/a-share/special-data/hot-stock-list``（24h 日榜）

龙头口径（只按接口字段筛选，不计算分数）：

- 连板龙头：当日连板天梯里该题材最高板位的涨停股，并列全部保留。
- 人气龙头：该题材今日涨停股中，24h 热榜排名最高的一只。

已剔除 ST / 未开板新股，以及融资融券、陆股通、指数成份等交易属性类概念。
每只龙头附上其所属全部概念题材（``stock_themes``），并按官方涨停原因文本
直接匹配所属题材名称/常见同义说法，标出最相关的一个题材（仅供展示，不是官方标签）。
"""

from __future__ import annotations

import logging
import re
import threading
import time
from datetime import datetime
from zoneinfo import ZoneInfo

from src.modules.screener import snapshot

logger = logging.getLogger(__name__)

_TZ = ZoneInfo("Asia/Shanghai")
_TTL_TRADING_S = 180.0
_TTL_CLOSED_S = 600.0
_CATALOG_TTL_S = 12 * 3600.0
_MEMBERSHIP_BATCH = 100
_POOL_PAGE_SIZE = 200
_POOL_MAX_PAGES = 20
_HOT_LIMIT = 100

_CACHE: dict = {"ts": 0.0, "data": None}
_CATALOG_CACHE: dict = {"ts": 0.0, "items": None}
_LOCK = threading.Lock()

# 不是题材的「交易属性 / 指数成份 / 业绩预告」类概念：同花顺概念目录里数量不少，
# 如果不过滤，「融资融券」「深股通」「沪深300」这类会占据题材版图头部。
_NOISE_CONCEPT_KEYWORDS = (
    "融资融券",
    "深股通",
    "沪股通",
    "陆股通",
    "MSCI",
    "富时罗素",
    "标普",
    "道琼斯",
    "机构重仓",
    "基金重仓",
    "QFII",
    "社保重仓",
    "券商重仓",
    "信托重仓",
    "预盈预增",
    "预亏预减",
    "业绩预增",
    "业绩预减",
    "高送转",
    "送转预期",
    "摘帽",
    "ST股",
    "ST板块",
    "次新股",
    "新股与次新股",
    "注册制次新股",
    "创业板综",
    "深证成指",
    "上证180",
    "上证50",
    "沪深300",
    "中证500",
    "中证1000",
    "央视50",
    "上证380",
    "深证100",
    "富时A50",
    "AH股",
    "B股",
    "GDR",
    "转债标的",
)

# 涨停原因里的常见说法 → 所属题材名称片段。
# 仅用于在「所属题材」里标出最相关的一个，不参与选龙头，也不是评分。
_THEME_REASON_ALIASES: dict[str, tuple[str, ...]] = {
    "国企改革": ("央企", "国企", "国资", "国有控股", "国有企业", "国资控股"),
    "股权转让": ("拟收购", "收购", "注资", "重组", "股权转让"),
    "并购重组": ("拟收购", "收购", "注资", "重组", "股权转让"),
    "量子科技": ("量子",),
    "网络安全": ("AI安全", "信息安全"),
    "数据安全": ("信息安全",),
    "AI应用": ("大模型", "AIGC"),
    "AI智能体": ("智能体",),
    "多模态AI": ("多模态",),
    "智能医疗": ("AI医疗", "医疗"),
    "无人驾驶": ("智能驾驶", "自动驾驶"),
    "智能座舱": ("智能驾驶",),
    "低空经济": ("低空经济", "eVTOL", "飞行汽车", "通用航空"),
    "飞行汽车": ("飞行汽车", "eVTOL"),
    "机器人概念": ("机器人", "关节模组", "减速器", "减速机"),
    "人形机器人": ("人形机器人",),
    "减速器": ("减速器", "减速机"),
    "新能源汽车": ("新能源汽车", "新能源"),
    "军工": ("航展",),
    "智慧灯杆": ("照明",),
    "海峡两岸": ("两岸", "台资", "台企"),
    "啤酒概念": ("啤酒", "饮料"),
    "MiniLED": ("LED",),
    "CRO概念": ("CRO",),
    "预制菜": ("水产", "预制菜"),
}

_THEME_SUFFIX_RE = re.compile(r"(?:概念|板块|产业|指数|主题|行业)$")
_THEME_PAREN_RE = re.compile(r"[（(]([^)）]+)[)）]")
_THEME_SPLIT_RE = re.compile(r"[\s/、,，+＋]+")


class ThemeAtlasError(Exception):
    """题材版图取数失败。"""


def _is_noise_concept(name: str) -> bool:
    return any(keyword in name for keyword in _NOISE_CONCEPT_KEYWORDS)


def _normalize_day(value: object) -> str | None:
    """把接口里的交易日统一成 YYYY-MM-DD；无法识别时返回 None。"""
    text = str(value or "").strip()
    digits = text.replace("-", "")
    if len(digits) != 8 or not digits.isdigit():
        return None
    return f"{digits[:4]}-{digits[4:6]}-{digits[6:]}"


def _to_date_ms(day: str) -> int:
    """交易日（Asia/Shanghai）零点毫秒时间戳。"""
    normalized = _normalize_day(day)
    if not normalized:
        raise ThemeAtlasError(f"无效交易日: {day}")
    dt = datetime.strptime(normalized, "%Y-%m-%d").replace(tzinfo=_TZ)
    return int(dt.timestamp() * 1000)


def _num(value: object) -> float | None:
    if value is None or value == "" or value == "-":
        return None
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out if out == out else None


def _int(value: object) -> int | None:
    if value is None or value == "":
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _clean_code(value: object) -> str:
    return str(value or "").strip().upper()


def _theme_reason_keys(name: str) -> list[str]:
    """题材名可用于匹配涨停原因的写法（题材名/去后缀/括号内容/常见同义说法）。"""
    raw = str(name or "").strip().lower()
    if not raw:
        return []
    keys: list[str] = []

    def add(value: str) -> None:
        key = value.strip().lower()
        if len(key) < 2 or key in keys:
            return
        # AI 这类两个字母的通用词太宽泛，不参与匹配。
        if key.isascii() and key.isalpha() and len(key) <= 2:
            return
        keys.append(key)

    for inside in _THEME_PAREN_RE.findall(raw):
        add(inside)
    main = _THEME_PAREN_RE.sub(" ", raw).strip()
    for token in _THEME_SPLIT_RE.split(main):
        token = token.strip()
        if not token:
            continue
        add(token)
        add(_THEME_SUFFIX_RE.sub("", token))
    for needle, aliases in _THEME_REASON_ALIASES.items():
        if needle.lower() in raw:
            for alias in aliases:
                add(alias)
    return keys


def _theme_reason_hit(name: str, reason_lower: str) -> tuple[int, int, str] | None:
    """返回该题材在涨停原因中命中的 (长度, 位置, 关键词)；越长、越靠前越优先。"""
    if not reason_lower:
        return None
    best: tuple[int, int, str] | None = None
    for key in _theme_reason_keys(name):
        pos = reason_lower.find(key)
        if pos < 0:
            continue
        if best is None or (len(key), -pos) > (best[0], -best[1]):
            best = (len(key), pos, key)
    return best


def _leader_theme_entries(
    code: str,
    reason: str | None,
    memberships: dict[str, list[str]],
    catalog_map: dict[str, str],
) -> list[dict]:
    """一只龙头所属的全部题材；并标出与涨停原因最相关的一个（至多一个）。"""
    concept_codes = sorted(
        {
            concept
            for concept in (memberships.get(code) or [])
            if concept in catalog_map
            and not _is_noise_concept(catalog_map[concept])
        }
    )
    original_reason = str(reason or "").strip()
    reason_lower = original_reason.lower()
    entries: list[dict] = []
    best: tuple[tuple[int, int, str], str, str] | None = None
    for concept_code in concept_codes:
        name = catalog_map[concept_code]
        hit = _theme_reason_hit(name, reason_lower)
        entries.append(
            {
                "code": concept_code,
                "name": name,
                "most_relevant": False,
                "reason_hit": None,
            }
        )
        if hit is None:
            continue
        length, pos, _key = hit
        hit_text = original_reason[pos : pos + length]
        rank = (-length, pos, name)
        if best is None or rank < best[0]:
            best = (rank, concept_code, hit_text)
    if best is not None:
        _, best_code, hit_text = best
        for entry in entries:
            if entry["code"] == best_code:
                entry["most_relevant"] = True
                entry["reason_hit"] = hit_text or None
                break
    elif len(entries) == 1:
        # 没有可匹配的涨停原因时，只有一个所属题材的股票自然就是该题材。
        entries[0]["most_relevant"] = True
    entries.sort(key=lambda entry: (not entry["most_relevant"], entry["name"]))
    return entries


def _latest_ladder_day(ladder: dict) -> str | None:
    days: list[str] = []
    for item in ladder.get("item") or []:
        if isinstance(item, dict):
            day = _normalize_day(item.get("date"))
            if day:
                days.append(day)
    if not days:
        window = ladder.get("window") or {}
        for raw in window.get("date_list") or []:
            day = _normalize_day(raw)
            if day:
                days.append(day)
    return max(days) if days else None


def _today_ladder_boards(ladder: dict, trade_date: str) -> dict[str, int]:
    """当日连板天梯：{个股代码: 连板数}。只收 2 板及以上。"""
    target = _normalize_day(trade_date)
    boards_map: dict[str, int] = {}
    for item in ladder.get("item") or []:
        if not isinstance(item, dict) or _normalize_day(item.get("date")) != target:
            continue
        for board_items in (item.get("boards") or {}).values():
            if not isinstance(board_items, list):
                continue
            for stock in board_items:
                if not isinstance(stock, dict):
                    continue
                code = _clean_code(stock.get("thscode"))
                board_num = _int(stock.get("board_num"))
                if code and board_num and board_num >= 2:
                    boards_map[code] = max(board_num, boards_map.get(code, 0))
        break
    return boards_map


def _leader_base(stock: dict, board_num: int | None) -> dict:
    return {
        "thscode": stock["thscode"],
        "ticker": stock["ticker"],
        "name": stock["name"],
        "continue_day_cnt": stock["continue_day_cnt"],
        "continue_day_text": stock["continue_day_text"],
        "board_num": board_num if board_num and board_num >= 2 else None,
        "limit_up_time": stock["limit_up_time"],
        "seal_money": stock["seal_money"],
        "price_change_ratio_pct": stock["price_change_ratio_pct"],
        "limit_up_reason": stock["limit_up_reason"],
    }


def _leader_from_hot(stock: dict, board_num: int | None, hot: dict) -> dict:
    leader = _leader_base(stock, board_num)
    leader.update(
        {
            "hot_rank": hot["rank"],
            "heat": hot["heat"],
            "rank_change": hot["rank_change"],
            "rank_trend": hot["rank_trend"],
        }
    )
    return leader


def build_theme_atlas(
    catalog: list[dict],
    pool_items: list[dict],
    ladder_boards: dict[str, int],
    hot_items: list[dict],
    memberships: dict[str, list[str]],
    trade_date: str,
) -> dict:
    """纯函数：用官方接口原始数据组装题材版图（不做额外打分）。"""
    catalog_map: dict[str, str] = {}
    for row in catalog or []:
        if not isinstance(row, dict):
            continue
        code = _clean_code(row.get("thscode"))
        name = str(row.get("name") or "").strip()
        if code and name and not _is_noise_concept(name):
            catalog_map[code] = name

    eligible: dict[str, dict] = {}
    for row in pool_items or []:
        if not isinstance(row, dict):
            continue
        code = _clean_code(row.get("thscode"))
        ticker = str(row.get("ticker") or "").strip()
        name = str(row.get("name") or "").strip()
        if not code or not ticker or not name:
            continue
        if row.get("is_st") or row.get("is_new"):
            continue
        continue_day_cnt = _int(row.get("continue_day_cnt")) or 1
        if continue_day_cnt < 1:
            continue_day_cnt = 1
        eligible[code] = {
            "thscode": code,
            "ticker": ticker,
            "name": name,
            "continue_day_cnt": continue_day_cnt,
            "continue_day_text": str(row.get("continue_day_text") or "").strip()
            or (f"{continue_day_cnt}连板" if continue_day_cnt >= 2 else "首板"),
            "limit_up_time": str(row.get("limit_up_time") or "").strip() or None,
            "seal_money": _num(row.get("seal_money")),
            "price_change_ratio_pct": _num(row.get("price_change_ratio_pct")),
            "limit_up_reason": (
                str(row.get("limit_up_reason")).strip()
                if row.get("limit_up_reason") not in (None, "")
                else None
            ),
        }

    hot_by_code: dict[str, dict] = {}
    for row in hot_items or []:
        if not isinstance(row, dict):
            continue
        code = _clean_code(row.get("thscode"))
        if code not in eligible:
            # 只把「今日涨停池内」的个股作为题材人气龙头候选，避免把大跌热股当龙头。
            continue
        rank = _int(row.get("rank"))
        if not code or rank is None:
            continue
        hot = {
            "rank": rank,
            "heat": str(row.get("heat")) if row.get("heat") is not None else None,
            "rank_change": _int(row.get("rank_change")),
            "rank_trend": str(row.get("rank_trend") or "flat"),
        }
        previous = hot_by_code.get(code)
        if previous is None or rank < previous["rank"]:
            hot_by_code[code] = hot

    themes: dict[str, dict] = {}
    for code in sorted(eligible):
        stock = eligible[code]
        board_num = ladder_boards.get(code)
        concept_codes = memberships.get(code) or []
        if not concept_codes:
            continue
        themes_seen_for_stock: set[str] = set()
        for concept_code in concept_codes:
            concept_code = _clean_code(concept_code)
            if concept_code in themes_seen_for_stock or concept_code not in catalog_map:
                continue
            themes_seen_for_stock.add(concept_code)
            entry = themes.setdefault(
                concept_code,
                {"hot": None, "hot_code": None, "stocks": [], "ladder": []},
            )
            entry["stocks"].append(stock)
            if board_num and board_num >= 2:
                entry["ladder"].append((board_num, stock))
            hot = hot_by_code.get(code)
            if hot is not None and (
                entry["hot"] is None or hot["rank"] < entry["hot"]["rank"]
            ):
                entry["hot"] = hot
                entry["hot_code"] = code

    built: list[tuple[tuple, dict]] = []
    for concept_code, entry in themes.items():
        max_board = max((board for board, _ in entry["ladder"]), default=0)
        streak_leaders: list[dict] = []
        if max_board >= 2:
            winners = [
                (stock, board)
                for board, stock in entry["ladder"]
                if board == max_board
            ]
            winners.sort(
                key=lambda pair: (
                    str(pair[0].get("limit_up_time") or "99:99"),
                    pair[0]["ticker"],
                )
            )
            streak_leaders = [
                _leader_base(stock, board) for stock, board in winners
            ]
        hot_stock = entry["hot"]
        hot_leader = None
        hot_code = entry.get("hot_code")
        if hot_stock is not None and hot_code:
            hot_leader = _leader_from_hot(
                eligible[hot_code], ladder_boards.get(hot_code), hot_stock
            )
        if hot_leader is None and not streak_leaders:
            continue
        item = {
            "code": concept_code,
            "name": catalog_map[concept_code],
            "max_board": max_board,
            "hot_leader": hot_leader,
            "streak_leaders": streak_leaders,
        }
        hot_rank = hot_leader["hot_rank"] if hot_leader else None
        sort_key = (
            -max_board,
            hot_rank is None,
            hot_rank if hot_rank is not None else 10**9,
            -len(entry["stocks"]),
            item["name"],
        )
        built.append((sort_key, item))

    built.sort(key=lambda pair: pair[0])
    items = [item for _, item in built]
    stock_themes: dict[str, list[dict]] = {}
    for item in items:
        leaders = list(item["streak_leaders"])
        if item["hot_leader"] is not None:
            leaders.append(item["hot_leader"])
        for leader in leaders:
            code = leader["thscode"]
            if code in stock_themes:
                continue
            stock_themes[code] = _leader_theme_entries(
                code,
                (eligible.get(code) or {}).get("limit_up_reason"),
                memberships,
                catalog_map,
            )
    stats = {
        "themes": len(items),
        "streak_themes": sum(1 for item in items if item["streak_leaders"]),
        "hot_themes": sum(1 for item in items if item["hot_leader"]),
        "catalog_concepts": len(catalog_map),
        "limit_up_stocks": len(eligible),
        "hot_stocks": len(hot_items or []),
        "ladder_stocks": len(ladder_boards or {}),
    }
    return {
        "trade_date": _normalize_day(trade_date) or str(trade_date),
        "hot_period": "day",
        "stats": stats,
        "stock_themes": {code: stock_themes[code] for code in sorted(stock_themes)},
        "items": items,
    }


def _load_catalog(client) -> list[dict]:
    now = time.monotonic()
    cached = _CATALOG_CACHE.get("items")
    if cached is not None and now - float(_CATALOG_CACHE.get("ts") or 0.0) < _CATALOG_TTL_S:
        return cached
    items = client.ths_index_list("cn_concept")
    if not items:
        raise ThemeAtlasError("同花顺概念目录为空")
    _CATALOG_CACHE["items"] = items
    _CATALOG_CACHE["ts"] = now
    return items


def _fetch_theme_atlas() -> dict:
    from src.platform.dataset.qfq import _fuyao_key
    from src.platform.dataset.providers.fuyao import FuyaoClient

    key = _fuyao_key()
    if not key:
        raise ThemeAtlasError("未配置同花顺官方 API Key（环境变量 FUYAO_API_KEY 或数据源配置）")
    client = FuyaoClient(key, timeout=25.0)
    try:
        ladder = client.limit_up_ladder()
        trade_date = _latest_ladder_day(ladder)
        if not trade_date:
            raise ThemeAtlasError("连板天梯未返回交易日")
        date_ms = _to_date_ms(trade_date)
        pool_items: list[dict] = []
        page = 1
        while page <= _POOL_MAX_PAGES:
            data = client.limit_up_pool(date_ms, page=page, size=_POOL_PAGE_SIZE)
            rows = data.get("item") or []
            pool_items.extend(rows)
            pages = _int((data.get("pagination") or {}).get("pages")) or 1
            if not rows or page >= pages:
                break
            page += 1
        hot_items = client.hot_stock_list(period="day", limit=_HOT_LIMIT)
        catalog = _load_catalog(client)
        ladder_boards = _today_ladder_boards(ladder, trade_date)
        eligible_codes = sorted(
            {
                _clean_code(row.get("thscode"))
                for row in pool_items
                if isinstance(row, dict)
                and not row.get("is_st")
                and not row.get("is_new")
                and _clean_code(row.get("thscode"))
            }
        )
        memberships: dict[str, list[str]] = {}
        for start in range(0, len(eligible_codes), _MEMBERSHIP_BATCH):
            batch = eligible_codes[start : start + _MEMBERSHIP_BATCH]
            for group in client.ths_index_list_by_stock(batch, index_type="cn_concept"):
                if not isinstance(group, dict):
                    continue
                code = _clean_code(group.get("thscode"))
                codes = [
                    _clean_code(entry.get("thscode"))
                    for entry in (group.get("index_list") or [])
                    if isinstance(entry, dict)
                    and str(entry.get("type") or "cn_concept") == "cn_concept"
                    and _clean_code(entry.get("thscode"))
                ]
                if code:
                    memberships[code] = codes
        data = build_theme_atlas(
            catalog, pool_items, ladder_boards, hot_items, memberships, trade_date
        )
        data["generated_at"] = datetime.now(_TZ).isoformat(timespec="seconds")
        return data
    finally:
        client.close()


def _ttl_s() -> float:
    try:
        trading = snapshot.is_trading_session()
    except Exception:  # noqa: BLE001
        trading = False
    return _TTL_TRADING_S if trading else _TTL_CLOSED_S


def get_theme_atlas(refresh: bool = False) -> dict:
    """读取题材版图（带短时缓存；刷新失败有旧数据时回退旧数据）。"""
    now = time.monotonic()
    with _LOCK:
        cached = _CACHE.get("data")
        if (
            not refresh
            and cached is not None
            and now - float(_CACHE.get("ts") or 0.0) < _ttl_s()
        ):
            return cached
        try:
            data = _fetch_theme_atlas()
        except Exception as exc:  # noqa: BLE001
            if cached is not None:
                stale = dict(cached)
                stale["warning"] = f"刷新失败，展示上次缓存：{exc}"
                stale["stale"] = True
                logger.warning("[题材版图] 刷新失败，使用缓存: %s", exc)
                return stale
            if isinstance(exc, ThemeAtlasError):
                raise
            raise ThemeAtlasError(str(exc)) from exc
        _CACHE["data"] = data
        _CACHE["ts"] = now
        return data


def clear_cache() -> None:
    """测试/手工排障用：清空内存缓存。"""
    global _CACHE, _CATALOG_CACHE
    with _LOCK:
        _CACHE = {"ts": 0.0, "data": None}
        _CATALOG_CACHE = {"ts": 0.0, "items": None}
