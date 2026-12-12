"""题材强度快照：只读、日期可选、历史曲线。"""

from __future__ import annotations

from src.modules.screener import theme_strength


def test_missing_day_returns_error_and_dates():
    result = theme_strength.read_snapshot("1999-01-01", limit=10)
    assert result["trade_date"] == "1999-01-01"
    assert result["items"] == []
    assert result["error"]
    assert isinstance(result.get("dates"), list)


def test_history_returns_dates_and_series_shape():
    result = theme_strength.history(days=5)
    assert isinstance(result["dates"], list)
    assert isinstance(result["series"], dict)
    for bucket in result["series"].values():
        assert bucket["code"]
        assert isinstance(bucket["points"], list)

def test_leader_score_prefers_early_seal_and_penalizes_breaks():
    base = {
        "limit_up_days": 3,
        "first_seal_time": "092500",
        "seal_fund": 1e8,
        "amount": 2e8,
        "turnover_rate": 15.0,
        "float_market_cap": 5e9,
        "break_count": 0,
    }
    late = {**base, "first_seal_time": "143000", "break_count": 2}
    early_score, early_reasons = theme_strength._leader_score(base, 4)
    late_score, _ = theme_strength._leader_score(late, 4)
    assert early_score > late_score
    assert any("9:25" in reason for reason in early_reasons)
