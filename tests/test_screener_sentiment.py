from datetime import date

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from src.modules.screener import concepts, sentiment, snapshot
from src.platform.persistence.models import DailyBar, LimitUpPool, ScreenerSnapshot


def use_local_bars(monkeypatch, bars):
    engine = create_engine("sqlite://")
    for model in (DailyBar, LimitUpPool, ScreenerSnapshot):
        model.__table__.create(engine)
    sessions = sessionmaker(engine)
    with sessions.begin() as db:
        db.add_all(bars)
    monkeypatch.setattr(sentiment, "SessionLocal", sessions)
    monkeypatch.setattr(sentiment, "_cache", {})


def test_trend_applies_confirmed_fade_even_if_leader_continues(monkeypatch):
    days = ("2025-11-03", "2025-11-04", "2025-11-05")
    closes = [(10, 11, 12.1), (10, 11, 10.45), (10, 11, 9.9), (10, 11, 10.23)]
    bars = [
        DailyBar(symbol=f"60000{symbol}", trade_date=day, close=price, high=12.1 if index == 2 else price)
        for symbol, prices in enumerate(closes, 1)
        for index, (day, price) in enumerate(zip(days, prices))
    ]
    use_local_bars(monkeypatch, bars)
    monkeypatch.setattr(concepts, "get_concept_map", lambda _: {})
    current = sentiment.compute_sentiment(days[-1])
    latest = sentiment.history(20, days[-1])["points"][-1]

    assert current["leader"]["status"] == "limit_up"
    assert current["stage"] == latest["stage"] == "退潮"
    assert latest["score"] == current["score"]


def test_trend_keeps_history_before_the_latest_session_bar_arrives(monkeypatch):
    earlier, today = "2025-11-04", "2025-11-05"
    use_local_bars(monkeypatch, [DailyBar(symbol="600001", trade_date=earlier, close=10, high=10)])
    monkeypatch.setattr(snapshot, "latest_trade_date", lambda: date.fromisoformat(today))
    live = {"available": True, "score": 20, "stage": "退潮", "zt_count": 38}
    monkeypatch.setattr(sentiment, "compute_sentiment", lambda _: live)

    trend = sentiment.history(20, today)

    assert [point["trade_date"] for point in trend["points"]] == [earlier, today]
    assert (trend["points"][-1]["score"], trend["points"][-1]["stage"]) == (20, "退潮")


def test_default_sentiment_uses_latest_dated_quotes_before_daily_sync(monkeypatch):
    earlier, today = "2025-11-04", "2025-11-05"
    use_local_bars(monkeypatch, [
        DailyBar(symbol="600001", trade_date=earlier, close=10, high=10),
        ScreenerSnapshot(symbol="600001", trade_date=today, market="CN", price=10.5),
    ])
    monkeypatch.setattr(snapshot, "latest_trade_date", lambda: date.fromisoformat(today))
    monkeypatch.setattr(sentiment, "_intraday_state", lambda *_: {
        "zt": set(), "zb": set(), "dt": set(), "streak": {},
    })

    result = sentiment.compute_sentiment()

    assert result["trade_date"] == today
    assert result["available"]
