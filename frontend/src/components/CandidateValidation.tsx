import { useEffect, useState } from 'react'
import { fetchAPI } from '@panwatch/api'
import './candidate-desk.css'

const modes = { yijiner: '一进二', erjinsan: '二进三', weak_to_strong: '弱转强', weak_pullback: '回调弱转强' }
type EvaluationRow = {
  mode: keyof typeof modes
  source: string
  layer: string
  count: number
  excluded: number
  lift: number | null
  days: number
  observed: number
  fills: number
  exited: number
  promotion: number | null
  median: number | null
  p10: number | null
}

const pct = (value: number | null) => value == null ? '—' : `${value > 0 ? '+' : ''}${value.toFixed(2)}%`

export default function CandidateValidation({ onCalibrate }: { onCalibrate: () => void }) {
  const [open, setOpen] = useState(false)
  const [holdout, setHoldout] = useState('')
  const [rows, setRows] = useState<EvaluationRow[] | null>(null)
  const [error, setError] = useState('')
  const [retry, setRetry] = useState(0)

  useEffect(() => {
    if (!open) return
    let alive = true
    setRows(null)
    setError('')
    const query = holdout ? '?' + new URLSearchParams({ holdout }) : ''
    fetchAPI<{ groups: EvaluationRow[] }>('/screener/desk/evaluation' + query, { timeoutMs:180000 })
      .then(result => { if (alive) setRows(result.groups) })
      .catch(err => { if (alive) setError(err instanceof Error ? err.message : '读取失败') })
    return () => { alive = false }
  }, [open, holdout, retry])

  return <section className="candidate-desk" aria-label="策略验证">
    <div className="cd-heading">
      <h2>策略验证</h2>
      <a className="cd-backtest-link" target="_blank" rel="noopener" href="/opportunities?view=backtest&list=1">策略中心回测 ↗</a>
    </div>
    <div className="cd-validation-card">
      <div className="cd-heading">
        <div><h3>回测校准</h3><p>按连板分和板位比较历史样本的次日晋级率。</p></div>
        <button onClick={onCalibrate}>打开回测校准</button>
      </div>
    </div>
    <details className="cd-validation-card" onToggle={e => setOpen(e.currentTarget.open)}>
      <summary>全池模式对照</summary>
      <p>比较基础候选与加入首次分歧、同组胜出、回封后跟随条件后的结果。</p>
      <div className="cd-controls">
        <label>留出期开始<input type="date" value={holdout} onChange={e => setHoldout(e.target.value)} /></label>
      </div>
      <p>统一按观察日收盘确认信号，使用本机默认费用和滑点模拟结算。</p>
      {error ? <p role="alert">{error} <button onClick={() => setRetry(n => n + 1)}>重试</button></p> :
        !rows ? <p role="status">正在读取对照结果…</p> :
        !rows.length ? <p>暂无归档样本。</p> :
        rows.map(row => <div className="cd-result" key={row.mode + row.source + row.layer}>
          <b>{modes[row.mode]} · {row.layer}</b>
          <small>{row.source} · {row.days} 天 · {row.count} 个候选 · 有结果 {row.observed} 个 · 过滤 {row.excluded} 个</small>
          <span>晋级 {pct(row.promotion)}（较基线 {row.lift ?? '—'} 个百分点）　成交 {row.fills} / 退出 {row.exited}　净收益中位 {pct(row.median)}　较差一成 {pct(row.p10)}</span>
        </div>)}
    </details>
  </section>
}
