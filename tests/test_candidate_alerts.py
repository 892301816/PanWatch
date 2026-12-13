"""候选池打板通知：规则与涨停幅度。"""

from src.modules.screener import candidate_alerts


def test_rules_cover_auction_buckets():
    ids = {rule["id"] for rule in candidate_alerts.CANDIDATE_RULES}
    assert {"auction_premium", "auction_flat", "auction_weak", "zhaban_weak2strong", "duanban_reversal"} <= ids


def test_limit_pct_by_board():
    assert candidate_alerts._limit_pct("300001", "", None) == 20.0
    assert candidate_alerts._limit_pct("600001", "", None) == 10.0
    assert candidate_alerts._limit_pct("600001", "ST某某", None) == 5.0
    assert candidate_alerts._limit_pct("600001", "", 20) == 20.0
