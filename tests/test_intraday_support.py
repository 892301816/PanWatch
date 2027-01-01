from __future__ import annotations

from src.modules.screener import intraday_support as support


def _bars(prices: list[float], volumes: list[float] | None = None) -> list[dict]:
    rows = []
    previous = prices[0]
    for index, price in enumerate(prices):
        minutes = 9 * 60 + 30 + index
        rows.append(
            {
                "time": f"{minutes // 60:02d}:{minutes % 60:02d}",
                "open": previous if index else price,
                "high": max(previous if index else price, price),
                "low": min(previous if index else price, price),
                "close": price,
                "volume": volumes[index] if volumes else 1000,
            }
        )
        previous = price
    return rows


def test_support_strong_trend_is_explainable():
    prices = [10 + 0.018 * index for index in range(30)]
    result = support.score_support(_bars(prices, [1200 + index * 30 for index in range(30)]))
    assert result is not None
    assert result["level"] == "strong"
    assert result["score"] >= 70
    assert result["label"] == "强承接"
    assert [factor["key"] for factor in result["factors"]] == [
        "vwap",
        "trend",
        "drawdown",
        "volume_price",
        "levels",
    ]
    assert result["reasons"]
    assert "纪律" in result["hint"]
    assert result["levels"]["vwap"] > result["levels"]["open"]


def test_support_heavy_selloff_flags_turning_weak():
    prices = [10 + 0.02 * index for index in range(15)]
    prices += [10.3 - 0.028 * index for index in range(1, 16)]
    volumes = [1500] * 15 + [1800 + index * 100 for index in range(15)]
    result = support.score_support(_bars(prices, volumes))
    assert result is not None
    assert result["score"] < 55
    assert result["level"] in ("weak", "poor")
    assert {"below_vwap", "below_open", "heavy_sell_volume", "turning_weak"} <= set(result["risk_flags"])
    assert "承接" in result["summary"]
    assert "近 15 分钟回落" in " ".join(result["reasons"])


def test_support_insufficient_bars_returns_none():
    assert support.score_support(_bars([10.0, 10.05, 10.1, 10.06])) is None
    assert support.score_support([]) is None


def test_sealed_override_is_a_copy_and_marks_strong():
    result = support.score_support(_bars([10 + 0.01 * (index % 3) for index in range(30)]))
    assert result is not None
    original_score = result["score"]
    sealed = support.as_sealed(result)
    assert sealed is not None
    assert sealed["score"] >= 85
    assert sealed["level"] == "strong"
    assert sealed["tone"] == "up"
    assert sealed["sealed"] is True
    assert "limit_sealed" in sealed["risk_flags"]
    assert result["score"] == original_score
    assert result["sealed"] is False


def test_extreme_negative_day_caps_flat_intraday_score():
    flat = _bars([10.0] * 30)
    neutral = support.score_support(flat)
    assert neutral is not None
    assert neutral["score"] >= 55
    assert neutral["metrics"]["day_pct"] is None

    limit_down = support.score_support(flat, prev_close=11.11)
    assert limit_down is not None
    assert limit_down["metrics"]["day_pct"] < -9
    assert limit_down["raw_score"] > limit_down["score"]
    assert limit_down["score_cap"] == 35
    assert limit_down["level"] == "poor"
    assert limit_down["score"] <= 35
    assert {"weak_day", "deep_loss"} <= set(limit_down["risk_flags"])
    assert limit_down["reasons"][0].startswith("相对昨收")
    assert "日内跌幅较大" in limit_down["summary"]

    weak = support.score_support(flat, prev_close=10.35)
    assert weak is not None
    assert weak["score_cap"] == 50
    assert weak["level"] == "weak"
    assert "日内相对昨收" in weak["summary"]


def test_support_batch_caches_and_tolerates_failures(monkeypatch):
    prices = [10 + 0.02 * index for index in range(30)]
    calls: list[str] = []

    def fake_load(symbol: str, day: str):
        calls.append(symbol)
        if symbol == "000002":
            return [], ""
        return [{**row, "day": day} for row in _bars(prices)], "minute_kline"

    support.clear_cache()
    monkeypatch.setattr(support, "_load_symbol_bars", fake_load)
    monkeypatch.setattr(support, "_fetch_prev_closes", lambda symbols: {})
    first = support.support_for_symbols(["000001", "000002", "000001"], "2026-12-31")
    second = support.support_for_symbols(["000001", "000002"], "2026-12-31")
    assert set(first) == {"000001"}
    assert first["000001"]["level"] == "strong"
    assert set(second) == {"000001"}
    assert calls.count("000001") == 1
    assert calls.count("000002") == 1
    support.clear_cache()
