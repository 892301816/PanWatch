"""打板环境与竞价决策辅助函数。"""

from datetime import date
from datetime import datetime
from zoneinfo import ZoneInfo

from src.modules.screener import candidate_decision, sentiment
from src.platform.scheduling.trading_calendar import is_trading_day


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
    assert candidate_decision._phase(datetime(2026, 12, 14, 10, 1, tzinfo=tz)) == "盘中跟踪"
    assert candidate_decision._phase(datetime(2026, 12, 14, 11, 30, tzinfo=tz)) == "午间休市"
    assert candidate_decision._phase(datetime(2026, 12, 14, 12, 0, tzinfo=tz)) == "午间休市"
    assert candidate_decision._phase(datetime(2026, 12, 14, 13, 1, tzinfo=tz)) == "午后跟踪"
    assert candidate_decision._phase(datetime(2026, 12, 14, 14, 45, tzinfo=tz)) == "尾盘确认"
    assert candidate_decision._phase(datetime(2026, 12, 14, 15, 1, tzinfo=tz)) == "已收盘"


def test_decision_window_covers_auction_to_close_excluding_lunch():
    tz = ZoneInfo("Asia/Shanghai")
    day = date(2026, 12, 14)
    if not is_trading_day("CN", day):
        day = date(2026, 12, 15)
    def at(hour: int, minute: int) -> datetime:
        return datetime(day.year, day.month, day.day, hour, minute, tzinfo=tz)

    assert candidate_decision.decision_window(at(9, 14)) is False
    assert candidate_decision.decision_window(at(9, 15)) is True
    assert candidate_decision.decision_window(at(10, 30)) is True
    assert candidate_decision.decision_window(at(11, 30)) is True
    assert candidate_decision.decision_window(at(11, 31)) is False
    assert candidate_decision.decision_window(at(13, 0)) is True
    assert candidate_decision.decision_window(at(15, 0)) is True
    assert candidate_decision.decision_window(at(15, 1)) is False
    # 原有竞价状态推送仍限早盘，避免与盘中提醒重复。
    assert candidate_decision.notify_window(at(9, 50)) is True
    assert candidate_decision.notify_window(at(10, 1)) is False


def test_support_only_downgrades_buy_or_hold_decisions():
    poor = {
        "score": 28,
        "level": "poor",
        "hint": "承接差：已有仓位按纪律优先处理",
        "sealed": False,
    }
    item = {"verdict": "可打，看承接", "tone": "buy", "hint": "原提示"}
    candidate_decision._apply_support_verdict(item, poor)
    assert item["verdict"] == "承接差"
    assert item["tone"] == "sell"
    assert item["hint"] == poor["hint"]

    weak = {**poor, "score": 45, "level": "weak", "hint": "走弱预警"}
    item = {"verdict": "等回封", "tone": "buy", "hint": "原提示"}
    candidate_decision._apply_support_verdict(item, weak)
    assert item["verdict"] == "承接偏弱"
    assert item["tone"] == "watch"

    hard = {"verdict": "封板确认", "tone": "buy", "hint": "已封板"}
    candidate_decision._apply_support_verdict(hard, poor)
    assert hard == {"verdict": "封板确认", "tone": "buy", "hint": "已封板"}

    strong = {"score": 80, "level": "strong", "sealed": False}
    keep = {"verdict": "可打，看承接", "tone": "buy", "hint": "原提示"}
    candidate_decision._apply_support_verdict(keep, strong)
    assert keep == {"verdict": "可打，看承接", "tone": "buy", "hint": "原提示"}
