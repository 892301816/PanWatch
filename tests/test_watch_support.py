from datetime import datetime
from zoneinfo import ZoneInfo

from src.modules.screener import auction, desk, intraday_support, watchtrack


def test_watch_context_attaches_support_for_latest_observation(monkeypatch):
    now = datetime(2026, 12, 31, 10, 5, tzinfo=ZoneInfo("Asia/Shanghai"))
    monkeypatch.setattr(desk, "local_now", lambda: now)
    monkeypatch.setattr(desk, "records", lambda *args, **kwargs: [])
    monkeypatch.setattr(desk, "following", lambda *_: "2026-12-31")
    monkeypatch.setattr(
        auction,
        "snapshot_map",
        lambda *_: {
            "600001": {"pct": 3.2, "open_price": 10.2, "prev_close": 10.0, "amount": 123},
        },
    )
    calls = []
    support = {
        "score": 42,
        "level": "weak",
        "label": "承接偏弱",
        "tone": "warn",
        "summary": "反抽不足",
    }

    def fake_support(symbols, day):
        calls.append((list(symbols), day))
        return {"600001": support}

    monkeypatch.setattr(intraday_support, "support_for_symbols", fake_support)
    # 避免测试访问真实数据库；观察日快照分支不读取 round。
    items = [
        {
            "id": 1,
            "trade_date": "2026-12-30",
            "symbol": "600001",
            "name": "甲",
            "source": "yijiner",
            "group_key": "",
            "archived": False,
            "score": 80,
            "next_limit_up": None,
            "next_pct": None,
        },
        {
            "id": 2,
            "trade_date": "2026-12-30",
            "symbol": "600002",
            "name": "乙",
            "source": "yijiner",
            "group_key": "",
            "archived": True,
            "score": 80,
            "next_limit_up": None,
            "next_pct": None,
        },
    ]
    result = watchtrack.with_desk_context(items)
    assert calls == [(["600001"], "2026-12-31")]
    assert result[0]["support"] == support
    assert "support" not in result[1]
    assert result[0]["status"] == "live"
    assert result[1]["status"] == "archived"
