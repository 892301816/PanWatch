"""候选来源：标签归类、去重合并与历史回补标记。"""

from __future__ import annotations

from src.modules.strategy import entry_candidates as ec


def test_make_seed_splits_watch_pool_and_market_pool():
    watch = ec._make_seed(
        symbol="600000",
        market="CN",
        name="浦发银行",
        sources=["watchlist", "holding"],
        source_agent="watchlist",
    )
    assert watch["candidate_source"] == "watchlist"
    assert watch["meta"]["sources"] == ["watchlist", "holding"]

    market = ec._make_seed(
        symbol="000001",
        market="CN",
        name="平安银行",
        sources=["limit_up"],
        source_agent="limit_up",
    )
    assert market["candidate_source"] == "market_scan"


def test_merge_unions_sources_and_keeps_fallback_flag():
    base = {
        "CN:600000": ec._make_seed(
            symbol="600000",
            market="CN",
            name="浦发银行",
            sources=["turnover"],
            source_agent="market_scan",
            quote={"change_pct": 2.0},
        )
    }
    incoming = {
        "CN:600000": ec._make_seed(
            symbol="600000",
            market="CN",
            name="浦发银行",
            sources=["limit_up"],
            source_agent="limit_up",
            meta={"fallback": True, "limit_up_days": 2},
        )
    }

    added = ec._merge_market_scan_seed(base, incoming, market="CN", limit_per_market=10)

    assert added == 0
    meta = base["CN:600000"]["meta"]
    assert meta["sources"] == ["turnover", "limit_up"]
    assert meta["fallback"] is True
    assert meta["limit_up_days"] == 2
    assert base["CN:600000"]["quote_seed"]["change_pct"] == 2.0


class _BrokenCollector:
    def __init__(self, *args, **kwargs):
        pass

    async def fetch_hot_stocks(self, **kwargs):
        raise RuntimeError("network down")


def test_discovery_falls_back_to_bkzj_provider(monkeypatch):
    from types import SimpleNamespace

    class _ProviderCollector:
        def __init__(self, *, proxy=None, provider="eastmoney"):
            self.provider = provider

        async def fetch_hot_stocks(self, *, market, mode, limit):
            if self.provider == "eastmoney":
                raise RuntimeError("push2 disconnected")
            if market != "CN":
                return []
            return [
                SimpleNamespace(
                    symbol="600000",
                    name="浦发银行",
                    price=10.0,
                    change_pct=2.5,
                    turnover=1e9,
                    volume=1e6,
                )
            ]

    monkeypatch.setattr(ec, "EastMoneyDiscoveryCollector", _ProviderCollector)
    monkeypatch.setattr(ec, "_load_limit_up_inputs", lambda snapshot: {})
    monkeypatch.setattr(ec, "_load_hot_board_inputs", lambda snapshot: {})
    monkeypatch.setattr(ec, "_load_market_scan_history_inputs", lambda **kwargs: {})

    result = ec._load_market_scan_inputs(limit_per_market=20, snapshot_date="2026-12-10")

    assert "CN:600000" in result
    assert result["CN:600000"]["meta"]["provider"] == "eastmoney_bkzj"
    assert "gainers" in result["CN:600000"]["meta"]["sources"]


def test_market_scan_marks_history_fallback_and_drops_seed_symbols(monkeypatch):
    monkeypatch.setattr(ec, "EastMoneyDiscoveryCollector", _BrokenCollector)
    monkeypatch.setattr(ec, "_load_limit_up_inputs", lambda snapshot: {})
    monkeypatch.setattr(ec, "_load_hot_board_inputs", lambda snapshot: {})
    history = {
        f"CN:{symbol}": ec._make_seed(
            symbol=symbol,
            market="CN",
            name=symbol,
            sources=["turnover"],
            source_agent="market_scan",
        )
        for symbol in ("600000", "000001")
    }
    monkeypatch.setattr(
        ec,
        "_load_market_scan_history_inputs",
        lambda **kwargs: dict(history) if kwargs.get("market") == "CN" else {},
    )

    result = ec._load_market_scan_inputs(limit_per_market=20, snapshot_date="2026-12-10")

    cn = {key: value for key, value in result.items() if key.startswith("CN:")}
    assert set(cn) == {"CN:600000", "CN:000001"}
    for value in cn.values():
        meta = value["meta"]
        assert meta["fallback"] is True
        assert "history" in meta["sources"]
