from sqlalchemy import (
    JSON,
    Boolean,
    Column,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    event,
)
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func

from src.platform.persistence.database import Base


class AIService(Base):
    """AI 服务商（base_url + api_key）"""

    __tablename__ = "ai_services"

    id = Column(Integer, primary_key=True, autoincrement=True)
    name = Column(String, nullable=False)  # "OpenAI", "智谱", "DeepSeek"
    base_url = Column(String, nullable=False)
    api_key = Column(String, default="")
    created_at = Column(DateTime, server_default=func.now())

    models = relationship(
        "AIModel", back_populates="service", cascade="all, delete-orphan"
    )


class AIModel(Base):
    """AI 模型（属于某个服务商）"""

    __tablename__ = "ai_models"

    id = Column(Integer, primary_key=True, autoincrement=True)
    name = Column(String, nullable=False)  # 显示名，如 "GLM-4-Flash"
    service_id = Column(
        Integer, ForeignKey("ai_services.id", ondelete="CASCADE"), nullable=False
    )
    model = Column(String, nullable=False)  # 实际模型标识，如 "glm-4-flash"
    is_default = Column(Boolean, default=False)
    created_at = Column(DateTime, server_default=func.now())

    service = relationship("AIService", back_populates="models")


class NotifyChannel(Base):
    __tablename__ = "notify_channels"

    id = Column(Integer, primary_key=True, autoincrement=True)
    name = Column(String, nullable=False)
    type = Column(String, nullable=False)  # "telegram"
    config = Column(JSON, default={})  # {"bot_token": "...", "chat_id": "..."}
    enabled = Column(Boolean, default=True)
    is_default = Column(Boolean, default=False)
    created_at = Column(DateTime, server_default=func.now())


class Account(Base):
    """交易账户"""

    __tablename__ = "accounts"

    id = Column(Integer, primary_key=True, autoincrement=True)
    name = Column(String, nullable=False)  # 账户名称，如 "招商证券"、"华泰证券"
    available_funds = Column(Float, default=0)  # 可用资金
    enabled = Column(Boolean, default=True)
    # 账户策略：aggr=激进, steady=稳健, 空=未设置（保持原有行为）
    strategy_type = Column(String, default="")
    # 风控参数：max_single_weight / min_positions / stop_loss_pct / take_profit_pct
    risk_policy = Column(JSON, default={})
    # 资金计划：dca_enabled / dca_amount / dca_frequency / dca_day 等
    capital_plan = Column(JSON, default={})
    # 费用参数：commission_rate / min_commission / stamp_duty_rate / transfer_fee_rate
    fee_policy = Column(JSON, default={})
    # 红利账户是否默认把现金分红再投资
    dividend_reinvest = Column(Boolean, default=True)
    created_at = Column(DateTime, server_default=func.now())
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())

    positions = relationship(
        "Position", back_populates="account", cascade="all, delete-orphan"
    )


class Stock(Base):
    __tablename__ = "stocks"

    id = Column(Integer, primary_key=True, autoincrement=True)
    symbol = Column(String, nullable=False)
    name = Column(String, nullable=False)
    market = Column(String, nullable=False)  # CN / HK / US
    # 以下字段已废弃，持仓信息移至 Position 表
    cost_price = Column(Float, nullable=True)
    quantity = Column(Integer, nullable=True)
    invested_amount = Column(Float, nullable=True)
    sort_order = Column(Integer, default=0)
    group_name = Column(String, default="")  # 自选分组名,空串=未分组
    created_at = Column(DateTime, server_default=func.now())
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())

    agents = relationship(
        "StockAgent", back_populates="stock", cascade="all, delete-orphan"
    )
    positions = relationship(
        "Position", back_populates="stock", cascade="all, delete-orphan"
    )


class Position(Base):
    """持仓记录（多账户多股票）"""

    __tablename__ = "positions"
    __table_args__ = (
        UniqueConstraint("account_id", "stock_id", name="uq_account_stock"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    account_id = Column(
        Integer, ForeignKey("accounts.id", ondelete="CASCADE"), nullable=False
    )
    stock_id = Column(
        Integer, ForeignKey("stocks.id", ondelete="CASCADE"), nullable=False
    )
    cost_price = Column(Float, nullable=False)  # 成本价
    quantity = Column(Integer, nullable=False)  # 持仓数量
    invested_amount = Column(Float, nullable=True)  # 投入资金（用于盘中监控）
    sort_order = Column(Integer, default=0)
    trading_style = Column(
        String, default="swing"
    )  # short: 短线, swing: 波段, long: 长线
    # 个股风控线（仅作为 AI 上下文与手动创建提醒的依据，不自动下单/建提醒）
    stop_loss_price = Column(Float, nullable=True)
    take_profit_price = Column(Float, nullable=True)
    created_at = Column(DateTime, server_default=func.now())
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())

    account = relationship("Account", back_populates="positions")
    stock = relationship("Stock", back_populates="positions")


class StockAgent(Base):
    """多对多: 每只股票可被多个 Agent 监控"""

    __tablename__ = "stock_agents"
    __table_args__ = (
        UniqueConstraint("stock_id", "agent_name", name="uq_stock_agent"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    stock_id = Column(
        Integer, ForeignKey("stocks.id", ondelete="CASCADE"), nullable=False
    )
    agent_name = Column(String, nullable=False)
    schedule = Column(String, default="")
    ai_model_id = Column(
        Integer, ForeignKey("ai_models.id", ondelete="SET NULL"), nullable=True
    )
    notify_channel_ids = Column(JSON, default=[])
    created_at = Column(DateTime, server_default=func.now())

    stock = relationship("Stock", back_populates="agents")


class AgentConfig(Base):
    __tablename__ = "agent_configs"

    id = Column(Integer, primary_key=True, autoincrement=True)
    name = Column(String, unique=True, nullable=False)
    display_name = Column(String, nullable=False)
    description = Column(String, default="")
    kind = Column(String, default="workflow")  # workflow / capability
    visible = Column(Boolean, default=True)
    lifecycle_status = Column(String, default="active")  # active / deprecated
    replaced_by = Column(String, default="")
    display_order = Column(Integer, default=0)
    enabled = Column(Boolean, default=True)
    schedule = Column(String, default="")
    # 执行模式: batch=批量(多只股票一起分析发送) / single=单只(逐只分析发送，实时性高)
    execution_mode = Column(String, default="batch")
    ai_model_id = Column(
        Integer, ForeignKey("ai_models.id", ondelete="SET NULL"), nullable=True
    )
    notify_channel_ids = Column(JSON, default=[])
    config = Column(JSON, default={})
    created_at = Column(DateTime, server_default=func.now())
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())


class AgentRun(Base):
    __tablename__ = "agent_runs"

    id = Column(Integer, primary_key=True, autoincrement=True)
    agent_name = Column(String, nullable=False)
    status = Column(String, nullable=False)  # running / success / failed
    trace_id = Column(String, default="")
    trigger_source = Column(String, default="")  # schedule / manual / api
    notify_attempted = Column(Boolean, default=False)
    notify_sent = Column(Boolean, default=False)
    context_chars = Column(Integer, default=0)
    model_label = Column(String, default="")
    result = Column(String, default="")
    error = Column(String, default="")
    duration_ms = Column(Integer, default=0)
    created_at = Column(DateTime, server_default=func.now())


class LogEntry(Base):
    __tablename__ = "log_entries"
    __table_args__ = (
        Index("ix_log_entries_time_id", "timestamp", "id"),
        Index("ix_log_entries_trace", "trace_id"),
        Index("ix_log_entries_agent_event", "agent_name", "event"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    timestamp = Column(DateTime, nullable=False)
    level = Column(String, nullable=False)
    logger_name = Column(String, default="")
    message = Column(String, default="")
    trace_id = Column(String, default="")
    run_id = Column(String, default="")
    agent_name = Column(String, default="")
    event = Column(String, default="")
    tags = Column(JSON, default={})
    notify_status = Column(String, default="")
    notify_reason = Column(String, default="")
    created_at = Column(DateTime, server_default=func.now())


class AppSettings(Base):
    __tablename__ = "app_settings"

    id = Column(Integer, primary_key=True, autoincrement=True)
    key = Column(String, unique=True, nullable=False)
    value = Column(String, default="")
    description = Column(String, default="")


class DataSource(Base):
    """数据源配置（新闻、K线图、行情）"""

    __tablename__ = "data_sources"

    id = Column(Integer, primary_key=True, autoincrement=True)
    name = Column(String, nullable=False)  # "雪球资讯"
    type = Column(
        String, nullable=False
    )  # "news" / "chart" / "quote" / "kline" / "capital_flow"
    provider = Column(String, nullable=False)  # "xueqiu" / "eastmoney" / "tencent"
    config = Column(JSON, default={})  # 配置参数
    enabled = Column(Boolean, default=True)
    priority = Column(Integer, default=0)  # 越小优先级越高
    supports_batch = Column(Boolean, default=False)  # 是否支持批量查询
    test_symbols = Column(JSON, default=[])  # 测试用股票代码列表
    created_at = Column(DateTime, server_default=func.now())


class NewsCache(Base):
    """新闻缓存（用于去重）"""

    __tablename__ = "news_cache"
    __table_args__ = (
        UniqueConstraint("source", "external_id", name="uq_news_source_external"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    source = Column(String, nullable=False)  # "cls" / "eastmoney"
    external_id = Column(String, nullable=False)  # 来源侧 ID
    title = Column(String, nullable=False)
    content = Column(String, default="")
    publish_time = Column(DateTime, nullable=False)
    symbols = Column(JSON, default=[])  # 关联股票代码列表
    importance = Column(Integer, default=0)  # 0-3 重要性
    created_at = Column(DateTime, server_default=func.now())


class NotifyThrottle(Base):
    """通知节流记录（防止同一股票短时间内重复通知）"""

    __tablename__ = "notify_throttle"
    __table_args__ = (
        UniqueConstraint("agent_name", "stock_symbol", name="uq_agent_stock_throttle"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    agent_name = Column(String, nullable=False)
    stock_symbol = Column(String, nullable=False)
    last_notify_at = Column(DateTime, nullable=False)
    notify_count = Column(Integer, default=1)  # 当日通知次数


class AnalysisHistory(Base):
    """分析历史记录（盘后分析、盘前分析等）"""

    __tablename__ = "analysis_history"
    __table_args__ = (
        UniqueConstraint(
            "agent_name", "stock_symbol", "analysis_date", name="uq_agent_stock_date"
        ),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    agent_name = Column(String, nullable=False)  # "daily_report" / "premarket_outlook"
    stock_symbol = Column(String, nullable=False)  # 股票代码，"*" 表示全部
    analysis_date = Column(String, nullable=False)  # 分析日期 "YYYY-MM-DD"
    title = Column(String, default="")  # 分析标题
    content = Column(String, nullable=False)  # AI 分析结果
    raw_data = Column(JSON, default={})  # 原始数据快照
    agent_kind_snapshot = Column(String, default="workflow")
    created_at = Column(DateTime, server_default=func.now())
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())


class MarketReviewReport(Base):
    """市场全景 AI 复盘报告历史。"""

    __tablename__ = "market_review_reports"
    __table_args__ = (
        Index("ix_market_review_mode_created", "mode", "created_at"),
        Index("ix_market_review_trade_date", "trade_date"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    mode = Column(String, nullable=False, default="daily")  # daily / weekend
    trade_date = Column(String, nullable=False, default="")
    news_cutoff = Column(String, nullable=False, default="")
    title = Column(String, nullable=False, default="")
    one_line = Column(String, nullable=False, default="")
    report_json = Column(Text, nullable=False, default="{}")
    evidence_json = Column(Text, nullable=False, default="{}")
    evidence_hash = Column(String, nullable=False, default="")
    model = Column(String, nullable=False, default="")
    prompt_version = Column(String, nullable=False, default="")
    source_count = Column(Integer, nullable=False, default=0)
    created_at = Column(DateTime, server_default=func.now())


class IntradayMovementEvent(Base):
    """全市场盘中异动事件：规则扫描、分钟 K 确认、冷却去重后的持久记录。"""

    __tablename__ = "intraday_movement_events"
    __table_args__ = (
        UniqueConstraint("event_key", name="uq_intraday_movement_event_key"),
        Index("ix_intraday_movement_date_created", "trade_date", "created_at"),
        Index("ix_intraday_movement_symbol", "symbol"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    event_key = Column(String(96), nullable=False)
    trade_date = Column(String(16), nullable=False)
    symbol = Column(String(16), nullable=False)
    name = Column(String(64), nullable=False, default="")
    sector = Column(String(64), nullable=False, default="")
    event_type = Column(String(32), nullable=False)
    direction = Column(String(16), nullable=False, default="opportunity")  # opportunity / risk
    level = Column(String(16), nullable=False, default="normal")
    title = Column(String(160), nullable=False, default="")
    summary = Column(Text, nullable=False, default="")
    price = Column(Float, nullable=True)
    change_pct = Column(Float, nullable=True)
    move_pct = Column(Float, nullable=True)
    amount = Column(Float, nullable=True)
    score = Column(Integer, nullable=False, default=0)
    confirmed = Column(Boolean, nullable=False, default=False)
    kline_note = Column(String(160), nullable=False, default="")
    metrics = Column(JSON, default=dict)
    notified = Column(Boolean, nullable=False, default=False)
    notify_error = Column(String(200), nullable=False, default="")
    is_read = Column(Boolean, nullable=False, default=False)
    is_muted = Column(Boolean, nullable=False, default=False)
    created_at = Column(DateTime, server_default=func.now())


class StockContextSnapshot(Base):
    """按股票/日期保存结构化上下文快照（用于跨天记忆）"""

    __tablename__ = "stock_context_snapshots"
    __table_args__ = (
        UniqueConstraint(
            "symbol",
            "market",
            "snapshot_date",
            "context_type",
            name="uq_stock_context_snapshot",
        ),
        Index(
            "ix_stock_context_symbol_date",
            "symbol",
            "market",
            "snapshot_date",
        ),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    symbol = Column(String, nullable=False)
    market = Column(String, nullable=False)  # CN/HK/US
    snapshot_date = Column(String, nullable=False)  # YYYY-MM-DD
    context_type = Column(String, nullable=False)  # premarket_outlook/daily_report/...
    payload = Column(JSON, default={})
    quality = Column(JSON, default={})
    created_at = Column(DateTime, server_default=func.now())


class NewsTopicSnapshot(Base):
    """新闻主题快照（按日期和窗口聚合）"""

    __tablename__ = "news_topic_snapshots"
    __table_args__ = (
        UniqueConstraint(
            "snapshot_date",
            "window_days",
            name="uq_news_topic_snapshot_date_window",
        ),
        Index("ix_news_topic_snapshot_date", "snapshot_date"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    snapshot_date = Column(String, nullable=False)  # YYYY-MM-DD
    window_days = Column(Integer, nullable=False, default=7)
    symbols = Column(JSON, default=[])
    summary = Column(String, default="")
    topics = Column(JSON, default=[])
    sentiment = Column(String, default="neutral")
    coverage = Column(JSON, default={})
    created_at = Column(DateTime, server_default=func.now())


class AgentContextRun(Base):
    """每次 Agent 执行时使用的上下文摘要"""

    __tablename__ = "agent_context_runs"
    __table_args__ = (
        Index("ix_agent_context_agent_date", "agent_name", "analysis_date"),
        Index("ix_agent_context_stock_date", "stock_symbol", "analysis_date"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    agent_name = Column(String, nullable=False)
    stock_symbol = Column(String, nullable=False, default="*")
    analysis_date = Column(String, nullable=False)  # YYYY-MM-DD
    context_payload = Column(JSON, default={})
    quality = Column(JSON, default={})
    created_at = Column(DateTime, server_default=func.now())


class AgentPredictionOutcome(Base):
    """建议后验评估记录（用于回放与效果统计）"""

    __tablename__ = "agent_prediction_outcomes"
    __table_args__ = (
        Index(
            "ix_prediction_agent_stock_date",
            "agent_name",
            "stock_symbol",
            "prediction_date",
        ),
        Index("ix_prediction_status_horizon", "outcome_status", "horizon_days"),
        Index("ix_prediction_group_horizon", "prediction_group_id", "horizon_days"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    agent_name = Column(String, nullable=False)
    stock_symbol = Column(String, nullable=False)
    stock_market = Column(String, nullable=False, default="CN")
    prediction_date = Column(String, nullable=False)  # YYYY-MM-DD
    horizon_days = Column(Integer, nullable=False, default=1)  # 1/5/10...
    # 同一次建议的各 horizon 共用 UUID；历史记录为空时由查询侧兼容聚合。
    prediction_group_id = Column(String, nullable=True)
    # 旧数据按自然日评估；新写入统一按实际 K 线交易日评估。
    horizon_unit = Column(String, nullable=False, default="trading_days")
    action = Column(String, nullable=False, default="watch")
    action_label = Column(String, nullable=False, default="观望")
    confidence = Column(Float, nullable=True)
    trigger_price = Column(Float, nullable=True)
    outcome_price = Column(Float, nullable=True)
    outcome_return_pct = Column(Float, nullable=True)
    outcome_status = Column(String, nullable=False, default="pending")
    meta = Column(JSON, default={})
    evaluated_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, server_default=func.now())


class StockSuggestion(Base):
    """股票建议池 - 汇总各 Agent 建议"""

    __tablename__ = "stock_suggestions"

    id = Column(Integer, primary_key=True, autoincrement=True)
    stock_symbol = Column(String, nullable=False, index=True)
    stock_market = Column(String, nullable=False, default="CN", index=True)
    stock_name = Column(String, default="")

    # 建议内容
    action = Column(
        String, nullable=False
    )  # buy/add/reduce/sell/hold/watch/alert/avoid
    action_label = Column(
        String, nullable=False
    )  # 中文标签：建仓/加仓/减仓/清仓/持有/观望
    signal = Column(String, default="")  # 信号描述
    reason = Column(String, default="")  # 建议理由

    # 来源追踪
    agent_name = Column(
        String, nullable=False
    )  # intraday_monitor/daily_report/premarket_outlook
    agent_label = Column(String, default="")  # 盘中监测/盘后日报/盘前分析

    # 上下文信息
    prompt_context = Column(String, default="")  # Prompt 上下文摘要
    ai_response = Column(String, default="")  # AI 原始响应

    # 元数据（输入快照/触发原因等）
    meta = Column(JSON, default={})

    # 时间信息
    created_at = Column(DateTime, server_default=func.now())
    expires_at = Column(DateTime, nullable=True)  # 建议过期时间

    # 索引：按市场+股票+时间快速查询
    __table_args__ = (
        Index(
            "ix_suggestion_market_symbol_time",
            "stock_market",
            "stock_symbol",
            "created_at",
        ),
        Index("ix_suggestion_market_expires", "stock_market", "expires_at"),
    )


class EntryCandidate(Base):
    """入场候选榜快照（按天去重，可追溯来源建议与证据）。"""

    __tablename__ = "entry_candidates"
    __table_args__ = (
        UniqueConstraint(
            "stock_symbol",
            "stock_market",
            "snapshot_date",
            name="uq_entry_candidate_stock_date",
        ),
        Index("ix_entry_candidate_score_date", "snapshot_date", "score"),
        Index("ix_entry_candidate_status_updated", "status", "updated_at"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    stock_symbol = Column(String, nullable=False)
    stock_market = Column(String, nullable=False, default="CN")
    stock_name = Column(String, default="")
    snapshot_date = Column(String, nullable=False)  # YYYY-MM-DD
    status = Column(String, default="active")  # active / inactive / invalidated
    score = Column(Float, nullable=False, default=0)
    confidence = Column(Float, nullable=True)
    action = Column(String, nullable=False, default="watch")
    action_label = Column(String, nullable=False, default="观望")
    signal = Column(String, default="")
    reason = Column(String, default="")
    candidate_source = Column(String, nullable=False, default="watchlist")  # watchlist / market_scan
    strategy_tags = Column(JSON, default=[])
    is_holding_snapshot = Column(Boolean, default=False)
    plan_quality = Column(Integer, default=0)  # 0-100
    entry_low = Column(Float, nullable=True)
    entry_high = Column(Float, nullable=True)
    stop_loss = Column(Float, nullable=True)
    target_price = Column(Float, nullable=True)
    invalidation = Column(String, default="")
    source_agent = Column(String, default="")
    source_suggestion_id = Column(Integer, nullable=True)
    source_trace_id = Column(String, default="")
    evidence = Column(JSON, default=[])
    plan = Column(JSON, default={})
    meta = Column(JSON, default={})
    created_at = Column(DateTime, server_default=func.now())
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())


class MarketScanSnapshot(Base):
    """市场池候选快照（用于多源回退与覆盖诊断）。"""

    __tablename__ = "market_scan_snapshots"
    __table_args__ = (
        UniqueConstraint(
            "snapshot_date",
            "stock_symbol",
            "stock_market",
            name="uq_market_scan_snapshot_symbol",
        ),
        Index("ix_market_scan_snapshot_day_market", "snapshot_date", "stock_market"),
        Index("ix_market_scan_snapshot_source", "snapshot_date", "source"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    snapshot_date = Column(String, nullable=False)  # YYYY-MM-DD
    stock_symbol = Column(String, nullable=False)
    stock_market = Column(String, nullable=False, default="CN")
    stock_name = Column(String, default="")
    source = Column(String, nullable=False, default="market_scan")
    score_seed = Column(Float, nullable=False, default=0.0)
    quote = Column(JSON, default={})
    meta = Column(JSON, default={})
    created_at = Column(DateTime, server_default=func.now())
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())


class LimitUpPoolRun(Base):
    """涨停池一次构建的元数据（来源、数量、冲突与降级）。"""

    __tablename__ = "limit_up_pool_runs"
    __table_args__ = (
        UniqueConstraint("trade_date", name="uq_limit_up_pool_run_date"),
        Index("ix_limit_up_pool_run_date", "trade_date"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    trade_date = Column(String, nullable=False)
    source = Column(String, nullable=False, default="eastmoney")  # eastmoney/eastmoney+local/local
    quality = Column(String, nullable=False, default="ok")  # ok/partial/conflict
    east_count = Column(Integer, nullable=False, default=0)
    local_count = Column(Integer, nullable=False, default=0)
    merged_count = Column(Integer, nullable=False, default=0)
    conflict_count = Column(Integer, nullable=False, default=0)
    limit_down = Column(Integer, nullable=True)
    limit_down_source = Column(String, nullable=False, default="")
    warnings = Column(JSON, default=[])
    meta = Column(JSON, default={})
    created_at = Column(DateTime, server_default=func.now())
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())


class LimitUpPool(Base):
    """每日涨停池的合并结果：东财为准，本地日K补全/校验。"""

    __tablename__ = "limit_up_pool"
    __table_args__ = (
        UniqueConstraint("trade_date", "symbol", name="uq_limit_up_pool_day_symbol"),
        Index("ix_limit_up_pool_date", "trade_date"),
        Index("ix_limit_up_pool_source", "trade_date", "source"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    trade_date = Column(String, nullable=False)
    symbol = Column(String, nullable=False)
    name = Column(String, default="")
    source = Column(String, nullable=False, default="eastmoney")  # eastmoney/local
    limit_up_days = Column(Integer, nullable=False, default=0)
    first_seal_time = Column(String, default="")
    seal_fund = Column(Float, nullable=True)
    break_count = Column(Integer, nullable=False, default=0)
    industry = Column(String, nullable=True)
    change_pct = Column(Float, nullable=True)
    amount = Column(Float, nullable=True)
    turnover_rate = Column(Float, nullable=True)
    float_market_cap = Column(Float, nullable=True)
    board = Column(String, default="")
    limit_pct = Column(Float, nullable=True)
    is_st = Column(Boolean, nullable=False, default=False)
    fields_complete = Column(Boolean, nullable=False, default=False)
    confirmed_local = Column(Boolean, nullable=False, default=False)
    conflict = Column(Boolean, nullable=False, default=False)
    local_days = Column(Integer, nullable=True)
    raw = Column(JSON, default={})
    created_at = Column(DateTime, server_default=func.now())


class EntryCandidateFeedback(Base):
    """入场候选反馈（用于策略迭代与质量评估）。"""

    __tablename__ = "entry_candidate_feedback"
    __table_args__ = (
        Index("ix_entry_feedback_time", "created_at"),
        Index("ix_entry_feedback_symbol_day", "stock_market", "stock_symbol", "snapshot_date"),
        Index("ix_entry_feedback_source", "candidate_source"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    snapshot_date = Column(String, nullable=False, default="")  # YYYY-MM-DD
    stock_symbol = Column(String, nullable=False)
    stock_market = Column(String, nullable=False, default="CN")
    candidate_source = Column(String, nullable=False, default="watchlist")
    strategy_tags = Column(JSON, default=[])
    useful = Column(Boolean, default=True)
    reason = Column(String, default="")
    created_at = Column(DateTime, server_default=func.now(), index=True)


class EntryCandidateOutcome(Base):
    """入场候选后验结果（自动评估）。"""

    __tablename__ = "entry_candidate_outcomes"
    __table_args__ = (
        UniqueConstraint(
            "candidate_id",
            "horizon_days",
            name="uq_entry_outcome_candidate_horizon",
        ),
        Index("ix_entry_outcome_status_horizon", "outcome_status", "horizon_days"),
        Index("ix_entry_outcome_symbol_day", "stock_market", "stock_symbol", "snapshot_date"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    candidate_id = Column(Integer, ForeignKey("entry_candidates.id", ondelete="CASCADE"), nullable=False)
    snapshot_date = Column(String, nullable=False, default="")
    stock_symbol = Column(String, nullable=False)
    stock_market = Column(String, nullable=False, default="CN")
    candidate_source = Column(String, nullable=False, default="watchlist")
    strategy_tags = Column(JSON, default=[])
    horizon_days = Column(Integer, nullable=False, default=1)
    target_date = Column(String, nullable=False, default="")  # YYYY-MM-DD
    base_price = Column(Float, nullable=True)
    outcome_price = Column(Float, nullable=True)
    outcome_return_pct = Column(Float, nullable=True)
    hit_target = Column(Boolean, nullable=True)
    hit_stop = Column(Boolean, nullable=True)
    outcome_status = Column(String, nullable=False, default="pending")
    meta = Column(JSON, default={})
    evaluated_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, server_default=func.now())


class StrategyCatalog(Base):
    """策略目录（可版本化、可启停、可调权重）。"""

    __tablename__ = "strategy_catalog"
    __table_args__ = (
        UniqueConstraint("code", name="uq_strategy_catalog_code"),
        Index("ix_strategy_catalog_enabled", "enabled"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    code = Column(String, nullable=False)
    name = Column(String, nullable=False)
    description = Column(String, default="")
    version = Column(String, nullable=False, default="v1")
    enabled = Column(Boolean, default=True)
    market_scope = Column(String, default="ALL")  # ALL/CN/HK/US
    risk_level = Column(String, default="medium")  # low/medium/high
    params = Column(JSON, default={})
    default_weight = Column(Float, nullable=False, default=1.0)
    created_at = Column(DateTime, server_default=func.now())
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())


class StrategySignalRun(Base):
    """策略信号执行快照（按日/股票/策略去重）。"""

    __tablename__ = "strategy_signal_runs"
    __table_args__ = (
        UniqueConstraint(
            "snapshot_date",
            "stock_symbol",
            "stock_market",
            "strategy_code",
            "source_candidate_id",
            name="uq_strategy_signal_daily_unique",
        ),
        Index("ix_strategy_signal_snapshot_rank", "snapshot_date", "rank_score"),
        Index("ix_strategy_signal_strategy_market", "strategy_code", "stock_market"),
        Index("ix_strategy_signal_status", "status", "updated_at"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    snapshot_date = Column(String, nullable=False)  # YYYY-MM-DD
    stock_symbol = Column(String, nullable=False)
    stock_market = Column(String, nullable=False, default="CN")
    stock_name = Column(String, default="")

    strategy_code = Column(String, nullable=False)
    strategy_name = Column(String, default="")
    strategy_version = Column(String, default="v1")
    risk_level = Column(String, default="medium")
    source_pool = Column(String, default="watchlist")  # watchlist/market_scan

    score = Column(Float, nullable=False, default=0)
    rank_score = Column(Float, nullable=False, default=0)
    confidence = Column(Float, nullable=True)
    status = Column(String, default="active")  # active/inactive/invalidated
    action = Column(String, default="watch")
    action_label = Column(String, default="观望")
    signal = Column(String, default="")
    reason = Column(String, default="")
    evidence = Column(JSON, default=[])
    holding_days = Column(Integer, default=3)

    entry_low = Column(Float, nullable=True)
    entry_high = Column(Float, nullable=True)
    stop_loss = Column(Float, nullable=True)
    target_price = Column(Float, nullable=True)
    invalidation = Column(String, default="")
    plan_quality = Column(Integer, default=0)

    source_agent = Column(String, default="")
    source_suggestion_id = Column(Integer, nullable=True)
    source_candidate_id = Column(Integer, nullable=True)
    trace_id = Column(String, default="")
    is_holding_snapshot = Column(Boolean, default=False)
    context_quality_score = Column(Float, nullable=True)
    payload = Column(JSON, default={})
    created_at = Column(DateTime, server_default=func.now())
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())


class StrategyOutcome(Base):
    """策略后验结果。"""

    __tablename__ = "strategy_outcomes"
    __table_args__ = (
        UniqueConstraint(
            "signal_run_id",
            "horizon_days",
            name="uq_strategy_outcome_signal_horizon",
        ),
        Index("ix_strategy_outcome_strategy_horizon", "strategy_code", "horizon_days"),
        Index("ix_strategy_outcome_market_date", "stock_market", "target_date"),
        Index("ix_strategy_outcome_status", "outcome_status", "evaluated_at"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    signal_run_id = Column(
        Integer, ForeignKey("strategy_signal_runs.id", ondelete="CASCADE"), nullable=False
    )
    strategy_code = Column(String, nullable=False)
    snapshot_date = Column(String, nullable=False, default="")
    stock_symbol = Column(String, nullable=False)
    stock_market = Column(String, nullable=False, default="CN")
    source_pool = Column(String, default="watchlist")
    horizon_days = Column(Integer, nullable=False, default=1)
    target_date = Column(String, nullable=False, default="")  # YYYY-MM-DD
    base_price = Column(Float, nullable=True)
    outcome_price = Column(Float, nullable=True)
    outcome_return_pct = Column(Float, nullable=True)
    hit_target = Column(Boolean, nullable=True)
    hit_stop = Column(Boolean, nullable=True)
    outcome_status = Column(String, nullable=False, default="pending")
    meta = Column(JSON, default={})
    evaluated_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, server_default=func.now())


class BacktestRun(Base):
    """一次可回看的策略历史回测。"""

    __tablename__ = "backtest_runs"
    __table_args__ = (
        Index("ix_backtest_runs_created", "created_at"),
        Index("ix_backtest_runs_status_created", "status", "created_at"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    status = Column(String, nullable=False, default="queued")  # queued/running/succeeded/failed
    strategy_code = Column(String, nullable=False)
    strategy_version = Column(String, default="")
    market = Column(String, nullable=False, default="CN")
    start_date = Column(String, nullable=False)
    end_date = Column(String, nullable=False)
    config = Column(JSON, default={})
    input_snapshot = Column(JSON, default={})
    result = Column(JSON, default={})
    error_message = Column(Text, default="")
    created_at = Column(DateTime, server_default=func.now())
    started_at = Column(DateTime, nullable=True)
    finished_at = Column(DateTime, nullable=True)


class StrategyWeight(Base):
    """策略权重（当前生效值）。"""

    __tablename__ = "strategy_weights"
    __table_args__ = (
        UniqueConstraint(
            "strategy_code",
            "market",
            "regime",
            name="uq_strategy_weight_key",
        ),
        Index("ix_strategy_weight_effective", "effective_from"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    strategy_code = Column(String, nullable=False)
    market = Column(String, nullable=False, default="ALL")
    regime = Column(String, nullable=False, default="default")
    weight = Column(Float, nullable=False, default=1.0)
    reason = Column(String, default="")
    meta = Column(JSON, default={})
    effective_from = Column(DateTime, server_default=func.now())
    created_at = Column(DateTime, server_default=func.now())
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())


class StrategyWeightHistory(Base):
    """策略调权历史。"""

    __tablename__ = "strategy_weight_history"
    __table_args__ = (
        Index("ix_strategy_weight_history_time", "created_at"),
        Index("ix_strategy_weight_history_strategy_market", "strategy_code", "market"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    strategy_code = Column(String, nullable=False)
    market = Column(String, nullable=False, default="ALL")
    regime = Column(String, nullable=False, default="default")
    old_weight = Column(Float, nullable=False, default=1.0)
    new_weight = Column(Float, nullable=False, default=1.0)
    reason = Column(String, default="")
    window_days = Column(Integer, default=45)
    sample_size = Column(Integer, default=0)
    meta = Column(JSON, default={})
    created_at = Column(DateTime, server_default=func.now())


class FactorWeight(Base):
    """因子权重（当前生效值）——每因子 × 市场,由 IC/IR 自动标定 + 可手动覆盖。

    镜像 StrategyWeight,但作用于因子级(alpha/catalyst/quality/risk/crowd),
    让信号合成从「隐式权重=1 的黑盒」变成「外置可标定」。
    """

    __tablename__ = "factor_weights"
    __table_args__ = (
        UniqueConstraint("factor_code", "market", name="uq_factor_weight_key"),
        Index("ix_factor_weight_effective", "effective_from"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    factor_code = Column(String, nullable=False)
    market = Column(String, nullable=False, default="CN")  # CN/HK/US
    weight = Column(Float, nullable=False, default=1.0)
    is_pinned = Column(Boolean, nullable=False, default=False)  # 手动锁定,标定跳过
    auto_calibrate = Column(Boolean, nullable=False, default=True)  # 关掉则标定跳过
    reason = Column(String, default="")
    meta = Column(JSON, default={})
    effective_from = Column(DateTime, server_default=func.now())
    created_at = Column(DateTime, server_default=func.now())
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())


class FactorWeightHistory(Base):
    """因子调权历史(审计)。"""

    __tablename__ = "factor_weight_history"
    __table_args__ = (
        Index("ix_factor_weight_history_time", "created_at"),
        Index("ix_factor_weight_history_factor_market", "factor_code", "market"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    factor_code = Column(String, nullable=False)
    market = Column(String, nullable=False, default="CN")
    old_weight = Column(Float, nullable=False, default=1.0)
    new_weight = Column(Float, nullable=False, default=1.0)
    ic = Column(Float, nullable=True)
    ir = Column(Float, nullable=True)
    sample_size = Column(Integer, default=0)
    reason = Column(String, default="")  # auto/manual/pinned_skip/auto_off/insufficient_samples
    meta = Column(JSON, default={})
    created_at = Column(DateTime, server_default=func.now())


class MarketRegimeSnapshot(Base):
    """市场状态快照（用于按市场动态调权与解释）。"""

    __tablename__ = "market_regime_snapshots"
    __table_args__ = (
        UniqueConstraint(
            "snapshot_date",
            "market",
            name="uq_market_regime_day_market",
        ),
        Index("ix_market_regime_snapshot", "snapshot_date", "market"),
        Index("ix_market_regime_type", "regime"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    snapshot_date = Column(String, nullable=False)  # YYYY-MM-DD
    market = Column(String, nullable=False, default="CN")  # CN/HK/US
    regime = Column(String, nullable=False, default="neutral")  # bullish/neutral/bearish
    regime_score = Column(Float, nullable=False, default=0.0)  # [-1, 1]
    confidence = Column(Float, nullable=False, default=0.0)  # [0, 1]
    breadth_up_pct = Column(Float, nullable=True)
    avg_change_pct = Column(Float, nullable=True)
    volatility_pct = Column(Float, nullable=True)
    active_ratio = Column(Float, nullable=True)
    sample_size = Column(Integer, default=0)
    meta = Column(JSON, default={})
    created_at = Column(DateTime, server_default=func.now())
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())


class MarketSentimentSnapshot(Base):
    """跨日投机情绪周期快照（涨停/炸板/晋级/龙头 → L1/L2/L3 → 仓位档）。"""

    __tablename__ = "market_sentiment_snapshots"
    __table_args__ = (
        UniqueConstraint("trade_date", name="uq_market_sentiment_trade_date"),
        Index("ix_market_sentiment_date", "trade_date"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    trade_date = Column(String, nullable=False)  # YYYY-MM-DD
    l1 = Column(Float, nullable=False, default=0.0)
    mood = Column(String, nullable=False, default="neutral")  # panic/neutral/euphoric
    systemic_risk = Column(Boolean, nullable=False, default=False)
    drop_trigger = Column(Boolean, nullable=False, default=False)
    limit_up = Column(Integer, nullable=False, default=0)
    limit_down = Column(Integer, nullable=False, default=0)
    high_face = Column(Integer, nullable=False, default=0)
    sky_floor = Column(Integer, nullable=False, default=0)
    main_sector = Column(String, nullable=True)
    main_sector_hl = Column(Integer, nullable=False, default=0)
    sector_sticky = Column(Boolean, nullable=False, default=False)
    l2 = Column(Float, nullable=True)
    l2_parts = Column(JSON, default={})
    l3 = Column(String, nullable=False, default="none")  # none/warning/confirm
    leader = Column(String, nullable=True)
    leader_break_days = Column(Integer, nullable=False, default=0)
    fry_rate = Column(Float, nullable=True)
    promote_rate = Column(Float, nullable=True)
    global_fry_rate = Column(Float, nullable=True)
    global_promote_rate = Column(Float, nullable=True)
    fry_baseline = Column(Float, nullable=True)
    promote_baseline = Column(Float, nullable=True)
    ebb_confirmed = Column(Boolean, nullable=False, default=False)
    position_tier = Column(String, nullable=True)  # T0..T5 / NULL when partial
    single_position = Column(Float, nullable=True)
    total_position = Column(Float, nullable=True)
    data_coverage = Column(Float, nullable=False, default=0.0)
    source = Column(String, nullable=False, default="local")
    warnings = Column(JSON, default=[])
    created_at = Column(DateTime, server_default=func.now())
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())


class MarketSentimentState(Base):
    """情绪状态机跨日状态（单行，id=1）。"""

    __tablename__ = "market_sentiment_state"

    id = Column(Integer, primary_key=True, default=1)
    last_date = Column(String, nullable=False, default="")
    state = Column(JSON, default={})
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())


class StrategyFactorSnapshot(Base):
    """每条策略信号的因子分解快照。"""

    __tablename__ = "strategy_factor_snapshots"
    __table_args__ = (
        UniqueConstraint("signal_run_id", name="uq_strategy_factor_signal"),
        Index("ix_strategy_factor_snapshot_score", "snapshot_date", "final_score"),
        Index("ix_strategy_factor_strategy_market", "strategy_code", "stock_market"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    signal_run_id = Column(
        Integer, ForeignKey("strategy_signal_runs.id", ondelete="CASCADE"), nullable=False
    )
    snapshot_date = Column(String, nullable=False)  # YYYY-MM-DD
    stock_symbol = Column(String, nullable=False)
    stock_market = Column(String, nullable=False, default="CN")
    strategy_code = Column(String, nullable=False)
    alpha_score = Column(Float, default=0.0)
    catalyst_score = Column(Float, default=0.0)
    quality_score = Column(Float, default=0.0)
    risk_penalty = Column(Float, default=0.0)
    crowd_penalty = Column(Float, default=0.0)
    source_bonus = Column(Float, default=0.0)
    regime_multiplier = Column(Float, default=1.0)
    final_score = Column(Float, nullable=False, default=0.0)
    factor_payload = Column(JSON, default={})
    created_at = Column(DateTime, server_default=func.now())
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())


class PortfolioRiskSnapshot(Base):
    """按快照/市场聚合的组合风险画像。"""

    __tablename__ = "portfolio_risk_snapshots"
    __table_args__ = (
        UniqueConstraint(
            "snapshot_date",
            "market",
            name="uq_portfolio_risk_day_market",
        ),
        Index("ix_portfolio_risk_snapshot", "snapshot_date", "market"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    snapshot_date = Column(String, nullable=False)  # YYYY-MM-DD
    market = Column(String, nullable=False, default="CN")
    total_signals = Column(Integer, default=0)
    active_signals = Column(Integer, default=0)
    held_signals = Column(Integer, default=0)
    unheld_signals = Column(Integer, default=0)
    high_risk_ratio = Column(Float, nullable=True)
    concentration_top5 = Column(Float, nullable=True)
    avg_rank_score = Column(Float, nullable=True)
    risk_level = Column(String, default="medium")  # low/medium/high
    meta = Column(JSON, default={})
    created_at = Column(DateTime, server_default=func.now())
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())


class SuggestionFeedback(Base):
    """建议反馈（匿名、轻量）"""

    __tablename__ = "suggestion_feedback"

    id = Column(Integer, primary_key=True, autoincrement=True)
    suggestion_id = Column(
        Integer,
        ForeignKey("stock_suggestions.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    useful = Column(Boolean, default=True)
    created_at = Column(DateTime, server_default=func.now(), index=True)


class OperationPlan(Base):
    """AI 每日操作计划(按 市场+股票+日期 留档)。

    一份计划 = 一次 AI 生成的"多情景操作方案":总体判断 + 若干情景(每个情景同时带
    人读文本与量化价位) + 操作纪律 + 一句话总结 + 风险提示。

    为什么单独建表而不是塞进 analysis_history:
    - 情景里的价位要驱动提醒(一键加入提醒),需要可查询的结构化字段与稳定的行标识
      (提醒通过 source_plan_id 回指计划,便于按计划分组、一键清理);
    - 计划有状态生命周期(pending/executing/completed/expired),要能标记。
    同时仍会写一份 analysis_history,让它在既有的「报告」页签里按常规方式出现。

    唯一约束按 (market, symbol, plan_date):同一只股票同一天只留最新一份,历史日期
    原样留档 —— "当时是怎么计划的"可回溯。stock_id 可空且 SET NULL,标的被删也
    不丢历史。
    """

    __tablename__ = "operation_plans"
    __table_args__ = (
        UniqueConstraint(
            "market", "stock_symbol", "plan_date", name="uq_operation_plan_symbol_date"
        ),
        Index("ix_operation_plan_date", "plan_date"),
        Index("ix_operation_plan_symbol", "stock_symbol"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    stock_id = Column(
        Integer, ForeignKey("stocks.id", ondelete="SET NULL"), nullable=True
    )
    stock_symbol = Column(String, nullable=False, default="")
    stock_name = Column(String, nullable=False, default="")
    market = Column(String, nullable=False, default="CN")
    plan_date = Column(String, nullable=False, default="")  # YYYY-MM-DD
    plan_end_date = Column(String, nullable=False, default="")  # 空=仅当天有效
    agent_name = Column(String, nullable=False, default="operation_plan")
    overall_judgment = Column(Text, default="")
    scenarios = Column(JSON, default=[])  # 结构化情景数组,见 operation_plan.py
    discipline = Column(JSON, default=[])  # [{principle, detail}]
    summary = Column(Text, default="")
    risk_warning = Column(Text, default="")
    content = Column(Text, default="")  # 完整 markdown 报告
    status = Column(String, default="pending")  # pending/executing/completed/expired
    remarks = Column(Text, default="")
    created_at = Column(DateTime, server_default=func.now())
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())

    stock = relationship("Stock")


class PriceAlertRule(Base):
    """价格提醒规则"""

    __tablename__ = "price_alert_rules"
    __table_args__ = (
        Index("ix_price_alert_enabled", "enabled"),
        Index("ix_price_alert_stock_enabled", "stock_id", "enabled"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    stock_id = Column(
        Integer, ForeignKey("stocks.id", ondelete="CASCADE"), nullable=False
    )
    name = Column(String, nullable=False, default="")
    enabled = Column(Boolean, default=True)
    # 规则来源:空=用户手动创建;"operation_plan"=由每日操作计划一键加入。
    # source_plan_id 回指 operation_plans.id,source_label 记情景与价位名
    # (如 "情景一 · 止损"),用于界面分组显示与"清理该计划的全部提醒"。
    source = Column(String, default="")
    source_plan_id = Column(Integer, nullable=True)
    source_label = Column(String, default="")
    condition_group = Column(JSON, default={})
    market_hours_mode = Column(String, default="trading_only")  # always/trading_only
    cooldown_minutes = Column(Integer, default=30)
    max_triggers_per_day = Column(Integer, default=3)
    repeat_mode = Column(String, default="repeat")  # once/repeat
    expire_at = Column(DateTime, nullable=True)
    notify_channel_ids = Column(JSON, default=[])
    last_trigger_at = Column(DateTime, nullable=True)
    last_trigger_price = Column(Float, nullable=True)
    trigger_count_today = Column(Integer, default=0)
    trigger_date = Column(String, default="")  # YYYY-MM-DD
    created_at = Column(DateTime, server_default=func.now())
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())

    stock = relationship("Stock")


class PriceAlertHit(Base):
    """价格提醒命中记录"""

    __tablename__ = "price_alert_hits"
    __table_args__ = (
        Index("ix_price_alert_hits_rule_time", "rule_id", "trigger_time"),
        UniqueConstraint(
            "rule_id",
            "trigger_bucket",
            name="uq_price_alert_rule_bucket",
        ),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    rule_id = Column(
        Integer, ForeignKey("price_alert_rules.id", ondelete="CASCADE"), nullable=False
    )
    stock_id = Column(
        Integer, ForeignKey("stocks.id", ondelete="CASCADE"), nullable=False
    )
    trigger_time = Column(DateTime, server_default=func.now(), nullable=False)
    trigger_bucket = Column(String, nullable=False, default="")  # YYYYMMDDHHMM
    trigger_snapshot = Column(JSON, default={})
    notify_success = Column(Boolean, default=False)
    notify_error = Column(String, default="")
    created_at = Column(DateTime, server_default=func.now())

    rule = relationship("PriceAlertRule")
    stock = relationship("Stock")


class PaperTradingAccount(Base):
    """模拟盘账户（单例）"""

    __tablename__ = "paper_trading_account"

    id = Column(Integer, primary_key=True, autoincrement=True)
    initial_capital = Column(Float, nullable=False, default=1000000.0)
    current_capital = Column(Float, nullable=False, default=1000000.0)
    total_pnl = Column(Float, nullable=False, default=0.0)
    total_trades = Column(Integer, nullable=False, default=0)
    winning_trades = Column(Integer, nullable=False, default=0)
    max_drawdown_pct = Column(Float, nullable=False, default=0.0)
    peak_capital = Column(Float, nullable=False, default=1000000.0)
    enabled = Column(Boolean, default=True)
    excluded_markets = Column(JSON, default=[])  # 排除的市场，如 ["US"]（兼容旧字段，由 market_allocations 派生）
    # 各市场投资比例 {"CN":0.5,"HK":0.3,"US":0.2}，比例 0~1、合计 ≤ 1；比例 0 表示不投入该市场
    market_allocations = Column(JSON, default={})
    created_at = Column(DateTime, server_default=func.now())
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())


class PaperTradingPosition(Base):
    """模拟盘持仓"""

    __tablename__ = "paper_trading_positions"
    __table_args__ = (
        Index("ix_paper_pos_status", "status"),
        Index("ix_paper_pos_symbol_market", "stock_symbol", "stock_market"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    stock_symbol = Column(String, nullable=False)
    stock_market = Column(String, nullable=False, default="CN")
    stock_name = Column(String, default="")
    quantity = Column(Integer, nullable=False, default=100)
    entry_price = Column(Float, nullable=False)
    stop_loss = Column(Float, nullable=True)
    target_price = Column(Float, nullable=True)
    current_price = Column(Float, nullable=True)
    highest_price = Column(Float, nullable=True)  # 持仓期最高价(移动止损用)
    unrealized_pnl = Column(Float, nullable=False, default=0.0)
    status = Column(String, nullable=False, default="open")  # open/closed
    signal_run_id = Column(Integer, nullable=True)
    signal_snapshot_date = Column(String, default="")
    signal_action = Column(String, default="")
    strategy_code = Column(String, default="")
    opened_at = Column(DateTime, server_default=func.now())
    closed_at = Column(DateTime, nullable=True)
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())


class PaperTradingTrade(Base):
    """模拟盘已平仓记录"""

    __tablename__ = "paper_trading_trades"
    __table_args__ = (
        Index("ix_paper_trade_closed", "closed_at"),
        Index("ix_paper_trade_symbol", "stock_symbol", "stock_market"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    stock_symbol = Column(String, nullable=False)
    stock_market = Column(String, nullable=False, default="CN")
    stock_name = Column(String, default="")
    quantity = Column(Integer, nullable=False, default=100)
    entry_price = Column(Float, nullable=False)
    exit_price = Column(Float, nullable=False)
    pnl = Column(Float, nullable=False, default=0.0)
    pnl_pct = Column(Float, nullable=False, default=0.0)
    exit_reason = Column(String, nullable=False, default="")  # stop_loss/target_price/signal_reversal/manual
    signal_run_id = Column(Integer, nullable=True)
    signal_snapshot_date = Column(String, default="")
    strategy_code = Column(String, default="")
    holding_days = Column(Integer, default=0)
    opened_at = Column(DateTime, nullable=True)
    closed_at = Column(DateTime, server_default=func.now())
    meta = Column(JSON, default={})


class ChatConversation(Base):
    """AI 对话会话"""

    __tablename__ = "chat_conversations"
    __table_args__ = (
        Index("ix_chat_conv_updated", "updated_at"),
        Index("ix_chat_conv_stock", "stock_symbol", "stock_market"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    title = Column(String, default="")
    stock_symbol = Column(String, nullable=True)
    stock_market = Column(String, nullable=True)
    ai_model_id = Column(Integer, nullable=True)
    initial_context = Column(Text, nullable=True)
    created_at = Column(DateTime, server_default=func.now())
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())


class ChatMessage(Base):
    """AI 对话消息"""

    __tablename__ = "chat_messages"
    __table_args__ = (
        Index("ix_chat_msg_conv", "conversation_id", "created_at"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    conversation_id = Column(Integer, nullable=False)
    role = Column(String, nullable=False, default="user")  # user/assistant/system
    content = Column(Text, nullable=False, default="")
    created_at = Column(DateTime, server_default=func.now())


class AssistantContextSnapshot(Base):
    """The latest provider-neutral summary used to build assistant context."""

    __tablename__ = "assistant_context_snapshots"
    __table_args__ = (
        UniqueConstraint(
            "conversation_id", "version", name="ux_assistant_context_snapshot_version"
        ),
        Index(
            "ix_assistant_context_snapshot_conversation_created",
            "conversation_id",
            "created_at",
        ),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    conversation_id = Column(Integer, nullable=False)
    version = Column(Integer, nullable=False)
    mode = Column(String, nullable=False, default="balanced")
    summary = Column(JSON, nullable=False, default={})
    covered_until_message_id = Column(Integer, nullable=True)
    source_message_count = Column(Integer, nullable=False, default=0)
    usage_before = Column(JSON, nullable=False, default={})
    usage_after = Column(JSON, nullable=False, default={})
    created_at = Column(DateTime, server_default=func.now())


class AssistantTaskRun(Base):
    """Durable execution snapshot for an interactive assistant request."""

    __tablename__ = "assistant_task_runs"
    __table_args__ = (
        Index("ix_assistant_task_run_conversation_created", "conversation_id", "created_at"),
        Index("ix_assistant_task_run_status_created", "status", "created_at"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    conversation_id = Column(Integer, nullable=False)
    user_message_id = Column(Integer, nullable=True)
    final_message_id = Column(Integer, nullable=True)
    status = Column(String, nullable=False, default="pending")
    context = Column(JSON, default={})
    checkpoint = Column(JSON, nullable=True)
    state_version = Column(Integer, nullable=False, default=0)
    current_step = Column(Integer, nullable=False, default=0)
    last_event_id = Column(String, nullable=False, default="")
    checkpoint_id = Column(String, nullable=False, default="")
    cancel_requested = Column(Boolean, nullable=False, default=False)
    retry_count = Column(Integer, nullable=False, default=0)
    error_code = Column(String, nullable=True)
    model = Column(String, nullable=True)
    usage_source = Column(String, nullable=False, default="unknown")
    input_tokens = Column(Integer, nullable=False, default=0)
    output_tokens = Column(Integer, nullable=False, default=0)
    total_tokens = Column(Integer, nullable=False, default=0)
    cached_input_tokens = Column(Integer, nullable=False, default=0)
    reasoning_output_tokens = Column(Integer, nullable=False, default=0)
    created_at = Column(DateTime, server_default=func.now())
    started_at = Column(DateTime, nullable=True)
    finished_at = Column(DateTime, nullable=True)


class AssistantTaskEvent(Base):
    """Append-only facts used to replay a durable assistant task."""

    __tablename__ = "assistant_task_events"
    __table_args__ = (
        UniqueConstraint("task_run_id", "sequence", name="ux_assistant_task_event_sequence"),
        UniqueConstraint("event_id", name="ux_assistant_task_event_id"),
        Index("ix_assistant_task_event_run_sequence", "task_run_id", "sequence"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    task_run_id = Column(Integer, nullable=False)
    sequence = Column(Integer, nullable=False)
    event_id = Column(String, nullable=False)
    run_id = Column(String, nullable=True)
    event_type = Column(String, nullable=False)
    status = Column(String, nullable=True)
    step_index = Column(Integer, nullable=True)
    data = Column(JSON, default={})
    occurred_at = Column(DateTime, server_default=func.now())


class AssistantTaskStep(Base):
    """A planned or executed step in an assistant task."""

    __tablename__ = "assistant_task_steps"
    __table_args__ = (Index("ix_assistant_task_step_run_order", "task_run_id", "step_index"),)

    id = Column(Integer, primary_key=True, autoincrement=True)
    task_run_id = Column(Integer, nullable=False)
    step_index = Column(Integer, nullable=False)
    title = Column(String, nullable=False, default="")
    status = Column(String, nullable=False, default="pending")
    detail = Column(JSON, default={})
    created_at = Column(DateTime, server_default=func.now())
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())


class AssistantToolInvocation(Base):
    """One safe tool call, retained after the live event stream expires."""

    __tablename__ = "assistant_tool_invocations"
    __table_args__ = (Index("ix_assistant_tool_invocation_run", "task_run_id", "created_at"),)

    id = Column(Integer, primary_key=True, autoincrement=True)
    task_run_id = Column(Integer, nullable=False)
    call_id = Column(String, nullable=False)
    tool_name = Column(String, nullable=False)
    risk = Column(String, nullable=False, default="read")
    arguments = Column(JSON, default={})
    status = Column(String, nullable=False, default="started")
    summary = Column(Text, nullable=False, default="")
    source_data = Column(JSON, default=[])
    duration_ms = Column(Integer, nullable=False, default=0)
    attempt_count = Column(Integer, nullable=False, default=1)
    error_code = Column(String, nullable=True)
    created_at = Column(DateTime, server_default=func.now())
    completed_at = Column(DateTime, nullable=True)


class AssistantToolApproval(Base):
    """One human decision required before an agent tool call can execute."""

    __tablename__ = "assistant_tool_approvals"
    __table_args__ = (
        UniqueConstraint("task_run_id", "call_id", name="ux_assistant_approval_run_call"),
        Index("ix_assistant_approval_run_status", "task_run_id", "status"),
        Index("ix_assistant_approval_pending_expiry", "status", "expires_at"),
    )

    id = Column(String, primary_key=True)
    task_run_id = Column(Integer, nullable=False)
    call_id = Column(String, nullable=False)
    tool_name = Column(String, nullable=False)
    risk = Column(String, nullable=False)
    arguments = Column(JSON, default={})
    presentation = Column(JSON, default={})
    status = Column(String, nullable=False, default="pending")
    expires_at = Column(DateTime, nullable=False)
    decided_at = Column(DateTime, nullable=True)
    decided_by = Column(String, nullable=True)
    created_at = Column(DateTime, server_default=func.now())


class AssistantToolPermission(Base):
    """A local principal's durable preference for a tool or risk category."""

    __tablename__ = "assistant_tool_permissions"
    __table_args__ = (
        UniqueConstraint(
            "principal_scope",
            "selector_kind",
            "selector_value",
            name="ux_assistant_permission_selector",
        ),
        Index("ix_assistant_permission_principal", "principal_scope"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    principal_scope = Column(String, nullable=False, default="local")
    selector_kind = Column(String, nullable=False)  # tool | risk
    selector_value = Column(String, nullable=False)
    mode = Column(String, nullable=False)
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())


class AssistantArtifact(Base):
    """A durable user-visible output generated by an assistant task."""

    __tablename__ = "assistant_artifacts"
    __table_args__ = (Index("ix_assistant_artifact_run", "task_run_id", "created_at"),)

    id = Column(Integer, primary_key=True, autoincrement=True)
    task_run_id = Column(Integer, nullable=False)
    kind = Column(String, nullable=False)
    title = Column(String, nullable=False, default="")
    content = Column(Text, nullable=False, default="")
    payload = Column(JSON, default={})
    created_at = Column(DateTime, server_default=func.now())


class PersonalAccessToken(Base):
    """个人访问令牌(PAT)—— MCP 端点专用的独立长期凭据。

    与登录 JWT 分流:JWT 是单用户会话态(30 天、不可吊销、无 scope),不适合作为
    分发给外部 MCP client 的长期凭据;PAT 可独立吊销/审计、天然只读 scope。
    库里只存 sha256(token_hash),明文仅创建时返回一次。单用户应用,不设 user_id。
    """

    __tablename__ = "personal_access_tokens"
    __table_args__ = (
        Index("ix_pat_revoked", "revoked_at"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    name = Column(String, nullable=False, default="")  # 用户可读的用途备注
    token_hash = Column(String(128), nullable=False, unique=True, index=True)
    prefix = Column(String(32), nullable=False, default="")  # 明文前缀,列表展示用
    scopes_json = Column(Text, nullable=False, default="[]")  # JSON: ["mcp:read"]
    expires_at = Column(DateTime, nullable=True)  # None = 永不过期
    last_used_at = Column(DateTime, nullable=True)
    last_used_ip = Column(String, nullable=True)
    revoked_at = Column(DateTime, nullable=True)  # 非空即已吊销
    created_at = Column(DateTime, server_default=func.now())


class MCPCallLog(Base):
    """每次 MCP tool 调用的审计记录(只存元数据,不存参数/结果明文)。"""

    __tablename__ = "mcp_call_logs"
    __table_args__ = (
        Index("ix_mcp_log_tool", "tool_name"),
        Index("ix_mcp_log_called", "called_at"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    pat_id = Column(Integer, nullable=True)  # 软引用,PAT 删除后仍保留历史
    pat_prefix = Column(String, nullable=True)
    tool_name = Column(String, nullable=False, default="")
    status = Column(String, nullable=False, default="ok")  # ok / error
    error_message = Column(Text, nullable=True)
    args_summary = Column(Text, nullable=True)  # 脱敏摘要,截断
    duration_ms = Column(Integer, default=0)
    client_ip = Column(String, nullable=True)
    called_at = Column(DateTime, server_default=func.now())


class HotTheme(Base):
    """每日炒作题材榜(一个交易日 × 一个题材 = 一行)。

    落库而非实时算,是为了支持"近 5 日题材演进" —— 只有存了历史才看得出
    哪个题材在持续发酵、哪个是新上榜。

    ``limit_up_stocks`` / ``news`` 存 JSON 快照:当时的涨停股构成与命中的快讯,
    事后回溯不会因为次日数据变化而失真。
    """

    __tablename__ = "hot_themes"
    __table_args__ = (
        UniqueConstraint("trade_date", "code", name="uq_hot_theme_date_code"),
        Index("ix_hot_theme_date", "trade_date"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    trade_date = Column(String, nullable=False, default="")   # YYYY-MM-DD
    code = Column(String, nullable=False, default="")         # 概念代码(BKxxxx)
    name = Column(String, nullable=False, default="")
    rank = Column(Integer, default=0)
    score = Column(Float, default=0.0)
    limit_up_count = Column(Integer, default=0)
    limit_up_ratio = Column(Float, default=0.0)
    max_limit_up_days = Column(Integer, default=0)
    member_count = Column(Integer, default=0)
    main_net_inflow = Column(Float, nullable=True)
    change_pct = Column(Float, nullable=True)
    up_count = Column(Integer, default=0)
    leader_name = Column(String, default="")
    leader_code = Column(String, default="")
    limit_up_stocks = Column(JSON, default=list)
    news = Column(JSON, default=list)
    ai_comment = Column(String, default="")
    created_at = Column(DateTime, server_default=func.now())


class ScreenerSnapshot(Base):
    """全市场当日快照（选股粗筛用的本地副本）。

    东财 clist 的 pz 上限是 100，一次选股要 50+ 次分页请求。落库后选股只在
    本地 SQL 上跑，网络只在刷新快照时付出一次。
    """

    __tablename__ = "screener_snapshots"
    __table_args__ = (
        UniqueConstraint("trade_date", "symbol", name="uq_screener_snapshot_symbol"),
        Index("ix_screener_snapshot_date", "trade_date"),
        Index("ix_screener_snapshot_symbol", "symbol"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    trade_date = Column(String, nullable=False, default="")  # YYYY-MM-DD
    symbol = Column(String, nullable=False)
    name = Column(String, nullable=False, default="")
    market = Column(String, nullable=False, default="CN")

    price = Column(Float, nullable=True)
    change_pct = Column(Float, nullable=True)
    change_amount = Column(Float, nullable=True)
    volume = Column(Float, nullable=True)
    amount = Column(Float, nullable=True)          # 成交额(元)
    amplitude = Column(Float, nullable=True)       # 振幅(%)
    turnover_rate = Column(Float, nullable=True)   # 换手率(%)
    volume_ratio = Column(Float, nullable=True)    # 量比
    pe_ttm = Column(Float, nullable=True)
    pb = Column(Float, nullable=True)

    open_price = Column(Float, nullable=True)
    high_price = Column(Float, nullable=True)
    low_price = Column(Float, nullable=True)
    prev_close = Column(Float, nullable=True)

    total_mv = Column(Float, nullable=True)        # 总市值(元)
    float_mv = Column(Float, nullable=True)        # 流通市值(元)
    main_net_inflow = Column(Float, nullable=True)  # 主力净流入(元)
    speed = Column(Float, nullable=True)           # 涨速(%)
    industry = Column(String, default="")          # 东财行业板块
    is_st = Column(Boolean, default=False)
    is_suspended = Column(Boolean, default=False)

    created_at = Column(DateTime, server_default=func.now())
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())


class ScreenerConceptMember(Base):
    """个股 → 概念反查索引。

    东财只有「概念 → 成分股」的正向接口，每选一只股要查板块信息就得反查。
    每天收盘后按主力净流入取前 N 个概念拉成分股，把正反向都落到这张表，
    选股时就是一次本地 join。
    """

    __tablename__ = "screener_concept_members"
    __table_args__ = (
        UniqueConstraint(
            "trade_date", "symbol", "concept_code", name="uq_screener_concept_member"
        ),
        Index("ix_screener_concept_symbol", "trade_date", "symbol"),
        Index("ix_screener_concept_code", "trade_date", "concept_code"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    trade_date = Column(String, nullable=False, default="")
    symbol = Column(String, nullable=False)
    name = Column(String, default="")
    concept_code = Column(String, nullable=False, default="")
    concept_name = Column(String, nullable=False, default="")
    concept_change_pct = Column(Float, nullable=True)
    concept_rank = Column(Integer, default=0)
    created_at = Column(DateTime, server_default=func.now())


class DailyBar(Base):
    """本地日K（原始价，成交量单位=手，与腾讯 K 线口径一致）。"""

    __tablename__ = "daily_bars"
    __table_args__ = (
        UniqueConstraint("symbol", "trade_date", name="uq_daily_bar_symbol_date"),
        Index("ix_daily_bar_date", "trade_date"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    symbol = Column(String, nullable=False)  # 唯一索引 (symbol, trade_date) 已覆盖 symbol 前缀
    trade_date = Column(String, nullable=False)  # YYYY-MM-DD
    open = Column(Float, nullable=True)
    high = Column(Float, nullable=True)
    low = Column(Float, nullable=True)
    close = Column(Float, nullable=True)
    volume = Column(Float, nullable=True)   # 手
    amount = Column(Float, nullable=True)   # 元
    source = Column(String, default="")     # fuyao / tickflow / tdxquant
    created_at = Column(DateTime, server_default=func.now())
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())


class DailyBarQfq(Base):
    """前复权日K(仅供技术指标:均线/新高/MACD 等)。

    原始 ``daily_bars`` 是不复权价,除权日会出现假跳空;这张表用腾讯 ``qfq``
    日线单独存一份,成交量单位同为手,不含成交额。
    """

    __tablename__ = "daily_bars_qfq"
    __table_args__ = (
        UniqueConstraint("symbol", "trade_date", name="uq_daily_bar_qfq_symbol_date"),
        Index("ix_daily_bar_qfq_date", "trade_date"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    symbol = Column(String, nullable=False)
    trade_date = Column(String, nullable=False)  # YYYY-MM-DD
    open = Column(Float, nullable=True)
    high = Column(Float, nullable=True)
    low = Column(Float, nullable=True)
    close = Column(Float, nullable=True)
    volume = Column(Float, nullable=True)   # 手
    source = Column(String, default="tencent_qfq")
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())


class DatasetSyncState(Base):
    """数据集同步游标与最近一次结果。"""

    __tablename__ = "dataset_sync_state"
    __table_args__ = (UniqueConstraint("dataset", name="uq_dataset_sync_dataset"),)

    id = Column(Integer, primary_key=True, autoincrement=True)
    dataset = Column(String, nullable=False, default="daily")
    last_date = Column(String, default="")      # 已同步到的交易日
    last_mode = Column(String, default="")      # incremental / full
    rows = Column(Integer, default=0)
    status = Column(String, default="idle")     # idle / running / ok / error
    error = Column(String, default="")
    started_at = Column(DateTime, nullable=True)
    finished_at = Column(DateTime, nullable=True)
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())


class DatasetProvider(Base):
    """数据集的数据源与优先级（fuyao → tickflow → tdxquant）。"""

    __tablename__ = "dataset_providers"
    __table_args__ = (
        UniqueConstraint("dataset", "provider", name="uq_dataset_provider"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    dataset = Column(String, nullable=False, default="daily")
    provider = Column(String, nullable=False)
    priority = Column(Integer, default=100)
    enabled = Column(Boolean, default=True)
    config = Column(JSON, default=dict)   # api_key / base_url / lib_root
    last_ok_at = Column(DateTime, nullable=True)
    last_error = Column(String, default="")
    fail_count = Column(Integer, default=0)
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())


class ScreenerRule(Base):
    """用户保存的选股分组（同花顺「分组条件」）。"""

    __tablename__ = "screener_rules"

    id = Column(Integer, primary_key=True, autoincrement=True)
    name = Column(String, nullable=False, default="")
    market = Column(String, nullable=False, default="CN")
    conditions = Column(JSON, default=dict)
    order_by = Column(String, default="change_pct desc")
    limit_n = Column(Integer, default=100)
    is_preset = Column(Boolean, default=False)
    sort_order = Column(Integer, default=0)
    created_at = Column(DateTime, server_default=func.now())
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())


class TradeRecord(Base):
    """交易流水：加仓/减仓/定投/现金分红/分红再投。

    这是记账数据，不会触发任何真实下单。数量为 0 的现金分红也会记一条，
    保证现金变动可追溯。
    """

    __tablename__ = "trade_records"
    __table_args__ = (
        Index("ix_trade_external", "account_id", "external_id"),
        Index("ix_trade_account_date", "account_id", "trade_date"),
        Index("ix_trade_date", "trade_date"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    account_id = Column(
        Integer, ForeignKey("accounts.id", ondelete="CASCADE"), nullable=False
    )
    stock_id = Column(
        Integer, ForeignKey("stocks.id", ondelete="SET NULL"), nullable=True
    )
    stock_symbol = Column(String, default="")
    stock_name = Column(String, default="")
    # buy / sell / dca / dividend / reinvest
    action = Column(String, nullable=False, default="buy")
    quantity = Column(Integer, default=0)
    price = Column(Float, default=0)
    amount = Column(Float, default=0)
    commission = Column(Float, default=0)
    stamp_duty = Column(Float, default=0)
    transfer_fee = Column(Float, default=0)
    total_fee = Column(Float, default=0)
    # 卖出已实现盈亏；None 表示卖价或成本缺失、尚不能确认
    realized_pnl = Column(Float, nullable=True, default=None)
    # 持仓截图差额生成的流水：成交价/费用为估算值，不等同于券商逐笔成交
    is_estimated = Column(Boolean, default=False)
    cash_change = Column(Float, default=0)
    trade_date = Column(String, default="")  # YYYY-MM-DD
    note = Column(String, default="")
    source = Column(String, default="manual")  # manual / dca / dividend_auto
    # 外部成交编号（券商交割单/短信），用于幂等去重；手工记账为空
    external_id = Column(String, default="")
    created_at = Column(DateTime, server_default=func.now())


class PortfolioDailySnapshot(Base):
    """账户每日收盘快照：来自持仓截图识别出的账户汇总，同一账户同一天保留最新一份。"""

    __tablename__ = "portfolio_daily_snapshots"
    __table_args__ = (
        UniqueConstraint("account_id", "snapshot_date", name="uq_portfolio_daily_account_date"),
        Index("ix_portfolio_daily_snapshot_date", "snapshot_date"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    account_id = Column(
        Integer, ForeignKey("accounts.id", ondelete="CASCADE"), nullable=False
    )
    snapshot_date = Column(String, default="")  # YYYY-MM-DD
    broker = Column(String, default="")
    total_assets = Column(Float, nullable=True)
    market_value = Column(Float, nullable=True)
    available_funds = Column(Float, nullable=True)
    withdrawable = Column(Float, nullable=True)
    floating_pnl = Column(Float, nullable=True)
    daily_pnl = Column(Float, nullable=True)
    daily_pnl_pct = Column(Float, nullable=True)
    position_ratio = Column(Float, nullable=True)
    positions_count = Column(Integer, default=0)
    source = Column(String, default="screenshot")
    created_at = Column(DateTime, server_default=func.now())
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())


class DcaPlan(Base):
    """定投计划（记账式，不自动成交）。"""

    __tablename__ = "dca_plans"

    id = Column(Integer, primary_key=True, autoincrement=True)
    account_id = Column(
        Integer, ForeignKey("accounts.id", ondelete="CASCADE"), nullable=False
    )
    stock_id = Column(
        Integer, ForeignKey("stocks.id", ondelete="CASCADE"), nullable=False
    )
    amount = Column(Float, nullable=False, default=0)
    frequency = Column(String, default="monthly")  # monthly / weekly / biweekly
    day_of_month = Column(Integer, default=15)
    day_of_week = Column(Integer, default=0)  # 0=周一
    start_date = Column(String, default="")
    next_run_date = Column(String, default="")
    last_notified_date = Column(String, default="")
    enabled = Column(Boolean, default=True)
    executed_count = Column(Integer, default=0)
    total_invested = Column(Float, default=0)
    note = Column(String, default="")
    created_at = Column(DateTime, server_default=func.now())
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())


class DividendEvent(Base):
    """分红方案（来自东财 F10，按除权日处理）。"""

    __tablename__ = "dividend_events"
    __table_args__ = (
        UniqueConstraint("symbol", "report_date", "ex_date", name="uq_dividend_event"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    symbol = Column(String, nullable=False)
    market = Column(String, default="CN")
    report_date = Column(String, default="")
    ex_date = Column(String, default="")
    record_date = Column(String, default="")
    per_share = Column(Float, default=0)  # 每股税前现金分红
    plan_profile = Column(String, default="")
    fetched_at = Column(DateTime, server_default=func.now())


class DividendLedger(Base):
    """分红入账记录：保证同一方案在同一账户只记一次。"""

    __tablename__ = "dividend_ledger"
    __table_args__ = (
        UniqueConstraint("event_id", "account_id", name="uq_dividend_ledger"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    event_id = Column(
        Integer, ForeignKey("dividend_events.id", ondelete="CASCADE"), nullable=False
    )
    account_id = Column(
        Integer, ForeignKey("accounts.id", ondelete="CASCADE"), nullable=False
    )
    stock_id = Column(
        Integer, ForeignKey("stocks.id", ondelete="SET NULL"), nullable=True
    )
    quantity = Column(Integer, default=0)
    per_share = Column(Float, default=0)
    amount = Column(Float, default=0)
    action = Column(String, default="cash")  # cash / reinvest
    shares_added = Column(Integer, default=0)
    price = Column(Float, default=0)
    trade_id = Column(Integer, ForeignKey("trade_records.id"), nullable=True)
    created_at = Column(DateTime, server_default=func.now())


class StrategyPlaybook(Base):
    """交易策略卡:全局默认 + 个股覆盖。

    ``scope=global`` 时 symbol 为空,对所有股票生效;``scope=stock`` 时按 symbol 覆盖全局
    (完全替换,不做合并,避免规则歧义)。条件格式与选股一致:{field, op, value}。
    """

    __tablename__ = "strategy_playbooks"
    __table_args__ = (
        UniqueConstraint("scope", "symbol", name="uq_strategy_playbook_scope_symbol"),
        Index("ix_strategy_playbook_symbol", "symbol"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    scope = Column(String, nullable=False, default="global")  # global / stock
    symbol = Column(String, default="")
    name = Column(String, default="")
    buy_conditions = Column(JSON, default=list)
    sell_conditions = Column(JSON, default=list)
    # 禁买/风险条件:任一命中则当天不买(高开低走未修复、放量滞涨等)
    avoid_conditions = Column(JSON, default=list)
    note = Column(String, default="")
    enabled = Column(Boolean, default=True)
    market = Column(String, nullable=False, default="CN")
    timing = Column(String, nullable=False, default="completed_daily")
    active_revision_id = Column(Integer, nullable=True)
    policy_config = Column(JSON, default=dict)
    # ── 机会中心：这条策略每天怎么自动选股 ───────────────────────────────
    scan_source = Column(String, nullable=False, default="screener_pool")  # screener_pool/market_scan/watchlist_agent
    scan_limit = Column(Integer, nullable=False, default=120)  # 每次最多检查多少只
    watch_quota = Column(Integer, nullable=False, default=2)  # 每天进观察单几只
    push_enabled = Column(Boolean, nullable=False, default=True)
    trigger_mode = Column(String, nullable=False, default="close")  # close/auction/intraday
    expire_days = Column(Integer, nullable=False, default=2)  # 观察单有效期（自然日）
    emotion_gate = Column(String, nullable=False, default="record")  # record/push/off
    created_at = Column(DateTime, server_default=func.now())
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())


class StrategyReferenceValue(Base):
    """Historical inputs retain availability date and source; never backfill current values."""
    __tablename__ = 'strategy_reference_values'
    __table_args__ = (UniqueConstraint('symbol','field','effective_date','known_at','source',name='uq_strategy_reference'),Index('ix_strategy_reference_symbol','symbol'))
    id = Column(Integer, primary_key=True)
    symbol = Column(String, nullable=False)
    field = Column(String, nullable=False)
    effective_date = Column(String, nullable=False)
    known_at = Column(String, nullable=False)
    value = Column(Float, nullable=False)
    source = Column(String, nullable=False)


class StrategyDraft(Base):
    """Editable experiment; saving a draft never changes an active policy."""

    __tablename__ = "strategy_drafts"
    id = Column(Integer, primary_key=True, autoincrement=True)
    scope = Column(String, nullable=False, default="stock")
    symbol = Column(String, nullable=False, default="")
    market = Column(String, nullable=False, default="CN")
    payload = Column(JSON, nullable=False, default=dict)
    rules_hash = Column(String, nullable=False)
    source_text = Column(Text, default="")
    questions = Column(JSON, nullable=False, default=list)
    archived_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, server_default=func.now())
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())


class StrategyRevision(Base):
    """Append-only applied policy, retained after edits or playbook deletion."""

    __tablename__ = "strategy_revisions"
    __table_args__ = (UniqueConstraint("scope", "symbol", "market", "version", name="uq_strategy_revision_version"),)
    id = Column(Integer, primary_key=True, autoincrement=True)
    scope = Column(String, nullable=False)
    symbol = Column(String, nullable=False, default="")
    market = Column(String, nullable=False, default="CN")
    version = Column(Integer, nullable=False)
    rules_hash = Column(String, nullable=False)
    payload = Column(JSON, nullable=False, default=dict)
    source_draft_id = Column(Integer, nullable=True)
    created_at = Column(DateTime, server_default=func.now())


class StrategyDecision(Base):
    """A pre-trade check and its evidence; an exception never changes its status."""

    __tablename__ = "strategy_decisions"
    id = Column(Integer, primary_key=True, autoincrement=True)
    account_id = Column(Integer, nullable=True)
    symbol = Column(String, nullable=False)
    market = Column(String, nullable=False, default="CN")
    side = Column(String, nullable=False)
    price = Column(Float, nullable=True)
    quantity = Column(Float, nullable=True)
    revision_id = Column(Integer, nullable=True)
    rules_hash = Column(String, default="")
    input_hash = Column(String, nullable=False)
    status = Column(String, nullable=False)
    input_snapshot = Column(JSON, nullable=False, default=dict)
    result = Column(JSON, nullable=False, default=dict)
    data_as_of = Column(String, default="")
    expires_at = Column(DateTime, nullable=False)
    exception_reason = Column(Text, default="")
    exception_at = Column(DateTime, nullable=True)
    linked_trade_id = Column(Integer, ForeignKey("trade_records.id", ondelete="SET NULL"), nullable=True, unique=True)
    created_at = Column(DateTime, server_default=func.now())


class OpportunityWatch(Base):
    """机会中心观察单：一只票 + 一条策略 + 一次入池。

    唯一键用 (market, symbol, strategy_id, revision_id, enter_date)，其中
    ``strategy_id`` / ``revision_id`` 用 0 表示「无策略来源」，避免 SQLite 的
    NULL 不参与唯一约束导致重复建单。``push_state`` 落库，服务重启也不重推。
    """

    __tablename__ = "opportunity_watches"
    __table_args__ = (
        UniqueConstraint(
            "market",
            "symbol",
            "strategy_id",
            "revision_id",
            "enter_date",
            name="uq_opportunity_watch_identity",
        ),
        Index("ix_opportunity_watch_status", "status", "expire_date"),
        Index("ix_opportunity_watch_day", "enter_date", "status"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    market = Column(String, nullable=False, default="CN")
    symbol = Column(String, nullable=False)
    name = Column(String, default="")
    strategy_id = Column(Integer, nullable=False, default=0)
    revision_id = Column(Integer, nullable=False, default=0)
    rules_hash = Column(String, default="")
    strategy_name = Column(String, default="")
    enter_date = Column(String, nullable=False)  # YYYY-MM-DD
    enter_source = Column(String, nullable=False, default="screener_pool")
    enter_reason = Column(String, default="")
    candidate_score = Column(Float, nullable=True)
    candidate_evidence = Column(JSON, default=dict)  # 候选池打分因子，用于回答「为什么是它」
    rank_in_strategy = Column(Integer, nullable=True)
    trigger_desc = Column(String, default="")
    trigger_price = Column(Float, nullable=True)
    invalid_price = Column(Float, nullable=True)
    expire_date = Column(String, nullable=True)
    data_as_of = Column(String, default="")
    emotion_stage = Column(String, default="")  # 建单时的情绪阶段（退潮/冰点等），用于门控与复盘
    status = Column(String, nullable=False, default="pending")  # pending/triggered/invalidated/expired/closed
    triggered_at = Column(DateTime, nullable=True)
    trigger_actual = Column(Float, nullable=True)
    trigger_evidence = Column(JSON, default=dict)
    closed_reason = Column(String, default="")
    push_state = Column(String, nullable=False, default="none")  # none/sent/skipped
    push_key = Column(String, default="")
    push_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, server_default=func.now())
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())


class OpportunityWatchEvent(Base):
    """观察单的判定流水：只追加，保留当时的证据与行情时点。"""

    __tablename__ = "opportunity_watch_events"
    __table_args__ = (Index("ix_opportunity_watch_event", "watch_id", "at"),)

    id = Column(Integer, primary_key=True, autoincrement=True)
    watch_id = Column(Integer, nullable=False)
    at = Column(DateTime, nullable=False)
    kind = Column(String, nullable=False)  # check/trigger/invalidate/expire/close
    price = Column(Float, nullable=True)
    payload = Column(JSON, default=dict)
    data_lag_seconds = Column(Integer, nullable=True)
    created_at = Column(DateTime, server_default=func.now())


class OpportunityRun(Base):
    """每次运行的账：回答「跑完没有、覆盖多少、缺多少」。

    区分「运行成功·零命中」(status=ok) 与「行情不足·未跑完」(status=partial)，
    失败时写 error 原文，不做静默。
    """

    __tablename__ = "opportunity_runs"
    __table_args__ = (Index("ix_opportunity_run_day", "trade_date", "kind"),)

    id = Column(Integer, primary_key=True, autoincrement=True)
    kind = Column(String, nullable=False)  # close/auction/intraday/settle
    trade_date = Column(String, nullable=False)
    started_at = Column(DateTime, nullable=True)
    finished_at = Column(DateTime, nullable=True)
    universe_size = Column(Integer, default=0)
    checked = Column(Integer, default=0)
    missing_data = Column(Integer, default=0)
    hit_count = Column(Integer, default=0)
    watch_created = Column(Integer, default=0)
    triggered = Column(Integer, default=0)
    pushed = Column(Integer, default=0)
    quota = Column(Integer, default=0)  # 本次每条策略的名额
    emotion_stage = Column(String, default="")
    status = Column(String, nullable=False, default="running")  # running/ok/partial/failed
    error = Column(Text, default="")
    created_at = Column(DateTime, server_default=func.now())


class StockName(Base):
    """股票代码 → 名称的本地缓存。

    日线表只存价格/量/额，不含名称；名称从行情快照、涨停池或自选表取到后
    写进这里，离线时也能解析，避免回退成 6 位代码。
    """

    __tablename__ = "stock_names"

    symbol = Column(String, primary_key=True)
    name = Column(String, nullable=False, default="")
    market = Column(String, default="CN")
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())


class BoardSentimentSnapshot(Base):
    """打板情绪温度快照（涨停/炸板/晋级/龙头 → 分数与阶段）。

    每天收盘后由定时任务算一次落库，页面直接读库，避免每次打开都现算。
    """

    __tablename__ = "board_sentiment_snapshots"
    __table_args__ = (Index("ix_board_sentiment_date", "trade_date"),)

    id = Column(Integer, primary_key=True, autoincrement=True)
    trade_date = Column(String, nullable=False, unique=True)
    score = Column(Float, nullable=True)
    stage = Column(String, default="")
    verdict = Column(String, default="")
    payload = Column(JSON, default=dict)
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())


class OpportunityRejection(Base):
    """落选记录：回答「为什么没选它」。

    只记结论与第一条未满足的条件，不复制整段行情；同一 run 内一票一条。
    """

    __tablename__ = "opportunity_rejections"
    __table_args__ = (Index("ix_opportunity_rejection_day", "trade_date", "kind"),)

    id = Column(Integer, primary_key=True, autoincrement=True)
    run_id = Column(Integer, nullable=True)
    trade_date = Column(String, nullable=False)
    market = Column(String, default="CN")
    symbol = Column(String, nullable=False)
    name = Column(String, default="")
    source = Column(String, default="")
    strategy_name = Column(String, default="")
    kind = Column(String, nullable=False)  # not_matched/below_quota/no_data/emotion_gate
    reason = Column(String, default="")
    missing = Column(JSON, default=list)
    candidate_score = Column(Float, nullable=True)
    rank_in_strategy = Column(Integer, nullable=True)
    created_at = Column(DateTime, server_default=func.now())


class ThemeStrengthSnapshot(Base):
    """题材强度每日快照：定时计算后落库，页面只读，不做实时计算。"""

    __tablename__ = "theme_strength_snapshots"
    __table_args__ = (
        UniqueConstraint("trade_date", "code", name="uq_theme_strength_day_code"),
        Index("ix_theme_strength_date", "trade_date"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    trade_date = Column(String, nullable=False)
    code = Column(String, nullable=False)
    name = Column(String, nullable=False, default="")
    score = Column(Float, nullable=True)
    stage = Column(String, default="")
    action = Column(String, default="")
    zt_today = Column(Integer, default=0)
    zt_prev = Column(Integer, default=0)
    max_days = Column(Integer, default=0)
    breadth = Column(Float, nullable=True)
    amount_share = Column(Float, nullable=True)
    change_pct = Column(Float, nullable=True)
    members = Column(Integer, default=0)
    parts = Column(JSON, default=dict)
    leaders = Column(JSON, default=list)
    created_at = Column(DateTime, server_default=func.now())


@event.listens_for(StrategyRevision, "before_update")
def _immutable_strategy_revision(mapper, connection, target):
    raise ValueError("生效策略版本不可修改，请创建新版本")
