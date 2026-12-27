"""重要消息雷达：规则标注、板块关联、推送门槛与数据源能力说明。"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from src.modules.market import message_service as ms
from src.modules.market.news_radar import analyze_message, scan_once
from src.modules.market.data_source_capabilities import get_source_capability


POLICY_TITLE = "商务部新闻发言人就美拟签署《2026年出口管制现代化法案》答记者问"
POLICY_CONTENT = (
    "商务部新闻发言人就美拟签署《2026年出口管制现代化法案》答记者问。"
    "美东时间12月24日，美国总统特朗普表示仍将签署该法案。"
    "答：中方坚决反对，中方必将坚决反制，坚定维护国家主权、安全、发展利益。"
)
RARE_TITLE = "供需缺口叙事升温！氧化镨钕现货走高 稀土永磁概念股全梳理"
RARE_CONTENT = "12月23日，A股稀土永磁概念反复活跃，中科磁业（301141.SZ）、金力永磁等跟涨。"


def test_macro_export_control_headline_links_rare_earth_chain():
    result = analyze_message(POLICY_TITLE, POLICY_CONTENT, source_importance=2)
    assert result["valuable"] is True
    assert result["push_worthy"] is True
    assert result["event"] == "出口管制/反制"
    assert "稀土永磁" in result["sectors"]
    assert "关键矿产" in result["sectors"]
    assert "关联板块" in result["valuable_reason"]


def test_rare_earth_supply_catalyst_is_flagged_but_rally_recap_is_not():
    catalyst = analyze_message(RARE_TITLE, RARE_CONTENT)
    assert catalyst["valuable"] is True
    assert catalyst["push_worthy"] is True
    assert catalyst["sectors"] == ["稀土永磁"]
    assert "实质催化" in catalyst["valuable_reason"]

    recap = analyze_message(
        "稀土永磁概念涨0.56%，主力资金净流入29股",
        "三祥新材、龙磁科技等跟涨，主力资金净流入。",
    )
    assert recap["valuable"] is False
    assert recap["push_worthy"] is False
    assert recap["sectors"] == ["稀土永磁"]


def test_noise_and_digests_do_not_enter_radar():
    noise = [
        "伊拉克交通部门表示，最高海上安全委员会召开紧急会议，讨论领海最新安全局势。",
        "宇隆科技：网上发行中签率为0.0298754561%",
        "以色列央行行长亚隆将于3月前卸任",
    ]
    for title in noise:
        result = analyze_message(title)
        assert result["valuable"] is False, title
        assert result["push_worthy"] is False, title

    digest = analyze_message(
        "周日重要消息汇总",
        "央行宣布降准，证监会推出稳市措施，美方与中方就出口管制进行沟通，稀土永磁、半导体走强。",
    )
    assert digest["valuable"] is False
    assert digest["push_worthy"] is False


def test_build_messages_links_sector_symbols_to_watchlist():
    now = datetime.now(timezone.utc)
    rows = [
        {
            "id": "cls:policy",
            "source": "cls",
            "title": POLICY_TITLE,
            "content": POLICY_CONTENT,
            "datetime": now,
            "url": "https://example.test/policy",
            "importance": 2,
            "symbols": [],
        },
        {
            "id": "em:rare",
            "source": "eastmoney_news",
            "title": RARE_TITLE,
            "content": RARE_CONTENT,
            "datetime": now,
            "url": "",
            "importance": 0,
            "symbols": ["301141"],
        },
    ]
    messages = ms.build_message_objects(
        rows, watch={"301141"}, positions=set(), hours=72
    )
    by_id = {m.id: m for m in messages}
    policy = by_id["cls:policy"]
    assert policy.valuable is True
    assert policy.push_worthy is True
    assert "稀土永磁" in policy.sectors
    # 政策新闻本身没带股票代码，但同板块的个股新闻把 301141 关联进来了
    assert "301141" in policy.related_symbols
    assert by_id["em:rare"].in_watchlist is True
    assert any(getattr(m, "sectors", None) for m in messages)


def test_data_source_capability_covers_all_seed_sources():
    from server import DATA_SOURCE_SEEDS

    for source in DATA_SOURCE_SEEDS:
        capability = get_source_capability(source["type"], source["provider"], source.get("config"))
        assert capability and "取决于" not in capability and "待补充" not in capability, source["name"]
    assert "稀土" not in get_source_capability("quote", "tencent")  # 只是确保返回的是源能力，不是别的内容
    assert "实时" in get_source_capability("quote", "tencent")
    assert get_source_capability("quote", "custom", {"description": "自定义说明"}) == "自定义说明"


def test_scan_once_bootstraps_then_alerts_pushworthy_only(monkeypatch):
    from src.modules.market import news_radar as radar
    from src.platform.notifications import notify_dedupe

    now = datetime(2026, 12, 27, 15, 0, tzinfo=timezone.utc)
    state: dict[str, object] = {
        "enabled": True,
        "push": True,
        "agent": False,
        "watermark": "",
        "last_alert_at": "",
        "has_default_channel": True,
    }
    pushes: list[str] = []
    saved_settings: dict[str, str] = {}

    def fake_config():
        return dict(state)

    async def fake_collect_flash():
        return [
            {
                "id": "cls:1",
                "source": "cls",
                "title": POLICY_TITLE,
                "content": POLICY_CONTENT,
                "datetime": now,
                "url": "",
                "importance": 2,
                "symbols": [],
            }
        ]

    async def fake_push(item, related_names, agent_note=""):
        pushes.append(item.title)
        return True, ""

    monkeypatch.setattr(radar, "get_radar_config", fake_config)
    monkeypatch.setattr(radar, "_upsert_settings", lambda values: saved_settings.update(values))
    monkeypatch.setattr(radar, "_send_radar_push", fake_push)
    monkeypatch.setattr(radar, "_trigger_intraday_for_item", lambda *a, **k: asyncio.sleep(0))
    monkeypatch.setattr(radar, "_load_tracked_sets", lambda: (set(), set()))
    monkeypatch.setattr(radar, "_related_labels", lambda symbols: [])
    monkeypatch.setattr(notify_dedupe, "check_and_mark_notify", lambda *a, **k: True)
    # scan_once 内延迟 import 的 message_service 函数
    monkeypatch.setattr(ms, "_collect_flash", fake_collect_flash)
    monkeypatch.setattr(ms, "_save_cached_news", lambda rows: None)
    monkeypatch.setattr(ms, "_cached_news", lambda: [])
    real_build = ms.build_message_objects
    monkeypatch.setattr(
        ms,
        "build_message_objects",
        lambda rows, watch, positions, hours: real_build(
            rows, watch=watch, positions=positions, hours=hours
        ),
    )

    first = asyncio.run(scan_once(now=now))
    assert first["bootstrap"] is True and pushes == []
    # 模拟“之前水位”已建立，再来一条新的重要政策消息
    state["watermark"] = (now).isoformat()
    monkeypatch.setattr(radar, "_upsert_settings", lambda values: saved_settings.update(values))
    second = asyncio.run(scan_once(now=now))
    assert not second.get("bootstrap")

    # 直接用带水位的配置再扫一条“新”消息
    state["watermark"] = (now - timedelta(minutes=5)).isoformat()
    third = asyncio.run(scan_once(now=now))
    assert third["valuable"] >= 1
    assert pushes == [POLICY_TITLE]
    assert saved_settings.get("news_radar_last_alert_at")


def test_timezone_parsing_for_cn_flash_sources():
    # 详细解析测试在 packages/marketdata/tests/test_flash_news.py / test_news.py；
    # 这里验证本地导入可用，避免应用侧打包遗漏。
    from marketdata.vendors.flash_news import _parse_cn_datetime_str

    dt = _parse_cn_datetime_str("2026-07-16 09:31:00")
    assert dt == datetime(2026, 7, 16, 1, 31, 0, tzinfo=timezone.utc)


def test_intraday_trigger_only_in_trading_hours_and_for_related_stock(monkeypatch):
    from src.modules.market import news_radar as radar
    from src.platform.marketdata.models import MARKETS, MarketCode
    from src.platform.notifications import notify_dedupe
    import server

    item = SimpleNamespace(related_symbols=["002943"], symbols=[])
    stock = SimpleNamespace(symbol="002943", name="宇晶股份", market="CN")
    called = []

    async def fake_trigger(agent_name, st, **kwargs):
        called.append((agent_name, st.symbol, kwargs))
        return {}

    monkeypatch.setattr(radar, "_load_tracked_sets", lambda: ({"002943"}, set()))
    monkeypatch.setattr(radar, "_load_stock_rows", lambda symbols: [stock])
    monkeypatch.setattr(notify_dedupe, "check_and_mark_notify", lambda *a, **k: True)
    monkeypatch.setattr(server, "trigger_agent_for_stock", fake_trigger)
    monkeypatch.setattr(MARKETS[MarketCode.CN], "is_trading_time", lambda dt=None: False)

    triggered, errors = asyncio.run(radar._trigger_intraday_for_item(item))
    assert triggered == [] and errors == [] and called == []

    monkeypatch.setattr(MARKETS[MarketCode.CN], "is_trading_time", lambda dt=None: True)
    triggered, errors = asyncio.run(radar._trigger_intraday_for_item(item))
    assert triggered == ["宇晶股份(002943)"]
    assert errors == []
    assert called and called[0][0] == "intraday_monitor"
    assert called[0][2].get("suppress_notify") is True
    assert str(called[0][2].get("trace_id", "")).startswith("newsradar-")
