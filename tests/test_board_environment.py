"""打板环境与竞价决策辅助函数。"""

from datetime import datetime
from zoneinfo import ZoneInfo

from src.modules.screener import candidate_decision, sentiment


def test_board_environment_three_levels():
    normal = sentiment._board_environment(zt_count=60, zhaban_rate=25, broken_count=10, promotion={"1->2": 35})
    avoid = sentiment._board_environment(zt_count=52, zhaban_rate=48.5, broken_count=45, promotion={"1->2": 23.9})
    strong_only = sentiment._board_environment(zt_count=50, zhaban_rate=35, broken_count=25, promotion={"1->2": 28})
    assert normal["label"] == "可追"
    assert avoid["label"] == "空仓/观察"
    assert strong_only["label"] == "只做最强"


def test_decision_phase_boundaries():
    tz = ZoneInfo("Asia/Shanghai")
    assert candidate_decision._phase(datetime(2026, 12, 14, 9, 14, tzinfo=tz)) == "等待竞价"
    assert candidate_decision._phase(datetime(2026, 12, 14, 9, 20, tzinfo=tz)) == "竞价中"
    assert candidate_decision._phase(datetime(2026, 12, 14, 9, 27, tzinfo=tz)) == "竞价结果"
    assert candidate_decision._phase(datetime(2026, 12, 14, 9, 32, tzinfo=tz)) == "开盘承接"
    assert candidate_decision._phase(datetime(2026, 12, 14, 9, 50, tzinfo=tz)) == "封板确认"
    assert candidate_decision._phase(datetime(2026, 12, 14, 10, 1, tzinfo=tz)) == "决策结束"
