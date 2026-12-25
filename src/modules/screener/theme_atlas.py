"""题材版图：同花顺官方 API 的概念/行业目录 + 行情 + 涨停池 + 连板天梯 + 热榜。

数据全部来自同花顺金融数据官方 API（fuyao.aicubes.cn），不做题材评分：

- 题材目录：``/api/a-share-index/catalog/ths-index-list``（概念 ``cn_concept`` 与行业 ``industry``）
- 个股所属题材：``/api/a-share-index/constituents/ths-index-list-by-stock``
- 涨停池：``/api/a-share/special-data/limit-up-pool``
- 连板天梯：``/api/a-share/special-data/limit-up-ladder``
- 热榜：``/api/a-share/special-data/hot-stock-list``（24h 日榜）
- 全市场竞争快照与近 10 日行情 dump、A 股代码表：用于计算 5 日涨幅和补全未涨停个股名称

龙头口径（只按接口字段筛选，不计算分数）：

- 连板龙头：当日连板天梯里该题材最高板位的涨停股，并列全部保留。
- 领涨龙头：该题材成分股中近 5 个交易日涨幅排名前 3（需要有效 5 日行情）。
- 人气龙头：该题材成分股中 24h 热榜排名前 3（不再限定为当日涨停股）。

已剔除 ST / 未开板新股，以及融资融券、陆股通、指数成份等交易属性类概念。
概念与行业（881xxx）同时展示；行业按个股的同花顺一级行业归属关联。同花顺
App 内“领涨龙头N / 人气龙头N”没有在官方 Fuyao API 中直接返回，这里按公开
行情（5 日涨幅）与官方 24h 热榜排名透明计算，并在页面注明口径。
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
_SNAPSHOT_LIMIT = 6000
_RISING_CANDIDATE_LIMIT = 600
_STOCK_NAMES_TTL_S = 12 * 3600.0
_MEMBERSHIP_TTL_S = 6 * 3600.0

_CACHE: dict = {"ts": 0.0, "data": None}
_CATALOG_CACHE: dict[str, dict] = {
    "cn_concept": {"ts": 0.0, "items": None},
    "industry": {"ts": 0.0, "items": None},
}
_STOCK_NAMES_CACHE: dict = {"ts": 0.0, "items": None}
_MEMBERSHIP_CACHE: dict = {"ts": 0.0, "concept": {}, "industry": {}}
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
    industry_memberships: dict[str, list[str]] | None = None,
    industry_catalog_map: dict[str, str] | None = None,
) -> list[dict]:
    """一只龙头所属的全部概念/行业题材；并标出与涨停原因最相关的一个（至多一个）。"""
    concepts = {
        concept
        for concept in (memberships.get(code) or [])
        if concept in catalog_map and not _is_noise_concept(catalog_map[concept])
    }
    industries = {
        industry
        for industry in ((industry_memberships or {}).get(code) or [])
        if industry in (industry_catalog_map or {})
        and not _is_noise_concept((industry_catalog_map or {})[industry])
    }
    all_codes = [(item, "concept") for item in concepts] + [
        (item, "industry") for item in industries
    ]
    all_codes.sort(key=lambda pair: (pair[1] != "concept", pair[0]))
    original_reason = str(reason or "").strip()
    reason_lower = original_reason.lower()
    entries: list[dict] = []
    best: tuple[tuple[int, int, str], str, str] | None = None
    for concept_code, kind in all_codes:
        name = catalog_map[concept_code] if kind == "concept" else (industry_catalog_map or {})[concept_code]
        hit = _theme_reason_hit(name, reason_lower)
        entries.append(
            {
                "code": concept_code,
                "name": name,
                "kind": kind,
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


def _is_st_name(name: str) -> bool:
    upper = str(name or "").upper()
    return "ST" in upper or upper.startswith("退")


def _leader_base(
    stock: dict,
    board_num: int | None,
    *,
    is_limit_up: bool = True,
    change_5d_pct: float | None = None,
) -> dict:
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
        "is_limit_up": bool(is_limit_up),
        "change_5d_pct": round(change_5d_pct, 2) if change_5d_pct is not None else None,
    }


def build_theme_atlas(
    catalog: list[dict],
    pool_items: list[dict],
    ladder_boards: dict[str, int],
    hot_items: list[dict],
    memberships: dict[str, list[str]],
    trade_date: str,
    *,
    industry_catalog: list[dict] | None = None,
    industry_memberships: dict[str, list[str]] | None = None,
    stock_metrics: dict[str, dict] | None = None,
    stock_names: dict[str, dict] | None = None,
) -> dict:
    """纯函数：用官方接口原始数据组装题材版图（连板/5日领涨/热榜人气，不做额外打分）。"""
    catalog_map: dict[str, str] = {}
    for row in catalog or []:
        if not isinstance(row, dict):
            continue
        code = _clean_code(row.get("thscode"))
        name = str(row.get("name") or "").strip()
        if code and name and not _is_noise_concept(name):
            catalog_map[code] = name

    industry_map: dict[str, str] = {}
    for row in industry_catalog or []:
        if not isinstance(row, dict):
            continue
        code = _clean_code(row.get("thscode"))
        name = str(row.get("name") or "").strip()
        if code and name:
            industry_map[code] = name

    raw_pool: dict[str, dict] = {}
    for row in pool_items or []:
        if not isinstance(row, dict):
            continue
        code = _clean_code(row.get("thscode"))
        if code:
            raw_pool[code] = row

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
        rank = _int(row.get("rank"))
        if not code or rank is None:
            continue
        hot = {
            "rank": rank,
            "heat": str(row.get("heat")) if row.get("heat") is not None else None,
            "rank_change": _int(row.get("rank_change")),
            "rank_trend": str(row.get("rank_trend") or "flat"),
            "ticker": str(row.get("ticker") or "").strip(),
            "name": str(row.get("name") or "").strip(),
        }
        previous = hot_by_code.get(code)
        if previous is None or rank < previous["rank"]:
            hot_by_code[code] = hot

    metric_map: dict[str, dict] = {}
    for key, value in (stock_metrics or {}).items():
        code = _clean_code(key)
        if code and isinstance(value, dict):
            metric_map[code] = value

    name_map: dict[str, dict] = {}
    for key, value in (stock_names or {}).items():
        code = _clean_code(key)
        if code and isinstance(value, dict):
            name_map[code] = value

    profiles: dict[str, dict | None] = {}

    def base_profile(code: str) -> dict | None:
        if code in profiles:
            return profiles[code]
        stock = eligible.get(code)
        metric = metric_map.get(code) or {}
        five_day = _num(metric.get("five_day_pct", metric.get("change_5d_pct")))
        day_pct = _num(metric.get("change_pct", metric.get("price_change_ratio_pct")))
        if stock is not None:
            profile = _leader_base(
                stock,
                ladder_boards.get(code),
                is_limit_up=True,
                change_5d_pct=five_day,
            )
            if profile["price_change_ratio_pct"] is None and day_pct is not None:
                profile["price_change_ratio_pct"] = round(day_pct, 4)
            profiles[code] = profile
            return profile
        raw = raw_pool.get(code)
        if raw is not None and (raw.get("is_st") or raw.get("is_new")):
            profiles[code] = None
            return None
        meta = name_map.get(code) or {}
        hot = hot_by_code.get(code) or {}
        ticker = str(
            meta.get("ticker") or hot.get("ticker") or (code.split(".")[0] if code else "")
        ).strip()
        name = str(meta.get("name") or hot.get("name") or "").strip()
        if not code or not ticker or not name or _is_st_name(name):
            profiles[code] = None
            return None
        profile = {
            "thscode": code,
            "ticker": ticker,
            "name": name,
            "continue_day_cnt": 0,
            "continue_day_text": "未涨停",
            "board_num": None,
            "limit_up_time": None,
            "seal_money": None,
            "price_change_ratio_pct": round(day_pct, 4) if day_pct is not None else None,
            "limit_up_reason": None,
            "is_limit_up": False,
            "change_5d_pct": round(five_day, 2) if five_day is not None else None,
        }
        profiles[code] = profile
        return profile

    theme_codes: dict[str, list[str]] = {}
    candidate_codes = (
        set(memberships)
        | set((industry_memberships or {}).keys())
        | set(hot_by_code)
        | set(eligible)
    )
    for code in sorted(candidate_codes):
        if base_profile(code) is None:
            continue
        seen_themes: set[str] = set()
        for concept_code in memberships.get(code) or []:
            concept_code = _clean_code(concept_code)
            if (
                not concept_code
                or concept_code in seen_themes
                or concept_code not in catalog_map
            ):
                continue
            seen_themes.add(concept_code)
            theme_codes.setdefault(concept_code, []).append(code)
        for industry_code in (industry_memberships or {}).get(code) or []:
            industry_code = _clean_code(industry_code)
            if (
                not industry_code
                or industry_code in seen_themes
                or industry_code not in industry_map
            ):
                continue
            seen_themes.add(industry_code)
            theme_codes.setdefault(industry_code, []).append(code)

    built: list[tuple[tuple, dict]] = []
    for theme_code, codes in theme_codes.items():
        if theme_code in catalog_map:
            theme_name, theme_kind = catalog_map[theme_code], "concept"
        elif theme_code in industry_map:
            theme_name, theme_kind = industry_map[theme_code], "industry"
        else:
            continue
        ladder_members = [
            (int(ladder_boards.get(code) or 0), eligible[code])
            for code in codes
            if code in eligible and int(ladder_boards.get(code) or 0) >= 2
        ]
        max_board = max((board for board, _ in ladder_members), default=0)
        streak_leaders: list[dict] = []
        if max_board >= 2:
            winners = [
                (stock, board)
                for board, stock in ladder_members
                if board == max_board
            ]
            winners.sort(
                key=lambda pair: (
                    str(pair[0].get("limit_up_time") or "99:99"),
                    pair[0]["ticker"],
                )
            )
            streak_leaders = []
            for stock, board in winners:
                profile = dict(base_profile(stock["thscode"]) or {})
                profile["board_num"] = board
                profile["continue_day_cnt"] = stock["continue_day_cnt"]
                profile["continue_day_text"] = stock["continue_day_text"]
                profile["limit_up_time"] = stock["limit_up_time"]
                profile["seal_money"] = stock["seal_money"]
                profile["is_limit_up"] = True
                streak_leaders.append(profile)

        hot_candidates = sorted(
            (
                (hot_by_code[code]["rank"], code)
                for code in codes
                if code in hot_by_code and base_profile(code) is not None
            ),
            key=lambda pair: (pair[0], pair[1]),
        )
        hot_leaders: list[dict] = []
        for index, (hot_rank, code) in enumerate(hot_candidates[:3], start=1):
            hot = hot_by_code[code]
            leader = dict(base_profile(code) or {})
            leader.update(
                {
                    "hot_rank": hot_rank,
                    "heat": hot["heat"],
                    "rank_change": hot["rank_change"],
                    "rank_trend": hot["rank_trend"],
                    "hot_theme_rank": index,
                }
            )
            hot_leaders.append(leader)

        rising_candidates = []
        for code in codes:
            profile = base_profile(code)
            if profile is None or profile.get("change_5d_pct") is None:
                continue
            rising_candidates.append((-float(profile["change_5d_pct"]), code))
        rising_candidates.sort(key=lambda pair: (pair[0], pair[1]))
        rising_leaders: list[dict] = []
        for index, (_neg, code) in enumerate(rising_candidates[:3], start=1):
            leader = dict(base_profile(code) or {})
            leader["rising_rank"] = index
            rising_leaders.append(leader)

        if not streak_leaders and not hot_leaders:
            continue
        hot_leader = hot_leaders[0] if hot_leaders else None
        item = {
            "code": theme_code,
            "name": theme_name,
            "kind": theme_kind,
            "max_board": max_board,
            "hot_leader": hot_leader,
            "hot_leaders": hot_leaders,
            "rising_leaders": rising_leaders,
            "streak_leaders": streak_leaders,
        }
        hot_rank = hot_leader["hot_rank"] if hot_leader else None
        sort_key = (
            -max_board,
            hot_rank is None,
            hot_rank if hot_rank is not None else 10**9,
            -len(codes),
            item["name"],
        )
        built.append((sort_key, item))

    built.sort(key=lambda pair: pair[0])
    items = [item for _, item in built]
    stock_themes: dict[str, list[dict]] = {}
    for item in items:
        leaders = (
            list(item["streak_leaders"])
            + list(item["rising_leaders"])
            + list(item["hot_leaders"])
        )
        for leader in leaders:
            code = leader["thscode"]
            if code in stock_themes:
                continue
            stock_themes[code] = _leader_theme_entries(
                code,
                (eligible.get(code) or {}).get("limit_up_reason"),
                memberships,
                catalog_map,
                industry_memberships,
                industry_map,
            )
    stats = {
        "themes": len(items),
        "streak_themes": sum(1 for item in items if item["streak_leaders"]),
        "rising_themes": sum(1 for item in items if item["rising_leaders"]),
        "hot_themes": sum(1 for item in items if item["hot_leaders"]),
        "catalog_concepts": len(catalog_map),
        "catalog_industries": len(industry_map),
        "industry_themes": sum(1 for item in items if item["kind"] == "industry"),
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


def leader_tags_by_symbol(data: dict) -> dict[str, list[dict]]:
    """从题材版图提取每只股票的龙头标签（连板/领涨N/人气N，取各角色最好名次）。

    接力候选池等其他页面复用这里的标签口径，候选股代码用 6 位 ticker 作为 key。
    同一只股票在多个题材里分别排名时，页面只展示一次该角色，取最高（数字最小）名次。
    """
    roles: dict[str, dict] = {}

    def register(leader: dict, kind: str, rank: int | None = None) -> None:
        if not isinstance(leader, dict):
            return
        ticker = str(leader.get("ticker") or "").strip()
        if not ticker:
            ticker = (_clean_code(leader.get("thscode")) or "").split(".")[0]
        if not ticker:
            return
        current = roles.setdefault(ticker, {})
        if kind == "streak":
            current["streak"] = True
            return
        value = rank if rank is not None and rank > 0 else 1
        previous = current.get(kind)
        if previous is None or value < previous:
            current[kind] = value

    for item in data.get("items") or []:
        if not isinstance(item, dict):
            continue
        for leader in item.get("streak_leaders") or []:
            register(leader, "streak")
        for index, leader in enumerate(item.get("rising_leaders") or [], start=1):
            rank = _int((leader or {}).get("rising_rank")) if isinstance(leader, dict) else None
            register(leader, "rising", rank or index)
        hot_leaders = item.get("hot_leaders") or (
            [item["hot_leader"]] if item.get("hot_leader") else []
        )
        for index, leader in enumerate(hot_leaders, start=1):
            rank = (
                _int((leader or {}).get("hot_theme_rank"))
                if isinstance(leader, dict)
                else None
            )
            register(leader, "hot", rank or index)

    result: dict[str, list[dict]] = {}
    for ticker, role in roles.items():
        tags: list[dict] = []
        if role.get("streak"):
            tags.append({"kind": "streak", "label": "连板龙头"})
        if role.get("rising") is not None:
            tags.append(
                {
                    "kind": "rising",
                    "label": f"领涨龙头{role['rising']}",
                    "rank": role["rising"],
                }
            )
        if role.get("hot") is not None:
            tags.append(
                {
                    "kind": "hot",
                    "label": f"人气龙头{role['hot']}",
                    "rank": role["hot"],
                }
            )
        if tags:
            result[ticker] = tags
    return result


def _load_catalog(client, tag: str = "cn_concept") -> list[dict]:
    now = time.monotonic()
    cache = _CATALOG_CACHE.setdefault(tag, {"ts": 0.0, "items": None})
    cached = cache.get("items")
    if cached is not None and now - float(cache.get("ts") or 0.0) < _CATALOG_TTL_S:
        return cached
    items = client.ths_index_list(tag)
    if not items and tag == "cn_concept":
        raise ThemeAtlasError("同花顺概念目录为空")
    cache["items"] = items or []
    cache["ts"] = now
    return cache["items"]


def _load_stock_names(client) -> dict[str, dict]:
    """A 股代码、名称与上市日期，题材版图仅用于给未涨停龙头补名称。"""
    now = time.monotonic()
    cached = _STOCK_NAMES_CACHE.get("items")
    if (
        cached is not None
        and now - float(_STOCK_NAMES_CACHE.get("ts") or 0.0) < _STOCK_NAMES_TTL_S
    ):
        return cached
    rows: list[dict] = []
    offset = 0
    limit = 10000
    while True:
        chunk = client.a_share_tickers(limit=limit, offset=offset)
        if not isinstance(chunk, list) or not chunk:
            break
        rows.extend(chunk)
        if len(chunk) < limit:
            break
        offset += limit
    items: dict[str, dict] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        code = _clean_code(row.get("thscode"))
        ticker = str(row.get("ticker") or "").strip()
        name = str(row.get("name") or "").strip()
        if code and ticker and name:
            items[code] = {
                "thscode": code,
                "ticker": ticker,
                "name": name,
                "list_date": row.get("list_date"),
            }
    if items:
        _STOCK_NAMES_CACHE["items"] = items
        _STOCK_NAMES_CACHE["ts"] = now
    return items


def _load_snapshots(client) -> dict[str, dict]:
    """全市场最新快照，用于给 5 日涨幅补最新价与当日涨幅。"""
    rows: dict[str, dict] = {}
    offset = 0
    while True:
        chunk = client.snapshot_page(limit=_SNAPSHOT_LIMIT, offset=offset)
        if not isinstance(chunk, list) or not chunk:
            break
        for row in chunk:
            if not isinstance(row, dict):
                continue
            code = _clean_code(row.get("thscode"))
            if code:
                rows[code] = row
        if len(chunk) < _SNAPSHOT_LIMIT:
            break
        offset += _SNAPSHOT_LIMIT
    return rows


def _compute_market_metrics(
    history: list[dict],
    snapshots: dict[str, dict] | None,
    trade_date: str,
) -> dict[str, dict]:
    """用近 10 日收盘价快照计算 5 日涨幅与当日涨幅（纯函数，方便测试）。

    ``history`` 每项为 ``{thscode, trade_date, close_price}``。当 ``trade_date``
    晚于历史 dump 的最后一天（盘中当日还没生成 dump）时，把快照最新价当作
    ``trade_date`` 当日价格，基准取交易日历上的 5 个交易日前收盘价。
    """
    by_code: dict[str, dict[str, float]] = {}
    for row in history or []:
        if not isinstance(row, dict):
            continue
        code = _clean_code(row.get("thscode"))
        day = _normalize_day(row.get("trade_date"))
        close = _num(row.get("close_price", row.get("close")))
        if code and day and close is not None and close > 0:
            by_code.setdefault(code, {})[day] = close
    if not by_code:
        return {}
    hist_dates = sorted({day for closes in by_code.values() for day in closes})
    target = _normalize_day(trade_date) or hist_dates[-1]
    if target >= hist_dates[-1]:
        cut = list(hist_dates)
        after_hist = target > hist_dates[-1]
    else:
        cut = [day for day in hist_dates if day <= target]
        after_hist = False
    if not cut:
        return {}
    latest_date = target if after_hist else cut[-1]
    if after_hist:
        base_date = cut[-5] if len(cut) >= 5 else None
    else:
        base_date = cut[-6] if len(cut) >= 6 else None
    previous_date = cut[-1] if after_hist and cut else (cut[-2] if len(cut) >= 2 else None)

    out: dict[str, dict] = {}
    snaps = snapshots or {}
    for code, closes in by_code.items():
        snap = snaps.get(code) or {}
        snap_price = _num(snap.get("last_price"))
        snap_pct = _num(snap.get("price_change_ratio_pct"))
        hist_last_day = max(closes)
        hist_last_close = closes[hist_last_day]
        latest_close = hist_last_close
        if target >= hist_last_day and snap_price is not None and snap_price > 0:
            latest_close = snap_price
        base_close = closes.get(base_date) if base_date else None
        five_day_pct = None
        if base_close and base_close > 0 and latest_close:
            five_day_pct = round((latest_close / base_close - 1.0) * 100.0, 2)
        change_pct = snap_pct
        if change_pct is None:
            prev_close = closes.get(previous_date) if previous_date else None
            if prev_close and prev_close > 0 and latest_close:
                change_pct = round((latest_close / prev_close - 1.0) * 100.0, 2)
        out[code] = {
            "five_day_pct": five_day_pct,
            "change_pct": round(float(change_pct), 2) if change_pct is not None else None,
            "latest_price": latest_close,
        }
    return out


def _load_market_metrics(
    key: str, trade_date: str, snapshots: dict[str, dict] | None
) -> dict[str, dict]:
    """读取扶摇 10 日 dump（日更、有本地缓存）+ 实时快照，计算全市场 5 日/当日涨幅。"""
    from src.platform.dataset.providers.fuyao import FuyaoDailyProvider

    provider = FuyaoDailyProvider({"api_key": key})
    try:
        df = provider._ensure_small_dump("daily-k-10d", "daily_k_10d")
        history: list[dict] = []
        if df is not None and len(df):
            work = df
            if "adjusted" in work.columns:
                work = work[work["adjusted"].astype(str).str.lower() == "none"]
            if "volume" in work.columns:
                vol = work["volume"]
                work = work[vol.fillna(0).astype(float) > 0]
            for row in work[["thscode", "date_ms", "close_price"]].itertuples(index=False):
                try:
                    day = datetime.fromtimestamp(
                        float(row.date_ms) / 1000.0, tz=_TZ
                    ).strftime("%Y-%m-%d")
                except (TypeError, ValueError, OSError, OverflowError):
                    continue
                history.append(
                    {
                        "thscode": str(row.thscode),
                        "trade_date": day,
                        "close_price": row.close_price,
                    }
                )
        return _compute_market_metrics(history, snapshots, trade_date)
    finally:
        provider.close()


def _load_membership_maps(
    client, codes: list[str]
) -> tuple[dict[str, list[str]], dict[str, list[str]]]:
    """按代码缓存个股所属概念/一级行业；候选池每天变化时只补未缓存的代码。"""
    now = time.monotonic()
    if (
        now - float(_MEMBERSHIP_CACHE.get("ts") or 0.0)
        >= _MEMBERSHIP_TTL_S
    ):
        _MEMBERSHIP_CACHE["ts"] = now
        _MEMBERSHIP_CACHE["concept"] = {}
        _MEMBERSHIP_CACHE["industry"] = {}
    concept: dict[str, list[str]] = _MEMBERSHIP_CACHE["concept"]
    industry: dict[str, list[str]] = _MEMBERSHIP_CACHE["industry"]
    concept_missing = [code for code in codes if code not in concept]
    industry_missing = [code for code in codes if code not in industry]
    for start in range(0, len(concept_missing), _MEMBERSHIP_BATCH):
        batch = concept_missing[start : start + _MEMBERSHIP_BATCH]
        groups = client.ths_index_list_by_stock(batch, index_type="cn_concept")
        returned: set[str] = set()
        for group in groups if isinstance(groups, list) else []:
            if not isinstance(group, dict):
                continue
            code = _clean_code(group.get("thscode"))
            if not code:
                continue
            codes_for_stock = [
                _clean_code(entry.get("thscode"))
                for entry in (group.get("index_list") or [])
                if isinstance(entry, dict)
                and str(entry.get("type") or "cn_concept") == "cn_concept"
                and _clean_code(entry.get("thscode"))
            ]
            concept[code] = codes_for_stock
            returned.add(code)
        for code in batch:
            if code not in returned:
                concept.setdefault(code, [])
    for start in range(0, len(industry_missing), _MEMBERSHIP_BATCH):
        batch = industry_missing[start : start + _MEMBERSHIP_BATCH]
        try:
            groups = client.ths_index_list_by_stock(batch, index_type="industry")
        except Exception as exc:  # noqa: BLE001
            logger.warning("[题材版图] 行业归属获取失败，本次先按概念展示: %s", exc)
            break
        returned = set()
        for group in groups if isinstance(groups, list) else []:
            if not isinstance(group, dict):
                continue
            code = _clean_code(group.get("thscode"))
            if not code:
                continue
            codes_for_stock = [
                _clean_code(entry.get("thscode"))
                for entry in (group.get("index_list") or [])
                if isinstance(entry, dict)
                and str(entry.get("type") or "industry") == "industry"
                and _clean_code(entry.get("thscode"))
            ]
            industry[code] = codes_for_stock
            returned.add(code)
        for code in batch:
            if code not in returned:
                industry.setdefault(code, [])
    return concept, industry


def _fetch_theme_atlas() -> dict:
    from src.platform.dataset.qfq import _fuyao_key
    from src.platform.dataset.providers.fuyao import FuyaoClient

    key = _fuyao_key()
    if not key:
        raise ThemeAtlasError("未配置同花顺官方 API Key（环境变量 FUYAO_API_KEY 或数据源配置）")
    client = FuyaoClient(key, timeout=25.0)
    try:
        warnings: list[str] = []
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
        catalog = _load_catalog(client, "cn_concept")
        try:
            industry_catalog = _load_catalog(client, "industry")
        except Exception as exc:  # noqa: BLE001
            logger.warning("[题材版图] 同花顺行业目录读取失败，本次只展示概念: %s", exc)
            warnings.append("行业目录读取失败，本次仅展示概念")
            industry_catalog = []
        ladder_boards = _today_ladder_boards(ladder, trade_date)
        try:
            stock_names = _load_stock_names(client)
        except Exception as exc:  # noqa: BLE001
            logger.warning("[题材版图] A 股代码表读取失败，本次仅展示涨停/热榜已有名称的龙头: %s", exc)
            warnings.append("A 股代码表读取失败，领涨龙头可能缺失")
            stock_names = {}
        try:
            snapshots = _load_snapshots(client)
        except Exception as exc:  # noqa: BLE001
            logger.warning("[题材版图] 全市场快照读取失败，5 日涨幅回退到 dump 收盘: %s", exc)
            warnings.append("全市场快照读取失败，涨幅可能滞后")
            snapshots = {}
        try:
            metrics = _load_market_metrics(key, trade_date, snapshots)
        except Exception as exc:  # noqa: BLE001
            logger.warning("[题材版图] 5 日行情读取失败，本次仅展示连板/人气: %s", exc)
            warnings.append("5 日行情读取失败，本次暂无领涨龙头")
            metrics = {}

        pool_names: dict[str, str] = {}
        pool_flags: dict[str, bool] = {}
        for row in pool_items:
            if not isinstance(row, dict):
                continue
            code = _clean_code(row.get("thscode"))
            if not code:
                continue
            name = str(row.get("name") or "").strip()
            if name:
                pool_names[code] = name
            if row.get("is_st") or row.get("is_new"):
                pool_flags[code] = True
        hot_names: dict[str, str] = {}
        for row in hot_items:
            if not isinstance(row, dict):
                continue
            code = _clean_code(row.get("thscode"))
            name = str(row.get("name") or "").strip()
            if code and name:
                hot_names[code] = name

        def display_name(code: str) -> str:
            return (
                (stock_names.get(code) or {}).get("name")
                or pool_names.get(code)
                or hot_names.get(code)
                or ""
            )

        candidate_codes: set[str] = set()
        for row in pool_items:
            if not isinstance(row, dict) or row.get("is_st") or row.get("is_new"):
                continue
            code = _clean_code(row.get("thscode"))
            if code:
                candidate_codes.add(code)
        for row in hot_items:
            if not isinstance(row, dict):
                continue
            code = _clean_code(row.get("thscode"))
            name = str(row.get("name") or "").strip()
            if code and not _is_st_name(name):
                candidate_codes.add(code)
        rising_ranked: list[tuple[float, str]] = []
        for code, metric in metrics.items():
            if metric.get("five_day_pct") is None or pool_flags.get(code):
                continue
            name = display_name(code)
            if not name or _is_st_name(name):
                continue
            rising_ranked.append((-float(metric["five_day_pct"]), code))
        rising_ranked.sort(key=lambda pair: (pair[0], pair[1]))
        candidate_codes.update(code for _, code in rising_ranked[:_RISING_CANDIDATE_LIMIT])
        memberships, industry_memberships = _load_membership_maps(
            client, sorted(candidate_codes)
        )
        data = build_theme_atlas(
            catalog,
            pool_items,
            ladder_boards,
            hot_items,
            memberships,
            trade_date,
            industry_catalog=industry_catalog,
            industry_memberships=industry_memberships,
            stock_metrics=metrics,
            stock_names=stock_names,
        )
        if warnings:
            data["warning"] = "；".join(warnings)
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
    global _CACHE, _CATALOG_CACHE, _STOCK_NAMES_CACHE, _MEMBERSHIP_CACHE
    with _LOCK:
        _CACHE = {"ts": 0.0, "data": None}
        _CATALOG_CACHE = {
            "cn_concept": {"ts": 0.0, "items": None},
            "industry": {"ts": 0.0, "items": None},
        }
        _STOCK_NAMES_CACHE = {"ts": 0.0, "items": None}
        _MEMBERSHIP_CACHE = {"ts": 0.0, "concept": {}, "industry": {}}
