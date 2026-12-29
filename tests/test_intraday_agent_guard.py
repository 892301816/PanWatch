"""盘中监测的方法必须在类里(防止缩进错误把方法挪到模块级)。"""
import asyncio
from types import SimpleNamespace

from src.modules.automation import intraday_monitor as intraday_module
from src.modules.automation.base import AgentContext
from src.modules.automation.intraday_monitor import IntradayMonitorAgent
from src.platform.marketdata.models import MarketCode


def test_class_keeps_its_overrides():
    for method in ("analyze", "should_notify", "run_single", "_format_human_readable_content"):
        assert method in IntradayMonitorAgent.__dict__, f"{method} 应定义在类内"


def test_skip_reason_short_circuits_without_ai(monkeypatch):
    agent = IntradayMonitorAgent()

    class _Boom:
        async def chat(self, *a, **k):
            raise AssertionError("非交易时段不应调用 AI")

    ctx = AgentContext.__new__(AgentContext)
    ctx.ai_client = _Boom()
    ctx.config = SimpleNamespace(watchlist=[])
    ctx._primary_model_label = ""

    result = asyncio.run(
        agent.analyze(ctx, {"skip_reason": "当前A股非交易时段，已跳过执行", "stock_data": None})
    )
    assert result.raw_data.get("skipped") is True
    assert asyncio.run(agent.should_notify(result)) is False


def test_collect_attaches_sell_discipline_result(monkeypatch) -> None:
    """盘中上下文要真正带上撤退纪律结果；调用签名错误不能静默丢失该段。"""
    captured: dict[str, str] = {}
    sentinel = {"headline": "触发 1 条", "signals": []}

    class _SignalPackBuilder:
        async def build_for_symbols(self, **kwargs):
            return {
                "600444": SimpleNamespace(
                    quote=SimpleNamespace(symbol="600444"),
                    technical={"trend": "多头排列"},
                )
            }

    class _ContextBuilder:
        async def build_symbol_contexts(self, **kwargs):
            return {"symbols": {"600444": {}}, "quality_overview": {}}

    def _evaluate(symbol, *, market="CN", sector_name=None, db=None):
        captured.update(symbol=symbol, market=market)
        return sentinel

    monkeypatch.setattr(intraday_module, "is_market_trading", lambda market: True)
    monkeypatch.setattr(intraday_module, "SignalPackBuilder", _SignalPackBuilder)
    monkeypatch.setattr(intraday_module, "ContextBuilder", _ContextBuilder)
    monkeypatch.setattr(intraday_module, "get_latest_analysis", lambda **kwargs: None)
    monkeypatch.setattr(intraday_module, "get_analysis", lambda **kwargs: None)
    monkeypatch.setattr(intraday_module, "evaluate_sell_discipline", _evaluate)

    context = SimpleNamespace(
        watchlist=[
            SimpleNamespace(symbol="600444", market=MarketCode.CN, name="国机通用")
        ],
        portfolio=None,
    )
    data = asyncio.run(IntradayMonitorAgent().collect(context))

    assert captured == {"symbol": "600444", "market": "CN"}
    assert data["sell_discipline"] is sentinel
