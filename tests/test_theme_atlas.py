"""题材版图：概念+行业，连板天梯最高板 + 5日领涨前三 + 热榜人气前三。"""

from __future__ import annotations

import pytest

from src.modules.screener import theme_atlas


CATALOG = [
    {"thscode": "885001.TI", "name": "机器人概念"},
    {"thscode": "885002.TI", "name": "5G"},
    {"thscode": "885003.TI", "name": "融资融券"},
    {"thscode": "885004.TI", "name": "ST板块"},
    {"thscode": "885006.TI", "name": "充电桩"},
]


def _pool_row(ticker: str, name: str, days: int, **extra):
    return {
        "thscode": f"{ticker}.SZ",
        "ticker": ticker,
        "name": name,
        "is_st": False,
        "is_new": False,
        "continue_day_cnt": days,
        "continue_day_text": f"{days}连板" if days > 1 else "首板",
        "limit_up_time": "09:31",
        "seal_money": 1.0e8,
        "price_change_ratio_pct": 10.0,
        "limit_up_reason": "示例原因",
        **extra,
    }


POOL = [
    _pool_row("002101", "广东鸿图", 3, limit_up_time="09:31", limit_up_reason="机器人关节模组壳体+低空经济"),
    _pool_row("002104", "恒宝股份", 2, limit_up_time="09:25", limit_up_reason="量子安全+eSIM"),
    _pool_row("002017", "东信和平", 2, limit_up_time="09:58", limit_up_reason="后量子密码+数字身份安全"),
    _pool_row("002086", "东方海洋", 2, limit_up_time="09:42", limit_up_reason="海洋养殖"),
    _pool_row("300001", "特锐德", 1, limit_up_time="10:05", limit_up_reason="充电桩"),
    _pool_row("002547", "*ST春兴", 5, is_st=True, limit_up_time="09:25"),
    _pool_row("001001", "新股甲", 4, is_new=True, limit_up_time="09:25"),
]

LADDER = {
    "002101.SZ": 3,
    "002104.SZ": 2,
    "002017.SZ": 2,
    "002086.SZ": 2,
    "002547.SZ": 5,
}

HOT = [
    {"thscode": "002242.SZ", "ticker": "002242", "name": "九阳股份", "rank": 2, "heat": "5876474", "rank_change": 3, "rank_trend": "up"},
    {"thscode": "002017.SZ", "ticker": "002017", "name": "东信和平", "rank": 6, "heat": "3633764", "rank_change": 0, "rank_trend": "flat"},
    {"thscode": "002086.SZ", "ticker": "002086", "name": "东方海洋", "rank": 10, "heat": "3000000", "rank_change": -1, "rank_trend": "down"},
    {"thscode": "002104.SZ", "ticker": "002104", "name": "恒宝股份", "rank": 19, "heat": "2307652", "rank_change": 2, "rank_trend": "up"},
    {"thscode": "002101.SZ", "ticker": "002101", "name": "广东鸿图", "rank": 51, "heat": "800000", "rank_change": None, "rank_trend": "unknown"},
]

MEMBERSHIPS = {
    "002101.SZ": ["885001.TI", "885003.TI"],
    "002104.SZ": ["885002.TI", "885003.TI"],
    "002017.SZ": ["885001.TI", "885002.TI", "885003.TI"],
    "002086.SZ": ["885001.TI"],
    "300001.SZ": ["885002.TI", "885006.TI"],
    "002242.SZ": ["885001.TI"],
    "002547.SZ": ["885001.TI", "885004.TI"],
    "001001.SZ": ["885002.TI"],
}


def _build():
    return theme_atlas.build_theme_atlas(
        CATALOG, POOL, LADDER, HOT, MEMBERSHIPS, "2026-12-24"
    )


def test_normalize_day_supports_dash_and_compact():
    assert theme_atlas._normalize_day("2026-12-24") == "2026-12-24"
    assert theme_atlas._normalize_day("20261224") == "2026-12-24"
    assert theme_atlas._normalize_day("bad") is None


def test_ladder_boards_reads_latest_day_both_date_formats():
    ladder = {
        "item": [
            {
                "date": "20261224",
                "boards": {
                    "two_board": [{"thscode": "002017.SZ", "board_num": 2}],
                    "three_board": [{"thscode": "002101.SZ", "board_num": 3}],
                    "seven_over": [],
                },
            },
            {
                "date": "2026-12-23",
                "boards": {
                    "two_board": [{"thscode": "000001.SZ", "board_num": 2}],
                },
            },
        ],
        "window": {"date_list": ["2026-12-24", "2026-12-23"]},
    }
    assert theme_atlas._latest_ladder_day(ladder) == "2026-12-24"
    assert theme_atlas._today_ladder_boards(ladder, "2026-12-24") == {
        "002017.SZ": 2,
        "002101.SZ": 3,
    }


def test_build_atlas_uses_ladder_top_board_and_pool_hot_rank():
    result = _build()
    assert result["trade_date"] == "2026-12-24"
    items = result["items"]
    assert [item["name"] for item in items] == ["机器人概念", "5G"]

    robot = items[0]
    # 连板龙头取天梯最高板；同题材 2 板股不进入连板龙头
    assert robot["max_board"] == 3
    assert [leader["name"] for leader in robot["streak_leaders"]] == ["广东鸿图"]
    assert robot["streak_leaders"][0]["board_num"] == 3
    assert robot["streak_leaders"][0]["continue_day_cnt"] == 3

    # 人气龙头按题材内全部成分股的热榜排名取前三，不再限定涨停
    hot = robot["hot_leader"]
    assert hot["name"] == "九阳股份"
    assert hot["hot_rank"] == 2
    assert hot["hot_theme_rank"] == 1
    assert hot["board_num"] is None
    assert hot["is_limit_up"] is False
    assert hot["continue_day_text"] == "未涨停"
    assert hot["heat"] == "5876474"
    assert "limit_up_reason" in hot
    assert [x["name"] for x in robot["hot_leaders"]] == ["九阳股份", "东信和平", "东方海洋"]
    assert [x["hot_theme_rank"] for x in robot["hot_leaders"]] == [1, 2, 3]
    assert [x["hot_rank"] for x in robot["hot_leaders"]] == [2, 6, 10]
    assert robot["hot_leaders"][1]["board_num"] == 2
    assert robot["hot_leaders"][1]["continue_day_text"] == "2连板"

    five_g = items[1]
    # 两只并列 2 板：按首封时间、代码排序，全部保留
    assert five_g["max_board"] == 2
    assert [leader["name"] for leader in five_g["streak_leaders"]] == [
        "恒宝股份",
        "东信和平",
    ]
    assert five_g["hot_leader"]["name"] == "东信和平"
    assert [x["name"] for x in five_g["hot_leaders"]] == ["东信和平", "恒宝股份"]


def test_build_atlas_excludes_st_new_noise_and_first_board_only():
    result = _build()
    names = {item["name"] for item in result["items"]}
    assert "融资融券" not in names  # 交易属性概念
    assert "ST板块" not in names  # 非题材过滤
    assert "充电桩" not in names  # 只有首板且无人气龙头
    all_leaders = [
        leader
        for item in result["items"]
        for leader in item["hot_leaders"] + item["rising_leaders"] + item["streak_leaders"]
    ]
    assert all(leader["name"] not in {"*ST春兴", "新股甲"} for leader in all_leaders)
    assert all(leader["ticker"] != "002547" for leader in all_leaders)
    assert all(leader["ticker"] != "001001" for leader in all_leaders)
    assert result["stats"] == {
        "themes": 2,
        "streak_themes": 2,
        "rising_themes": 0,
        "hot_themes": 2,
        "catalog_concepts": 3,
        "catalog_industries": 0,
        "industry_themes": 0,
        "limit_up_stocks": 5,
        "hot_stocks": 5,
        "ladder_stocks": 5,
    }


def test_build_atlas_hot_fallback_when_theme_has_no_ladder(monkeypatch):
    # 装饰：只有一个首板涨停 + 上热榜的题材仍应展示（仅人气龙头）
    catalog = [{"thscode": "885006.TI", "name": "充电桩"}]
    result = theme_atlas.build_theme_atlas(
        catalog,
        [_pool_row("300001", "特锐德", 1)],
        {},
        [{"thscode": "300001.SZ", "ticker": "300001", "name": "特锐德", "rank": 8, "heat": "1000", "rank_change": 1, "rank_trend": "up"}],
        {"300001.SZ": ["885006.TI"]},
        "2026-12-24",
    )
    assert len(result["items"]) == 1
    item = result["items"][0]
    assert item["max_board"] == 0
    assert item["streak_leaders"] == []
    assert item["hot_leader"]["board_num"] is None
    assert item["hot_leader"]["continue_day_text"] == "首板"


def test_get_theme_atlas_cache_and_stale_fallback(monkeypatch):
    theme_atlas.clear_cache()
    calls = {"n": 0}

    def fake_fetch():
        calls["n"] += 1
        if calls["n"] == 3:
            raise theme_atlas.ThemeAtlasError("boom")
        return {"trade_date": "2026-12-24", "items": [], "calls": calls["n"]}

    monkeypatch.setattr(theme_atlas, "_fetch_theme_atlas", fake_fetch)
    monkeypatch.setattr(theme_atlas, "_ttl_s", lambda: 600.0)
    payload = {"calls": 1, "trade_date": "2026-12-24", "items": []}
    try:
        first = theme_atlas.get_theme_atlas()
        assert first["calls"] == 1
        assert theme_atlas.get_theme_atlas() is first
        assert calls["n"] == 1

        refreshed = theme_atlas.get_theme_atlas(refresh=True)
        assert refreshed["calls"] == 2
        assert calls["n"] == 2

        stale = theme_atlas.get_theme_atlas(refresh=True)
        assert stale["calls"] == 2
        assert stale["stale"] is True
        assert "boom" in stale["warning"]
        assert calls["n"] == 3
    finally:
        theme_atlas.clear_cache()


def test_get_theme_atlas_raises_without_cache(monkeypatch):
    theme_atlas.clear_cache()
    monkeypatch.setattr(
        theme_atlas,
        "_fetch_theme_atlas",
        lambda: (_ for _ in ()).throw(theme_atlas.ThemeAtlasError("无 Key")),
    )
    with pytest.raises(theme_atlas.ThemeAtlasError, match="无 Key"):
        theme_atlas.get_theme_atlas(refresh=True)
    theme_atlas.clear_cache()


def test_api_endpoint_delegates(monkeypatch):
    from src.modules.screener import api as screener_api

    called = {}

    def fake_get(refresh=False):
        called["refresh"] = refresh
        return {"trade_date": "2026-12-24", "items": []}

    monkeypatch.setattr(theme_atlas, "get_theme_atlas", fake_get)
    out = screener_api.get_theme_atlas_endpoint(refresh=True)
    assert called == {"refresh": True}
    assert out["trade_date"] == "2026-12-24"


def test_fuyao_client_atlas_endpoints_paths_and_params():
    from src.platform.dataset.providers.fuyao import FuyaoClient

    client = FuyaoClient.__new__(FuyaoClient)
    calls = []

    def fake_get(path, params=None):
        calls.append((path, params))
        if path.endswith("limit-up-ladder"):
            return {"window": {}, "item": []}
        if path.endswith("limit-up-pool"):
            return {"pagination": {"pages": 1}, "item": []}
        if path.endswith("stock"):
            return {"item": []}
        return {"item": []}

    client._get = fake_get
    assert client.hot_stock_list(period="day", limit=100) == []
    assert client.limit_up_pool(1798041600000, page=2, size=200) == {
        "timestamp": None,
        "pagination": {"pages": 1},
        "item": [],
    }
    assert client.limit_up_ladder() == {"timestamp": None, "window": {}, "item": []}
    assert client.ths_index_list("cn_concept") == []
    assert client.ths_index_list_by_stock(["002017.SZ", "002104.SZ"]) == []
    assert client.a_share_tickers(limit=123, offset=5) == []
    assert calls == [
        ("/api/a-share/special-data/hot-stock-list", {"period": "day", "limit": 100}),
        (
            "/api/a-share/special-data/limit-up-pool",
            {"date_ms": 1798041600000, "page": 2, "size": 200},
        ),
        ("/api/a-share/special-data/limit-up-ladder", None),
        ("/api/a-share-index/catalog/ths-index-list", {"tag": "cn_concept"}),
        (
            "/api/a-share-index/constituents/ths-index-list-by-stock",
            {"thscode": "002017.SZ,002104.SZ", "type": "cn_concept"},
        ),
        (
            "/api/meta/tickers/list",
            {"asset_type": "a-share", "limit": 123, "offset": 5},
        ),
    ]


def test_leader_theme_entries_lists_all_and_marks_only_most_relevant():
    catalog_map = {
        "885001.TI": "机器人概念",
        "885002.TI": "5G",
        "885003.TI": "国企改革",
        "885004.TI": "低空经济",
        "885005.TI": "量子科技",
    }
    memberships = {
        "002101.SZ": ["885001.TI", "885002.TI", "885003.TI", "885004.TI", "885005.TI"]
    }
    entries = theme_atlas._leader_theme_entries(
        "002101.SZ",
        "机器人关节模组壳体+低空经济+创新基金",
        memberships,
        catalog_map,
    )
    # 机器人概念命中「关节模组」，与「低空经济」同为 4 字且更靠前
    assert [entry["name"] for entry in entries if entry["most_relevant"]] == ["机器人概念"]
    # 所有所属题材都在，最相关排在最前
    assert {entry["name"] for entry in entries} == {
        "机器人概念",
        "5G",
        "国企改革",
        "低空经济",
        "量子科技",
    }
    assert entries[0]["name"] == "机器人概念"
    assert entries[0]["reason_hit"] == "关节模组"
    assert all(entry["most_relevant"] is False for entry in entries[1:])


def test_leader_theme_entries_matches_aliases_and_prefers_earliest_reason_hit():
    catalog_map = {"885003.TI": "国企改革", "885005.TI": "量子科技"}
    entries = theme_atlas._leader_theme_entries(
        "002017.SZ",
        "后量子密码+数字身份安全+央企",
        {"002017.SZ": ["885003.TI", "885005.TI"]},
        catalog_map,
    )
    assert [entry["name"] for entry in entries if entry["most_relevant"]] == ["量子科技"]
    primary = entries[0]
    assert primary["reason_hit"] == "量子"


def test_leader_theme_entries_unmatched_multi_theme_has_no_fake_marker():
    catalog_map = {"885001.TI": "机器人概念", "885002.TI": "5G"}
    entries = theme_atlas._leader_theme_entries(
        "300001.SZ",
        "专业照明+海洋工程照明",
        {"300001.SZ": ["885001.TI", "885002.TI"]},
        catalog_map,
    )
    assert [entry["name"] for entry in entries] == ["5G", "机器人概念"]
    assert all(entry["most_relevant"] is False for entry in entries)
    assert all(entry["reason_hit"] is None for entry in entries)


def test_leader_theme_entries_single_theme_fallback_and_noise_filtered():
    catalog_map = {
        "885120.TI": "MiniLED",
        "885580.TI": "融资融券",
        "885777.TI": "ST板块",
    }
    entries = theme_atlas._leader_theme_entries(
        "002005.SZ",
        "跨界算力+LED封装",
        {"002005.SZ": ["885120.TI", "885580.TI", "885777.TI"]},
        catalog_map,
    )
    assert [entry["name"] for entry in entries] == ["MiniLED"]
    assert entries[0]["most_relevant"] is True
    assert entries[0]["reason_hit"] == "LED"

    single = theme_atlas._leader_theme_entries(
        "002005.SZ",
        "跨界算力+小家电",
        {"002005.SZ": ["885120.TI"]},
        {"885120.TI": "MiniLED"},
    )
    assert single == [
        {
            "code": "885120.TI",
            "name": "MiniLED",
            "kind": "concept",
            "most_relevant": True,
            "reason_hit": None,
        }
    ]


def test_build_atlas_includes_stock_themes_for_leaders_only():
    result = _build()
    stock_themes = result["stock_themes"]
    assert set(stock_themes) == {"002086.SZ", "002101.SZ", "002017.SZ", "002104.SZ", "002242.SZ"}
    first = stock_themes["002101.SZ"]
    assert first == [
        {
            "code": "885001.TI",
            "name": "机器人概念",
            "kind": "concept",
            "most_relevant": True,
            "reason_hit": "关节模组",
        }
    ]
    # 单题材且原因未命中：标为最相关、没有 reason_hit
    assert stock_themes["002104.SZ"] == [
        {
            "code": "885002.TI",
            "name": "5G",
            "kind": "concept",
            "most_relevant": True,
            "reason_hit": None,
        }
    ]
    # 多题材且原因未命中：不伪造最相关
    assert all(entry["most_relevant"] is False for entry in stock_themes["002017.SZ"])
    assert {entry["name"] for entry in stock_themes["002017.SZ"]} == {"机器人概念", "5G"}


def test_compute_market_metrics_five_day_uses_snapshot_when_dump_is_previous_day():
    history = [
        {"thscode": "688778.SH", "trade_date": "2026-12-15", "close_price": 10.0},
        {"thscode": "688778.SH", "trade_date": "2026-12-16", "close_price": 10.5},
        {"thscode": "688778.SH", "trade_date": "2026-12-17", "close_price": 11.0},
        {"thscode": "688778.SH", "trade_date": "2026-12-18", "close_price": 11.2},
        {"thscode": "688778.SH", "trade_date": "2026-12-21", "close_price": 11.5},
        {"thscode": "688778.SH", "trade_date": "2026-12-22", "close_price": 12.0},
        {"thscode": "688778.SH", "trade_date": "2026-12-23", "close_price": 12.1},
        {"thscode": "688778.SH", "trade_date": "2026-12-24", "close_price": 12.2},
    ]
    snapshots = {
        "688778.SH": {
            "last_price": 13.0,
            "price_change_ratio_pct": 6.557,
        }
    }
    metrics = theme_atlas._compute_market_metrics(history, snapshots, "2026-12-25")
    row = metrics["688778.SH"]
    assert row["five_day_pct"] == pytest.approx(16.07, abs=0.01)
    assert row["change_pct"] == 6.56
    assert row["latest_price"] == 13.0

    # dump 已包含当日收盘时，以 5 个交易日前（dates[-6]）为基准；无快照时用 dump 计算
    snapshot_day = theme_atlas._compute_market_metrics(history, {}, "2026-12-24")
    row = snapshot_day["688778.SH"]
    assert row["five_day_pct"] == pytest.approx(10.91, abs=0.01)
    assert row["change_pct"] == 0.83


def test_build_atlas_adds_industry_rising_leaders_and_non_limit_hot_leader():
    concept_catalog = [{"thscode": "885001.TI", "name": "机器人概念"}]
    industry_catalog = [{"thscode": "881281.TI", "name": "电池"}]
    pool = [
        _pool_row(
            "300340",
            "科恒股份",
            1,
            price_change_ratio_pct=20.03,
            limit_up_reason="锂电池材料",
        )
    ]
    hot = [
        {
            "thscode": "002580.SZ",
            "ticker": "002580",
            "name": "圣阳股份",
            "rank": 70,
            "heat": "897673",
            "rank_change": 0,
            "rank_trend": "flat",
        }
    ]
    all_codes = ["300340.SZ", "688778.SH", "301513.SZ", "002580.SZ"]
    concept_memberships = {code: ["885001.TI"] for code in all_codes}
    industry_memberships = {code: ["881281.TI"] for code in all_codes}
    stock_names = {
        "688778.SH": {"thscode": "688778.SH", "ticker": "688778", "name": "厦钨新能"},
        "301513.SZ": {"thscode": "301513.SZ", "ticker": "301513", "name": "尚水智能"},
    }
    metrics = {
        "300340.SZ": {"five_day_pct": 17.45, "change_pct": 20.03},
        "688778.SH": {"five_day_pct": 16.03, "change_pct": 9.03},
        "301513.SZ": {"five_day_pct": 11.88, "change_pct": 8.27},
        "002580.SZ": {"five_day_pct": 10.0, "change_pct": 5.68},
    }
    result = theme_atlas.build_theme_atlas(
        concept_catalog,
        pool,
        {},
        hot,
        concept_memberships,
        "2026-12-25",
        industry_catalog=industry_catalog,
        industry_memberships=industry_memberships,
        stock_metrics=metrics,
        stock_names=stock_names,
    )
    assert result["stats"] == {
        "themes": 2,
        "streak_themes": 0,
        "rising_themes": 2,
        "hot_themes": 2,
        "catalog_concepts": 1,
        "catalog_industries": 1,
        "industry_themes": 1,
        "limit_up_stocks": 1,
        "hot_stocks": 1,
        "ladder_stocks": 0,
    }
    battery = next(item for item in result["items"] if item["code"] == "881281.TI")
    assert battery["kind"] == "industry"
    assert battery["name"] == "电池"
    hot_leader = battery["hot_leader"]
    assert hot_leader["name"] == "圣阳股份"
    assert hot_leader["hot_rank"] == 70
    assert hot_leader["hot_theme_rank"] == 1
    assert hot_leader["is_limit_up"] is False
    assert hot_leader["continue_day_text"] == "未涨停"
    assert hot_leader["board_num"] is None
    assert hot_leader["price_change_ratio_pct"] == 5.68
    rising = battery["rising_leaders"]
    assert [leader["name"] for leader in rising] == ["科恒股份", "厦钨新能", "尚水智能"]
    assert [leader["rising_rank"] for leader in rising] == [1, 2, 3]
    assert [leader["change_5d_pct"] for leader in rising] == [17.45, 16.03, 11.88]
    assert rising[0]["is_limit_up"] is True
    assert rising[0]["continue_day_text"] == "首板"
    assert rising[1]["is_limit_up"] is False
    assert rising[1]["limit_up_time"] is None
    assert rising[1]["price_change_ratio_pct"] == 9.03

    robot = next(item for item in result["items"] if item["code"] == "885001.TI")
    assert robot["kind"] == "concept"
    assert robot["hot_leader"]["name"] == "圣阳股份"
    assert [leader["name"] for leader in robot["rising_leaders"]] == [
        "科恒股份",
        "厦钨新能",
        "尚水智能",
    ]
    themes_for_xiamen = result["stock_themes"]["688778.SH"]
    industry_tag = next(tag for tag in themes_for_xiamen if tag["code"] == "881281.TI")
    assert industry_tag == {
        "code": "881281.TI",
        "name": "电池",
        "kind": "industry",
        "most_relevant": False,
        "reason_hit": None,
    }


def test_leader_tags_by_symbol_keeps_best_rank_per_role_and_orders_tags():
    delta = {
        "trade_date": "2026-12-25",
        "items": [
            {
                "code": "881281.TI",
                "name": "电池",
                "kind": "industry",
                "streak_leaders": [{"ticker": "002580", "thscode": "002580.SZ"}],
                "rising_leaders": [
                    {"ticker": "688778", "thscode": "688778.SH", "rising_rank": 2},
                    {"ticker": "002580", "thscode": "002580.SZ", "rising_rank": 3},
                ],
                "hot_leaders": [
                    {"ticker": "002580", "thscode": "002580.SZ", "hot_theme_rank": 2},
                ],
            },
            {
                "code": "885710.TI",
                "name": "锂电池概念",
                "kind": "concept",
                "streak_leaders": [],
                "rising_leaders": [
                    {"ticker": "688778", "thscode": "688778.SH", "rising_rank": 1},
                ],
                "hot_leaders": [
                    {"ticker": "002580", "thscode": "002580.SZ", "hot_theme_rank": 1},
                ],
            },
        ],
    }
    tags = theme_atlas.leader_tags_by_symbol(delta)
    assert tags["688778"] == [{"kind": "rising", "label": "领涨龙头1", "rank": 1}]
    assert tags["002580"] == [
        {"kind": "streak", "label": "连板龙头"},
        {"kind": "rising", "label": "领涨龙头3", "rank": 3},
        {"kind": "hot", "label": "人气龙头1", "rank": 1},
    ]
