# 机会中心实现方案 v2

更新日期：2026-12-08。状态：**P1/P2/P3 均已在本机实现，未提交、未推送、未部署**。目标分支 `codex/mobile-strategy-studio`（实现前 HEAD `3c2d3c7`）。

P1 落地情况（与下文方案的差异会单独标注）：

- 已实现：迁移 142（三表 + 七列）、`src/modules/opportunity/`（sources / pipeline / watches / messages / jobs / api）、16:45 收盘选股与 15:05 到期结算、`/api/opportunity/*` 六个接口、前端 `OpportunityCenter` 页与 `/strategy` 路由拆分。
- 暂缓：`entry_candidates.py` 的物理搬迁（改由 opportunity 模块直接复用其能力，避免一次动三处 import）；触发价/失效价仍为文字描述；内置模板 fork、落选原因、情绪门控。
- 顺带修掉一个 HEAD 已有 bug：`playbooks.check_symbol` 在 `config` 赋值前引用，空前置异常被 `board()` 吞掉，导致策略准入恒为空。

P2/P3 落地情况：

- P2：`GET /api/strategy/templates`（26 个内置模板的真实参数/评分/止损）与 `POST /api/strategy/templates/{id}/fork`（fork 成草稿，内置定义不改）；前端策略中心「我的策略」顶部新增内置模板面板，可一键复制成草稿。
- P2：落选原因表 `opportunity_rejections`（迁移 143），分 `no_strategy`（没有适用策略卡）/ `not_matched`（未满足条件）/ `below_quota`（名额之外）/ `no_data`（数据不足）/ `emotion_gate`（情绪门控）；同一天重跑只保留最近一次画面，空跑不覆盖。
- P3：情绪门控三态 `push/record/off`（多条策略取最严格），风险阶段 = 退潮 / 退潮初期 / 冰点；`record` 建单但 `push_state=skipped`。
- P3：建单时算好价格锚点（触发价 = 入池日最高、失效价 = 近 5 日最低），入池日当天不判触发，只判次日及以后。
- P3：盘中每 10 分钟按最新报价判定、收盘 15:05 按收盘价补判，同一触发只推一次（`push_state` 落库）。
- P3：`GET /api/opportunity/review` 复盘口径（建单/触发/到期/名额外命中/情绪阶段），前端首页底部展示近 7 天。

前置决策（本方案按此展开）：

1. **层级**：机会中心是主干，选股 = 候选生成环节，策略中心 = 准入环节。
2. **观察权**：采用**甲方案**——观察权与推送权收归机会中心，候选池那套 `desk`/`watchtrack` 降级为证据生成器，不删除、不并存第二套“今天盯谁”。
3. **排序权**：机会中心独占，禁止跨策略加总分。

> v1 文件（`opportunity-watch-plan.md` 旧内容）把选股/策略中心当并列上游，层级错误，已由本文件取代。

## 0. 一句话

把 `entry_candidates.py` 里的一个 300 行巨函数，拆成**六个可单独替换的环节**，补上**观察单 + 运行账 + 幂等推送**，并把入口从“策略中心里的折叠块”提升为一级页面。打分与买点判断全部复用现有实现。

## 1. 边界（不做）

- 不自动下单（`strategy/workflow.py` 明确 “No broker execution here”，保持）。
- 不改内置策略模板的原始定义（只 fork）。
- 不做跨策略分数加总。
- 首版不接全 A 股（现无全市场清单收集器，`discovery_collector` 只取榜单）。
- 不动 `entry_candidates` 现有表结构与 outcome 口径，保证历史可比。

## 2. 文件落位：改什么、动哪个文件

| 现在 | 改成 | 动作 |
| --- | --- | --- |
| `src/modules/strategy/entry_candidates.py` | `src/modules/opportunity/entry_candidates.py` | `git mv`，函数体先不改（零行为变化） |
| — | `src/modules/opportunity/pipeline.py` | 新增：六个 stage 编排，`run(kind, as_of) -> run_id` |
| — | `src/modules/opportunity/sources.py` | 新增：Provider 协议 + 4 个实现 |
| — | `src/modules/opportunity/watches.py` | 新增：观察单 CRUD、触发/失效/到期状态机 |
| — | `src/modules/opportunity/jobs.py` | 新增：`register_opportunity_jobs(scheduler)` |
| — | `src/modules/opportunity/api.py` | 新增：`/api/opportunity/*` 路由 |
| `src/modules/research/api/recommendations.py` `:entry-candidates` 段（L143–205） | `opportunity/api.py` | 迁走；旧路由保留薄别名 |
| `src/platform/persistence/models.py` | 同文件追加 3 个模型 | 单文件 models，不拆 |
| `src/platform/persistence/migrations.py` | 追加 `Migration(142, "opportunity_watch", _m142_opportunity_watch)` | 现最新 141（L2560） |
| `src/bootstrap/application.py`（L233 后） | 追加 `opportunity_api.router` 挂载 | 需登录，`dependencies=protected` |
| `server.py#L1736-L1740` | 追加 `opportunity_jobs.register_opportunity_jobs(...)` | 与 auction 三个任务并列 |

**旧接口不能直接删**：另有 `PanWatchMobile` 客户端独立存在，`/api/recommendations/entry-candidates*` 保留为别名转发一个版本周期，前端自身切换到 `/api/opportunity/*`。

## 3. 数据模型（迁移 142）

```python
# models.py 追加（风格对齐 EntryCandidate：Column + UniqueConstraint + Index）
class OpportunityWatch(Base):
    __tablename__ = "opportunity_watches"
    __table_args__ = (
        UniqueConstraint("market", "symbol", "strategy_id", "revision_id", "enter_date",
                         name="uq_watch_identity"),
        Index("ix_watch_status", "status", "expire_date"),
        Index("ix_watch_day", "enter_date", "status"),
    )
    id, market, symbol, name
    strategy_id, revision_id, rules_hash, strategy_name
    enter_date, enter_source, enter_reason, candidate_score, rank_in_strategy
    trigger_desc, trigger_price, invalid_price, expire_date, data_as_of
    status          # pending / triggered / invalidated / expired / closed
    triggered_at, trigger_actual, trigger_evidence(JSON), closed_reason
    push_state      # none / sent / skipped
    push_key        # 幂等键
    push_at, created_at, updated_at

class OpportunityWatchEvent(Base):   # 判定流水，可复盘
    id, watch_id, at, kind(check/trigger/invalidate/expire/close),
    price, payload(JSON), data_lag_seconds, created_at

class OpportunityRun(Base):          # 运行账，回答“跑完没有”
    id, kind(close/auction/intraday/settle), trade_date,
    started_at, finished_at,
    universe_size, checked, missing_data,
    hit_count, watch_created, triggered, pushed,
    status(ok/partial/failed), error, created_at
```

```python
# 迁移 142：只新建 3 表 + 给 strategy_playbooks 加 7 列，不改任何既有表结构（保证可回滚）
ALTER TABLE strategy_playbooks ADD COLUMN scan_source   TEXT NOT NULL DEFAULT 'screener_pool';
ALTER TABLE strategy_playbooks ADD COLUMN scan_limit    INTEGER NOT NULL DEFAULT 120;
ALTER TABLE strategy_playbooks ADD COLUMN watch_quota   INTEGER NOT NULL DEFAULT 2;
ALTER TABLE strategy_playbooks ADD COLUMN push_enabled  INTEGER NOT NULL DEFAULT 1;
ALTER TABLE strategy_playbooks ADD COLUMN trigger_mode  TEXT NOT NULL DEFAULT 'close';
ALTER TABLE strategy_playbooks ADD COLUMN expire_days   INTEGER NOT NULL DEFAULT 2;
ALTER TABLE strategy_playbooks ADD COLUMN emotion_gate  TEXT NOT NULL DEFAULT 'record';
```

与旧表的关系：`entry_candidates` 继续作为“市场池/关注池”这一路来源的产物；`enter_source in ('market_scan','watchlist_agent')` 时用 `symbol + enter_date` 关联，不复制证据。`watchtrack.CandidateTrack` 保留（它记的是“候选池关注”），观察单记的是“机会中心状态”，两者靠 `symbol+enter_date` 互相带上下文。

## 4. 六个环节的代码落点

| 环节 | 函数 | 归属 | 输入 → 输出 |
| --- | --- | --- | --- |
| ① 范围 | `pipeline.scope(as_of)` | 机会中心 | `scan_source` → `universe: list[str]`（附 size） |
| ② 候选生成 | `sources.build_all(as_of, universe)` | 选股/榜单 provider | → `list[Candidate]`（分 + 理由 + data_as_of） |
| ③ 准入 | `sources.playbook.filter(cands, as_of)` → `playbooks.board(universe)` | 策略中心 | → `pass/fail` + 未命中条件 |
| ④ 排序 | `pipeline.rank(cands)` | 机会中心独占 | 策略内排名 → 跨策略短名单 |
| ⑤ 观察·触发 | `watches.create(...)` / `watches.evaluate(kind)` | 机会中心 | → 状态迁移 + 事件流水 |
| ⑥ 复盘 | `watches.outcomes()` → 回写 `EntryCandidateOutcome` 口径 | 机会中心 | → 命中率、漏检率 |

拆分要点：`refresh_entry_candidates`（L1251–1553）里的四段（取数 / 打分 / 落库 / 评估）分别搬到上述函数，**第一版不改变任何输出**，验收方式是对同一份快照跑新旧两条路径，结果 diff 为空。

## 5. Provider 契约

```python
# sources.py
@dataclass(frozen=True)
class Candidate:
    market: str; symbol: str; name: str
    source: str            # playbook / screener_pool / market_scan / watchlist_agent
    score: float | None
    reason: str
    data_as_of: str
    extra: dict

class Source(Protocol):
    id: str
    def universe(self, as_of: str) -> list[str]: ...
    def build(self, as_of: str, universe: list[str], *, limit: int) -> list[Candidate]: ...
```

| provider | 复用 | 说明 |
| --- | --- | --- |
| `market_scan` | `_load_market_scan_inputs` L976 + `_score_market_scan_candidate` L702 | 原逻辑不动，包一层 |
| `watchlist_agent` | `_load_latest_suggestions` L1212 + `_score_suggestion` L385 | 原逻辑不动 |
| `playbook`（新） | `playbooks.board(universe)` L592 + `check_symbol` L415 | 打通自动选股的关键 |
| `screener_pool`（新） | `candidates.build()` L51 + `desk` 冻结组 | 复用候选分，不重算 |

合并规则：同 `symbol` 多来源命中合成 1 条观察单，`enter_source` 存并集（如 `playbook+screener_pool`），`enter_reason` 分列。优先级 `playbook(0) > screener_pool(1) > market_scan(2) > watchlist_agent(3)`，沿用 `entry_candidates.py` L169 现有写法扩展。

## 6. 定时任务

| 任务 | 时刻 | 实现 | 失败模式 |
| --- | --- | --- | --- |
| `opportunity_close` | 工作日 16:45 | 全流程 → 建单 → 汇总推 1 条 | 日线未就绪 → `partial`，不推送 |
| `opportunity_auction` | 09:26 | 读 `auction.snapshot_map` 更新确认位 | 竞价缺失 → 标注，不改状态 |
| `opportunity_intraday` | 9:30–14:57 每 10 分钟 | 只判 `trigger_mode=intraday` | 行情过期 → 记 `data_lag_seconds` |
| `opportunity_settle` | 15:05 | 到期/失效归位 + 后验 | — |

为什么 16:45：`check_symbol` 在 `timing=completed_daily` 会剔除当日 bar（`playbooks.py#L470-L472`），早于日线落库跑会拿到昨日数据。任务内先校验“今日 bar 是否存在”，否则记 `partial` 并写 `error`。

幂等三条：① 建单唯一键；② `push_key + push_state` 落库（不在内存，重启不重推）；③ 每次 run 冻结 `revision_id + rules_hash`，策略改动只影响下一次 run。

## 7. API

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/opportunity/summary` | 首页：pending / triggered 计数 + 前 N 条 |
| GET | `/api/opportunity/watches` | 按日/状态/来源/策略筛选 |
| GET | `/api/opportunity/watches/{id}` | 详情 + 事件时间线 + 失效原因 |
| POST | `/api/opportunity/watches/{id}/close` | 手动结束 |
| GET | `/api/opportunity/runs?date=` | 运行账 |
| POST | `/api/opportunity/runs/close` | 手动触发收盘运行（幂等，返回 run_id） |
| GET | `/api/strategy/templates` | 内置模板可读化（条件/门槛/权重） |
| POST | `/api/strategy/templates/{id}/fork` | fork 成 `StrategyDraft` |
| — | `/api/recommendations/entry-candidates*` | 保留别名，转发到新实现 |

## 8. 前端

| 文件 | 改动 |
| --- | --- |
| `frontend/src/pages/OpportunityCenter.tsx` | 新增：今日重点观察 + 运行账 + 落选原因（见预览） |
| `frontend/src/pages/Opportunities.tsx` | 现在是 `export { default } from './StrategyCenter'`，改指向新页 |
| `frontend/src/App.tsx#L38` | `/opportunities` 的 `label` 从「策略中心」改为「机会发现」；选股/策略中心加「环节」小标 |
| `frontend/src/components/StrategyCenter.tsx#L329` | 移除内嵌的 `<details>原机会发现</details>`，改为跳转链接 |
| `frontend/src/pages/OpportunityDiscovery.tsx` | 保留，降级为“候选来源”Tab 组件，由新页引用 |
| `frontend/packages/api/src/opportunity.ts` | 新增客户端；`recommendations.ts` 的 entry-candidates 段迁走 |

## 9. 三期实施与验收

### P1 打通收盘自动选股（3~4 天）— 已实现

范围：迁移 142、`playbook` + `screener_pool` 两个 provider、16:45 任务、首页列表、1 条汇总推送。

验收（可执行）：

1. `pytest tests/test_opportunity_pipeline.py tests/test_candidate_desk.py -q` 全绿。
2. 一致性：同一 `revision_id` + 同一 universe + 同一 `data_as_of`，手动 `POST /runs/close` 与定时任务产出名单逐条一致。
3. 不漏票：构造一只“符合个人规则、原榜单没有、原机会发现分为 0”的票，必须被选中。
4. 不重推：同日重复触发，观察单不重复、推送不重复；重启服务不补推。
5. 说得清范围：`universe_size / checked / missing_data` 三个数必须非空；0 命中时 `status=ok` 而非 `failed`。
6. `cd frontend && pnpm build` 与 `pnpm test` 通过；`git diff --check` 干净。

### P2 模板可编辑 + 可解释（3 天）

1. 26 个内置模板（`imported_tick/`）条件可读。
2. fork 后同行情跑出与内置默认一致的结果（差值 0）。
3. 未入选票能看到未命中的条件与实际数值。

### P3 情绪门控 + 竞价/盘中触发 + 复盘（4 天）

1. `emotion_gate` 三态生效。
2. 竞价确认位与盘中触发各跑通一条真实提醒，同一触发只推一次。
3. 复盘回答：只盯前 2 名漏掉多少有效触发。

## 10. 风险

| 风险 | 处理 |
| --- | --- |
| 60 根 K 线门槛（`playbooks.py#L473`） | 计入 `missing_data` 并展示，不参与排名 |
| 日线未落库 | 16:45 + 今日 bar 校验，否则 `partial` |
| 扫描耗时 | 首版限 universe（候选池百余只）；`board()` 复用同一 db session |
| 未来函数 | 只用在判定时点已收盘的 bar；分钟规则等该根 K 线结束 |
| AI 成本 | 首版触发判定**只走规则**，`gate.py` 仅在详情页人工复核时调用 |
| 移动端兼容 | 旧 entry-candidates 路由保留别名一个版本 |

## 11. 回滚

- 迁移 142 只新增表与列，不回改旧表 → 代码回退后旧版仍可启动（新表成为死表）。
- 前端新页用开关 `settings.opportunity_center_v2` 控制；关闭时 `/opportunities` 回到现有策略中心。
- 定时任务独立 `job_id`，出问题可单独 `scheduler.remove_job` 停掉，不影响候选池 16:30 任务。
