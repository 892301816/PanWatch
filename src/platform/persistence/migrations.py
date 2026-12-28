"""Versioned database migrations for PanWatch."""

from __future__ import annotations

import hashlib
import inspect
import json
import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date

from sqlalchemy import text
from sqlalchemy.engine import Connection, Engine

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Migration:
    version: int
    name: str
    runner: Callable[[Connection], None]

    @property
    def checksum(self) -> str:
        try:
            body = inspect.getsource(self.runner)
        except Exception:
            body = self.name
        raw = f"{self.version}:{self.name}:{body}".encode("utf-8")
        return hashlib.sha256(raw).hexdigest()


def _has_table(conn: Connection, table: str) -> bool:
    row = conn.execute(
        text(
            """
SELECT name
FROM sqlite_master
WHERE type='table' AND name=:table
LIMIT 1
"""
        ),
        {"table": table},
    ).first()
    return bool(row)


def _has_column(conn: Connection, table: str, column: str) -> bool:
    if not _has_table(conn, table):
        return False
    rows = conn.execute(text(f"PRAGMA table_info({table})")).fetchall()
    for r in rows:
        # PRAGMA table_info schema: cid, name, type, notnull, dflt_value, pk
        if len(r) > 1 and str(r[1]) == column:
            return True
    return False


def _add_column_if_missing(conn: Connection, table: str, column: str, sql: str) -> None:
    if not _has_table(conn, table):
        return
    if not _has_column(conn, table, column):
        conn.execute(text(sql))


def _create_index_if_missing(conn: Connection, name: str, sql: str) -> None:
    row = conn.execute(
        text(
            """
SELECT name
FROM sqlite_master
WHERE type='index' AND name=:name
LIMIT 1
"""
        ),
        {"name": name},
    ).first()
    if not row:
        conn.execute(text(sql))


def _ensure_schema_table(conn: Connection) -> None:
    conn.execute(
        text(
            """
CREATE TABLE IF NOT EXISTS schema_migrations (
  version INTEGER PRIMARY KEY,
  name TEXT NOT NULL,
  checksum TEXT NOT NULL,
  applied_at DATETIME DEFAULT CURRENT_TIMESTAMP,
  success INTEGER NOT NULL DEFAULT 0,
  error TEXT DEFAULT ''
)
"""
        )
    )


def _m101_agent_config_kind(conn: Connection) -> None:
    _add_column_if_missing(
        conn,
        "agent_configs",
        "kind",
        "ALTER TABLE agent_configs ADD COLUMN kind TEXT DEFAULT 'workflow'",
    )
    _add_column_if_missing(
        conn,
        "agent_configs",
        "visible",
        "ALTER TABLE agent_configs ADD COLUMN visible INTEGER DEFAULT 1",
    )
    _add_column_if_missing(
        conn,
        "agent_configs",
        "lifecycle_status",
        "ALTER TABLE agent_configs ADD COLUMN lifecycle_status TEXT DEFAULT 'active'",
    )
    _add_column_if_missing(
        conn,
        "agent_configs",
        "replaced_by",
        "ALTER TABLE agent_configs ADD COLUMN replaced_by TEXT DEFAULT ''",
    )
    _add_column_if_missing(
        conn,
        "agent_configs",
        "display_order",
        "ALTER TABLE agent_configs ADD COLUMN display_order INTEGER DEFAULT 0",
    )


def _m102_backfill_agent_kind(conn: Connection) -> None:
    if not _has_table(conn, "agent_configs"):
        return

    conn.execute(
        text(
            """
UPDATE agent_configs
SET kind = 'workflow'
WHERE kind IS NULL OR TRIM(kind) = ''
"""
        )
    )
    conn.execute(
        text(
            """
UPDATE agent_configs
SET kind = 'capability',
    visible = 0,
    lifecycle_status = 'deprecated',
    replaced_by = CASE
      WHEN name = 'news_digest' THEN 'premarket_outlook,daily_report,intraday_monitor'
      WHEN name = 'chart_analyst' THEN 'intraday_monitor,daily_report,premarket_outlook'
      ELSE replaced_by
    END,
    enabled = 0,
    schedule = ''
WHERE name IN ('news_digest', 'chart_analyst')
"""
        )
    )
    conn.execute(
        text(
            """
UPDATE agent_configs
SET kind = 'workflow',
    visible = 1,
    lifecycle_status = 'active',
    replaced_by = ''
WHERE name IN ('premarket_outlook', 'intraday_monitor', 'daily_report')
"""
        )
    )
    conn.execute(
        text(
            """
UPDATE agent_configs
SET display_name = '收盘复盘'
WHERE name = 'daily_report'
  AND (display_name IS NULL OR TRIM(display_name) = '' OR display_name = '盘后日报')
"""
        )
    )
    conn.execute(
        text(
            """
UPDATE agent_configs
SET display_order = CASE name
  WHEN 'premarket_outlook' THEN 10
  WHEN 'intraday_monitor' THEN 20
  WHEN 'daily_report' THEN 30
  WHEN 'news_digest' THEN 110
  WHEN 'chart_analyst' THEN 120
  ELSE display_order
END
"""
        )
    )


def _m103_agent_run_observability(conn: Connection) -> None:
    _add_column_if_missing(
        conn,
        "agent_runs",
        "trace_id",
        "ALTER TABLE agent_runs ADD COLUMN trace_id TEXT DEFAULT ''",
    )
    _add_column_if_missing(
        conn,
        "agent_runs",
        "trigger_source",
        "ALTER TABLE agent_runs ADD COLUMN trigger_source TEXT DEFAULT ''",
    )
    _add_column_if_missing(
        conn,
        "agent_runs",
        "notify_attempted",
        "ALTER TABLE agent_runs ADD COLUMN notify_attempted INTEGER DEFAULT 0",
    )
    _add_column_if_missing(
        conn,
        "agent_runs",
        "notify_sent",
        "ALTER TABLE agent_runs ADD COLUMN notify_sent INTEGER DEFAULT 0",
    )
    _add_column_if_missing(
        conn,
        "agent_runs",
        "context_chars",
        "ALTER TABLE agent_runs ADD COLUMN context_chars INTEGER DEFAULT 0",
    )
    _add_column_if_missing(
        conn,
        "agent_runs",
        "model_label",
        "ALTER TABLE agent_runs ADD COLUMN model_label TEXT DEFAULT ''",
    )


def _m104_history_kind_snapshot(conn: Connection) -> None:
    _add_column_if_missing(
        conn,
        "analysis_history",
        "agent_kind_snapshot",
        "ALTER TABLE analysis_history ADD COLUMN agent_kind_snapshot TEXT DEFAULT ''",
    )

    if not _has_table(conn, "analysis_history"):
        return

    conn.execute(
        text(
            """
UPDATE analysis_history
SET agent_kind_snapshot = CASE
  WHEN agent_name IN ('news_digest', 'chart_analyst') THEN 'capability'
  ELSE 'workflow'
END
WHERE agent_kind_snapshot IS NULL OR TRIM(agent_kind_snapshot) = ''
"""
        )
    )


def _m105_indexes(conn: Connection) -> None:
    if _has_table(conn, "agent_configs"):
        _create_index_if_missing(
            conn,
            "ix_agent_configs_kind_visible",
            "CREATE INDEX ix_agent_configs_kind_visible ON agent_configs(kind, visible)",
        )
        _create_index_if_missing(
            conn,
            "ix_agent_configs_order",
            "CREATE INDEX ix_agent_configs_order ON agent_configs(display_order, name)",
        )
    if _has_table(conn, "agent_runs"):
        _create_index_if_missing(
            conn,
            "ix_agent_runs_agent_created",
            "CREATE INDEX ix_agent_runs_agent_created ON agent_runs(agent_name, created_at)",
        )
    if _has_table(conn, "analysis_history"):
        _create_index_if_missing(
            conn,
            "ix_analysis_history_kind_date",
            "CREATE INDEX ix_analysis_history_kind_date ON analysis_history(agent_kind_snapshot, analysis_date)",
        )
        _create_index_if_missing(
            conn,
            "ix_analysis_history_agent_updated",
            "CREATE INDEX ix_analysis_history_agent_updated ON analysis_history(agent_name, updated_at)",
        )


def _m106_log_observability(conn: Connection) -> None:
    _add_column_if_missing(
        conn,
        "log_entries",
        "trace_id",
        "ALTER TABLE log_entries ADD COLUMN trace_id TEXT DEFAULT ''",
    )
    _add_column_if_missing(
        conn,
        "log_entries",
        "run_id",
        "ALTER TABLE log_entries ADD COLUMN run_id TEXT DEFAULT ''",
    )
    _add_column_if_missing(
        conn,
        "log_entries",
        "agent_name",
        "ALTER TABLE log_entries ADD COLUMN agent_name TEXT DEFAULT ''",
    )
    _add_column_if_missing(
        conn,
        "log_entries",
        "event",
        "ALTER TABLE log_entries ADD COLUMN event TEXT DEFAULT ''",
    )
    _add_column_if_missing(
        conn,
        "log_entries",
        "tags",
        "ALTER TABLE log_entries ADD COLUMN tags TEXT DEFAULT '{}'",
    )
    _add_column_if_missing(
        conn,
        "log_entries",
        "notify_status",
        "ALTER TABLE log_entries ADD COLUMN notify_status TEXT DEFAULT ''",
    )
    _add_column_if_missing(
        conn,
        "log_entries",
        "notify_reason",
        "ALTER TABLE log_entries ADD COLUMN notify_reason TEXT DEFAULT ''",
    )

    if _has_table(conn, "log_entries"):
        _create_index_if_missing(
            conn,
            "ix_log_entries_time_id",
            "CREATE INDEX ix_log_entries_time_id ON log_entries(timestamp, id)",
        )
        _create_index_if_missing(
            conn,
            "ix_log_entries_trace",
            "CREATE INDEX ix_log_entries_trace ON log_entries(trace_id)",
        )
        _create_index_if_missing(
            conn,
            "ix_log_entries_agent_event",
            "CREATE INDEX ix_log_entries_agent_event ON log_entries(agent_name, event)",
        )


def _m107_suggestion_market_dimension(conn: Connection) -> None:
    _add_column_if_missing(
        conn,
        "stock_suggestions",
        "stock_market",
        "ALTER TABLE stock_suggestions ADD COLUMN stock_market TEXT DEFAULT 'CN'",
    )

    if not _has_table(conn, "stock_suggestions"):
        return

    # 历史数据平滑回填：优先从 stocks 里推断 market，否则回退 CN。
    conn.execute(
        text(
            """
UPDATE stock_suggestions
SET stock_market = COALESCE(
    (
      SELECT s.market
      FROM stocks s
      WHERE s.symbol = stock_suggestions.stock_symbol
      ORDER BY CASE WHEN s.market='CN' THEN 0 ELSE 1 END, s.id ASC
      LIMIT 1
    ),
    'CN'
)
WHERE stock_market IS NULL OR TRIM(stock_market) = ''
"""
        )
    )
    _create_index_if_missing(
        conn,
        "ix_suggestion_market_symbol_time",
        "CREATE INDEX ix_suggestion_market_symbol_time ON stock_suggestions(stock_market, stock_symbol, created_at)",
    )
    _create_index_if_missing(
        conn,
        "ix_suggestion_market_expires",
        "CREATE INDEX ix_suggestion_market_expires ON stock_suggestions(stock_market, expires_at)",
    )


def _m108_entry_candidates_table(conn: Connection) -> None:
    conn.execute(
        text(
            """
CREATE TABLE IF NOT EXISTS entry_candidates (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  stock_symbol TEXT NOT NULL,
  stock_market TEXT NOT NULL DEFAULT 'CN',
  stock_name TEXT DEFAULT '',
  snapshot_date TEXT NOT NULL,
  status TEXT DEFAULT 'active',
  score REAL NOT NULL DEFAULT 0,
  confidence REAL,
  action TEXT NOT NULL DEFAULT 'watch',
  action_label TEXT NOT NULL DEFAULT '观望',
  signal TEXT DEFAULT '',
  reason TEXT DEFAULT '',
  entry_low REAL,
  entry_high REAL,
  stop_loss REAL,
  target_price REAL,
  invalidation TEXT DEFAULT '',
  source_agent TEXT DEFAULT '',
  source_suggestion_id INTEGER,
  source_trace_id TEXT DEFAULT '',
  evidence TEXT DEFAULT '[]',
  plan TEXT DEFAULT '{}',
  meta TEXT DEFAULT '{}',
  created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
  updated_at DATETIME DEFAULT CURRENT_TIMESTAMP,
  CONSTRAINT uq_entry_candidate_stock_date UNIQUE(stock_symbol, stock_market, snapshot_date)
)
"""
        )
    )
    _create_index_if_missing(
        conn,
        "ix_entry_candidate_score_date",
        "CREATE INDEX ix_entry_candidate_score_date ON entry_candidates(snapshot_date, score)",
    )
    _create_index_if_missing(
        conn,
        "ix_entry_candidate_status_updated",
        "CREATE INDEX ix_entry_candidate_status_updated ON entry_candidates(status, updated_at)",
    )

    # 历史平滑迁移：将每个市场/股票最新建议回填为“今日候选”基线记录。
    today = date.today().strftime("%Y-%m-%d")
    conn.execute(
        text(
            """
INSERT OR IGNORE INTO entry_candidates (
  stock_symbol, stock_market, stock_name, snapshot_date,
  status, score, action, action_label, signal, reason,
  source_agent, source_suggestion_id, evidence, plan, meta
)
SELECT
  s.stock_symbol,
  COALESCE(NULLIF(TRIM(s.stock_market), ''), 'CN') AS stock_market,
  COALESCE(s.stock_name, ''),
  :today AS snapshot_date,
  CASE
    WHEN s.action IN ('buy', 'add', 'hold', 'watch') THEN 'active'
    ELSE 'inactive'
  END AS status,
  CASE
    WHEN s.action = 'buy' THEN 78
    WHEN s.action = 'add' THEN 72
    WHEN s.action = 'hold' THEN 58
    WHEN s.action = 'watch' THEN 50
    ELSE 30
  END AS score,
  COALESCE(s.action, 'watch'),
  COALESCE(s.action_label, '观望'),
  COALESCE(s.signal, ''),
  COALESCE(s.reason, ''),
  COALESCE(s.agent_name, ''),
  s.id,
  '[]',
  '{}',
  COALESCE(s.meta, '{}')
FROM stock_suggestions s
JOIN (
  SELECT stock_symbol, COALESCE(NULLIF(TRIM(stock_market), ''), 'CN') AS stock_market, MAX(id) AS max_id
  FROM stock_suggestions
  GROUP BY stock_symbol, COALESCE(NULLIF(TRIM(stock_market), ''), 'CN')
) latest
ON latest.max_id = s.id
"""
        ),
        {"today": today},
    )


def _m109_entry_candidate_upgrade(conn: Connection) -> None:
    _add_column_if_missing(
        conn,
        "entry_candidates",
        "candidate_source",
        "ALTER TABLE entry_candidates ADD COLUMN candidate_source TEXT DEFAULT 'watchlist'",
    )
    _add_column_if_missing(
        conn,
        "entry_candidates",
        "strategy_tags",
        "ALTER TABLE entry_candidates ADD COLUMN strategy_tags TEXT DEFAULT '[]'",
    )
    _add_column_if_missing(
        conn,
        "entry_candidates",
        "is_holding_snapshot",
        "ALTER TABLE entry_candidates ADD COLUMN is_holding_snapshot INTEGER DEFAULT 0",
    )
    _add_column_if_missing(
        conn,
        "entry_candidates",
        "plan_quality",
        "ALTER TABLE entry_candidates ADD COLUMN plan_quality INTEGER DEFAULT 0",
    )
    _create_index_if_missing(
        conn,
        "ix_entry_candidate_source_score",
        "CREATE INDEX ix_entry_candidate_source_score ON entry_candidates(candidate_source, score)",
    )
    _create_index_if_missing(
        conn,
        "ix_entry_candidate_market_status",
        "CREATE INDEX ix_entry_candidate_market_status ON entry_candidates(stock_market, status)",
    )

    conn.execute(
        text(
            """
CREATE TABLE IF NOT EXISTS entry_candidate_feedback (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  snapshot_date TEXT DEFAULT '',
  stock_symbol TEXT NOT NULL,
  stock_market TEXT NOT NULL DEFAULT 'CN',
  candidate_source TEXT NOT NULL DEFAULT 'watchlist',
  strategy_tags TEXT DEFAULT '[]',
  useful INTEGER DEFAULT 1,
  reason TEXT DEFAULT '',
  created_at DATETIME DEFAULT CURRENT_TIMESTAMP
)
"""
        )
    )
    _create_index_if_missing(
        conn,
        "ix_entry_feedback_time",
        "CREATE INDEX ix_entry_feedback_time ON entry_candidate_feedback(created_at)",
    )
    _create_index_if_missing(
        conn,
        "ix_entry_feedback_symbol_day",
        "CREATE INDEX ix_entry_feedback_symbol_day ON entry_candidate_feedback(stock_market, stock_symbol, snapshot_date)",
    )
    _create_index_if_missing(
        conn,
        "ix_entry_feedback_source",
        "CREATE INDEX ix_entry_feedback_source ON entry_candidate_feedback(candidate_source)",
    )


def _m110_entry_candidate_outcomes(conn: Connection) -> None:
    conn.execute(
        text(
            """
CREATE TABLE IF NOT EXISTS entry_candidate_outcomes (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  candidate_id INTEGER NOT NULL REFERENCES entry_candidates(id) ON DELETE CASCADE,
  snapshot_date TEXT DEFAULT '',
  stock_symbol TEXT NOT NULL,
  stock_market TEXT NOT NULL DEFAULT 'CN',
  candidate_source TEXT NOT NULL DEFAULT 'watchlist',
  strategy_tags TEXT DEFAULT '[]',
  horizon_days INTEGER NOT NULL DEFAULT 1,
  target_date TEXT DEFAULT '',
  base_price REAL,
  outcome_price REAL,
  outcome_return_pct REAL,
  hit_target INTEGER,
  hit_stop INTEGER,
  outcome_status TEXT DEFAULT 'pending',
  meta TEXT DEFAULT '{}',
  evaluated_at DATETIME,
  created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
  CONSTRAINT uq_entry_outcome_candidate_horizon UNIQUE(candidate_id, horizon_days)
)
"""
        )
    )
    _create_index_if_missing(
        conn,
        "ix_entry_outcome_status_horizon",
        "CREATE INDEX ix_entry_outcome_status_horizon ON entry_candidate_outcomes(outcome_status, horizon_days)",
    )
    _create_index_if_missing(
        conn,
        "ix_entry_outcome_symbol_day",
        "CREATE INDEX ix_entry_outcome_symbol_day ON entry_candidate_outcomes(stock_market, stock_symbol, snapshot_date)",
    )


def _m111_strategy_layer(conn: Connection) -> None:
    conn.execute(
        text(
            """
CREATE TABLE IF NOT EXISTS strategy_catalog (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  code TEXT NOT NULL UNIQUE,
  name TEXT NOT NULL,
  description TEXT DEFAULT '',
  version TEXT DEFAULT 'v1',
  enabled INTEGER DEFAULT 1,
  market_scope TEXT DEFAULT 'ALL',
  risk_level TEXT DEFAULT 'medium',
  params TEXT DEFAULT '{}',
  default_weight REAL DEFAULT 1.0,
  created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
  updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
)
"""
        )
    )
    _create_index_if_missing(
        conn,
        "ix_strategy_catalog_enabled",
        "CREATE INDEX ix_strategy_catalog_enabled ON strategy_catalog(enabled)",
    )

    conn.execute(
        text(
            """
CREATE TABLE IF NOT EXISTS strategy_signal_runs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  snapshot_date TEXT NOT NULL,
  stock_symbol TEXT NOT NULL,
  stock_market TEXT NOT NULL DEFAULT 'CN',
  stock_name TEXT DEFAULT '',
  strategy_code TEXT NOT NULL,
  strategy_name TEXT DEFAULT '',
  strategy_version TEXT DEFAULT 'v1',
  risk_level TEXT DEFAULT 'medium',
  source_pool TEXT DEFAULT 'watchlist',
  score REAL NOT NULL DEFAULT 0,
  rank_score REAL NOT NULL DEFAULT 0,
  confidence REAL,
  status TEXT DEFAULT 'active',
  action TEXT DEFAULT 'watch',
  action_label TEXT DEFAULT '观望',
  signal TEXT DEFAULT '',
  reason TEXT DEFAULT '',
  evidence TEXT DEFAULT '[]',
  holding_days INTEGER DEFAULT 3,
  entry_low REAL,
  entry_high REAL,
  stop_loss REAL,
  target_price REAL,
  invalidation TEXT DEFAULT '',
  plan_quality INTEGER DEFAULT 0,
  source_agent TEXT DEFAULT '',
  source_suggestion_id INTEGER,
  source_candidate_id INTEGER,
  trace_id TEXT DEFAULT '',
  is_holding_snapshot INTEGER DEFAULT 0,
  context_quality_score REAL,
  payload TEXT DEFAULT '{}',
  created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
  updated_at DATETIME DEFAULT CURRENT_TIMESTAMP,
  CONSTRAINT uq_strategy_signal_daily_unique UNIQUE(snapshot_date, stock_symbol, stock_market, strategy_code, source_candidate_id)
)
"""
        )
    )
    _create_index_if_missing(
        conn,
        "ix_strategy_signal_snapshot_rank",
        "CREATE INDEX ix_strategy_signal_snapshot_rank ON strategy_signal_runs(snapshot_date, rank_score)",
    )
    _create_index_if_missing(
        conn,
        "ix_strategy_signal_strategy_market",
        "CREATE INDEX ix_strategy_signal_strategy_market ON strategy_signal_runs(strategy_code, stock_market)",
    )
    _create_index_if_missing(
        conn,
        "ix_strategy_signal_status",
        "CREATE INDEX ix_strategy_signal_status ON strategy_signal_runs(status, updated_at)",
    )

    conn.execute(
        text(
            """
CREATE TABLE IF NOT EXISTS strategy_outcomes (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  signal_run_id INTEGER NOT NULL REFERENCES strategy_signal_runs(id) ON DELETE CASCADE,
  strategy_code TEXT NOT NULL,
  snapshot_date TEXT DEFAULT '',
  stock_symbol TEXT NOT NULL,
  stock_market TEXT NOT NULL DEFAULT 'CN',
  source_pool TEXT DEFAULT 'watchlist',
  horizon_days INTEGER NOT NULL DEFAULT 1,
  target_date TEXT DEFAULT '',
  base_price REAL,
  outcome_price REAL,
  outcome_return_pct REAL,
  hit_target INTEGER,
  hit_stop INTEGER,
  outcome_status TEXT DEFAULT 'pending',
  meta TEXT DEFAULT '{}',
  evaluated_at DATETIME,
  created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
  CONSTRAINT uq_strategy_outcome_signal_horizon UNIQUE(signal_run_id, horizon_days)
)
"""
        )
    )
    _create_index_if_missing(
        conn,
        "ix_strategy_outcome_strategy_horizon",
        "CREATE INDEX ix_strategy_outcome_strategy_horizon ON strategy_outcomes(strategy_code, horizon_days)",
    )
    _create_index_if_missing(
        conn,
        "ix_strategy_outcome_market_date",
        "CREATE INDEX ix_strategy_outcome_market_date ON strategy_outcomes(stock_market, target_date)",
    )
    _create_index_if_missing(
        conn,
        "ix_strategy_outcome_status",
        "CREATE INDEX ix_strategy_outcome_status ON strategy_outcomes(outcome_status, evaluated_at)",
    )

    conn.execute(
        text(
            """
CREATE TABLE IF NOT EXISTS strategy_weights (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  strategy_code TEXT NOT NULL,
  market TEXT NOT NULL DEFAULT 'ALL',
  regime TEXT NOT NULL DEFAULT 'default',
  weight REAL NOT NULL DEFAULT 1.0,
  reason TEXT DEFAULT '',
  meta TEXT DEFAULT '{}',
  effective_from DATETIME DEFAULT CURRENT_TIMESTAMP,
  created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
  updated_at DATETIME DEFAULT CURRENT_TIMESTAMP,
  CONSTRAINT uq_strategy_weight_key UNIQUE(strategy_code, market, regime)
)
"""
        )
    )
    _create_index_if_missing(
        conn,
        "ix_strategy_weight_effective",
        "CREATE INDEX ix_strategy_weight_effective ON strategy_weights(effective_from)",
    )

    conn.execute(
        text(
            """
CREATE TABLE IF NOT EXISTS strategy_weight_history (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  strategy_code TEXT NOT NULL,
  market TEXT NOT NULL DEFAULT 'ALL',
  regime TEXT NOT NULL DEFAULT 'default',
  old_weight REAL NOT NULL DEFAULT 1.0,
  new_weight REAL NOT NULL DEFAULT 1.0,
  reason TEXT DEFAULT '',
  window_days INTEGER DEFAULT 45,
  sample_size INTEGER DEFAULT 0,
  meta TEXT DEFAULT '{}',
  created_at DATETIME DEFAULT CURRENT_TIMESTAMP
)
"""
        )
    )
    _create_index_if_missing(
        conn,
        "ix_strategy_weight_history_time",
        "CREATE INDEX ix_strategy_weight_history_time ON strategy_weight_history(created_at)",
    )
    _create_index_if_missing(
        conn,
        "ix_strategy_weight_history_strategy_market",
        "CREATE INDEX ix_strategy_weight_history_strategy_market ON strategy_weight_history(strategy_code, market)",
    )

    # Seed strategy catalog (parameterized to avoid ':' bind parsing in JSON literals)
    seed_sql = text(
        """
INSERT OR IGNORE INTO strategy_catalog(
  code, name, description, version, enabled, market_scope, risk_level, params, default_weight
)
VALUES(
  :code, :name, :description, :version, :enabled, :market_scope, :risk_level, :params, :default_weight
)
"""
    )
    seed_rows = [
        {
            "code": "trend_follow",
            "name": "趋势延续",
            "description": "顺势跟随，优先均线多头且动量延续",
            "version": "v1",
            "enabled": 1,
            "market_scope": "ALL",
            "risk_level": "medium",
            "params": '{"horizon_days":5}',
            "default_weight": 1.15,
        },
        {
            "code": "macd_golden",
            "name": "MACD金叉",
            "description": "MACD 金叉确认，偏中短线",
            "version": "v1",
            "enabled": 1,
            "market_scope": "ALL",
            "risk_level": "medium",
            "params": '{"horizon_days":3}',
            "default_weight": 1.10,
        },
        {
            "code": "volume_breakout",
            "name": "放量突破",
            "description": "放量突破关键位，偏进攻",
            "version": "v1",
            "enabled": 1,
            "market_scope": "ALL",
            "risk_level": "high",
            "params": '{"horizon_days":3}',
            "default_weight": 1.18,
        },
        {
            "code": "pullback",
            "name": "回踩确认",
            "description": "回踩支撑后二次启动",
            "version": "v1",
            "enabled": 1,
            "market_scope": "ALL",
            "risk_level": "low",
            "params": '{"horizon_days":5}',
            "default_weight": 1.05,
        },
        {
            "code": "rebound",
            "name": "超跌反弹",
            "description": "超跌后的反弹交易",
            "version": "v1",
            "enabled": 1,
            "market_scope": "ALL",
            "risk_level": "high",
            "params": '{"horizon_days":3}',
            "default_weight": 0.95,
        },
        {
            "code": "watchlist_agent",
            "name": "Agent建议",
            "description": "来自既有 Agent 的综合建议映射",
            "version": "v1",
            "enabled": 1,
            "market_scope": "ALL",
            "risk_level": "medium",
            "params": '{"horizon_days":3}',
            "default_weight": 1.00,
        },
        {
            "code": "market_scan",
            "name": "市场扫描",
            "description": "市场池扫描策略（热门与活跃）",
            "version": "v1",
            "enabled": 1,
            "market_scope": "ALL",
            "risk_level": "medium",
            "params": '{"horizon_days":3}',
            "default_weight": 1.08,
        },
    ]
    for row in seed_rows:
        conn.execute(seed_sql, row)

    # Legacy smooth migration: entry_candidates -> strategy_signal_runs
    if _has_table(conn, "entry_candidates"):
        conn.execute(
            text(
                """
INSERT OR IGNORE INTO strategy_signal_runs (
  snapshot_date, stock_symbol, stock_market, stock_name,
  strategy_code, strategy_name, strategy_version, risk_level, source_pool,
  score, rank_score, confidence, status, action, action_label, signal, reason,
  evidence, holding_days, entry_low, entry_high, stop_loss, target_price, invalidation,
  plan_quality, source_agent, source_suggestion_id, source_candidate_id, trace_id,
  is_holding_snapshot, payload, created_at, updated_at
)
SELECT
  ec.snapshot_date,
  ec.stock_symbol,
  ec.stock_market,
  ec.stock_name,
  CASE
    WHEN ec.strategy_tags LIKE '%trend_follow%' THEN 'trend_follow'
    WHEN ec.strategy_tags LIKE '%macd_golden%' THEN 'macd_golden'
    WHEN ec.strategy_tags LIKE '%volume_breakout%' THEN 'volume_breakout'
    WHEN ec.strategy_tags LIKE '%pullback%' THEN 'pullback'
    WHEN ec.strategy_tags LIKE '%rebound%' THEN 'rebound'
    WHEN ec.candidate_source = 'market_scan' THEN 'market_scan'
    ELSE 'watchlist_agent'
  END AS strategy_code,
  CASE
    WHEN ec.strategy_tags LIKE '%trend_follow%' THEN '趋势延续'
    WHEN ec.strategy_tags LIKE '%macd_golden%' THEN 'MACD金叉'
    WHEN ec.strategy_tags LIKE '%volume_breakout%' THEN '放量突破'
    WHEN ec.strategy_tags LIKE '%pullback%' THEN '回踩确认'
    WHEN ec.strategy_tags LIKE '%rebound%' THEN '超跌反弹'
    WHEN ec.candidate_source = 'market_scan' THEN '市场扫描'
    ELSE 'Agent建议'
  END AS strategy_name,
  'v1' AS strategy_version,
  CASE
    WHEN ec.action IN ('buy', 'add') AND ec.score >= 80 THEN 'high'
    WHEN ec.action IN ('watch', 'hold') THEN 'low'
    ELSE 'medium'
  END AS risk_level,
  COALESCE(ec.candidate_source, 'watchlist') AS source_pool,
  ec.score,
  ec.score,
  ec.confidence,
  ec.status,
  ec.action,
  ec.action_label,
  COALESCE(ec.signal, ''),
  COALESCE(ec.reason, ''),
  COALESCE(ec.evidence, '[]'),
  3,
  ec.entry_low,
  ec.entry_high,
  ec.stop_loss,
  ec.target_price,
  COALESCE(ec.invalidation, ''),
  COALESCE(ec.plan_quality, 0),
  COALESCE(ec.source_agent, ''),
  ec.source_suggestion_id,
  ec.id,
  COALESCE(ec.source_trace_id, ''),
  COALESCE(ec.is_holding_snapshot, 0),
  COALESCE(ec.meta, '{}'),
  ec.created_at,
  ec.updated_at
FROM entry_candidates ec
"""
            )
        )

    # Legacy smooth migration: entry_candidate_outcomes -> strategy_outcomes
    if _has_table(conn, "entry_candidate_outcomes"):
        conn.execute(
            text(
                """
INSERT OR IGNORE INTO strategy_outcomes (
  signal_run_id, strategy_code, snapshot_date, stock_symbol, stock_market, source_pool,
  horizon_days, target_date, base_price, outcome_price, outcome_return_pct,
  hit_target, hit_stop, outcome_status, meta, evaluated_at, created_at
)
SELECT
  sr.id,
  sr.strategy_code,
  eco.snapshot_date,
  eco.stock_symbol,
  eco.stock_market,
  COALESCE(eco.candidate_source, 'watchlist'),
  eco.horizon_days,
  eco.target_date,
  eco.base_price,
  eco.outcome_price,
  eco.outcome_return_pct,
  eco.hit_target,
  eco.hit_stop,
  eco.outcome_status,
  COALESCE(eco.meta, '{}'),
  eco.evaluated_at,
  eco.created_at
FROM entry_candidate_outcomes eco
JOIN strategy_signal_runs sr ON sr.source_candidate_id = eco.candidate_id
"""
            )
        )


def _m112_strategy_analytics_snapshots(conn: Connection) -> None:
    conn.execute(
        text(
            """
CREATE TABLE IF NOT EXISTS market_regime_snapshots (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  snapshot_date TEXT NOT NULL,
  market TEXT NOT NULL DEFAULT 'CN',
  regime TEXT NOT NULL DEFAULT 'neutral',
  regime_score REAL NOT NULL DEFAULT 0.0,
  confidence REAL NOT NULL DEFAULT 0.0,
  breadth_up_pct REAL,
  avg_change_pct REAL,
  volatility_pct REAL,
  active_ratio REAL,
  sample_size INTEGER DEFAULT 0,
  meta TEXT DEFAULT '{}',
  created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
  updated_at DATETIME DEFAULT CURRENT_TIMESTAMP,
  CONSTRAINT uq_market_regime_day_market UNIQUE(snapshot_date, market)
)
"""
        )
    )
    _create_index_if_missing(
        conn,
        "ix_market_regime_snapshot",
        "CREATE INDEX ix_market_regime_snapshot ON market_regime_snapshots(snapshot_date, market)",
    )
    _create_index_if_missing(
        conn,
        "ix_market_regime_type",
        "CREATE INDEX ix_market_regime_type ON market_regime_snapshots(regime)",
    )

    conn.execute(
        text(
            """
CREATE TABLE IF NOT EXISTS strategy_factor_snapshots (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  signal_run_id INTEGER NOT NULL REFERENCES strategy_signal_runs(id) ON DELETE CASCADE,
  snapshot_date TEXT NOT NULL,
  stock_symbol TEXT NOT NULL,
  stock_market TEXT NOT NULL DEFAULT 'CN',
  strategy_code TEXT NOT NULL,
  alpha_score REAL DEFAULT 0.0,
  catalyst_score REAL DEFAULT 0.0,
  quality_score REAL DEFAULT 0.0,
  risk_penalty REAL DEFAULT 0.0,
  crowd_penalty REAL DEFAULT 0.0,
  source_bonus REAL DEFAULT 0.0,
  regime_multiplier REAL DEFAULT 1.0,
  final_score REAL NOT NULL DEFAULT 0.0,
  factor_payload TEXT DEFAULT '{}',
  created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
  updated_at DATETIME DEFAULT CURRENT_TIMESTAMP,
  CONSTRAINT uq_strategy_factor_signal UNIQUE(signal_run_id)
)
"""
        )
    )
    _create_index_if_missing(
        conn,
        "ix_strategy_factor_snapshot_score",
        "CREATE INDEX ix_strategy_factor_snapshot_score ON strategy_factor_snapshots(snapshot_date, final_score)",
    )
    _create_index_if_missing(
        conn,
        "ix_strategy_factor_strategy_market",
        "CREATE INDEX ix_strategy_factor_strategy_market ON strategy_factor_snapshots(strategy_code, stock_market)",
    )

    conn.execute(
        text(
            """
CREATE TABLE IF NOT EXISTS portfolio_risk_snapshots (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  snapshot_date TEXT NOT NULL,
  market TEXT NOT NULL DEFAULT 'CN',
  total_signals INTEGER DEFAULT 0,
  active_signals INTEGER DEFAULT 0,
  held_signals INTEGER DEFAULT 0,
  unheld_signals INTEGER DEFAULT 0,
  high_risk_ratio REAL,
  concentration_top5 REAL,
  avg_rank_score REAL,
  risk_level TEXT DEFAULT 'medium',
  meta TEXT DEFAULT '{}',
  created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
  updated_at DATETIME DEFAULT CURRENT_TIMESTAMP,
  CONSTRAINT uq_portfolio_risk_day_market UNIQUE(snapshot_date, market)
)
"""
        )
    )
    _create_index_if_missing(
        conn,
        "ix_portfolio_risk_snapshot",
        "CREATE INDEX ix_portfolio_risk_snapshot ON portfolio_risk_snapshots(snapshot_date, market)",
    )

    if not _has_table(conn, "strategy_signal_runs"):
        return

    rows = conn.execute(
        text(
            """
SELECT
  id,
  snapshot_date,
  stock_symbol,
  stock_market,
  strategy_code,
  status,
  risk_level,
  rank_score,
  is_holding_snapshot,
  payload
FROM strategy_signal_runs
ORDER BY snapshot_date DESC, stock_market ASC, rank_score DESC
"""
        )
    ).fetchall()
    if not rows:
        return

    factor_insert = text(
        """
INSERT OR IGNORE INTO strategy_factor_snapshots(
  signal_run_id, snapshot_date, stock_symbol, stock_market, strategy_code,
  alpha_score, catalyst_score, quality_score, risk_penalty, crowd_penalty, source_bonus,
  regime_multiplier, final_score, factor_payload
)
VALUES(
  :signal_run_id, :snapshot_date, :stock_symbol, :stock_market, :strategy_code,
  :alpha_score, :catalyst_score, :quality_score, :risk_penalty, :crowd_penalty, :source_bonus,
  :regime_multiplier, :final_score, :factor_payload
)
"""
    )

    bucket: dict[tuple[str, str], dict] = {}
    for r in rows:
        signal_id = int(r[0])
        snapshot_date = str(r[1] or "")
        stock_symbol = str(r[2] or "")
        stock_market = str(r[3] or "CN")
        strategy_code = str(r[4] or "")
        status = str(r[5] or "")
        risk_level = str(r[6] or "medium")
        rank_score = float(r[7] or 0.0)
        is_holding = bool(r[8] or 0)
        payload_raw = r[9]

        payload_obj = {}
        if isinstance(payload_raw, str) and payload_raw.strip():
            try:
                payload_obj = json.loads(payload_raw)
            except Exception:
                payload_obj = {}
        elif isinstance(payload_raw, dict):
            payload_obj = payload_raw

        change_pct = None
        source_meta = payload_obj.get("source_meta") if isinstance(payload_obj, dict) else None
        if isinstance(source_meta, dict):
            quote = source_meta.get("quote") if isinstance(source_meta.get("quote"), dict) else {}
            try:
                if quote.get("change_pct") is not None:
                    change_pct = float(quote.get("change_pct"))
            except Exception:
                change_pct = None

        # Backfill factor snapshot with conservative decomposition.
        conn.execute(
            factor_insert,
            {
                "signal_run_id": signal_id,
                "snapshot_date": snapshot_date,
                "stock_symbol": stock_symbol,
                "stock_market": stock_market,
                "strategy_code": strategy_code,
                "alpha_score": round(rank_score * 0.35, 4),
                "catalyst_score": 0.0,
                "quality_score": round(rank_score * 0.15, 4),
                "risk_penalty": 0.0,
                "crowd_penalty": 0.0,
                "source_bonus": 0.0,
                "regime_multiplier": 1.0,
                "final_score": round(rank_score, 4),
                "factor_payload": json.dumps(
                    {
                        "backfilled": True,
                        "change_pct": change_pct,
                    },
                    ensure_ascii=False,
                ),
            },
        )

        key = (snapshot_date, stock_market)
        agg = bucket.setdefault(
            key,
            {
                "scores": [],
                "changes": [],
                "total": 0,
                "active": 0,
                "held": 0,
                "high_risk": 0,
            },
        )
        agg["total"] += 1
        if status == "active":
            agg["active"] += 1
        if is_holding:
            agg["held"] += 1
        if risk_level == "high":
            agg["high_risk"] += 1
        agg["scores"].append(rank_score)
        if change_pct is not None:
            agg["changes"].append(change_pct)

    regime_insert = text(
        """
INSERT OR REPLACE INTO market_regime_snapshots(
  snapshot_date, market, regime, regime_score, confidence, breadth_up_pct,
  avg_change_pct, volatility_pct, active_ratio, sample_size, meta, updated_at
)
VALUES(
  :snapshot_date, :market, :regime, :regime_score, :confidence, :breadth_up_pct,
  :avg_change_pct, :volatility_pct, :active_ratio, :sample_size, :meta, CURRENT_TIMESTAMP
)
"""
    )
    risk_insert = text(
        """
INSERT OR REPLACE INTO portfolio_risk_snapshots(
  snapshot_date, market, total_signals, active_signals, held_signals, unheld_signals,
  high_risk_ratio, concentration_top5, avg_rank_score, risk_level, meta, updated_at
)
VALUES(
  :snapshot_date, :market, :total_signals, :active_signals, :held_signals, :unheld_signals,
  :high_risk_ratio, :concentration_top5, :avg_rank_score, :risk_level, :meta, CURRENT_TIMESTAMP
)
"""
    )

    for (snap, market), agg in bucket.items():
        total = int(agg["total"] or 0)
        active = int(agg["active"] or 0)
        held = int(agg["held"] or 0)
        unheld = max(0, total - held)
        scores = sorted([float(x) for x in agg["scores"] if x is not None], reverse=True)
        score_sum = sum(scores)
        avg_score = (score_sum / total) if total else 0.0
        top5 = sum(scores[:5])
        concentration = (top5 / score_sum) if score_sum > 0 else 0.0
        high_risk_ratio = (float(agg["high_risk"]) / total) if total else 0.0

        changes = [float(x) for x in agg["changes"] if x is not None]
        breadth_up_pct = (
            sum(1 for c in changes if c > 0) / len(changes) * 100.0 if changes else None
        )
        avg_change_pct = (sum(changes) / len(changes)) if changes else None
        volatility_pct = None
        if len(changes) >= 2:
            mean = sum(changes) / len(changes)
            variance = sum((c - mean) ** 2 for c in changes) / (len(changes) - 1)
            volatility_pct = variance ** 0.5

        active_ratio = (active / total) if total else 0.0
        breadth_norm = (
            max(-1.0, min(1.0, ((breadth_up_pct or 50.0) - 50.0) / 50.0))
            if breadth_up_pct is not None
            else 0.0
        )
        change_norm = (
            max(-1.0, min(1.0, (avg_change_pct or 0.0) / 3.0))
            if avg_change_pct is not None
            else 0.0
        )
        active_norm = max(-1.0, min(1.0, (active_ratio - 0.5) / 0.5))
        regime_score = 0.45 * breadth_norm + 0.30 * change_norm + 0.25 * active_norm
        if regime_score >= 0.20:
            regime = "bullish"
        elif regime_score <= -0.20:
            regime = "bearish"
        else:
            regime = "neutral"
        confidence = min(
            1.0,
            max(0.0, abs(regime_score) * 1.4 + min(0.4, total / 250.0)),
        )

        if high_risk_ratio >= 0.45 or concentration >= 0.65:
            risk_level = "high"
        elif high_risk_ratio >= 0.28 or concentration >= 0.48:
            risk_level = "medium"
        else:
            risk_level = "low"

        conn.execute(
            regime_insert,
            {
                "snapshot_date": snap,
                "market": market,
                "regime": regime,
                "regime_score": round(regime_score, 4),
                "confidence": round(confidence, 4),
                "breadth_up_pct": round(breadth_up_pct, 4) if breadth_up_pct is not None else None,
                "avg_change_pct": round(avg_change_pct, 4) if avg_change_pct is not None else None,
                "volatility_pct": round(volatility_pct, 4) if volatility_pct is not None else None,
                "active_ratio": round(active_ratio, 4),
                "sample_size": total,
                "meta": json.dumps(
                    {
                        "from_strategy_runs": True,
                        "active_signals": active,
                    },
                    ensure_ascii=False,
                ),
            },
        )
        conn.execute(
            risk_insert,
            {
                "snapshot_date": snap,
                "market": market,
                "total_signals": total,
                "active_signals": active,
                "held_signals": held,
                "unheld_signals": unheld,
                "high_risk_ratio": round(high_risk_ratio, 4),
                "concentration_top5": round(concentration, 4),
                "avg_rank_score": round(avg_score, 4),
                "risk_level": risk_level,
                "meta": json.dumps(
                    {
                        "from_strategy_runs": True,
                        "score_sum": round(score_sum, 4),
                    },
                    ensure_ascii=False,
                ),
            },
        )


def _m113_market_scan_snapshot_and_mixed_source(conn: Connection) -> None:
    conn.execute(
        text(
            """
CREATE TABLE IF NOT EXISTS market_scan_snapshots (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  snapshot_date TEXT NOT NULL,
  stock_symbol TEXT NOT NULL,
  stock_market TEXT NOT NULL DEFAULT 'CN',
  stock_name TEXT DEFAULT '',
  source TEXT NOT NULL DEFAULT 'market_scan',
  score_seed REAL NOT NULL DEFAULT 0.0,
  quote TEXT DEFAULT '{}',
  meta TEXT DEFAULT '{}',
  created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
  updated_at DATETIME DEFAULT CURRENT_TIMESTAMP,
  CONSTRAINT uq_market_scan_snapshot_symbol UNIQUE(snapshot_date, stock_symbol, stock_market)
)
"""
        )
    )
    _create_index_if_missing(
        conn,
        "ix_market_scan_snapshot_day_market",
        "CREATE INDEX ix_market_scan_snapshot_day_market ON market_scan_snapshots(snapshot_date, stock_market)",
    )
    _create_index_if_missing(
        conn,
        "ix_market_scan_snapshot_source",
        "CREATE INDEX ix_market_scan_snapshot_source ON market_scan_snapshots(snapshot_date, source)",
    )

    if _has_table(conn, "entry_candidates"):
        conn.execute(
            text(
                """
UPDATE entry_candidates
SET candidate_source = 'mixed'
WHERE candidate_source = 'market_scan'
  AND source_suggestion_id IS NOT NULL
"""
            )
        )
    if _has_table(conn, "strategy_signal_runs"):
        conn.execute(
            text(
                """
UPDATE strategy_signal_runs
SET source_pool = 'mixed'
WHERE source_pool = 'market_scan'
  AND source_suggestion_id IS NOT NULL
"""
            )
        )


def _m114_paper_trading_tables(conn: Connection) -> None:
    """创建模拟盘三张表。"""
    if not _has_table(conn, "paper_trading_account"):
        conn.execute(
            text(
                """
CREATE TABLE paper_trading_account (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    initial_capital REAL NOT NULL DEFAULT 1000000.0,
    current_capital REAL NOT NULL DEFAULT 1000000.0,
    total_pnl REAL NOT NULL DEFAULT 0.0,
    total_trades INTEGER NOT NULL DEFAULT 0,
    winning_trades INTEGER NOT NULL DEFAULT 0,
    max_drawdown_pct REAL NOT NULL DEFAULT 0.0,
    peak_capital REAL NOT NULL DEFAULT 1000000.0,
    enabled BOOLEAN DEFAULT 1,
    created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
)
"""
            )
        )
    if not _has_table(conn, "paper_trading_positions"):
        conn.execute(
            text(
                """
CREATE TABLE paper_trading_positions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    stock_symbol TEXT NOT NULL,
    stock_market TEXT NOT NULL DEFAULT 'CN',
    stock_name TEXT DEFAULT '',
    quantity INTEGER NOT NULL DEFAULT 100,
    entry_price REAL NOT NULL,
    stop_loss REAL,
    target_price REAL,
    current_price REAL,
    unrealized_pnl REAL NOT NULL DEFAULT 0.0,
    status TEXT NOT NULL DEFAULT 'open',
    signal_run_id INTEGER,
    signal_snapshot_date TEXT DEFAULT '',
    signal_action TEXT DEFAULT '',
    strategy_code TEXT DEFAULT '',
    opened_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    closed_at DATETIME,
    updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
)
"""
            )
        )
        conn.execute(text("CREATE INDEX ix_paper_pos_status ON paper_trading_positions(status)"))
        conn.execute(text("CREATE INDEX ix_paper_pos_symbol_market ON paper_trading_positions(stock_symbol, stock_market)"))
    if not _has_table(conn, "paper_trading_trades"):
        conn.execute(
            text(
                """
CREATE TABLE paper_trading_trades (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    stock_symbol TEXT NOT NULL,
    stock_market TEXT NOT NULL DEFAULT 'CN',
    stock_name TEXT DEFAULT '',
    quantity INTEGER NOT NULL DEFAULT 100,
    entry_price REAL NOT NULL,
    exit_price REAL NOT NULL,
    pnl REAL NOT NULL DEFAULT 0.0,
    pnl_pct REAL NOT NULL DEFAULT 0.0,
    exit_reason TEXT NOT NULL DEFAULT '',
    signal_run_id INTEGER,
    signal_snapshot_date TEXT DEFAULT '',
    strategy_code TEXT DEFAULT '',
    holding_days INTEGER DEFAULT 0,
    opened_at DATETIME,
    closed_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    meta TEXT DEFAULT '{}'
)
"""
            )
        )
        conn.execute(text("CREATE INDEX ix_paper_trade_closed ON paper_trading_trades(closed_at)"))
        conn.execute(text("CREATE INDEX ix_paper_trade_symbol ON paper_trading_trades(stock_symbol, stock_market)"))


def _m115_paper_trading_excluded_markets(conn: Connection) -> None:
    """模拟盘账户新增 excluded_markets 字段。"""
    _add_column_if_missing(
        conn,
        "paper_trading_account",
        "excluded_markets",
        "ALTER TABLE paper_trading_account ADD COLUMN excluded_markets TEXT DEFAULT '[]'",
    )


def _m116_chat_tables(conn: Connection) -> None:
    """AI 对话表。"""
    conn.execute(
        text("""
        CREATE TABLE IF NOT EXISTS chat_conversations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT DEFAULT '',
            stock_symbol TEXT,
            stock_market TEXT,
            ai_model_id INTEGER,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """)
    )
    conn.execute(
        text("""
        CREATE TABLE IF NOT EXISTS chat_messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            conversation_id INTEGER NOT NULL,
            role TEXT NOT NULL DEFAULT 'user',
            content TEXT NOT NULL DEFAULT '',
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """)
    )
    _create_index_if_missing(
        conn, "ix_chat_conv_updated",
        "CREATE INDEX ix_chat_conv_updated ON chat_conversations(updated_at)",
    )
    _create_index_if_missing(
        conn, "ix_chat_conv_stock",
        "CREATE INDEX ix_chat_conv_stock ON chat_conversations(stock_symbol, stock_market)",
    )
    _create_index_if_missing(
        conn, "ix_chat_msg_conv",
        "CREATE INDEX ix_chat_msg_conv ON chat_messages(conversation_id, created_at)",
    )


def _m117_chat_initial_context(conn: Connection) -> None:
    """Add initial_context column to chat_conversations."""
    try:
        conn.execute(text("ALTER TABLE chat_conversations ADD COLUMN initial_context TEXT"))
    except Exception:
        pass  # column already exists


def _m118_paper_trading_market_allocations(conn: Connection) -> None:
    """模拟盘账户新增 market_allocations（各市场投资比例），并由 excluded_markets 回填。"""
    _add_column_if_missing(
        conn,
        "paper_trading_account",
        "market_allocations",
        "ALTER TABLE paper_trading_account ADD COLUMN market_allocations TEXT DEFAULT '{}'",
    )
    if not _has_table(conn, "paper_trading_account"):
        return

    # 迁移必须自包含，不能依赖业务模块的运行时代码。
    def allocations_from_excluded(excluded: list[str]) -> dict[str, float]:
        markets = ("CN", "HK", "US")
        defaults = {"CN": 0.5, "HK": 0.3, "US": 0.2}
        excluded_set = {market.upper() for market in excluded}
        weights = {market: defaults[market] for market in markets if market not in excluded_set}
        total = sum(weights.values())
        if total <= 0:
            return {"CN": 1.0, "HK": 0.0, "US": 0.0}
        return {market: round(weights.get(market, 0.0) / total, 6) for market in markets}

    rows = conn.execute(
        text("SELECT id, excluded_markets, market_allocations FROM paper_trading_account")
    ).fetchall()
    for r in rows:
        row_id = r[0]

        # 已有非空比例则跳过，避免覆盖用户配置
        raw_alloc = r[2]
        has_alloc = False
        if isinstance(raw_alloc, str) and raw_alloc.strip() and raw_alloc.strip() not in ("{}", "null"):
            try:
                has_alloc = bool(json.loads(raw_alloc))
            except Exception:
                has_alloc = False
        elif isinstance(raw_alloc, dict):
            has_alloc = bool(raw_alloc)
        if has_alloc:
            continue

        excluded: list[str] = []
        raw_excluded = r[1]
        if isinstance(raw_excluded, str) and raw_excluded.strip():
            try:
                parsed = json.loads(raw_excluded)
                if isinstance(parsed, list):
                    excluded = [str(x) for x in parsed]
            except Exception:
                excluded = []
        elif isinstance(raw_excluded, list):
            excluded = [str(x) for x in raw_excluded]

        alloc = allocations_from_excluded(excluded)
        conn.execute(
            text("UPDATE paper_trading_account SET market_allocations = :alloc WHERE id = :id"),
            {"alloc": json.dumps(alloc, ensure_ascii=False), "id": row_id},
        )


def _m119_pat_and_mcp_tables(conn: Connection) -> None:
    """PAT 令牌表 + MCP 调用日志表(MCP Server 鉴权与审计)。"""
    conn.execute(
        text(
            """
        CREATE TABLE IF NOT EXISTS personal_access_tokens (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT DEFAULT '',
            token_hash TEXT NOT NULL,
            prefix TEXT DEFAULT '',
            scopes_json TEXT DEFAULT '[]',
            expires_at TIMESTAMP,
            last_used_at TIMESTAMP,
            last_used_ip TEXT,
            revoked_at TIMESTAMP,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """
        )
    )
    # 与 ORM 模型的自动唯一索引同名(token_hash unique+index),便于 create_all 复核
    _create_index_if_missing(
        conn,
        "ix_personal_access_tokens_token_hash",
        "CREATE UNIQUE INDEX ix_personal_access_tokens_token_hash "
        "ON personal_access_tokens(token_hash)",
    )
    _create_index_if_missing(
        conn,
        "ix_pat_revoked",
        "CREATE INDEX ix_pat_revoked ON personal_access_tokens(revoked_at)",
    )
    conn.execute(
        text(
            """
        CREATE TABLE IF NOT EXISTS mcp_call_logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            pat_id INTEGER,
            pat_prefix TEXT,
            tool_name TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'ok',
            error_message TEXT,
            args_summary TEXT,
            duration_ms INTEGER DEFAULT 0,
            client_ip TEXT,
            called_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """
        )
    )
    _create_index_if_missing(
        conn,
        "ix_mcp_log_tool",
        "CREATE INDEX ix_mcp_log_tool ON mcp_call_logs(tool_name)",
    )
    _create_index_if_missing(
        conn,
        "ix_mcp_log_called",
        "CREATE INDEX ix_mcp_log_called ON mcp_call_logs(called_at)",
    )


def _m120_agent_prediction_evaluation(conn: Connection) -> None:
    """建议后验分组与交易日口径。

    已存在记录保留旧自然日口径，避免升级时把历史结果悄悄改写；新记录由 ORM
    默认写入 trading_days。
    """
    _add_column_if_missing(
        conn,
        "agent_prediction_outcomes",
        "prediction_group_id",
        "ALTER TABLE agent_prediction_outcomes ADD COLUMN prediction_group_id TEXT",
    )
    _add_column_if_missing(
        conn,
        "agent_prediction_outcomes",
        "horizon_unit",
        "ALTER TABLE agent_prediction_outcomes "
        "ADD COLUMN horizon_unit TEXT NOT NULL DEFAULT 'calendar_days_legacy'",
    )
    _create_index_if_missing(
        conn,
        "ix_prediction_group_horizon",
        "CREATE INDEX ix_prediction_group_horizon "
        "ON agent_prediction_outcomes(prediction_group_id, horizon_days)",
    )


def _m121_backtest_runs(conn: Connection) -> None:
    """可持久化的策略回测运行记录。"""
    conn.execute(
        text(
            """
            CREATE TABLE IF NOT EXISTS backtest_runs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                status TEXT NOT NULL DEFAULT 'queued',
                strategy_code TEXT NOT NULL,
                strategy_version TEXT DEFAULT '',
                market TEXT NOT NULL DEFAULT 'CN',
                start_date TEXT NOT NULL,
                end_date TEXT NOT NULL,
                config JSON DEFAULT '{}',
                input_snapshot JSON DEFAULT '{}',
                result JSON DEFAULT '{}',
                error_message TEXT DEFAULT '',
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                started_at DATETIME,
                finished_at DATETIME
            )
            """
        )
    )
    _create_index_if_missing(
        conn,
        "ix_backtest_runs_created",
        "CREATE INDEX ix_backtest_runs_created ON backtest_runs(created_at)",
    )
    _create_index_if_missing(
        conn,
        "ix_backtest_runs_status_created",
        "CREATE INDEX ix_backtest_runs_status_created ON backtest_runs(status, created_at)",
    )


def _m122_assistant_task_snapshots(conn: Connection) -> None:
    """Durable assistant task, tool and artifact snapshots."""
    conn.execute(text("""
        CREATE TABLE IF NOT EXISTS assistant_task_runs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            conversation_id INTEGER NOT NULL,
            user_message_id INTEGER,
            final_message_id INTEGER,
            status TEXT NOT NULL DEFAULT 'pending',
            context JSON DEFAULT '{}',
            error_code TEXT,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            started_at DATETIME,
            finished_at DATETIME
        )
    """))
    conn.execute(text("""
        CREATE TABLE IF NOT EXISTS assistant_task_steps (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            task_run_id INTEGER NOT NULL,
            step_index INTEGER NOT NULL,
            title TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'pending',
            detail JSON DEFAULT '{}',
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
        )
    """))
    conn.execute(text("""
        CREATE TABLE IF NOT EXISTS assistant_tool_invocations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            task_run_id INTEGER NOT NULL,
            call_id TEXT NOT NULL,
            tool_name TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'started',
            summary TEXT NOT NULL DEFAULT '',
            source_data JSON DEFAULT '[]',
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            completed_at DATETIME
        )
    """))
    conn.execute(text("""
        CREATE TABLE IF NOT EXISTS assistant_artifacts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            task_run_id INTEGER NOT NULL,
            kind TEXT NOT NULL,
            title TEXT NOT NULL DEFAULT '',
            content TEXT NOT NULL DEFAULT '',
            payload JSON DEFAULT '{}',
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP
        )
    """))
    _create_index_if_missing(conn, "ix_assistant_task_run_conversation_created",
                             "CREATE INDEX ix_assistant_task_run_conversation_created ON assistant_task_runs(conversation_id, created_at)")
    _create_index_if_missing(conn, "ix_assistant_task_run_status_created",
                             "CREATE INDEX ix_assistant_task_run_status_created ON assistant_task_runs(status, created_at)")
    _create_index_if_missing(conn, "ix_assistant_task_step_run_order",
                             "CREATE INDEX ix_assistant_task_step_run_order ON assistant_task_steps(task_run_id, step_index)")
    _create_index_if_missing(conn, "ix_assistant_tool_invocation_run",
                             "CREATE INDEX ix_assistant_tool_invocation_run ON assistant_tool_invocations(task_run_id, created_at)")
    _create_index_if_missing(conn, "ix_assistant_artifact_run",
                             "CREATE INDEX ix_assistant_artifact_run ON assistant_artifacts(task_run_id, created_at)")


def _m123_assistant_approval_workflow(conn: Connection) -> None:
    """Add durable checkpoints, approval decisions and tool permission rules."""
    _add_column_if_missing(
        conn,
        "assistant_task_runs",
        "checkpoint",
        "ALTER TABLE assistant_task_runs ADD COLUMN checkpoint JSON",
    )
    _add_column_if_missing(
        conn,
        "assistant_tool_invocations",
        "arguments",
        "ALTER TABLE assistant_tool_invocations ADD COLUMN arguments JSON DEFAULT '{}'",
    )
    _add_column_if_missing(
        conn,
        "assistant_tool_invocations",
        "risk",
        "ALTER TABLE assistant_tool_invocations ADD COLUMN risk TEXT NOT NULL DEFAULT 'read'",
    )
    conn.execute(text("""
        CREATE TABLE IF NOT EXISTS assistant_tool_approvals (
            id TEXT PRIMARY KEY,
            task_run_id INTEGER NOT NULL,
            call_id TEXT NOT NULL,
            tool_name TEXT NOT NULL,
            risk TEXT NOT NULL,
            arguments JSON DEFAULT '{}',
            presentation JSON DEFAULT '{}',
            status TEXT NOT NULL DEFAULT 'pending',
            expires_at DATETIME NOT NULL,
            decided_at DATETIME,
            decided_by TEXT,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP
        )
    """))
    conn.execute(text("""
        CREATE TABLE IF NOT EXISTS assistant_tool_permissions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            principal_scope TEXT NOT NULL DEFAULT 'local',
            selector_kind TEXT NOT NULL,
            selector_value TEXT NOT NULL,
            mode TEXT NOT NULL,
            updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
        )
    """))
    _create_index_if_missing(
        conn,
        "ux_assistant_approval_run_call",
        "CREATE UNIQUE INDEX ux_assistant_approval_run_call "
        "ON assistant_tool_approvals(task_run_id, call_id)",
    )
    _create_index_if_missing(
        conn,
        "ix_assistant_approval_run_status",
        "CREATE INDEX ix_assistant_approval_run_status "
        "ON assistant_tool_approvals(task_run_id, status)",
    )
    _create_index_if_missing(
        conn,
        "ix_assistant_approval_pending_expiry",
        "CREATE INDEX ix_assistant_approval_pending_expiry "
        "ON assistant_tool_approvals(status, expires_at)",
    )
    _create_index_if_missing(
        conn,
        "ux_assistant_permission_selector",
        "CREATE UNIQUE INDEX ux_assistant_permission_selector "
        "ON assistant_tool_permissions(principal_scope, selector_kind, selector_value)",
    )
    _create_index_if_missing(
        conn,
        "ix_assistant_permission_principal",
        "CREATE INDEX ix_assistant_permission_principal "
        "ON assistant_tool_permissions(principal_scope)",
    )


def _m124_assistant_context_snapshots(conn: Connection) -> None:
    """Persist versioned context summaries without mutating chat messages."""
    conn.execute(text("""
        CREATE TABLE IF NOT EXISTS assistant_context_snapshots (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            conversation_id INTEGER NOT NULL,
            version INTEGER NOT NULL,
            mode TEXT NOT NULL DEFAULT 'balanced',
            summary JSON NOT NULL DEFAULT '{}',
            covered_until_message_id INTEGER,
            source_message_count INTEGER NOT NULL DEFAULT 0,
            usage_before JSON NOT NULL DEFAULT '{}',
            usage_after JSON NOT NULL DEFAULT '{}',
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP
        )
    """))
    _create_index_if_missing(
        conn,
        "ux_assistant_context_snapshot_version",
        "CREATE UNIQUE INDEX ux_assistant_context_snapshot_version "
        "ON assistant_context_snapshots(conversation_id, version)",
    )
    _create_index_if_missing(
        conn,
        "ix_assistant_context_snapshot_conversation_created",
        "CREATE INDEX ix_assistant_context_snapshot_conversation_created "
        "ON assistant_context_snapshots(conversation_id, created_at)",
    )


def _m125_assistant_task_protocol(conn: Connection) -> None:
    """Add optimistic-version metadata for durable task snapshots."""
    _add_column_if_missing(
        conn,
        "assistant_task_runs",
        "state_version",
        "ALTER TABLE assistant_task_runs ADD COLUMN state_version INTEGER NOT NULL DEFAULT 0",
    )
    _add_column_if_missing(
        conn,
        "assistant_task_runs",
        "current_step",
        "ALTER TABLE assistant_task_runs ADD COLUMN current_step INTEGER NOT NULL DEFAULT 0",
    )
    _add_column_if_missing(
        conn,
        "assistant_task_runs",
        "last_event_id",
        "ALTER TABLE assistant_task_runs ADD COLUMN last_event_id TEXT NOT NULL DEFAULT ''",
    )
    _add_column_if_missing(
        conn,
        "assistant_task_runs",
        "checkpoint_id",
        "ALTER TABLE assistant_task_runs ADD COLUMN checkpoint_id TEXT NOT NULL DEFAULT ''",
    )


def _m126_assistant_task_events(conn: Connection) -> None:
    """Persist replayable facts independently from the SSE connection."""
    _add_column_if_missing(
        conn,
        "assistant_task_runs",
        "cancel_requested",
        "ALTER TABLE assistant_task_runs ADD COLUMN cancel_requested INTEGER NOT NULL DEFAULT 0",
    )
    _add_column_if_missing(
        conn,
        "assistant_task_runs",
        "retry_count",
        "ALTER TABLE assistant_task_runs ADD COLUMN retry_count INTEGER NOT NULL DEFAULT 0",
    )
    conn.execute(text("""
        CREATE TABLE IF NOT EXISTS assistant_task_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            task_run_id INTEGER NOT NULL,
            sequence INTEGER NOT NULL,
            event_id TEXT NOT NULL,
            run_id TEXT,
            event_type TEXT NOT NULL,
            status TEXT,
            step_index INTEGER,
            data JSON DEFAULT '{}',
            occurred_at DATETIME DEFAULT CURRENT_TIMESTAMP
        )
    """))
    _create_index_if_missing(
        conn,
        "ux_assistant_task_event_sequence",
        "CREATE UNIQUE INDEX ux_assistant_task_event_sequence "
        "ON assistant_task_events(task_run_id, sequence)",
    )
    _create_index_if_missing(
        conn,
        "ux_assistant_task_event_id",
        "CREATE UNIQUE INDEX ux_assistant_task_event_id "
        "ON assistant_task_events(event_id)",
    )
    _create_index_if_missing(
        conn,
        "ix_assistant_task_event_run_sequence",
        "CREATE INDEX ix_assistant_task_event_run_sequence "
        "ON assistant_task_events(task_run_id, sequence)",
    )


def _m127_assistant_trace_metrics(conn: Connection) -> None:
    """Store lightweight assistant timing and provider usage summaries."""
    for name, statement in (
        ("model", "ALTER TABLE assistant_task_runs ADD COLUMN model TEXT"),
        (
            "usage_source",
            "ALTER TABLE assistant_task_runs ADD COLUMN usage_source TEXT NOT NULL DEFAULT 'unknown'",
        ),
        (
            "input_tokens",
            "ALTER TABLE assistant_task_runs ADD COLUMN input_tokens INTEGER NOT NULL DEFAULT 0",
        ),
        (
            "output_tokens",
            "ALTER TABLE assistant_task_runs ADD COLUMN output_tokens INTEGER NOT NULL DEFAULT 0",
        ),
        (
            "total_tokens",
            "ALTER TABLE assistant_task_runs ADD COLUMN total_tokens INTEGER NOT NULL DEFAULT 0",
        ),
        (
            "cached_input_tokens",
            "ALTER TABLE assistant_task_runs ADD COLUMN cached_input_tokens INTEGER NOT NULL DEFAULT 0",
        ),
        (
            "reasoning_output_tokens",
            "ALTER TABLE assistant_task_runs ADD COLUMN reasoning_output_tokens INTEGER NOT NULL DEFAULT 0",
        ),
    ):
        _add_column_if_missing(conn, "assistant_task_runs", name, statement)
    for name, statement in (
        (
            "duration_ms",
            "ALTER TABLE assistant_tool_invocations ADD COLUMN duration_ms INTEGER NOT NULL DEFAULT 0",
        ),
        (
            "attempt_count",
            "ALTER TABLE assistant_tool_invocations ADD COLUMN attempt_count INTEGER NOT NULL DEFAULT 1",
        ),
        (
            "error_code",
            "ALTER TABLE assistant_tool_invocations ADD COLUMN error_code TEXT",
        ),
    ):
        _add_column_if_missing(conn, "assistant_tool_invocations", name, statement)


def _m128_operation_plans(conn: Connection) -> None:
    """AI 每日操作计划表 + 提醒规则的来源字段。

    operation_plans 是新表,理论上 create_all 会建;但此处显式建一次并补齐索引,
    保证"表已存在但缺索引"的库也能收敛到同一形态。提醒规则的两个来源字段是
    ALTER 已有表,create_all 不会处理,必须显式加。
    """
    if not _has_table(conn, "operation_plans"):
        conn.execute(
            text(
                "CREATE TABLE operation_plans ("
                "id INTEGER PRIMARY KEY AUTOINCREMENT, "
                "stock_id INTEGER REFERENCES stocks(id) ON DELETE SET NULL, "
                "stock_symbol TEXT NOT NULL DEFAULT '', "
                "stock_name TEXT NOT NULL DEFAULT '', "
                "market TEXT NOT NULL DEFAULT 'CN', "
                "plan_date TEXT NOT NULL DEFAULT '', "
                "plan_end_date TEXT NOT NULL DEFAULT '', "
                "agent_name TEXT NOT NULL DEFAULT 'operation_plan', "
                "overall_judgment TEXT DEFAULT '', "
                "scenarios JSON DEFAULT '[]', "
                "discipline JSON DEFAULT '[]', "
                "summary TEXT DEFAULT '', "
                "risk_warning TEXT DEFAULT '', "
                "content TEXT DEFAULT '', "
                "status TEXT DEFAULT 'pending', "
                "remarks TEXT DEFAULT '', "
                "created_at DATETIME DEFAULT CURRENT_TIMESTAMP, "
                "updated_at DATETIME DEFAULT CURRENT_TIMESTAMP, "
                "CONSTRAINT uq_operation_plan_symbol_date "
                "UNIQUE (market, stock_symbol, plan_date)"
                ")"
            )
        )
    _create_index_if_missing(
        conn,
        "ix_operation_plan_date",
        "CREATE INDEX ix_operation_plan_date ON operation_plans(plan_date)",
    )
    _create_index_if_missing(
        conn,
        "ix_operation_plan_symbol",
        "CREATE INDEX ix_operation_plan_symbol ON operation_plans(stock_symbol)",
    )

    for name, statement in (
        ("source", "ALTER TABLE price_alert_rules ADD COLUMN source TEXT DEFAULT ''"),
        (
            "source_plan_id",
            "ALTER TABLE price_alert_rules ADD COLUMN source_plan_id INTEGER",
        ),
        (
            "source_label",
            "ALTER TABLE price_alert_rules ADD COLUMN source_label TEXT DEFAULT ''",
        ),
    ):
        _add_column_if_missing(conn, "price_alert_rules", name, statement)


def _m129_operation_plan_manual(conn: Connection) -> None:
    """操作计划 Agent 改为手动触发。

    它最初是按"盘前 08:45 定时跑自选股"设计的,但计划本就是"要看某只股票时才生成",
    定时对全自选股跑一遍既慢又费 token。种子已改为 enabled=False/schedule="",
    但 seed_agents 有意不覆盖已存在行的 enabled/schedule(那是用户配置),所以老库
    需要这条一次性收敛。

    只在行的值**仍是我们当初写入的旧默认**时才改 —— 用户若已自行启用或改过排期,
    说明那是他的选择,不该被迁移无声推翻。
    """
    if not _has_table(conn, "agent_configs"):
        return
    conn.execute(
        text(
            "UPDATE agent_configs SET enabled = 0, schedule = '' "
            "WHERE name = 'operation_plan' "
            "AND enabled = 1 AND schedule = '45 8 * * 1-5'"
        )
    )


def _m130_fundamentals_priority(conn: Connection) -> None:
    """基本面数据源优先级:东财提到腾讯之前。

    腾讯 qt.gtimg 只给 PE/PB/市值,**没有营收/净利/毛利率/资产负债率**;东财(改造后)
    两者都有。原先腾讯 prio=0 会先命中并终止失败转移,导致东财的财报永远取不到 ——
    Agent 只能写"基本面数据不足"。

    只在两行**仍是当初的默认优先级**(腾讯 0 / 东财 5)时才交换,用户自行调过顺序的
    不碰。
    """
    if not _has_table(conn, "data_sources"):
        return
    rows = {
        r[0]: r[1]
        for r in conn.execute(
            text(
                "SELECT provider, priority FROM data_sources "
                "WHERE type = 'fundamentals' AND provider IN ('tencent', 'eastmoney')"
            )
        )
    }
    if rows.get("tencent") == 0 and rows.get("eastmoney") == 5:
        conn.execute(
            text(
                "UPDATE data_sources SET priority = 0 "
                "WHERE type = 'fundamentals' AND provider = 'eastmoney'"
            )
        )
        conn.execute(
            text(
                "UPDATE data_sources SET priority = 5 "
                "WHERE type = 'fundamentals' AND provider = 'tencent'"
            )
        )


def _m132_stock_group_name(conn: Connection) -> None:
    """自选股分组:选股结果批量加入时可指定分组,关注页按分组筛选。"""
    _add_column_if_missing(
        conn,
        "stocks",
        "group_name",
        "ALTER TABLE stocks ADD COLUMN group_name VARCHAR DEFAULT ''",
    )


def _m133_wealth_accounts(conn: Connection) -> None:
    """理财化：账户策略、持仓风控线、交易流水、定投计划、分红入账。"""
    for column, ddl in (
        (
            "strategy_type",
            "ALTER TABLE accounts ADD COLUMN strategy_type VARCHAR DEFAULT ''",
        ),
        (
            "risk_policy",
            "ALTER TABLE accounts ADD COLUMN risk_policy JSON DEFAULT '{}'",
        ),
        (
            "capital_plan",
            "ALTER TABLE accounts ADD COLUMN capital_plan JSON DEFAULT '{}'",
        ),
        (
            "fee_policy",
            "ALTER TABLE accounts ADD COLUMN fee_policy JSON DEFAULT '{}'",
        ),
        (
            "dividend_reinvest",
            "ALTER TABLE accounts ADD COLUMN dividend_reinvest BOOLEAN DEFAULT 1",
        ),
    ):
        _add_column_if_missing(conn, "accounts", column, ddl)

    for column, ddl in (
        (
            "stop_loss_price",
            "ALTER TABLE positions ADD COLUMN stop_loss_price REAL",
        ),
        (
            "take_profit_price",
            "ALTER TABLE positions ADD COLUMN take_profit_price REAL",
        ),
    ):
        _add_column_if_missing(conn, "positions", column, ddl)

    conn.execute(
        text(
            "CREATE TABLE IF NOT EXISTS trade_records ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, "
            "account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE, "
            "stock_id INTEGER REFERENCES stocks(id) ON DELETE SET NULL, "
            "stock_symbol VARCHAR DEFAULT '', "
            "stock_name VARCHAR DEFAULT '', "
            "action VARCHAR NOT NULL DEFAULT 'buy', "
            "quantity INTEGER DEFAULT 0, "
            "price REAL DEFAULT 0, "
            "amount REAL DEFAULT 0, "
            "commission REAL DEFAULT 0, "
            "stamp_duty REAL DEFAULT 0, "
            "transfer_fee REAL DEFAULT 0, "
            "total_fee REAL DEFAULT 0, "
            "realized_pnl REAL DEFAULT 0, "
            "cash_change REAL DEFAULT 0, "
            "trade_date VARCHAR DEFAULT '', "
            "note VARCHAR DEFAULT '', "
            "source VARCHAR DEFAULT 'manual', "
            "created_at DATETIME DEFAULT CURRENT_TIMESTAMP)"
        )
    )
    conn.execute(
        text(
            "CREATE INDEX IF NOT EXISTS ix_trade_records_account_date "
            "ON trade_records(account_id, trade_date)"
        )
    )

    conn.execute(
        text(
            "CREATE TABLE IF NOT EXISTS dca_plans ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, "
            "account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE, "
            "stock_id INTEGER NOT NULL REFERENCES stocks(id) ON DELETE CASCADE, "
            "amount REAL NOT NULL DEFAULT 0, "
            "frequency VARCHAR DEFAULT 'monthly', "
            "day_of_month INTEGER DEFAULT 15, "
            "day_of_week INTEGER DEFAULT 0, "
            "start_date VARCHAR DEFAULT '', "
            "next_run_date VARCHAR DEFAULT '', "
            "last_notified_date VARCHAR DEFAULT '', "
            "enabled BOOLEAN DEFAULT 1, "
            "executed_count INTEGER DEFAULT 0, "
            "total_invested REAL DEFAULT 0, "
            "note VARCHAR DEFAULT '', "
            "created_at DATETIME DEFAULT CURRENT_TIMESTAMP, "
            "updated_at DATETIME DEFAULT CURRENT_TIMESTAMP)"
        )
    )
    conn.execute(
        text(
            "CREATE INDEX IF NOT EXISTS ix_dca_plans_account_enabled "
            "ON dca_plans(account_id, enabled)"
        )
    )

    conn.execute(
        text(
            "CREATE TABLE IF NOT EXISTS dividend_events ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, "
            "symbol VARCHAR NOT NULL, "
            "market VARCHAR DEFAULT 'CN', "
            "report_date VARCHAR DEFAULT '', "
            "ex_date VARCHAR DEFAULT '', "
            "record_date VARCHAR DEFAULT '', "
            "per_share REAL DEFAULT 0, "
            "plan_profile VARCHAR DEFAULT '', "
            "fetched_at DATETIME DEFAULT CURRENT_TIMESTAMP, "
            "UNIQUE(symbol, report_date, ex_date))"
        )
    )
    conn.execute(
        text(
            "CREATE INDEX IF NOT EXISTS ix_dividend_events_symbol "
            "ON dividend_events(symbol)"
        )
    )

    conn.execute(
        text(
            "CREATE TABLE IF NOT EXISTS dividend_ledger ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, "
            "event_id INTEGER NOT NULL REFERENCES dividend_events(id) ON DELETE CASCADE, "
            "account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE, "
            "stock_id INTEGER REFERENCES stocks(id) ON DELETE SET NULL, "
            "quantity INTEGER DEFAULT 0, "
            "per_share REAL DEFAULT 0, "
            "amount REAL DEFAULT 0, "
            "action VARCHAR DEFAULT 'cash', "
            "shares_added INTEGER DEFAULT 0, "
            "price REAL DEFAULT 0, "
            "trade_id INTEGER REFERENCES trade_records(id), "
            "created_at DATETIME DEFAULT CURRENT_TIMESTAMP, "
            "UNIQUE(event_id, account_id))"
        )
    )
    conn.execute(
        text(
            "CREATE INDEX IF NOT EXISTS ix_dividend_ledger_account "
            "ON dividend_ledger(account_id)"
        )
    )


def _m131_hot_themes(conn: Connection) -> None:
    """每日炒作题材表。

    新表理论上 create_all 会建;此处显式建一次并补索引,保证"表已存在但缺索引"的库
    也能收敛到同一形态(与 _m128_operation_plans 同款处理)。

    JSON 列存的是当时的快照(涨停股构成 / 命中的快讯),事后回溯不会因次日数据变化失真。
    """
    if not _has_table(conn, "hot_themes"):
        conn.execute(
            text(
                "CREATE TABLE hot_themes ("
                "id INTEGER PRIMARY KEY AUTOINCREMENT, "
                "trade_date TEXT NOT NULL DEFAULT '', "
                "code TEXT NOT NULL DEFAULT '', "
                "name TEXT NOT NULL DEFAULT '', "
                "rank INTEGER DEFAULT 0, "
                "score REAL DEFAULT 0.0, "
                "limit_up_count INTEGER DEFAULT 0, "
                "limit_up_ratio REAL DEFAULT 0.0, "
                "max_limit_up_days INTEGER DEFAULT 0, "
                "member_count INTEGER DEFAULT 0, "
                "main_net_inflow REAL, "
                "change_pct REAL, "
                "up_count INTEGER DEFAULT 0, "
                "leader_name TEXT DEFAULT '', "
                "leader_code TEXT DEFAULT '', "
                "limit_up_stocks JSON DEFAULT '[]', "
                "news JSON DEFAULT '[]', "
                "ai_comment TEXT DEFAULT '', "
                "created_at DATETIME DEFAULT CURRENT_TIMESTAMP, "
                "CONSTRAINT uq_hot_theme_date_code UNIQUE (trade_date, code)"
                ")"
            )
        )
    conn.execute(
        text("CREATE INDEX IF NOT EXISTS ix_hot_theme_date ON hot_themes(trade_date)")
    )


def _m134_strategy_playbook_avoid(conn: Connection) -> None:
    """策略卡新增「禁买条件」。

    ``strategy_playbooks`` 表由 create_all 建出;这里补列,兼容已存在的库。
    列含义:任一条件命中即当天不买(高开低走未修复、放量滞涨等风控)。
    """
    if not _has_table(conn, "strategy_playbooks"):
        return
    _add_column_if_missing(
        conn,
        "strategy_playbooks",
        "avoid_conditions",
        "ALTER TABLE strategy_playbooks ADD COLUMN avoid_conditions JSON DEFAULT '[]'",
    )


def _m135_trade_external_id(conn: Connection) -> None:
    """交易流水补 ``external_id``（券商成交编号/短信幂等键）。

    交割单导入与手机转发都会重复投递，靠它 + 复合键去重，避免重复记账。
    """
    if not _has_table(conn, "trade_records"):
        return
    _add_column_if_missing(
        conn,
        "trade_records",
        "external_id",
        "ALTER TABLE trade_records ADD COLUMN external_id TEXT DEFAULT ''",
    )
    conn.execute(
        text(
            "CREATE INDEX IF NOT EXISTS ix_trade_external "
            "ON trade_records(account_id, external_id)"
        )
    )


def _m136_strategy_workflow(conn: Connection) -> None:
    """Drafts, immutable policy revisions and evidence-backed trade intentions."""
    from src.platform.persistence.models import StrategyDraft, StrategyRevision, StrategyDecision

    for table in (StrategyDraft.__table__, StrategyRevision.__table__, StrategyDecision.__table__):
        table.create(conn, checkfirst=True)
    if _has_table(conn, "strategy_playbooks"):
        for column, definition in (
            ("market", "TEXT NOT NULL DEFAULT 'CN'"),
            ("timing", "TEXT NOT NULL DEFAULT 'completed_daily'"),
            ("active_revision_id", "INTEGER"),
        ):
            _add_column_if_missing(conn, "strategy_playbooks", column, f"ALTER TABLE strategy_playbooks ADD COLUMN {column} {definition}")


def _m137_strategy_factor_config(conn: Connection) -> None:
    from src.platform.persistence.models import StrategyReferenceValue
    StrategyReferenceValue.__table__.create(conn, checkfirst=True)
    _add_column_if_missing(conn, "strategy_playbooks", "policy_config", "ALTER TABLE strategy_playbooks ADD COLUMN policy_config JSON DEFAULT '{}'")


def _m138_strategy_draft_trash(conn: Connection) -> None:
    if _has_table(conn, "strategy_drafts"):
        _add_column_if_missing(conn, "strategy_drafts", "archived_at", "ALTER TABLE strategy_drafts ADD COLUMN archived_at DATETIME")


def _m139_market_sentiment(conn: Connection) -> None:
    conn.execute(
        text(
            """
CREATE TABLE IF NOT EXISTS market_sentiment_snapshots (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  trade_date VARCHAR(10) NOT NULL,
  l1 FLOAT NOT NULL DEFAULT 0,
  mood VARCHAR(16) NOT NULL DEFAULT 'neutral',
  systemic_risk BOOLEAN NOT NULL DEFAULT 0,
  drop_trigger BOOLEAN NOT NULL DEFAULT 0,
  limit_up INTEGER NOT NULL DEFAULT 0,
  limit_down INTEGER NOT NULL DEFAULT 0,
  high_face INTEGER NOT NULL DEFAULT 0,
  sky_floor INTEGER NOT NULL DEFAULT 0,
  main_sector VARCHAR(64),
  main_sector_hl INTEGER NOT NULL DEFAULT 0,
  sector_sticky BOOLEAN NOT NULL DEFAULT 0,
  l2 FLOAT,
  l2_parts JSON,
  l3 VARCHAR(16) NOT NULL DEFAULT 'none',
  leader VARCHAR(16),
  leader_break_days INTEGER NOT NULL DEFAULT 0,
  fry_rate FLOAT,
  promote_rate FLOAT,
  global_fry_rate FLOAT,
  global_promote_rate FLOAT,
  fry_baseline FLOAT,
  promote_baseline FLOAT,
  ebb_confirmed BOOLEAN NOT NULL DEFAULT 0,
  position_tier VARCHAR(8),
  single_position FLOAT,
  total_position FLOAT,
  data_coverage FLOAT NOT NULL DEFAULT 0,
  source VARCHAR(32) NOT NULL DEFAULT 'local',
  warnings JSON,
  created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
  updated_at DATETIME DEFAULT CURRENT_TIMESTAMP,
  CONSTRAINT uq_market_sentiment_trade_date UNIQUE (trade_date)
)
"""
        )
    )
    conn.execute(
        text(
            "CREATE INDEX IF NOT EXISTS ix_market_sentiment_date "
            "ON market_sentiment_snapshots(trade_date)"
        )
    )
    conn.execute(
        text(
            """
CREATE TABLE IF NOT EXISTS market_sentiment_state (
  id INTEGER PRIMARY KEY,
  last_date VARCHAR(10) NOT NULL DEFAULT '',
  state JSON,
  updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
)
"""
        )
    )


def _m140_limit_up_pool(conn: Connection) -> None:
    conn.execute(
        text(
            """
CREATE TABLE IF NOT EXISTS limit_up_pool_runs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  trade_date VARCHAR(10) NOT NULL,
  source VARCHAR(32) NOT NULL DEFAULT 'eastmoney',
  quality VARCHAR(16) NOT NULL DEFAULT 'ok',
  east_count INTEGER NOT NULL DEFAULT 0,
  local_count INTEGER NOT NULL DEFAULT 0,
  merged_count INTEGER NOT NULL DEFAULT 0,
  conflict_count INTEGER NOT NULL DEFAULT 0,
  limit_down INTEGER,
  limit_down_source VARCHAR(32) NOT NULL DEFAULT '',
  warnings JSON,
  meta JSON,
  created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
  updated_at DATETIME DEFAULT CURRENT_TIMESTAMP,
  CONSTRAINT uq_limit_up_pool_run_date UNIQUE (trade_date)
)
"""
        )
    )
    conn.execute(
        text(
            """
CREATE TABLE IF NOT EXISTS limit_up_pool (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  trade_date VARCHAR(10) NOT NULL,
  symbol VARCHAR(12) NOT NULL,
  name VARCHAR(64) DEFAULT '',
  source VARCHAR(16) NOT NULL DEFAULT 'eastmoney',
  limit_up_days INTEGER NOT NULL DEFAULT 0,
  first_seal_time VARCHAR(16) DEFAULT '',
  seal_fund FLOAT,
  break_count INTEGER NOT NULL DEFAULT 0,
  industry VARCHAR(64),
  change_pct FLOAT,
  amount FLOAT,
  turnover_rate FLOAT,
  float_market_cap FLOAT,
  board VARCHAR(24) DEFAULT '',
  limit_pct FLOAT,
  is_st BOOLEAN NOT NULL DEFAULT 0,
  fields_complete BOOLEAN NOT NULL DEFAULT 0,
  confirmed_local BOOLEAN NOT NULL DEFAULT 0,
  conflict BOOLEAN NOT NULL DEFAULT 0,
  local_days INTEGER,
  raw JSON,
  created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
  CONSTRAINT uq_limit_up_pool_day_symbol UNIQUE (trade_date, symbol)
)
"""
        )
    )
    conn.execute(text("CREATE INDEX IF NOT EXISTS ix_limit_up_pool_date ON limit_up_pool(trade_date)"))
    conn.execute(text("CREATE INDEX IF NOT EXISTS ix_limit_up_pool_source ON limit_up_pool(trade_date, source)"))
    conn.execute(text("CREATE INDEX IF NOT EXISTS ix_limit_up_pool_run_date ON limit_up_pool_runs(trade_date)"))


def _m141_drop_screener_history(conn: Connection) -> None:
    conn.execute(text("DROP TABLE IF EXISTS screener_run_items"))
    conn.execute(text("DROP TABLE IF EXISTS screener_runs"))


def _m142_opportunity_watch(conn: Connection) -> None:
    """机会中心：观察单 / 事件流水 / 运行账，并给策略卡补自动选股配置。

    只新增表与列、不回改既有结构：代码回滚后旧版仍可启动，新表成为死表。
    """
    conn.execute(
        text(
            """
CREATE TABLE IF NOT EXISTS opportunity_watches (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  market VARCHAR(8) NOT NULL DEFAULT 'CN',
  symbol VARCHAR(12) NOT NULL,
  name VARCHAR(64) DEFAULT '',
  strategy_id INTEGER NOT NULL DEFAULT 0,
  revision_id INTEGER NOT NULL DEFAULT 0,
  rules_hash VARCHAR(64) DEFAULT '',
  strategy_name VARCHAR(128) DEFAULT '',
  enter_date VARCHAR(10) NOT NULL,
  enter_source VARCHAR(32) NOT NULL DEFAULT 'screener_pool',
  enter_reason TEXT DEFAULT '',
  candidate_score FLOAT,
  rank_in_strategy INTEGER,
  trigger_desc TEXT DEFAULT '',
  trigger_price FLOAT,
  invalid_price FLOAT,
  expire_date VARCHAR(10),
  data_as_of VARCHAR(32) DEFAULT '',
  status VARCHAR(16) NOT NULL DEFAULT 'pending',
  triggered_at DATETIME,
  trigger_actual FLOAT,
  trigger_evidence JSON,
  closed_reason TEXT DEFAULT '',
  push_state VARCHAR(8) NOT NULL DEFAULT 'none',
  push_key VARCHAR(64) DEFAULT '',
  push_at DATETIME,
  created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
  updated_at DATETIME DEFAULT CURRENT_TIMESTAMP,
  CONSTRAINT uq_opportunity_watch_identity
    UNIQUE (market, symbol, strategy_id, revision_id, enter_date)
)
"""
        )
    )
    conn.execute(
        text(
            """
CREATE TABLE IF NOT EXISTS opportunity_watch_events (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  watch_id INTEGER NOT NULL,
  at DATETIME NOT NULL,
  kind VARCHAR(16) NOT NULL,
  price FLOAT,
  payload JSON,
  data_lag_seconds INTEGER,
  created_at DATETIME DEFAULT CURRENT_TIMESTAMP
)
"""
        )
    )
    conn.execute(
        text(
            """
CREATE TABLE IF NOT EXISTS opportunity_runs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  kind VARCHAR(16) NOT NULL,
  trade_date VARCHAR(10) NOT NULL,
  started_at DATETIME,
  finished_at DATETIME,
  universe_size INTEGER DEFAULT 0,
  checked INTEGER DEFAULT 0,
  missing_data INTEGER DEFAULT 0,
  hit_count INTEGER DEFAULT 0,
  watch_created INTEGER DEFAULT 0,
  triggered INTEGER DEFAULT 0,
  pushed INTEGER DEFAULT 0,
  status VARCHAR(12) NOT NULL DEFAULT 'running',
  error TEXT DEFAULT '',
  created_at DATETIME DEFAULT CURRENT_TIMESTAMP
)
"""
        )
    )
    _create_index_if_missing(
        conn,
        "ix_opportunity_watch_status",
        "CREATE INDEX IF NOT EXISTS ix_opportunity_watch_status ON opportunity_watches(status, expire_date)",
    )
    _create_index_if_missing(
        conn,
        "ix_opportunity_watch_day",
        "CREATE INDEX IF NOT EXISTS ix_opportunity_watch_day ON opportunity_watches(enter_date, status)",
    )
    _create_index_if_missing(
        conn,
        "ix_opportunity_watch_event",
        "CREATE INDEX IF NOT EXISTS ix_opportunity_watch_event ON opportunity_watch_events(watch_id, at)",
    )
    _create_index_if_missing(
        conn,
        "ix_opportunity_run_day",
        "CREATE INDEX IF NOT EXISTS ix_opportunity_run_day ON opportunity_runs(trade_date, kind)",
    )
    for column, sql in (
        ("scan_source", "VARCHAR(24) NOT NULL DEFAULT 'screener_pool'"),
        ("scan_limit", "INTEGER NOT NULL DEFAULT 120"),
        ("watch_quota", "INTEGER NOT NULL DEFAULT 2"),
        ("push_enabled", "BOOLEAN NOT NULL DEFAULT 1"),
        ("trigger_mode", "VARCHAR(16) NOT NULL DEFAULT 'close'"),
        ("expire_days", "INTEGER NOT NULL DEFAULT 2"),
        ("emotion_gate", "VARCHAR(16) NOT NULL DEFAULT 'record'"),
    ):
        _add_column_if_missing(
            conn,
            "strategy_playbooks",
            column,
            f"ALTER TABLE strategy_playbooks ADD COLUMN {column} {sql}",
        )


def _m143_opportunity_insight(conn: Connection) -> None:
    """机会中心 P2/P3：落选记录表；观察单与运行账补情绪阶段与名额。"""
    conn.execute(
        text(
            """
CREATE TABLE IF NOT EXISTS opportunity_rejections (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  run_id INTEGER,
  trade_date VARCHAR(10) NOT NULL,
  market VARCHAR(8) NOT NULL DEFAULT 'CN',
  symbol VARCHAR(12) NOT NULL,
  name VARCHAR(64) DEFAULT '',
  source VARCHAR(32) DEFAULT '',
  strategy_name VARCHAR(128) DEFAULT '',
  kind VARCHAR(16) NOT NULL,
  reason TEXT DEFAULT '',
  missing JSON,
  candidate_score FLOAT,
  rank_in_strategy INTEGER,
  created_at DATETIME DEFAULT CURRENT_TIMESTAMP
)
"""
        )
    )
    _create_index_if_missing(
        conn,
        "ix_opportunity_rejection_day",
        "CREATE INDEX IF NOT EXISTS ix_opportunity_rejection_day ON opportunity_rejections(trade_date, kind)",
    )
    _add_column_if_missing(
        conn,
        "opportunity_watches",
        "emotion_stage",
        "ALTER TABLE opportunity_watches ADD COLUMN emotion_stage VARCHAR(16) DEFAULT ''",
    )
    _add_column_if_missing(
        conn,
        "opportunity_runs",
        "quota",
        "ALTER TABLE opportunity_runs ADD COLUMN quota INTEGER DEFAULT 0",
    )
    _add_column_if_missing(
        conn,
        "opportunity_runs",
        "emotion_stage",
        "ALTER TABLE opportunity_runs ADD COLUMN emotion_stage VARCHAR(16) DEFAULT ''",
    )


def _m144_board_sentiment_store(conn: Connection) -> None:
    """打板情绪温度快照表：页面读库，不再每次现算。"""
    conn.execute(
        text(
            """
CREATE TABLE IF NOT EXISTS board_sentiment_snapshots (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  trade_date VARCHAR(10) NOT NULL UNIQUE,
  score FLOAT,
  stage VARCHAR(16) DEFAULT '',
  verdict TEXT DEFAULT '',
  payload JSON,
  updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
)
"""
        )
    )
    _create_index_if_missing(
        conn,
        "ix_board_sentiment_date",
        "CREATE INDEX IF NOT EXISTS ix_board_sentiment_date ON board_sentiment_snapshots(trade_date)",
    )


def _m145_watch_candidate_evidence(conn: Connection) -> None:
    """观察单带上候选池打分因子：回答「为什么是它」。"""
    _add_column_if_missing(
        conn,
        "opportunity_watches",
        "candidate_evidence",
        "ALTER TABLE opportunity_watches ADD COLUMN candidate_evidence JSON",
    )


def _m146_stock_names(conn: Connection) -> None:
    """本地股票名称缓存：日线表没有名称，避免离线时回退成代码。"""
    if _has_table(conn, "stock_names"):
        return
    conn.execute(
        text(
            """
CREATE TABLE stock_names (
    symbol TEXT PRIMARY KEY,
    name TEXT NOT NULL DEFAULT '',
    market TEXT DEFAULT 'CN',
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
)
"""
        )
    )

def _m147_theme_strength_snapshots(conn: Connection) -> None:
    """题材强度每日快照：定时计算后落库，页面只读。"""
    if _has_table(conn, "theme_strength_snapshots"):
        return
    conn.execute(
        text(
            """
CREATE TABLE theme_strength_snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    trade_date TEXT NOT NULL,
    code TEXT NOT NULL,
    name TEXT NOT NULL DEFAULT '',
    score REAL,
    stage TEXT DEFAULT '',
    action TEXT DEFAULT '',
    zt_today INTEGER DEFAULT 0,
    zt_prev INTEGER DEFAULT 0,
    max_days INTEGER DEFAULT 0,
    breadth REAL,
    amount_share REAL,
    change_pct REAL,
    members INTEGER DEFAULT 0,
    parts JSON,
    leaders JSON,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT uq_theme_strength_day_code UNIQUE (trade_date, code)
)
"""
        )
    )
    conn.execute(
        text("CREATE INDEX IF NOT EXISTS ix_theme_strength_date ON theme_strength_snapshots(trade_date)")
    )

def _m148_market_review_reports(conn: Connection) -> None:
    """市场全景 AI 复盘报告历史：结构化结果 + 证据包。"""
    if _has_table(conn, "market_review_reports"):
        return
    conn.execute(
        text(
            """
CREATE TABLE market_review_reports (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    mode TEXT NOT NULL DEFAULT 'daily',
    trade_date TEXT NOT NULL DEFAULT '',
    news_cutoff TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL DEFAULT '',
    one_line TEXT NOT NULL DEFAULT '',
    report_json TEXT NOT NULL DEFAULT '{}',
    evidence_json TEXT NOT NULL DEFAULT '{}',
    evidence_hash TEXT NOT NULL DEFAULT '',
    model TEXT NOT NULL DEFAULT '',
    prompt_version TEXT NOT NULL DEFAULT '',
    source_count INTEGER NOT NULL DEFAULT 0,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
)
"""
        )
    )
    conn.execute(text("CREATE INDEX IF NOT EXISTS ix_market_review_mode_created ON market_review_reports(mode, created_at)"))
    conn.execute(text("CREATE INDEX IF NOT EXISTS ix_market_review_trade_date ON market_review_reports(trade_date)"))


def _m149_trade_ledger_review(conn: Connection) -> None:
    """交易账本补估算标记与每日账户快照。"""
    _add_column_if_missing(
        conn,
        "trade_records",
        "is_estimated",
        "ALTER TABLE trade_records ADD COLUMN is_estimated INTEGER NOT NULL DEFAULT 0",
    )
    if _has_table(conn, "trade_records"):
        # 旧版持仓截图生成的流水备注以“[截图]”开头且注明费用未计；标记为估算。
        conn.execute(
            text(
                """
UPDATE trade_records
SET is_estimated = 1
WHERE source = 'screenshot'
  AND (note LIKE '%[截图]%' OR note LIKE '%费用未计%')
"""
            )
        )
    conn.execute(
        text(
            """
CREATE TABLE IF NOT EXISTS portfolio_daily_snapshots (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
  snapshot_date TEXT NOT NULL DEFAULT '',
  broker TEXT NOT NULL DEFAULT '',
  total_assets FLOAT,
  market_value FLOAT,
  available_funds FLOAT,
  withdrawable FLOAT,
  floating_pnl FLOAT,
  daily_pnl FLOAT,
  daily_pnl_pct FLOAT,
  position_ratio FLOAT,
  positions_count INTEGER NOT NULL DEFAULT 0,
  source TEXT NOT NULL DEFAULT 'screenshot',
  created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
  updated_at DATETIME DEFAULT CURRENT_TIMESTAMP,
  CONSTRAINT uq_portfolio_daily_account_date UNIQUE(account_id, snapshot_date)
)
"""
        )
    )
    conn.execute(
        text(
            "CREATE INDEX IF NOT EXISTS ix_portfolio_daily_snapshot_date "
            "ON portfolio_daily_snapshots(snapshot_date)"
        )
    )
    if _has_table(conn, "trade_records"):
        conn.execute(
            text(
                "CREATE INDEX IF NOT EXISTS ix_trade_account_date "
                "ON trade_records(account_id, trade_date)"
            )
        )
        conn.execute(
            text(
                "CREATE INDEX IF NOT EXISTS ix_trade_date ON trade_records(trade_date)"
            )
        )


def _m150_intraday_movements(conn: Connection) -> None:
    """全市场盘中异动事件表。"""
    conn.execute(
        text(
            """
CREATE TABLE IF NOT EXISTS intraday_movement_events (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  event_key VARCHAR(96) NOT NULL,
  trade_date VARCHAR(16) NOT NULL,
  symbol VARCHAR(16) NOT NULL,
  name VARCHAR(64) NOT NULL DEFAULT '',
  sector VARCHAR(64) NOT NULL DEFAULT '',
  event_type VARCHAR(32) NOT NULL,
  direction VARCHAR(16) NOT NULL DEFAULT 'opportunity',
  level VARCHAR(16) NOT NULL DEFAULT 'normal',
  title VARCHAR(160) NOT NULL DEFAULT '',
  summary TEXT NOT NULL DEFAULT '',
  price FLOAT,
  change_pct FLOAT,
  move_pct FLOAT,
  amount FLOAT,
  score INTEGER NOT NULL DEFAULT 0,
  confirmed BOOLEAN NOT NULL DEFAULT 0,
  kline_note VARCHAR(160) NOT NULL DEFAULT '',
  metrics JSON DEFAULT '{}',
  notified BOOLEAN NOT NULL DEFAULT 0,
  notify_error VARCHAR(200) NOT NULL DEFAULT '',
  is_read BOOLEAN NOT NULL DEFAULT 0,
  is_muted BOOLEAN NOT NULL DEFAULT 0,
  created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
  CONSTRAINT uq_intraday_movement_event_key UNIQUE(event_key)
)
"""
        )
    )
    conn.execute(
        text(
            "CREATE INDEX IF NOT EXISTS ix_intraday_movement_date_created "
            "ON intraday_movement_events(trade_date, created_at)"
        )
    )
    conn.execute(
        text(
            "CREATE INDEX IF NOT EXISTS ix_intraday_movement_symbol "
            "ON intraday_movement_events(symbol)"
        )
    )


MIGRATIONS: tuple[Migration, ...] = (
    Migration(101, "agent_config_kind_and_visibility", _m101_agent_config_kind),
    Migration(102, "backfill_agent_kind_data", _m102_backfill_agent_kind),
    Migration(103, "agent_run_observability_fields", _m103_agent_run_observability),
    Migration(104, "analysis_history_kind_snapshot", _m104_history_kind_snapshot),
    Migration(105, "indexes_for_agent_kind_and_history", _m105_indexes),
    Migration(106, "log_entry_observability_fields", _m106_log_observability),
    Migration(107, "stock_suggestion_market_dimension", _m107_suggestion_market_dimension),
    Migration(108, "entry_candidates_table", _m108_entry_candidates_table),
    Migration(109, "entry_candidate_upgrade", _m109_entry_candidate_upgrade),
    Migration(110, "entry_candidate_outcomes", _m110_entry_candidate_outcomes),
    Migration(111, "strategy_layer", _m111_strategy_layer),
    Migration(112, "strategy_analytics_snapshots", _m112_strategy_analytics_snapshots),
    Migration(113, "market_scan_snapshot_and_mixed_source", _m113_market_scan_snapshot_and_mixed_source),
    Migration(114, "paper_trading_tables", _m114_paper_trading_tables),
    Migration(115, "paper_trading_excluded_markets", _m115_paper_trading_excluded_markets),
    Migration(116, "chat_tables", _m116_chat_tables),
    Migration(117, "chat_initial_context", _m117_chat_initial_context),
    Migration(118, "paper_trading_market_allocations", _m118_paper_trading_market_allocations),
    Migration(119, "pat_and_mcp_tables", _m119_pat_and_mcp_tables),
    Migration(120, "agent_prediction_evaluation", _m120_agent_prediction_evaluation),
    Migration(121, "backtest_runs", _m121_backtest_runs),
    Migration(122, "assistant_task_snapshots", _m122_assistant_task_snapshots),
    Migration(123, "assistant_approval_workflow", _m123_assistant_approval_workflow),
    Migration(124, "assistant_context_snapshots", _m124_assistant_context_snapshots),
    Migration(125, "assistant_task_protocol", _m125_assistant_task_protocol),
    Migration(126, "assistant_task_events", _m126_assistant_task_events),
    Migration(127, "assistant_trace_metrics", _m127_assistant_trace_metrics),
    Migration(128, "operation_plans", _m128_operation_plans),
    Migration(129, "operation_plan_manual", _m129_operation_plan_manual),
    Migration(130, "fundamentals_priority", _m130_fundamentals_priority),
    Migration(131, "hot_themes", _m131_hot_themes),
    Migration(132, "stock_group_name", _m132_stock_group_name),
    Migration(133, "wealth_accounts", _m133_wealth_accounts),
    Migration(134, "strategy_playbook_avoid", _m134_strategy_playbook_avoid),
    Migration(135, "trade_external_id", _m135_trade_external_id),
    Migration(136, "strategy_workflow", _m136_strategy_workflow),
    Migration(137, "strategy_factor_config", _m137_strategy_factor_config),
    Migration(138, "strategy_draft_trash", _m138_strategy_draft_trash),
    Migration(139, "market_sentiment", _m139_market_sentiment),
    Migration(140, "limit_up_pool", _m140_limit_up_pool),
    Migration(141, "drop_screener_history", _m141_drop_screener_history),
    Migration(142, "opportunity_watch", _m142_opportunity_watch),
    Migration(143, "opportunity_insight", _m143_opportunity_insight),
    Migration(144, "board_sentiment_store", _m144_board_sentiment_store),
    Migration(145, "watch_candidate_evidence", _m145_watch_candidate_evidence),
    Migration(146, "stock_names", _m146_stock_names),
    Migration(147, "theme_strength_snapshots", _m147_theme_strength_snapshots),
    Migration(148, "market_review_reports", _m148_market_review_reports),
    Migration(149, "trade_ledger_review", _m149_trade_ledger_review),
    Migration(150, "intraday_movements", _m150_intraday_movements),
)


def _get_applied(conn: Connection, version: int) -> tuple[int, str, int] | None:
    row = conn.execute(
        text(
            """
SELECT version, checksum, success
FROM schema_migrations
WHERE version = :version
LIMIT 1
"""
        ),
        {"version": version},
    ).first()
    if not row:
        return None
    return int(row[0]), str(row[1]), int(row[2])


def has_pending_migrations(engine: Engine) -> bool:
    with engine.begin() as conn:
        _ensure_schema_table(conn)
        for m in MIGRATIONS:
            rec = _get_applied(conn, m.version)
            if not rec or rec[2] != 1 or rec[1] != m.checksum:
                return True
    return False


def run_versioned_migrations(engine: Engine) -> None:
    with engine.begin() as conn:
        _ensure_schema_table(conn)

    for m in MIGRATIONS:
        with engine.begin() as conn:
            _ensure_schema_table(conn)
            rec = _get_applied(conn, m.version)
            if rec and rec[2] == 1 and rec[1] == m.checksum:
                continue

            conn.execute(
                text(
                    """
INSERT INTO schema_migrations(version, name, checksum, success, error)
VALUES(:version, :name, :checksum, 0, '')
ON CONFLICT(version) DO UPDATE SET
  name = excluded.name,
  checksum = excluded.checksum,
  success = 0,
  error = ''
"""
                ),
                {
                    "version": m.version,
                    "name": m.name,
                    "checksum": m.checksum,
                },
            )
            logger.info("Applying migration v%s: %s", m.version, m.name)

            try:
                m.runner(conn)
                conn.execute(
                    text(
                        """
UPDATE schema_migrations
SET success = 1,
    error = '',
    applied_at = CURRENT_TIMESTAMP
WHERE version = :version
"""
                    ),
                    {"version": m.version},
                )
            except Exception as exc:
                conn.execute(
                    text(
                        """
UPDATE schema_migrations
SET success = 0,
    error = :error,
    applied_at = CURRENT_TIMESTAMP
WHERE version = :version
"""
                    ),
                    {"version": m.version, "error": str(exc)[:2000]},
                )
                logger.exception("Migration v%s failed: %s", m.version, m.name)
                raise
