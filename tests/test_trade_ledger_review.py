"""交易账本筛选/分页/按日合计与简版收盘复盘接口。"""

from __future__ import annotations

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from src.modules.portfolio.api import wealth as api
from src.platform.persistence.database import Base
from src.platform.persistence.models import (
    Account,
    PortfolioDailySnapshot,
    Stock,
    TradeRecord,
)


@pytest.fixture()
def ledger_book():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(engine)
    db = Session(engine)
    a1 = Account(name="中信建设证券", available_funds=100000)
    a2 = Account(name="东吴证券", available_funds=50000)
    s1 = Stock(symbol="600900", name="长江电力", market="CN")
    s2 = Stock(symbol="002943", name="宇晶股份", market="CN")
    db.add_all([a1, a2, s1, s2])
    db.commit()
    for obj in (a1, a2, s1, s2):
        db.refresh(obj)
    try:
        yield db, a1, a2, s1, s2
    finally:
        db.close()
        engine.dispose()


def _add_trade(
    db: Session,
    account: Account,
    stock: Stock,
    *,
    date: str,
    action: str,
    quantity: int,
    price: float,
    amount: float,
    fee: float,
    pnl: float | None,
    estimated: bool = False,
    source: str = "manual",
) -> TradeRecord:
    record = TradeRecord(
        account_id=account.id,
        stock_id=stock.id,
        stock_symbol=stock.symbol,
        stock_name=stock.name,
        action=action,
        quantity=quantity,
        price=price,
        amount=amount,
        total_fee=fee,
        realized_pnl=pnl,
        is_estimated=estimated,
        trade_date=date,
        source=source,
        note="[截图] 持仓差额估算" if estimated else "",
    )
    db.add(record)
    db.commit()
    db.refresh(record)
    return record


def _seed_trades(ledger_book):
    db, a1, a2, s1, s2 = ledger_book
    _add_trade(db, a1, s1, date="2026-12-01", action="buy", quantity=100, price=10,
               amount=1000, fee=5, pnl=0)
    _add_trade(db, a1, s1, date="2026-12-01", action="sell", quantity=40, price=11,
               amount=440, fee=1, pnl=38, estimated=True, source="screenshot")
    _add_trade(db, a1, s1, date="2026-12-03", action="sell", quantity=20, price=12,
               amount=240, fee=2, pnl=18, estimated=True, source="screenshot")
    _add_trade(db, a1, s1, date="2026-12-04", action="sell", quantity=10, price=9,
               amount=90, fee=0, pnl=None, estimated=True, source="screenshot")
    _add_trade(db, a2, s2, date="2026-12-02", action="buy", quantity=200, price=29.5,
               amount=5900, fee=5.02, pnl=0, source="screenshot")
    return db, a1, a2, s1, s2


def test_trade_ledger_filters_paginates_and_sums_by_day(ledger_book):
    db, a1, *_ = _seed_trades(ledger_book)
    first = api.trade_ledger(
        account_id=a1.id, action=None, source=None, start_date=None, end_date=None,
        offset=0, limit=2, db=db,
    )
    assert first["total"] == 4 and len(first["items"]) == 2 and first["has_more"] is True
    assert [item["trade_date"] for item in first["items"]] == ["2026-12-04", "2026-12-03"]
    assert first["summary"] == {
        "count": 4, "buy_count": 1, "sell_count": 3,
        "buy_amount": 1000.0, "sell_amount": 770.0, "fees": 8.0,
        "realized_pnl": 56.0, "unknown_pnl_count": 1, "estimated_count": 3,
    }
    assert all(item["is_estimated"] is True for item in first["items"])
    assert all(item["source"] == "screenshot" for item in first["items"])
    assert [day["date"] for day in first["daily"]] == [
        "2026-12-04", "2026-12-03", "2026-12-01"
    ]
    dec1 = first["daily"][-1]
    assert dec1["count"] == 2 and dec1["buy_count"] == 1 and dec1["sell_count"] == 1
    assert dec1["realized_pnl"] == 38.0 and dec1["estimated_count"] == 1
    assert dec1["fees"] == 6.0

    second = api.trade_ledger(
        account_id=a1.id, action=None, source=None, start_date=None, end_date=None,
        offset=2, limit=2, db=db,
    )
    assert second["has_more"] is False and second["total"] == 4
    assert [item["trade_date"] for item in second["items"]] == ["2026-12-01", "2026-12-01"]

    # 日期、操作与来源筛选都发生在分页/汇总之前
    range_only = api.trade_ledger(
        account_id=a1.id, action=None, source=None,
        start_date="2026-12-03", end_date="2026-12-03", offset=0, limit=20, db=db,
    )
    assert range_only["total"] == 1 and range_only["items"][0]["realized_pnl"] == 18.0
    sells = api.trade_ledger(
        account_id=a1.id, action="sell", source=None, start_date=None, end_date=None,
        offset=0, limit=20, db=db,
    )
    assert sells["total"] == 3 and sells["summary"]["unknown_pnl_count"] == 1
    manual = api.trade_ledger(
        account_id=a1.id, action=None, source="manual", start_date=None, end_date=None,
        offset=0, limit=20, db=db,
    )
    assert manual["total"] == 1 and manual["summary"]["buy_amount"] == 1000.0
    all_accounts = api.trade_ledger(
        account_id=None, action=None, source=None, start_date=None, end_date=None,
        offset=0, limit=20, db=db,
    )
    assert all_accounts["total"] == 5 and len(all_accounts["daily"]) == 4


def test_legacy_trade_list_supports_date_and_offset(ledger_book):
    db, a1, *_ = _seed_trades(ledger_book)
    rows = api.list_trades(
        account_id=a1.id, action=None, start_date="2026-12-01", end_date="2026-12-01",
        offset=0, limit=10, db=db,
    )
    assert len(rows) == 2 and all(row["trade_date"] == "2026-12-01" for row in rows)
    offset = api.list_trades(
        account_id=a1.id, action=None, start_date=None, end_date=None,
        offset=1, limit=2, db=db,
    )
    assert len(offset) == 2 and offset[0]["trade_date"] == "2026-12-03"
    for kwargs in (
        {"start_date": "2026/12/01"},
        {"start_date": "2026-13-01"},
        {"start_date": "2026-12-04", "end_date": "2026-12-01"},
    ):
        params = {
            "account_id": None, "action": None, "start_date": None, "end_date": None,
            "offset": 0, "limit": 10, "db": db,
        }
        params.update(kwargs)
        with pytest.raises(HTTPException) as exc:
            api.list_trades(**params)
        assert exc.value.status_code == 400


def test_daily_review_merges_snapshots_and_trade_totals(ledger_book):
    db, a1, a2, s1, _ = _seed_trades(ledger_book)
    db.add_all([
        PortfolioDailySnapshot(
            account_id=a1.id, snapshot_date="2026-12-01", broker="中信建设证券",
            total_assets=100200, market_value=50000, available_funds=50200,
            withdrawable=50000, floating_pnl=200, daily_pnl=120, daily_pnl_pct=0.12,
            position_ratio=49.9, positions_count=2, source="screenshot",
        ),
        PortfolioDailySnapshot(
            account_id=a1.id, snapshot_date="2026-12-03", broker="中信建设证券",
            total_assets=101000, market_value=51000, available_funds=50000,
            withdrawable=49800, floating_pnl=1000, daily_pnl=800, daily_pnl_pct=0.8,
            position_ratio=50.5, positions_count=1, source="screenshot",
        ),
        PortfolioDailySnapshot(
            account_id=a2.id, snapshot_date="2026-12-02", broker="东吴证券",
            total_assets=60000, market_value=5900, available_funds=54100,
            withdrawable=54000, floating_pnl=300, daily_pnl=50, daily_pnl_pct=0.08,
            position_ratio=9.8, positions_count=1, source="screenshot",
        ),
    ])
    db.commit()

    result = api.daily_review(account_id=None, start_date=None, end_date=None, limit=30, db=db)
    assert result["total"] == 4
    assert [(item["date"], item["account_id"]) for item in result["items"]] == [
        ("2026-12-04", a1.id), ("2026-12-03", a1.id),
        ("2026-12-02", a2.id), ("2026-12-01", a1.id),
    ]
    dec3 = result["items"][1]
    assert dec3["has_snapshot"] is True
    assert dec3["snapshot"]["total_assets"] == 101000
    assert dec3["snapshot"]["available_funds"] == 50000
    assert dec3["snapshot"]["daily_pnl"] == 800
    assert dec3["snapshot"]["daily_pnl_pct"] == 0.8
    assert dec3["snapshot"]["positions_count"] == 1
    assert dec3["trades"]["count"] == 1 and dec3["trades"]["realized_pnl"] == 18.0
    assert dec3["trades"]["estimated_count"] == 1
    dec4 = result["items"][0]
    assert dec4["has_snapshot"] is False and dec4["snapshot"] is None
    assert dec4["trades"]["unknown_pnl_count"] == 1
    dec1 = result["items"][3]
    assert dec1["snapshot"]["total_assets"] == 100200
    assert dec1["trades"]["count"] == 2 and dec1["trades"]["realized_pnl"] == 38.0

    only_a1 = api.daily_review(account_id=a1.id, start_date=None, end_date=None, limit=30, db=db)
    assert only_a1["total"] == 3 and all(item["account_id"] == a1.id for item in only_a1["items"])
    limited = api.daily_review(account_id=None, start_date=None, end_date=None, limit=2, db=db)
    assert limited["total"] == 4 and len(limited["items"]) == 2
    ranged = api.daily_review(
        account_id=None, start_date="2026-12-02", end_date="2026-12-03", limit=30, db=db
    )
    assert ranged["total"] == 2 and all(
        "2026-12-02" <= item["date"] <= "2026-12-03" for item in ranged["items"]
    )


def test_trade_ledger_and_review_routes_mounted():
    from src.bootstrap.application import app

    paths = set(app.openapi().get("paths", {}).keys())
    assert "/api/portfolio/trades/ledger" in paths
    assert "/api/portfolio/review/daily" in paths
