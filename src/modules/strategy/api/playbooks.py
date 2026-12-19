"""交易策略卡、买卖前体检与单票回测 API。"""

from __future__ import annotations

import json
import logging
from datetime import datetime
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from src.modules.strategy import gate as gate_service
from src.modules.strategy import playbooks
from src.modules.strategy import workflow
from src.modules.strategy.backtest.single import FEATURES, DEFAULT_BUY, DEFAULT_SELL, run_single_backtest
from src.modules.strategy.backtest.cost_model import CostConfig, CostModel
from src.platform.persistence.database import get_db
from src.platform.persistence.models import AppSettings, BacktestRun, StrategyDraft, StrategyRevision, StrategyDecision

logger = logging.getLogger(__name__)
router = APIRouter()


class ConditionIn(BaseModel):
    field: str
    op: str = "eq"
    value: Any = None
    children: list['ConditionIn'] | None = None
    logic: Literal['all','any'] = 'all'
    offset: int = Field(default=0,ge=0,le=240)
    consecutive: int = Field(default=1,ge=1,le=60)

    def model_dump(self, **kwargs):
        kwargs.setdefault('exclude_none',True)
        return super().model_dump(**kwargs)


class PlaybookIn(BaseModel):
    scope: str = Field("global", description="global / stock")
    symbol: str = ""
    name: str = ""
    buy: list[ConditionIn] = Field(default_factory=list)
    sell: list[ConditionIn] = Field(default_factory=list)
    avoid: list[ConditionIn] = Field(default_factory=list)
    note: str = ""
    enabled: bool = True
    market: Literal["CN", "HK", "US"] = "CN"
    timing: Literal["completed_daily", "intraday_preview"] = "completed_daily"
    config: dict = Field(default_factory=dict)


class DraftIn(PlaybookIn):
    draft_id: int | None = None
    source_text: str = ""
    questions: list[str] = Field(default_factory=list)


class AIDraftIn(BaseModel):
    text: str = Field(min_length=1, max_length=12000)
    scope: Literal["global", "stock"] = "stock"
    symbol: str = ""
    market: Literal["CN", "HK", "US"] = "CN"
    model_id: int | None = None
    draft_id: int | None = None
    expected_hash: str | None = None


class CheckIn(BaseModel):
    symbol: str
    market: Literal["CN", "HK", "US"] = "CN"


class BoardIn(BaseModel):
    symbols: list[str] = Field(default_factory=list)


class BacktestIn(BaseModel):
    chart_script: str | None = Field(default=None, max_length=200000)
    script_name: str = Field(default="图表脚本", max_length=200)
    inputs: dict | None = None
    symbol: str
    market: str = "CN"
    buy: list[ConditionIn] | None = None
    sell: list[ConditionIn] | None = None
    avoid: list[ConditionIn] | None = None
    days: int = Field(default=500, ge=60, le=5000)
    draft_id: int | None = None
    revision_id: int | None = None
    start_date: str | None = None
    end_date: str | None = None
    start: str | None = None
    end: str | None = None
    initial_capital: float = Field(default=100000, gt=0, allow_inf_nan=False)
    commission_rate: float = Field(default=.00025, ge=0, le=.1, allow_inf_nan=False)
    min_commission: float = Field(default=5, ge=0, allow_inf_nan=False)
    stamp_duty_rate: float = Field(default=.0005, ge=0, le=.1, allow_inf_nan=False)
    transfer_fee_rate: float = Field(default=.00001, ge=0, le=.1, allow_inf_nan=False)
    slippage_bps: float = Field(default=5, ge=0, le=1000, allow_inf_nan=False)


class GateIn(BaseModel):
    symbol: str
    side: Literal["buy", "sell"] = "buy"
    market: Literal["CN", "HK", "US"] = "CN"
    account_id: int | None = None
    price: float | None = Field(default=None, gt=0, allow_inf_nan=False)
    quantity: float | None = Field(default=None, gt=0, allow_inf_nan=False)
    use_ai: bool = True
    model_id: int | None = None


class ExceptionIn(BaseModel):
    reason: str = Field(min_length=5, max_length=4000)


class LinkIn(BaseModel):
    trade_id: int


class LibraryApplyIn(BaseModel):
    scope: Literal["stock", "global"] = "stock"
    symbol: str = ""
    expected_hash: str = Field(min_length=1)


class ScanSymbolIn(BaseModel):
    symbol: str = Field(min_length=1, max_length=20)
    market: Literal["CN", "HK", "US"] = "CN"
    name: str = ""


class LibraryScanIn(BaseModel):
    symbols: list[ScanSymbolIn] = Field(min_length=1, max_length=30)
    expected_hash: str = Field(min_length=1)
    allow_network: bool = False


class BindingEnabledIn(BaseModel):
    enabled: bool


class LibraryDeleteIn(BaseModel):
    expected_hash: str = Field(min_length=1)
    disable_bindings: bool = False
    binding_ids: list[int] = Field(default_factory=list, max_length=10000)


class PortfolioRunIn(BaseModel):
    draft_id: int
    start_date: str
    end_date: str
    universe: Literal['watchlist','all','custom'] = 'watchlist'
    symbols: list[str] = Field(default_factory=list,max_length=10000)
    initial_capital: float = Field(default=100000,gt=0,allow_inf_nan=False)
    max_positions: int = Field(default=5,ge=1,le=100)
    max_weight: float = Field(default=.2,gt=0,le=1,allow_inf_nan=False)


@router.post('/portfolio-runs')
def start_portfolio_run(payload: PortfolioRunIn, db: Session = Depends(get_db)):
    from src.modules.strategy import portfolio_jobs
    try:return portfolio_jobs.start(db,payload.model_dump())
    except ValueError as exc:raise HTTPException(400,str(exc)) from exc


@router.get('/portfolio-runs/{run_id}')
def read_portfolio_run(run_id: int, db: Session = Depends(get_db)):
    from src.modules.strategy import portfolio_jobs
    try:return portfolio_jobs.read(db,run_id)
    except ValueError as exc:raise HTTPException(404,str(exc)) from exc


@router.post('/portfolio-runs/{run_id}/cancel')
def cancel_portfolio_run(run_id: int, db: Session = Depends(get_db)):
    from src.modules.strategy import portfolio_jobs
    try: portfolio_jobs.read(db,run_id)
    except ValueError as exc: raise HTTPException(404, str(exc)) from exc
    return portfolio_jobs.cancel(run_id)


@router.post("/bindings/{playbook_id}/enabled")
def set_binding_enabled(playbook_id: int, payload: BindingEnabledIn, db: Session = Depends(get_db)):
    from src.platform.persistence.models import StrategyPlaybook
    row = db.get(StrategyPlaybook, playbook_id)
    if row is None:
        raise HTTPException(404, "应用范围不存在")
    revision = db.get(StrategyRevision, row.active_revision_id) if row.active_revision_id else None
    return playbooks.save_playbook({**workflow.policy_payload(row), "enabled": payload.enabled, "source_draft_id": revision.source_draft_id if revision else None}, db)


@router.get("/library")
def library(market: Literal["ALL", "CN", "HK", "US"] = "ALL", include_deleted: bool = False, db: Session = Depends(get_db)):
    from src.modules.strategy import center
    return center.library(db, market, include_deleted)


@router.delete("/library/{draft_id}")
def delete_library(draft_id: int, payload: LibraryDeleteIn, db: Session = Depends(get_db)):
    from src.modules.strategy import center
    try:
        return center.delete_library(db, draft_id, payload.expected_hash, payload.disable_bindings, payload.binding_ids)
    except ValueError as exc:
        db.rollback()
        raise HTTPException(409, str(exc)) from exc


@router.post("/library/{draft_id}/restore")
def restore_library(draft_id: int, db: Session = Depends(get_db)):
    from src.modules.strategy import center
    try:
        return center.restore_library(db, draft_id)
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from exc


@router.post("/library/{draft_id}/apply")
def apply_library(draft_id: int, payload: LibraryApplyIn, db: Session = Depends(get_db)):
    from src.modules.strategy import center
    try:
        return center.apply_library(db, draft_id, payload.model_dump())
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.post("/library/{draft_id}/scan")
def scan_library(draft_id: int, payload: LibraryScanIn, db: Session = Depends(get_db)):
    from src.modules.strategy import center
    try:
        return center.scan(db, draft_id, [row.model_dump() for row in payload.symbols], payload.expected_hash, payload.allow_network)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.get("/backtests")
def list_backtests(draft_id: int | None = None, db: Session = Depends(get_db)):
    from src.modules.strategy import center
    rows = db.query(BacktestRun).filter(BacktestRun.strategy_code.in_(("playbook", "strategy_portfolio"))).order_by(BacktestRun.id.desc()).all()
    return {"items": [center.report_dict(row) for row in rows if draft_id is None or (row.input_snapshot or {}).get("draft_id") == draft_id][:50]}


class ExplainIn(BaseModel):
    model_id: int | None = None


@router.get("/playbooks")
def list_playbooks(db: Session = Depends(get_db)):
    # 每次返回字段目录前先注册用户自定义字段，避免设置页拿到旧字段表
    try:
        from src.modules.strategy import custom_fields as _cf

        _cf.register(_cf.load_definitions(db))
    except Exception:  # noqa: BLE001
        pass
    return playbooks.list_playbooks(db=db)


@router.get("/presets")
def list_presets():
    return playbooks.presets()


@router.post("/playbooks")
def save_playbook(payload: PlaybookIn, db: Session = Depends(get_db)):
    try:
        return playbooks.save_playbook(payload.model_dump(), db=db)
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@router.delete("/playbooks/{playbook_id}")
def delete_playbook(playbook_id: int, db: Session = Depends(get_db)):
    if not playbooks.delete_playbook(playbook_id, db=db):
        raise HTTPException(404, "策略不存在")
    return {"deleted": playbook_id}


@router.post("/check")
def check(payload: CheckIn, db: Session = Depends(get_db)):
    return playbooks.check_symbol(payload.symbol, db=db, market=payload.market)


@router.post("/board")
def board(payload: BoardIn, db: Session = Depends(get_db)):
    return playbooks.board([s for s in payload.symbols if s][:60], db=db)


@router.get("/fields")
def fields():
    return {"fields": FEATURES}


@router.get('/data-audit')
def data_audit(symbol: str = '', db: Session = Depends(get_db)):
    from src.modules.strategy.data_capabilities import audit
    return audit(db,symbol.strip())


@router.post('/reference-data')
def import_reference_data(payload: dict, db: Session = Depends(get_db)):
    from src.modules.strategy.data_capabilities import import_references
    try:return import_references(db,payload.get('records'))
    except (ValueError,KeyError,TypeError) as exc:
        db.rollback()
        raise HTTPException(400,str(exc)) from exc


@router.post("/gate")
async def trade_gate(payload: GateIn, db: Session = Depends(get_db)):
    """买卖前体检:规则 + 形态 + AI(没配 AI 也能出规则结论)。"""
    try:
        return await gate_service.evaluate(
            payload.symbol,
            side=payload.side,
            market=payload.market,
            price=payload.price,
            quantity=payload.quantity,
            use_ai=payload.use_ai,
            model_id=payload.model_id,
            db=db,
        )
    except Exception as exc:  # noqa: BLE001 — 体检失败要给出可读错误
        logger.exception("[策略] 买卖前体检失败")
        raise HTTPException(500, f"体检失败: {exc}")


class ChartWriterIn(BaseModel):
    instruction: str = Field(min_length=1, max_length=3000)
    current: str = Field(default="", max_length=20000)


@router.post("/chart-script/ai")
async def chart_writer(payload: ChartWriterIn, db: Session = Depends(get_db)):
    from src.modules.strategy.chart_writer import write_script
    try:
        return await write_script(db, payload.instruction, payload.current)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except TimeoutError as exc:
        raise HTTPException(504, "AI 编写超时，请重试") from exc
    except Exception:
        logger.warning("[策略] AI 编写请求失败")
        raise HTTPException(502, "AI 编写暂不可用，请检查 AI 服务与模型配置后重试")


class ChartPreviewIn(BaseModel):
    symbol: str = Field(min_length=1, max_length=32)
    market: Literal["CN", "HK", "US"] = "CN"
    instrument: Literal["stock", "index"] = "stock"
    interval: Literal["1d", "1w", "1m"] = "1d"
    script: str = Field(max_length=200000)
    price_only: bool = False
    draft_id: int | None = None
    inputs: dict | None = None


class ChartCompileIn(BaseModel):
    script: str = Field(max_length=200000)


@router.post("/chart-compile")
def chart_compile(payload: ChartCompileIn):
    """只做语法检查：返回诊断 + 标题/类型/参数/绘图概要，不跑行情。"""
    from src.modules.strategy.chart_script import compile_script
    from src.modules.strategy.pine import compile_source as pine_compile_source, is_pine_source

    if is_pine_source(payload.script):
        result = pine_compile_source(payload.script)
        return {
            "ok": result["ok"],
            "engine": "pine",
            "diagnostics": result["diagnostics"],
            "title": result.get("title"),
            "kind": result.get("kind"),
            "warnings": result.get("warnings") or [],
            "inputs": [],
            "plots": [],
        }
    try:
        compile_script(payload.script)
    except ValueError as exc:
        return {
            "ok": False,
            "engine": "v1",
            "diagnostics": [{"line": 1, "column": 1, "message": str(exc)}],
            "title": None,
            "kind": None,
            "warnings": [],
            "inputs": [],
            "plots": [],
        }
    return {
        "ok": True,
        "engine": "v1",
        "diagnostics": [],
        "title": "四语句脚本",
        "kind": "strategy",
        "warnings": [],
        "inputs": [],
        "plots": [],
    }


@router.post("/chart-preview")
def chart_preview(payload: ChartPreviewIn, db: Session = Depends(get_db)):
    from src.modules.strategy.chart_script import (
        chart_bar,
        compile_script,
        series_with_meta,
        strategy_rows,
    )
    from src.modules.strategy.backtest.single import load_bars, network_bars
    from src.modules.strategy.backtest.data_adapter import PriceBar, from_klines
    from src.modules.market.api.klines import _aggregate_klines
    from src.platform.marketdata.collectors.kline_collector import get_index_klines
    from src.platform.marketdata.models import MarketCode
    try:
        compile_script(payload.script)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    days = {"1d": 620, "1w": 1500, "1m": 3000}[payload.interval]
    if payload.instrument == "index":
        bars = from_klines(get_index_klines(payload.symbol, MarketCode(payload.market), days=days))
    elif payload.market == "CN":
        bars = load_bars(payload.symbol, days, market=payload.market)
    else:
        bars = network_bars(payload.symbol, days, market=payload.market)
    if not bars:
        raise HTTPException(404, "当前标的暂无历史行情，请稍后重试或切换标的")
    source = getattr(bars[-1], 'source', '指数行情')
    adjustment = getattr(bars[-1], 'adjustment', 'unknown')
    clean = [PriceBar(**{k: getattr(b, k) for k in PriceBar.__dataclass_fields__}) for b in bars]
    candles = _aggregate_klines(sorted(clean, key=lambda b: b.date), payload.interval)
    meta: dict = {"engine": "v1", "plots": [], "inputs": [], "warnings": []}
    if payload.draft_id:
        draft = db.get(StrategyDraft, payload.draft_id)
        if draft is None or draft.archived_at:
            raise HTTPException(404, "策略草稿已移除")
        rules = draft.payload
        if draft.questions or rules["market"] != payload.market or (rules["scope"] == "stock" and rules["symbol"] != payload.symbol):
            raise HTTPException(400, "请检查策略适用范围及待确认的条件")
        if payload.interval != "1d" or payload.instrument != "stock" or rules.get("timing") == "intraday_preview":
            raise HTTPException(400, "该规则需要已完成的个股日线")
        from src.modules.strategy.rule_engine import evaluate, combine
        ordered = sorted(bars, key=lambda b: b.date)
        buy, sell, avoid = (rules[key] for key in ("buy", "sell", "avoid"))
        try:
            rows = strategy_rows(ordered, rules.get("config", {}), buy + sell + avoid, payload.symbol)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        # 信号只走一个实现：持仓状态机（无买不卖、持仓不加仓），与回测同源
        from src.modules.strategy.chart_script import apply_paired_markers
        apply_paired_markers(rows, buy, sell, avoid)
        points = [{**row, "template_entry": row.get("template_entry") == 1,
                   "template_exit": row.get("template_exit") == 1} for row in rows]
    else:
        try:
            if payload.price_only:
                points, meta = [{} for _ in candles], {"engine": "v1", "plots": [], "inputs": [], "warnings": []}
            else:
                points, meta = series_with_meta(
                    candles,
                    payload.script,
                    symbol=payload.symbol,
                    market=payload.market,
                    interval=payload.interval,
                    inputs=payload.inputs,
                )
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
    return {
        "source": source,
        "adjustment": adjustment,
        "engine": (meta or {}).get("engine", "v1"),
        "plots": (meta or {}).get("plots", []),
        "inputs": (meta or {}).get("inputs", []),
        "warnings": (meta or {}).get("warnings", []),
        "script_title": (meta or {}).get("title"),
        "script_kind": (meta or {}).get("kind"),
        "stats": (meta or {}).get("stats") or {},
        "trades": (meta or {}).get("trades") or [],
        "equity_curve": (meta or {}).get("equity_curve") or [],
        "bars": [chart_bar(bar, row) for bar, row in zip(candles, points)],
    }


class RotationBacktestIn(BaseModel):
    symbol_a: str = Field(min_length=1, max_length=16)
    symbol_b: str = Field(min_length=1, max_length=16)
    method: Literal["ratio_ma", "momentum"] = "ratio_ma"
    lookback: int = Field(default=20, ge=2, le=250)
    rebalance: int = Field(default=5, ge=1, le=60)
    start: str | None = None
    end: str | None = None
    cost_rate: float = Field(default=0.0002, ge=0, le=0.01)
    days: int = Field(default=1400, ge=60, le=5000)


@router.get("/rotation/series")
def rotation_series(
    symbol_a: str,
    symbol_b: str,
    days: int = 1400,
    ma1: int = 20,
    ma2: int = 60,
):
    from src.modules.strategy import rotation

    return rotation.rotation_series(symbol_a, symbol_b, days=days, ma_lengths=(ma1, ma2))


_ROTATION_LAST_KEY = "rotation_last_backtest"


def _run_rotation_backtest(payload: RotationBacktestIn, db: Session) -> tuple[dict, dict | None]:
    from src.modules.strategy import rotation

    result = rotation.rotation_backtest(
        payload.symbol_a,
        payload.symbol_b,
        method=payload.method,
        lookback=payload.lookback,
        rebalance=payload.rebalance,
        start=payload.start,
        end=payload.end,
        cost_rate=payload.cost_rate,
        days=payload.days,
    )
    if result.get("error"):
        return result, None
    request = payload.model_dump(mode="json")
    if not request.get("start"):
        request["start"] = result.get("start") or ""
    if not request.get("end"):
        request["end"] = result.get("end") or ""
    saved_at = datetime.now().astimezone().isoformat(timespec="seconds")
    body = json.dumps(
        {"request": request, "result": result, "saved_at": saved_at},
        ensure_ascii=False,
    )
    row = db.query(AppSettings).filter(AppSettings.key == _ROTATION_LAST_KEY).first()
    if row is None:
        db.add(AppSettings(key=_ROTATION_LAST_KEY, value=body, description="最近一次轮动回测结果"))
    else:
        row.value = body
    db.commit()
    result["saved_at"] = saved_at
    return result, {"result": result, "request": request, "saved_at": saved_at}


@router.get("/rotation/last")
def rotation_last(db: Session = Depends(get_db)):
    """最近一次轮动回测结果；首次没有记录时自动按默认参数回测并保存。"""
    row = db.query(AppSettings).filter(AppSettings.key == _ROTATION_LAST_KEY).first()
    if row and row.value:
        try:
            saved = json.loads(row.value)
            if saved.get("result") and not saved["result"].get("error"):
                return {
                    "result": saved.get("result"),
                    "request": saved.get("request"),
                    "saved_at": saved.get("saved_at") or "",
                }
        except Exception:  # noqa: BLE001
            pass
    default = RotationBacktestIn(
        symbol_a="510880",
        symbol_b="159915",
        method="ratio_ma",
        lookback=60,
        rebalance=5,
        start="2024-01-02",
        cost_rate=0.0002,
        days=1400,
    )
    _result, saved = _run_rotation_backtest(default, db)
    return saved or {"result": None, "request": None, "saved_at": ""}


@router.post("/rotation/backtest")
def rotation_backtest(payload: RotationBacktestIn, db: Session = Depends(get_db)):
    result, _saved = _run_rotation_backtest(payload, db)
    return result


@router.post("/backtest")
def backtest(payload: BacktestIn, db: Session = Depends(get_db)):
    if payload.chart_script is not None and (payload.draft_id or payload.revision_id or any(
        value is not None for value in (payload.buy, payload.sell, payload.avoid)
    )):
        raise HTTPException(400, "一次回测只能选择一种策略来源")
    if payload.draft_id and payload.revision_id:
        raise HTTPException(400, "一次回测只能选择草稿或生效版本")
    revision = db.get(StrategyRevision, payload.revision_id) if payload.revision_id else None
    draft = db.get(StrategyDraft, payload.draft_id) if payload.draft_id else None
    if payload.revision_id and revision is None or payload.draft_id and (draft is None or draft.archived_at):
        raise HTTPException(404, "所选草稿或版本不存在")
    if draft and draft.questions:
        raise HTTPException(400, "请先确认草稿中的问题，回测不能假装已实现这些条件")
    if revision or draft:
        rules = (revision or draft).payload
        if rules.get("market", "CN") != payload.market.upper():
            raise HTTPException(400, "回测市场与所选策略版本不一致")
        if rules.get("scope") == "stock" and rules.get("symbol") != payload.symbol.strip().upper():
            raise HTTPException(400, "个股策略不能用于另一个标的")
    elif payload.chart_script is not None:
        try:
            script_config: dict = {"chart_script": payload.chart_script}
            if payload.inputs:
                script_config["inputs"] = payload.inputs
            rules = workflow.validate_rules({
                "scope": "global", "name": payload.script_name, "market": payload.market,
                "config": script_config,
                "buy": [{"field": "template_entry", "op": "eq", "value": 1}],
                "sell": [{"field": "template_exit", "op": "eq", "value": 1}],
            })
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
    else:
        try:
            rules = workflow.validate_rules({
                "scope": "stock", "symbol": payload.symbol, "market": payload.market,
                "buy": [c.model_dump() for c in payload.buy] if payload.buy is not None else DEFAULT_BUY,
                "sell": [c.model_dump() for c in payload.sell] if payload.sell is not None else DEFAULT_SELL,
                "avoid": [c.model_dump() for c in payload.avoid] if payload.avoid is not None else [],
            })
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
    if rules.get("timing") == "intraday_preview":
        raise HTTPException(400, "盘中暂态规则不能用日线收盘回测验证")
    costs = {key: getattr(payload, key) for key in ("commission_rate", "min_commission", "stamp_duty_rate", "transfer_fee_rate", "slippage_bps")}
    row = BacktestRun(
        status="running", strategy_code="playbook", strategy_version=str(revision.version) if revision else "draft",
        market=payload.market, start_date=payload.start_date or payload.start or "", end_date=payload.end_date or payload.end or "",
        config={"days": payload.days, "initial_capital": payload.initial_capital, **costs},
        input_snapshot={"rules": rules, "rules_hash": workflow.rules_hash(rules), "draft_id": draft.id if draft else None, "revision_id": revision.id if revision else None, "symbol": payload.symbol},
        started_at=workflow.now(),
    )
    db.add(row)
    # Store the queued/running identity before slow data collection; do not hold
    # SQLite's writer lock throughout a historical run or a network fallback.
    db.commit()
    try:
        result = run_single_backtest(
            payload.symbol,
            buy=rules["buy"], sell=rules["sell"], avoid=rules["avoid"],
            days=payload.days,
            market=payload.market,
            start=payload.start_date or payload.start, end=payload.end_date or payload.end,
            initial_capital=payload.initial_capital, cost_model=CostModel(CostConfig(**costs)),
            config=rules.get('config'),
        )
        result.update(backtest_id=row.id, draft_id=draft.id if draft else None, revision_id=revision.id if revision else None, rules_hash=workflow.rules_hash(rules), rules_snapshot=rules)
        row.status = "failed" if result.get("error") else "succeeded"
        row.error_message = result.get("error", "")
        row.result = result
        row.start_date = result.get("start", row.start_date)
        row.end_date = result.get("end", row.end_date)
        row.input_snapshot = {**row.input_snapshot, "data_info": result.get("data_info", {})}
        row.finished_at = workflow.now()
        db.commit()
        return result
    except Exception as exc:
        row.status, row.error_message, row.finished_at = "failed", str(exc)[:1000], workflow.now()
        db.commit()
        logger.exception("[策略] 回测失败")
        raise HTTPException(400, "回测失败，检查日期范围、可用数据和交易成本参数") from exc


@router.get("/backtests/{run_id}")
def get_backtest(run_id: int, db: Session = Depends(get_db)):
    row = db.get(BacktestRun, run_id)
    if row is None:
        raise HTTPException(404, "回测记录不存在")
    return {"id": row.id, "backtest_id": row.id, "status": row.status, "config": row.config, "input_snapshot": row.input_snapshot, "result": row.result, "error": row.error_message}


@router.get("/drafts")
def list_drafts(symbol: str = "", market: str = "CN", db: Session = Depends(get_db)):
    query = db.query(StrategyDraft).filter(StrategyDraft.market == market.upper(), StrategyDraft.archived_at.is_(None))
    if symbol:
        query = query.filter(StrategyDraft.symbol.in_((symbol.strip().upper(), "")))
    return {"items": [workflow.draft_dict(row) for row in query.order_by(StrategyDraft.updated_at.desc()).limit(100)]}


@router.post("/drafts")
def save_draft(payload: DraftIn, db: Session = Depends(get_db)):
    try:
        return workflow.save_draft(db, payload.model_dump())
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


class CustomFieldIn(BaseModel):
    key: str = Field(min_length=1, max_length=64)
    label: str = Field(min_length=1, max_length=64)
    expr: str = Field(min_length=1, max_length=2000)
    unit: str = ""
    group: str = "自定义"
    kind: str = "number"
    description: str = ""


class CustomFieldsIn(BaseModel):
    items: list[CustomFieldIn] = []


class CustomFieldPreviewIn(BaseModel):
    expr: str = Field(min_length=1, max_length=2000)
    symbol: str = "000001"
    market: Literal["CN", "HK", "US"] = "CN"
    days: int = 20


class CustomFieldAIIn(BaseModel):
    text: str = Field(min_length=1, max_length=2000)
    symbol: str = "000001"
    market: Literal["CN", "HK", "US"] = "CN"


@router.post("/custom-fields/ai")
async def ai_custom_field(payload: CustomFieldAIIn, db: Session = Depends(get_db)):
    """用一句中文描述生成字段表达式（内置字段 + 内置函数），并试算一遍。"""
    import asyncio

    from src.modules.strategy import custom_fields
    from src.platform.ai.ai_failover import get_configured_failover_client

    custom_fields.register(custom_fields.load_definitions(db))
    from src.modules.strategy.patterns import FEATURES

    catalog = "、".join(f"{f['key']}({f.get('label') or f['key']})" for f in FEATURES if f.get("key") not in ("template_entry", "template_exit"))
    system = (
        "把用户的一句话需求写成一个派生字段表达式。只输出 JSON 对象，不要解释："
        '{"key":"snake_case","label":"中文名","unit":"%(或元/天/倍/空)","expr":"表达式","description":"一句话说明"}。'
        "表达式运行在每个交易日的序列上。可用函数："
        "last_when(条件,值)、bars_since(条件)、shift(序列,n)、roll_mean/roll_max/roll_min(序列,n)、"
        "where(条件,a,b)、abs、四则运算与比较运算。"
        "【关键约束】where/abs/min/max 的参数可以是标量，也可以是序列（例如 where(x>=2, y, 0) 合法）；"
        "但只能用上面列出的函数，不能用 python 的 sum/len/if 语句或列表推导。"
        "【字段语义】pullback_from_limit_pct 是「相对涨停价的回撤」，用当日最低价算，恒为正数；"
        "若你要的是相对涨停价的涨跌幅，请自己写 (close - limit_up_price) / limit_up_price * 100。"
        "days_since_limit_up：0 表示当天涨停，1 表示昨天；从未涨停时为 null。"
        "【示例】涨停后第 2-4 日相对涨停价的涨跌幅："
        "where(days_since_limit_up >= 2, where(days_since_limit_up <= 4, (close - limit_up_price) / limit_up_price * 100, null), null)。"
        "只能用下面的字段：" + catalog +
        "。不要编造字段名。"
    )
    timeout_s = 90.0
    try:
        content = await asyncio.wait_for(
            get_configured_failover_client(db, None).chat(system, payload.text[:2000], temperature=0.1),
            timeout=timeout_s,
        )
    except asyncio.TimeoutError as exc:
        raise HTTPException(504, "AI 生成字段超时，请稍后重试") from exc

    import json as _json

    def _normalize_expr(expr: str) -> str:
        return (expr or "").replace("null", "None").replace("true", "True").replace("false", "False")

    def _extract_json(text: str) -> dict | None:
        body = (text or "").strip()
        if body.startswith("```"):
            lines = body.splitlines()
            if lines and lines[0].startswith("```"):
                lines = lines[1:]
            if lines and lines[-1].strip().startswith("```"):
                lines = lines[:-1]
            body = chr(10).join(lines).strip()
        start, end = body.find("{"), body.rfind("}")
        if start < 0 or end <= start:
            return None
        try:
            value = _json.loads(body[start:end + 1])
            return value if isinstance(value, dict) else None
        except Exception:  # noqa: BLE001
            return None

    item = _extract_json(content or "")
    if item is None:
        # 再要一次，明确"只输出一行 JSON"
        try:
            retry = await asyncio.wait_for(
                get_configured_failover_client(db, None).chat(
                    system + " 现在只输出一行 JSON，不要任何解释或代码块标记。",
                    payload.text[:2000],
                    temperature=0,
                ),
                timeout=60,
            )
            item = _extract_json(retry or "")
        except Exception:  # noqa: BLE001
            item = None
    if item is None:
        raise HTTPException(400, "AI 没有返回可解析的字段定义，请换个说法再试")

    try:
        definition = custom_fields.validate_definition(
            {
                "key": item.get("key"),
                "label": item.get("label") or item.get("key"),
                "unit": item.get("unit") or "",
                "expr": _normalize_expr(item.get("expr")),
                "description": item.get("description") or payload.text,
            },
            [],
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc

    # 立刻试算一遍，公式引用错字段/除零等问题在这里暴露
    from src.modules.strategy.backtest.single import load_bars
    from src.modules.strategy.chart_script import strategy_rows

    bars = load_bars(payload.symbol, 180, market=payload.market)
    points = []
    if bars:
        rows = strategy_rows(bars, {}, [], payload.symbol)
        errors: list = []
        rows = custom_fields.apply(rows, [definition], bars, errors)
        if errors:
            raise HTTPException(400, f"AI 生成的表达式无法执行：{errors[0]['error']}")
        values = [row.get(definition["key"]) for row in rows]
        if not any(value is not None for value in values):
            raise HTTPException(400, "AI 生成的表达式在最近行情上算不出任何值，请补充说明后重试")
        points = [
            {"date": bar.date, "close": bar.close, "value": rows[index].get("preview_value", rows[index].get(definition["key"]))}
            for index, bar in enumerate(bars)
        ][-10:]
    return {"item": definition, "points": points}


@router.post("/custom-fields/preview")
def preview_custom_field(payload: CustomFieldPreviewIn, db: Session = Depends(get_db)):
    """试算一个字段表达式：用真实行情算最近 N 天，确认公式写得对不对。"""
    from src.modules.strategy import custom_fields
    from src.modules.strategy.backtest.single import load_bars
    from src.modules.strategy.chart_script import strategy_rows

    custom_fields.register(custom_fields.load_definitions(db))
    bars = load_bars(payload.symbol, max(150, payload.days + 60), market=payload.market)
    if not bars:
        raise HTTPException(404, "该标的没有本地行情，无法试算")
    rows = strategy_rows(bars, {}, [], payload.symbol)
    definition = custom_fields.validate_definition(
        {"key": "preview_value", "label": "预览", "expr": payload.expr}, []
    )
    errors: list = []
    rows = custom_fields.apply(rows, [definition], bars, errors)
    if errors:
        raise HTTPException(400, f"表达式执行失败：{errors[0]['error']}")
    days = max(1, min(120, int(payload.days)))
    points = [
        {"date": bar.date, "close": bar.close, "value": rows[index].get("preview_value")}
        for index, bar in enumerate(bars)
    ][-days:]
    return {"symbol": payload.symbol, "points": points}


@router.get("/custom-fields")
def list_custom_fields(db: Session = Depends(get_db)):
    from src.modules.strategy import custom_fields

    items = custom_fields.load_definitions(db)
    custom_fields.register(items)
    return {"items": items}


@router.put("/custom-fields")
def save_custom_fields(payload: CustomFieldsIn, db: Session = Depends(get_db)):
    from src.modules.strategy import custom_fields

    try:
        items = custom_fields.save_definitions(db, [item.model_dump() for item in payload.items])
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    custom_fields.register(items)
    return {"items": items}


@router.post("/drafts/ai")
async def ai_draft(payload: AIDraftIn, db: Session = Depends(get_db)):
    import asyncio

    try:
        return await workflow.generate_draft(db, payload.model_dump())
    except asyncio.TimeoutError as exc:
        raise HTTPException(504, "AI 生成超时，请精简描述后重试（生成完整规则通常需要 30-60 秒）") from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except Exception as exc:
        logger.exception("[策略] AI 草稿生成失败")
        raise HTTPException(502, "AI 草稿生成失败，请重试或手工定义规则") from exc


@router.post("/drafts/{draft_id}/activate")
def activate_draft(draft_id: int, db: Session = Depends(get_db)):
    try:
        return workflow.activate_draft(db, draft_id)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.get("/revisions")
def list_revisions(symbol: str = "", market: str = "CN", scope: str = "", db: Session = Depends(get_db)):
    query = db.query(StrategyRevision).filter(StrategyRevision.market == market.upper())
    if symbol:
        query = query.filter(StrategyRevision.symbol.in_((symbol.strip().upper(), "")))
    if scope:
        query = query.filter(StrategyRevision.scope == scope)
    return {"items": [workflow.revision_dict(row) for row in query.order_by(StrategyRevision.created_at.desc(), StrategyRevision.id.desc()).limit(100)]}


@router.post("/decisions")
async def create_decision(payload: GateIn, db: Session = Depends(get_db)):
    try:
        return await workflow.create_decision(db, payload.model_dump())
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.get("/decisions")
def list_decisions(symbol: str = "", market: str = "CN", account_id: int | None = None, limit: int = 20, draft_id: int | None = None, db: Session = Depends(get_db)):
    query = db.query(StrategyDecision)
    if market.upper() != "ALL":
        query = query.filter(StrategyDecision.market == market.upper())
    if draft_id is not None:
        query = query.filter(StrategyDecision.revision_id.in_(db.query(StrategyRevision.id).filter(StrategyRevision.source_draft_id == draft_id)))
    if symbol:
        query = query.filter(StrategyDecision.symbol == symbol.strip().upper())
    if account_id is not None:
        query = query.filter(StrategyDecision.account_id == account_id)
    return {"items": [workflow.decision_dict(row) for row in query.order_by(StrategyDecision.created_at.desc(), StrategyDecision.id.desc()).limit(max(1, min(limit, 100)))]}


@router.get("/decisions/{decision_id}")
def get_decision(decision_id: int, db: Session = Depends(get_db)):
    row = db.get(StrategyDecision, decision_id)
    if row is None:
        raise HTTPException(404, "检查记录不存在")
    return workflow.decision_dict(row)


@router.post("/decisions/{decision_id}/exception")
def decision_exception(decision_id: int, payload: ExceptionIn, db: Session = Depends(get_db)):
    try:
        return workflow.add_exception(db, decision_id, payload.reason)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.post("/decisions/{decision_id}/explain")
async def explain_decision(decision_id: int, payload: ExplainIn, db: Session = Depends(get_db)):
    try:
        return await workflow.explain_decision(db, decision_id, payload.model_id)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.post("/decisions/{decision_id}/link")
def decision_link(decision_id: int, payload: LinkIn, db: Session = Depends(get_db)):
    try:
        return workflow.link_trade(db, decision_id, payload.trade_id)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


# ── 内置策略模板：可查看、可 fork 成草稿 ────────────────────────────────


@router.get("/templates")
def template_catalog() -> dict:
    """列出内置模板的真实条件、参数与加分项，供前端展示与 fork。"""
    from src.modules.strategy.factor_engine import CATALOG

    items = [
        {
            "id": spec["id"],
            "name": spec.get("name") or spec["id"],
            "description": spec.get("description") or "",
            "tags": spec.get("tags") or [],
            "module": spec.get("module") or "",
            "params": spec.get("params") or [],
            "scoring": spec.get("scoring") or {},
            "stop_loss": spec.get("stop_loss"),
            "max_hold_days": spec.get("max_hold_days"),
        }
        for spec in CATALOG.get("strategies") or []
    ]
    return {"items": items, "total": len(items), "factor_version": CATALOG.get("version")}


class TemplateForkRequest(BaseModel):
    scope: Literal["global", "stock"] = "global"
    symbol: str = ""
    name: str | None = None
    market: str = "CN"
    params: dict[str, Any] = Field(default_factory=dict)


@router.post("/templates/{template_id}/fork")
def template_fork(
    template_id: str,
    payload: TemplateForkRequest,
    db: Session = Depends(get_db),
) -> dict:
    """把内置模板 fork 成可编辑草稿；内置定义本身永不修改。"""
    from src.modules.strategy.factor_engine import CATALOG

    specs = {spec["id"]: spec for spec in CATALOG.get("strategies") or []}
    spec = specs.get(template_id)
    if spec is None:
        raise HTTPException(404, "模板不存在")
    defaults = {param["id"]: param.get("default") for param in spec.get("params") or []}
    params = {**defaults, **(payload.params or {})}
    config: dict[str, Any] = {"template_id": template_id, "params": params}
    if spec.get("scoring"):
        config["scoring"] = dict(spec["scoring"])
    body = {
        "scope": payload.scope,
        "symbol": payload.symbol,
        "market": payload.market,
        "name": payload.name or f"{spec.get('name') or template_id}（副本）",
        "note": f"由内置模板「{spec.get('name') or template_id}」fork：{spec.get('description') or ''}"[:2000],
        "enabled": True,
        "buy": [],
        "sell": [],
        "avoid": [],
        "config": config,
    }
    try:
        draft = workflow.save_draft(db, body)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"ok": True, "template_id": template_id, "draft": draft}
