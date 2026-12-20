from datetime import datetime
from zoneinfo import ZoneInfo

from src.modules.market import market_review as review


def test_extract_json_from_fence():
    raw = '```json\n{"one_line":"测试","regime":"震荡"}\n```'
    assert review._extract_json(raw)["one_line"] == "测试"


def test_normalize_report_filters_refs_and_bounds_items():
    evidence = {
        "meta": {"allowed_refs": ["news:n1", "theme:t1", "sentiment:2026-12-18"]},
        "data_gaps": ["证据缺口"],
    }
    raw = {
        "one_line": "  市场偏震荡  ",
        "regime": "震荡",
        "market_review": "综述",
        "week_review": ["变化1", "变化1", ""],
        "news_review": [
            {"title": "事件", "direction": "利多", "evidence_refs": ["news:n1", "fake:1"]}
        ],
        "scenarios": [
            {"name": "基准情景", "direction": "震荡", "summary": "描述", "triggers": ["条件1"], "invalidations": ["失效1"]}
        ],
        "style_and_sectors": {"strong": ["强", "强"], "weak": ["弱"], "rotation": "均衡"},
        "watch_next": [{"indicator": "成交额", "condition": "放大", "meaning": "转强"}],
        "risks": ["风险1", "风险1"],
        "data_gaps": ["模型补充缺口"],
        "evidence_refs": ["news:n1", "fake:1", "theme:t1"],
    }
    report = review._normalize_report(raw, evidence)
    assert report["one_line"] == "市场偏震荡"
    assert report["week_review"] == ["变化1"]
    assert report["style_and_sectors"]["strong"] == ["强"]
    assert report["news_review"][0]["evidence_refs"] == ["news:n1"]
    assert report["evidence_refs"] == ["news:n1", "theme:t1"]
    assert "证据缺口" in report["data_gaps"]
    assert "模型补充缺口" in report["data_gaps"]


def test_resolve_mode_for_weekend_and_preopen():
    tz = ZoneInfo("Asia/Shanghai")
    assert review._resolve_mode("auto", datetime(2026, 12, 20, 18, 0, tzinfo=tz)) == "weekend"
    assert review._resolve_mode("weekend") == "weekend"
    assert review._resolve_mode("daily") == "daily"
