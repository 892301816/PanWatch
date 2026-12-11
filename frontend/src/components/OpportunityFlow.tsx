import { useEffect, useMemo, useState } from 'react'
import { fetchAPI } from '@panwatch/api'
import ProcessFlow, { FlowRule, type FlowStep } from './ProcessFlow'

type Config = {
  base_scores: Record<string, number>
  action_rules: Record<string, number>
  action_thresholds: Record<string, number>
  score_rules: Record<string, number>
  validity: { market_min_score: number; watch_min_score: number; min_plan_quality: number; actions: string[] }
}

const fallback: Config = {
  base_scores: { buy: 78, add: 72, hold: 58, watch: 52, alert: 45, reduce: 30, sell: 20, avoid: 15 },
  action_rules: { ma_bull: 2, ma_bear: -2, macd_golden: 2, macd_dead: -2, volume_up: 1, volume_down: -1, volume_up_ratio: 1.8, volume_down_ratio: 0.7, pct_ok: 1, pct_ok_min: 1.5, pct_ok_max: 8.5, pct_hot: -2, pct_hot_min: 10.5, pct_rebound: 1, pct_rebound_max: -5.5, support_near: 1, support_near_pct: 3 },
  action_thresholds: { buy: 4, add: 3, avoid: -3 },
  score_rules: { tag_each: 2, tag_cap: 8, pct_ok: 2, pct_ok_min: 1, pct_ok_max: 7, pct_hot: -3, pct_hot_min: 10, turnover_high: 3, turnover_high_amount: 3e9, turnover_mid: 1, turnover_mid_amount: 1e9, ma_bull: 5, ma_bear: -6 },
  validity: { market_min_score: 62, watch_min_score: 55, min_plan_quality: 90, actions: ['buy', 'add'] },
}

const num = (value: number | undefined, digits = 1) => (value == null ? '—' : Number(value).toFixed(digits))
const int = (value: number | undefined) => (value == null ? '—' : String(Math.round(Number(value))))

export default function OpportunityFlow() {
  const [cfg, setCfg] = useState<Config>(fallback)
  useEffect(() => {
    fetchAPI<{ config: Config }>('/recommendations/scoring-config')
      .then(res => setCfg(res.config || fallback))
      .catch(() => setCfg(fallback))
  }, [])

  const steps = useMemo<FlowStep[]>(() => {
    const a = cfg.action_rules
    const s = cfg.score_rules
    const t = cfg.action_thresholds
    const v = cfg.validity
    const b = cfg.base_scores
    return [
      {
        id: '1', name: '采集', hint: '谁进入池子',
        chips: ['成交额榜', '涨幅榜', '涨停池', '强势板块', '自选/持仓'],
        body: (
          <>
            <FlowRule label="成交额榜 / 涨幅榜" value="东财 clist（f6 / f3）→ data.eastmoney.com → 本地日线" />
            <FlowRule label="涨停池 / 强势板块" value="本地涨停表 / 板块成分 + 当日涨幅" />
            <FlowRule label="自选 / 持仓 / Agent / 我的策略命中" value="直接进关注侧" />
            <FlowRule label="历史回补" value="仅在不足时使用，打 fallback 标记" />
            <FlowRule label="每来源配额" value="成交额 30 · 涨幅 30 · 涨停池 40 · 板块 40" />
            <FlowRule label="每市场上限" value="120 只" />
          </>
        ),
      },
      {
        id: '2', name: '归类', hint: '用哪个门槛',
        chips: ['市场池', '关注池', '融合池'],
        body: (
          <>
            <FlowRule label="市场侧" value="成交额榜 / 涨幅榜 / 涨停池 / 强势板块 / 历史回补" />
            <FlowRule label="关注侧" value="自选 / 持仓 / Agent / 我的策略命中" />
            <FlowRule label="融合池" value="命中 ≥2 个来源" />
            <FlowRule label="排序" value="市场池优先，其次按分数" />
          </>
        ),
      },
      {
        id: '3', name: '档位判定', hint: '要不要动手',
        chips: [`≥${int(t.buy)} 建仓`, `≥${int(t.add)} 加仓`, `≤${int(t.avoid)} 回避`],
        body: (
          <>
            <FlowRule label="均线多头 / 空头" value={`${a.ma_bull > 0 ? '+' : ''}${num(a.ma_bull)} / ${num(a.ma_bear)}`} />
            <FlowRule label="MACD 金叉 / 死叉" value={`+${num(a.macd_golden)} / ${num(a.macd_dead)}`} />
            <FlowRule label={`量比 ≥${num(a.volume_up_ratio)} / ≤${num(a.volume_down_ratio)}`} value={`+${num(a.volume_up)} / ${num(a.volume_down)}`} />
            <FlowRule label={`涨幅 ${num(a.pct_ok_min)}%~${num(a.pct_ok_max)}%`} value={`+${num(a.pct_ok)}`} />
            <FlowRule label={`涨幅 ≥${num(a.pct_hot_min)}%`} value={num(a.pct_hot)} />
            <FlowRule label={`涨幅 ≤${num(a.pct_rebound_max)}%（超跌）`} value={`+${num(a.pct_rebound)}`} />
            <FlowRule label={`现价在支撑位 ${int(a.support_near_pct)}% 内`} value={`+${num(a.support_near)}`} />
            <FlowRule label="落档" value={`≥${int(t.buy)} 建仓 · ≥${int(t.add)} 加仓 · ≤${int(t.avoid)} 回避 · 其余观望`} />
          </>
        ),
      },
      {
        id: '4', name: '打分', hint: '先看谁',
        chips: [`建仓 ${int(b.buy)}`, `标签 +${num(s.tag_each)}`, '0~100'],
        body: (
          <>
            <FlowRule label="基础分" value={`建仓 ${int(b.buy)} · 加仓 ${int(b.add)} · 持有 ${int(b.hold)} · 观望 ${int(b.watch)} · 回避 ${int(b.avoid)}`} />
            <FlowRule label={`策略标签（每个 +${num(s.tag_each)}，上限 ${int(s.tag_cap)}）`} value="趋势 / 金叉 / 放量 / 回踩 / 超跌" />
            <FlowRule label={`涨幅 ${num(s.pct_ok_min)}%~${num(s.pct_ok_max)}%`} value={`+${num(s.pct_ok)}`} />
            <FlowRule label={`涨幅 ≥${num(s.pct_hot_min)}%`} value={num(s.pct_hot)} />
            <FlowRule label={`成交额 ≥${int(s.turnover_high_amount / 1e8)} 亿 / ≥${int(s.turnover_mid_amount / 1e8)} 亿`} value={`+${num(s.turnover_high)} / +${num(s.turnover_mid)}`} />
            <FlowRule label="均线多头 / 空头" value={`+${num(s.ma_bull)} / ${num(s.ma_bear)}`} />
            <FlowRule label="计划质量" value="入场 30 + 止损 30 + 目标 30 + 失效 10" />
          </>
        ),
      },
      {
        id: '5', name: '策略信号层', hint: '全市场再估一次',
        chips: ['Alpha', '事件催化', '质量', '风险', '拥挤'],
        body: (
          <>
            <FlowRule label="Alpha" value="(基础分−50)×0.45，−12~18；再叠相对强度" />
            <FlowRule label="事件催化" value="市场来源 +2.5；涨幅区间；突破 +2.5；负面事件扣分" />
            <FlowRule label="质量" value="(计划质量−50)/5，−8~10" />
            <FlowRule label="风险扣分" value="高风险 +1.5；涨幅 ≥8% +2；非 active +2.5" />
            <FlowRule label="拥挤扣分" value="涨幅 ≥9% +2.5；量比 ≥3 +1.5；成交额 ≥80 亿 +1" />
            <FlowRule label="合成" value="基础分 + 因子×权重 + 来源加分 − 风险 − 拥挤" />
            <FlowRule label="市场状态" value="多头 ×1.06 / 空头 ×0.90（按置信度微调）" />
            <FlowRule label="组合约束" value="未持仓 Top20 · 高风险占比上限 · 单策略集中度 → 超限降级" />
          </>
        ),
      },
      {
        id: '6', name: '有效性', hint: '两层都过',
        chips: [`分 ≥${int(v.market_min_score)}`, `分 ≥${int(v.watch_min_score)}`, `质量 ≥${int(v.min_plan_quality)}`],
        body: (
          <>
            <FlowRule label="动作" value={`${v.actions.join(' / ')}（建仓 / 加仓）`} />
            <FlowRule label="计划质量" value={`≥ ${int(v.min_plan_quality)}`} />
            <FlowRule label="分数（市场 / 融合）" value={`≥ ${int(v.market_min_score)}`} />
            <FlowRule label="分数（纯关注池）" value={`≥ ${int(v.watch_min_score)}`} />
            <FlowRule label="历史回补" value="纯回补一律不算有效候选" />
          </>
        ),
      },
      {
        id: '7', name: '输出', hint: '这一页的结果',
        chips: ['有效候选', '排序', '来源筛选'],
        body: (
          <>
            <FlowRule label="展示" value="有效候选按排序分排序，可按来源 / 状态 / 评分筛选" />
            <FlowRule label="观察单 · 触发价推送" value="属新版机会中心，当前停用；旧流程到第⑥步" />
          </>
        ),
      },
    ]
  }, [cfg])

  return (
    <ProcessFlow
      title="机会发现流程"
      note="数字取自「打分设置」"
      steps={steps}
      accentSteps={['3', '6']}
    />
  )
}
