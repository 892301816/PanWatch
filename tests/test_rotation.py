"""轮动回测：切换、净值曲线与买入持有基准。"""

from __future__ import annotations

from src.modules.strategy import rotation


def test_simulate_switches_and_curve():
    dates = ["2024-01-02", "2024-01-03", "2024-01-04", "2024-01-05", "2024-01-08"]
    closes_a = [10.0, 11.0, 12.0, 11.0, 13.0]
    closes_b = [10.0, 10.0, 9.0, 10.0, 10.0]
    states = ["A", "A", "B", "B", "B"]
    result = rotation._simulate(dates, closes_a, closes_b, states, 0, 0.0002)
    assert len(result["equity"]) == len(dates)
    assert result["metrics"]["switch_count"] >= 1
    assert result["metrics"]["hold_a_return"] > 0
    assert result["switches"][0]["to"] == "B"


def test_rotation_series_shape():
    result = rotation.rotation_series("510880", "159915", days=300)
    assert result["dates"]
    assert len(result["dates"]) == len(result["a"]) == len(result["b"]) == len(result["ratio"])
    assert result["a"][0] == 100
