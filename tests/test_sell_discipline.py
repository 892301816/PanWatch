"""Six short-term retreat signals and the sell-discipline service."""

from __future__ import annotations

from datetime import datetime, timedelta

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from src.modules.automation.intraday_monitor import _format_sell_discipline_context
from src.modules.strategy import sell_discipline as sd
from src.platform.persistence.models import Base, StockName


def _times(count: int) -> list[str]:
    start = datetime(2026, 12, 29, 9, 30)
    return [(start + timedelta(minutes=index)).strftime("%H:%M") for index in range(count)]


def _bar(time_text: str, open_: float, high: float, low: float, close: float, volume: float = 1000) -> dict:
    return {
        "date": "2026-12-29",
        "time": time_text,
        "open": open_,
        "high": high,
        "low": low,
        "close": close,
        "volume": volume,
    }


def _surge_fade_bars() -> list[dict]:
    times = _times(35)
    closes = (
        [10.0 + index * 0.06 for index in range(10)]
        + [10.54 - index * 0.09 for index in range(1, 7)]
        + [10.02 + index * 0.07 for index in range(1, 8)]
        + [10.4 - index * 0.05 for index in range(1, 13)]
    )
    assert len(closes) == len(times)
    return [
        _bar(times[i], close, close + 0.02, close - 0.02, close)
        for i, close in enumerate(closes)
    ]


def test_surge_fade_detects_lower_second_high_and_turn_down():
    signal = sd._surge_fade_signal(_surge_fade_bars())
    assert signal["status"] == "triggered"
    assert "未及前高" in signal["evidence"]

    # 第二次冲高突破前高时不应判定为冲高回落。
    bars = _surge_fade_bars()
    for bar in bars[15:23]:
        bar["high"] = max(bar["high"], 10.62)
        bar["close"] = max(bar["close"], 10.55)
    assert sd._surge_fade_signal(bars)["status"] != "triggered"


def test_limit_open_failed_requires_touch_and_failed_reseal():
    times = _times(24)
    closes = (
        [10.2 + index * 0.08 for index in range(10)]
        + [11.0, 11.0, 11.0, 10.88, 10.78, 10.95, 10.86]
        + [10.84, 10.82, 10.8, 10.78, 10.76, 10.74, 10.72]
    )
    bars = [
        _bar(
            times[i],
            11.0 if 10 <= i <= 12 else close,
            11.0 if 10 <= i <= 12 else close + 0.03,
            11.0 if 10 <= i <= 12 else close - 0.04,
            close,
        )
        for i, close in enumerate(closes)
    ]
    quote = {"prev_close": 10.0, "price": 10.72, "high": 11.0, "is_st": False}
    signal = sd._limit_open_failed_signal(bars, quote, "600001", "测试股")
    assert signal["status"] == "triggered"
    assert "涨停价 11.00" in signal["evidence"]

    # 当前重新封在涨停价时不触发。
    sealed_quote = {**quote, "price": 11.0}
    assert sd._limit_open_failed_signal(bars, sealed_quote, "600001", "测试股")["status"] == "none"


def test_break_prior_low_then_rebound_rejected():
    times = _times(32)
    closes = (
        [10.2 - index * 0.02 for index in range(5)]
        + [10.0] * 10
        + [9.86, 9.84, 9.88, 9.90]
        + [9.96, 9.97, 9.98, 9.99, 9.96, 9.92]
        + [9.88, 9.86, 9.85, 9.84, 9.84, 9.83, 9.83]
    )
    assert len(closes) == len(times)
    bars = [
        _bar(
            times[i],
            close,
            max(close + 0.01, 9.99 if 18 <= i <= 22 else close + 0.01),
            close - 0.02,
            close,
        )
        for i, close in enumerate(closes)
    ]
    bars[0:14] = [
        _bar(times[i], close, close + 0.01, 10.0 if i < 14 else close - 0.02, close)
        for i, close in enumerate(closes[:14])
    ]
    bars[14]["low"] = 10.0
    bars[15]["low"] = 9.80
    bars[16]["low"] = 9.80
    bars[-1]["close"] = 9.82
    signal = sd._break_prior_low_signal(bars)
    assert signal["status"] == "triggered"
    assert "前低 10.00" in signal["evidence"]


def test_gap_up_fade_requires_4pct_gap_and_failed_open_recovery():
    times = _times(30)
    closes = [10.4] + [10.4 - index * 0.012 for index in range(1, 16)]
    closes += [10.2 + index * 0.008 for index in range(1, 5)]
    closes += [10.24 - index * 0.012 for index in range(1, 11)]
    assert len(closes) == len(times)
    bars = [
        _bar(
            times[i],
            close,
            min(close + 0.02, 10.48 if i == 0 else 10.38),
            close - 0.02,
            close,
        )
        for i, close in enumerate(closes)
    ]
    quote = {"prev_close": 10.0, "open": 10.45, "price": closes[-1], "high": 10.48}
    signal = sd._gap_up_fade_signal(bars, quote)
    assert signal["status"] == "triggered"
    assert "未收回开盘价" in signal["evidence"]

    small_gap = {**quote, "open": 10.2}
    assert sd._gap_up_fade_signal(bars, small_gap)["status"] == "none"


def test_sector_laggard_and_ebb_use_relative_strength_and_leader_fades():
    context = {
        "concept": "测试题材",
        "peer_count": 5,
        "avg_change_pct": 2.4,
        "up_ratio": 0.8,
        "insufficient": False,
        "leader_fade_count": 2,
        "faded_peer_ratio": 0.4,
        "leaders": [
            {"name": "龙头甲", "change_pct": 2.0, "high_pct": 9.0, "fade_from_high_pct": -4.0},
            {"name": "龙头乙", "change_pct": 1.0, "high_pct": 7.0, "fade_from_high_pct": -5.0},
            {"name": "龙头丙", "change_pct": 5.0, "high_pct": 6.0, "fade_from_high_pct": -1.0},
        ],
    }
    stock_metrics = {
        "change_pct": -1.2,
        "fade_from_high_pct": -3.0,
        "recent_15m_change_pct": -1.0,
        "below_vwap": True,
    }
    laggard = sd._sector_laggard_signal([context], stock_metrics)
    assert laggard["status"] == "triggered"
    assert "测试题材" in laggard["evidence"]
    ebb = sd._sector_ebb_signal([context])
    assert ebb["status"] == "triggered"
    assert "龙头甲" in ebb["evidence"]

    weak_sector = {**context, "avg_change_pct": 0.1, "leader_fade_count": 0}
    assert sd._sector_laggard_signal([weak_sector], stock_metrics)["status"] == "none"
    assert sd._sector_ebb_signal([weak_sector])["status"] == "none"


def test_evaluate_sell_discipline_orchestrates_six_signals(monkeypatch):
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)()
    session.add(StockName(symbol="600001", name="测试股", market="CN"))
    session.commit()

    times = _times(36)
    closes = [10.0 + index * 0.05 for index in range(12)]
    closes += [10.55 - index * 0.08 for index in range(1, 8)]
    closes += [10.1 + index * 0.06 for index in range(1, 8)]
    closes += [10.5 - index * 0.05 for index in range(1, 10)]
    bars = [
        {
            "date": f"2026-12-29 {times[i]}",
            "open": close,
            "high": close + 0.02,
            "low": close - 0.02,
            "close": close,
            "volume": 1000,
        }
        for i, close in enumerate(closes)
    ]
    monkeypatch.setattr(sd, "_load_minute_bars", lambda symbol: bars)
    monkeypatch.setattr(
        sd,
        "_load_stock_concepts",
        lambda db, symbol, day, sector: (
            "2026-12-29",
            ["测试题材"],
            {"测试题材": {"600001", "600002", "600003", "600004"}},
        ),
    )
    rows = [
        {"symbol": "600001", "name": "测试股", "price": closes[-1], "prev_close": 10.0,
         "open_price": 10.0, "high_price": max(closes) + 0.02, "low_price": min(closes) - 0.02,
         "change_pct": (closes[-1] / 10.0 - 1) * 100, "is_st": False},
        {"symbol": "600002", "name": "同业甲", "price": 10.5, "prev_close": 10.0,
         "high_price": 11.0, "change_pct": 5.0, "is_st": False},
        {"symbol": "600003", "name": "同业乙", "price": 10.3, "prev_close": 10.0,
         "high_price": 10.9, "change_pct": 3.0, "is_st": False},
        {"symbol": "600004", "name": "同业丙", "price": 10.2, "prev_close": 10.0,
         "high_price": 10.2, "change_pct": 2.0, "is_st": False},
    ]
    monkeypatch.setattr(sd, "_load_full_market_rows", lambda: rows)
    monkeypatch.setattr(sd, "_load_quote_rows", lambda symbol: rows[:1])
    try:
        result = sd.evaluate_sell_discipline("600001", db=session)
    finally:
        session.close()
        engine.dispose()
    assert result["ready"] is True
    assert [item["code"] for item in result["signals"]] == [
        "surge_fade",
        "limit_open_failed",
        "sector_laggard",
        "break_prior_low",
        "sector_ebb",
        "gap_up_fade",
    ]
    assert result["discipline_question"] == "当初买入的理由现在还成立吗？"
    assert "不构成投资建议" in result["risk_note"]
    assert result["sector_contexts"]


def test_intraday_monitor_formats_sell_discipline_context():
    lines = _format_sell_discipline_context(
        {
            "headline": "六条撤退信号：触发 1 条、观察 1 条、数据不足 1 条",
            "signals": [
                {
                    "label": "冲高回落",
                    "status": "triggered",
                    "evidence": "二次冲高未及前高后掉头。",
                },
                {"label": "高位横盘", "status": "none", "evidence": "不展示。"},
                {"label": "跌破前低", "status": "watch", "evidence": "接近前低。"},
                {"label": "板块退潮", "status": "unavailable", "evidence": "无题材数据。"},
            ],
            "data_notes": ["板块信号按等权题材近似计算。"],
        }
    )
    text = "\n".join(lines)
    assert "## 超短线撤退纪律检查" in text
    assert "冲高回落 · 触发：二次冲高未及前高后掉头。" in text
    assert "跌破前低 · 观察：接近前低。" in text
    assert "板块退潮 · 数据不足：无题材数据。" in text
    assert "高位横盘" not in text
    assert "当初买入的理由现在还成立吗？" in text
    assert "不构成确定性卖出指令" in text
    assert _format_sell_discipline_context(None) == []
