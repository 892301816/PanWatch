import { useEffect, useState } from 'react'
import { fetchAPI, operationPlansApi, screenerApi, type OperationPlan, type WatchTrackItem } from '@panwatch/api'
import IntradayMini from './IntradayMini'
import './candidate-desk.css'

type Props = {
  items: WatchTrackItem[]
  busy: string | null
  loading: boolean
  failed: boolean
  watchlist: Set<string>
  reload: () => Promise<void>
  openCandidate: (item: WatchTrackItem) => void
  openStock: (item: WatchTrackItem) => void
  addStock: (item: WatchTrackItem) => void
  change: (item: WatchTrackItem) => void
}
const sections = [
  { id: 'waiting', name: '待观察' },
  { id: 'live', name: '盘中观察' },
  { id: 'result', name: '已出结果' },
  { id: 'archived', name: '已归档' },
] as const

function status(item: WatchTrackItem) {
  return item.status || (item.archived ? 'archived' : item.next_limit_up != null ? 'result' : 'waiting')
}

function fmtSeal(value?: string) {
  if (!value) return '--'
  const digits = value.replace(/[^0-9]/g, '')
  if (digits.length >= 6) return `${digits.slice(0, 2)}:${digits.slice(2, 4)}:${digits.slice(4, 6)}`
  return value
}

function formatTime(value: string) {
  if (value.includes(':')) return value
  return value.match(/.{2}/g)?.join(':') || ''
}

export default function CandidateTracking({items, busy, loading, failed, watchlist, reload, openCandidate, openStock, addStock, change}: Props) {
  const [showArchive, setShowArchive] = useState(false)
  const [reviewing, setReviewing] = useState<number | null>(null)
  const [reviewError, setReviewError] = useState('')
  const [automation, setAutomation] = useState<{ auto_plan: boolean; auto_alert: boolean; intraday: boolean; plan_mode: 'candidate' | 'operation_plan' } | null>(null)
  const [candidateRules, setCandidateRules] = useState<Array<{ id: string; title: string; action: string; detail: string }>>([])
  const [testingAlert, setTestingAlert] = useState(false)
  const [aiRunning, setAiRunning] = useState(false)
  const [decisionTab, setDecisionTab] = useState<'focus' | 'all'>('focus')
  const [decision, setDecision] = useState<{
    environment: { level: string; label: string; hint: string; detail: string }
    items: Array<{ symbol: string; name: string; source: string; trade_date: string; score: number | null; auction_pct: number | null; open_pct: number | null; pct: number | null; volume_frac: number; first_seal: string; break_count: number; verdict: string; action: string; tone: 'buy' | 'sell' | 'watch' | 'neutral'; hint: string; phase: string; ai_verdict?: string; ai_reason?: string; ai_at?: string }>
    phase: string
    updated_at: string
  } | null>(null)
  const [automationBusy, setAutomationBusy] = useState(false)
  const [planning, setPlanning] = useState<number | null>(null)
  const [alerts, setAlerts] = useState<Array<{ id: number; symbol: string; name: string; label: string; signal: string; created_at: string }>>([])
  const [planOpen, setPlanOpen] = useState(false)
  const [planLoading, setPlanLoading] = useState(false)
  const [planDetail, setPlanDetail] = useState<OperationPlan | null>(null)
  const [planRemarks, setPlanRemarks] = useState('')
  const [planStatus, setPlanStatus] = useState('pending')
  const [planBusy, setPlanBusy] = useState(false)
  const [planAlerts, setPlanAlerts] = useState<Array<{ id: number; name: string; enabled: boolean; condition_group: { op: string; items: Array<{ type: string; op: string; value: unknown }> }; source_label?: string }>>([])
  async function openPlan(id: number) {
    setPlanOpen(true)
    setPlanLoading(true)
    setPlanDetail(null)
    try {
      const [plan, rules] = await Promise.all([
        operationPlansApi.get(id),
        fetchAPI<Array<{ id: number; name: string; enabled: boolean; source_plan_id?: number; condition_group: { op: string; items: Array<{ type: string; op: string; value: unknown }> }; source_label?: string }>>('/price-alerts'),
      ])
      setPlanDetail(plan)
      setPlanRemarks(plan.remarks || '')
      setPlanStatus(plan.status || 'pending')
      setPlanAlerts(rules.filter(rule => rule.source_plan_id === id))
    } catch (error) {
      setReviewError(error instanceof Error ? error.message : '读取操作计划失败')
      setPlanOpen(false)
    } finally {
      setPlanLoading(false)
    }
  }
  async function savePlan() {
    if (!planDetail) return
    setPlanBusy(true)
    try {
      const next = await operationPlansApi.setStatus(planDetail.id, planStatus, planRemarks)
      setPlanDetail(next)
    } catch (error) {
      setReviewError(error instanceof Error ? error.message : '计划保存失败')
    } finally {
      setPlanBusy(false)
    }
  }
  async function togglePlanAlert(ruleId: number, enabled: boolean) {
    await fetchAPI(`/price-alerts/${ruleId}/toggle`, { method: 'POST', body: JSON.stringify({ enabled }) })
    setPlanAlerts(prev => prev.map(rule => rule.id === ruleId ? { ...rule, enabled } : rule))
  }
  async function updatePlanAlert(ruleId: number, condition: { op: string; items: Array<{ type: string; op: string; value: unknown }> }) {
    await fetchAPI(`/price-alerts/${ruleId}`, { method: 'PUT', body: JSON.stringify({ condition_group: condition }) })
    setPlanAlerts(prev => prev.map(rule => rule.id === ruleId ? { ...rule, condition_group: condition } : rule))
  }
  async function deletePlanAlert(ruleId: number) {
    await fetchAPI(`/price-alerts/${ruleId}`, { method: 'DELETE' })
    setPlanAlerts(prev => prev.filter(rule => rule.id !== ruleId))
  }
  async function runDecisionAi() {
    if (aiRunning) return
    setAiRunning(true)
    try {
      await screenerApi.watchDecisionAi()
      await loadDecision()
    } catch (error) {
      setReviewError(error instanceof Error ? error.message : 'AI 复核失败')
    } finally {
      setAiRunning(false)
    }
  }
  async function loadDecision() {
    try {
      setDecision(await screenerApi.watchDecisionBoard())
    } catch { /* 非决策时段或接口异常时保持旧数据 */ }
  }
  async function refreshAlerts() {
    try {
      const res = await screenerApi.watchAlerts()
      setAlerts(res.items)
    } catch { /* 提醒拉取失败不阻塞页面 */ }
  }
  async function testAlert() {
    if (testingAlert) return
    setTestingAlert(true)
    try {
      await screenerApi.testCandidateAlert()
      await refreshAlerts()
    } catch (error) {
      setReviewError(error instanceof Error ? error.message : '测试提醒生成失败')
    } finally {
      setTestingAlert(false)
    }
  }
  useEffect(() => {
    screenerApi.watchAutomation().then(setAutomation).catch(() => {})
    screenerApi.candidateRules().then(res => setCandidateRules(res.rules)).catch(() => {})
    void refreshAlerts()
    void loadDecision()
    const decisionTimer = window.setInterval(() => {
      const now = new Date()
      const minutes = now.getHours() * 60 + now.getMinutes()
      if (minutes >= 9 * 60 + 15 && minutes <= 10 * 60) void loadDecision()
    }, 30000)
    const timer = window.setInterval(refreshAlerts, 60000)

  return () => {
      window.clearInterval(timer)
      window.clearInterval(decisionTimer)
    }
  }, [])
  async function toggleAutomation(key: 'auto_plan' | 'auto_alert' | 'intraday') {
    if (!automation || automationBusy) return
    setAutomationBusy(true)
    try {
      setAutomation(await screenerApi.updateWatchAutomation({ [key]: !automation[key] }))
    } catch (error) {
      setReviewError(error instanceof Error ? error.message : '自动化开关保存失败')
    } finally {
      setAutomationBusy(false)
    }
  }
  async function makePlan(item: WatchTrackItem) {
    setReviewError('')
    setPlanning(item.id)
    try {
      await screenerApi.generateWatchPlan(item.id)
      await reload()
    } catch (error) {
      setReviewError(error instanceof Error ? error.message : '操作计划生成失败')
    } finally {
      setPlanning(null)
    }
  }
  const archiveCount = items.filter(item => status(item) === 'archived').length
  async function review(id: number) {
    setReviewError('')
    setReviewing(id)
    try {
      await screenerApi.analyzeWatch(id)
      await reload()
    } catch (error) {
      setReviewError(error instanceof Error ? error.message : 'AI 研判失败')
    } finally {
      setReviewing(null)
    }
  }
  const decisionFocusItems = decision
    ? decision.items.filter(item => !['放弃', '等待竞价', '等待竞价中'].includes(item.verdict))
    : []
  const decisionVisible = decisionTab === 'all' ? (decision?.items || []) : decisionFocusItems
  const decisionAbandoned = decision ? decision.items.length - decisionFocusItems.length : 0

  return <section className="candidate-desk" aria-label="我的跟踪">
    <header className="cd-heading">
      <div><h2>我的跟踪</h2><p>按入池日期保留每次观察，点「回到对照」继续查看原竞争组。</p></div>
      {archiveCount > 0 && <button aria-pressed={showArchive} onClick={() => setShowArchive(!showArchive)}>
        {showArchive ? '收起已归档' : `已归档 ${archiveCount}`}
      </button>}
    </header>
    <p>看完一轮后可点「归档」。记录和结果会保存在「已归档」，需要继续看时点「恢复跟踪」。</p>
    {automation && <div style={{display:'flex',gap:14,flexWrap:'wrap',fontSize:12,margin:'4px 0 8px'}}>
      {automation.plan_mode === 'operation_plan' && <>
        <label><input type="checkbox" checked={automation.auto_plan} disabled={automationBusy} onChange={() => void toggleAutomation('auto_plan')} /> AI 后自动生成操作计划</label>
        <label><input type="checkbox" checked={automation.auto_alert} disabled={automationBusy} onChange={() => void toggleAutomation('auto_alert')} /> 计划自动转价格提醒</label>
      </>}
      <label><input type="checkbox" checked={automation.intraday} disabled={automationBusy} onChange={() => void toggleAutomation('intraday')} /> 竞价与盘中监控</label>
      <label>方案：
        <select value={automation.plan_mode} disabled={automationBusy} onChange={event => { if (!automation) return; void screenerApi.updateWatchAutomation({ plan_mode: event.target.value as 'candidate' | 'operation_plan' }).then(setAutomation).catch(() => {}) }}>
          <option value="candidate">候选池打板</option>
          <option value="operation_plan">操作计划</option>
        </select>
      </label>
    </div>}
    {automation?.plan_mode === 'candidate' && (candidateRules.length > 0 || decision) && <details open style={{fontSize:11,margin:'0 0 8px',border:'1px solid hsl(var(--border))',borderRadius:8,padding:'6px 10px'}}>
      <summary style={{cursor:'pointer',fontWeight:600}}>候选池竞价打法与竞价决策（9:15–10:00）</summary>
      <div style={{display:'flex',flexWrap:'wrap',gap:8,alignItems:'center',margin:'4px 0 6px',opacity:.75}}>
        <span>股票来源：「我的跟踪」里未归档的候选池记录（本月入池），不是全市场扫描。</span>
        <button style={{marginLeft:'auto',fontSize:11}} disabled={testingAlert} onClick={() => void testAlert()}>{testingAlert ? '生成中…' : '触发一条测试提醒'}</button>
        <button style={{fontSize:11}} disabled={aiRunning} onClick={() => void runDecisionAi()}>{aiRunning ? 'AI 复核中…' : 'AI 复核一次'}</button>
      </div>
      {candidateRules.length > 0 && <>
        <table className="hidden md:table" style={{width:'100%',borderCollapse:'collapse'}}>
          <tbody>
            {candidateRules.map(rule => <tr key={rule.id} style={{borderTop:'1px solid hsl(var(--border))'}}>
              <td style={{padding:'3px 4px',whiteSpace:'nowrap',fontWeight:600}}>{rule.title}</td>
              <td style={{padding:'3px 4px'}}>{rule.action}</td>
              <td style={{padding:'3px 4px',opacity:.7}}>{rule.detail}</td>
            </tr>)}
          </tbody>
        </table>
        <div className="md:hidden">
          {candidateRules.map(rule => <div key={rule.id} style={{borderTop:'1px solid hsl(var(--border))',padding:'5px 0'}}>
            <div style={{fontWeight:600}}>{rule.title}</div>
            <div>{rule.action}</div>
            <div style={{opacity:.65,fontSize:10}}>{rule.detail}</div>
          </div>)}
        </div>
      </>}

      {decision && <div style={{marginTop:8,borderTop:'1px solid hsl(var(--border))',paddingTop:6}}>
        <div style={{display:'flex',flexWrap:'wrap',gap:8,alignItems:'baseline'}}>
          <b style={{fontSize:12}}>竞价决策</b>
          <span style={{opacity:.7}}>{decision.phase} · {decision.updated_at}</span><span style={{opacity:.55,fontSize:10}}>AI 每 10 分钟复核（9:25/35/45/55）</span>{decision.phase === '决策结束' && <span style={{opacity:.6}}>（已过 10:00，仅作复盘）</span>}
          <span style={{marginLeft:'auto'}}>环境：
            <b style={{color: decision.environment.level === 'avoid' ? '#f59e0b' : decision.environment.level === 'normal' ? '#ef4444' : '#38bdf8'}}>{decision.environment.label}</b>
            <span style={{opacity:.65}}>（{decision.environment.detail}）</span>
          </span>
        </div>
        <div style={{display:'flex',gap:6,marginTop:4,fontSize:11}}>
          <button onClick={() => setDecisionTab('focus')} style={{border:'1px solid hsl(var(--border))',borderRadius:6,padding:'2px 8px',fontWeight:decisionTab==='focus'?600:400,opacity:decisionTab==='focus'?1:.65}}>重点关注 {decisionFocusItems.length}</button>
          <button onClick={() => setDecisionTab('all')} style={{border:'1px solid hsl(var(--border))',borderRadius:6,padding:'2px 8px',fontWeight:decisionTab==='all'?600:400,opacity:decisionTab==='all'?1:.65}}>全部 {decision.items.length}</button>
          {decisionAbandoned > 0 && <span style={{opacity:.55,alignSelf:'center'}}>已折叠放弃/等待 {decisionAbandoned} 只</span>}
        </div>
        {decision.items.length === 0 ? <p style={{opacity:.7,margin:'4px 0 0'}}>当前没有跟踪股票</p> : decisionVisible.length === 0 ? <p style={{opacity:.7,margin:'4px 0 0'}}>当前没有重点关注票，可切到「全部」查看。</p> : <>
        <div className="hidden md:block" style={{overflowX:'auto',marginTop:6}}>
          <table style={{width:'100%',borderCollapse:'collapse',fontSize:11,minWidth:820}}>
            <thead style={{opacity:.65}}><tr>
              <th style={{textAlign:'left',padding:'2px 6px'}}>股票</th>
              <th style={{textAlign:'right',padding:'2px 6px'}}>竞价</th>
              <th style={{textAlign:'right',padding:'2px 6px'}}>开盘 / 现价</th>
              <th style={{textAlign:'right',padding:'2px 6px'}}>量能</th>
              <th style={{textAlign:'left',padding:'2px 6px'}}>首封 / 开板</th>
              <th style={{textAlign:'left',padding:'2px 6px'}}>结论</th>
              <th style={{textAlign:'left',padding:'2px 6px'}}>AI 复核（10 分钟）</th>
              <th style={{textAlign:'left',padding:'2px 6px'}}>提示</th>
            </tr></thead>
            <tbody>
              {decisionVisible.map(item => {
                const tone = item.tone === 'buy' ? '#ef4444' : item.tone === 'sell' ? '#10b981' : item.tone === 'watch' ? '#f59e0b' : '#94a3b8'
                const watchItem = items.find(row => row.symbol === item.symbol)
                return <tr key={item.symbol} style={{borderTop:'1px solid hsl(var(--border))'}}>
                  <td style={{padding:'3px 6px',whiteSpace:'nowrap'}}>
                    <button className="cd-stock-link" onClick={() => watchItem && openStock(watchItem)}><b>{item.name}</b></button>
                    {item.pct != null && <span style={{marginLeft:6,fontSize:11,fontWeight:600,color:item.pct > 0 ? '#ef4444' : item.pct < 0 ? '#10b981' : 'inherit'}}>{item.pct > 0 ? '+' : ''}{item.pct.toFixed(2)}%</span>}
                    <div style={{opacity:.55,fontSize:10}}>{item.symbol} · {item.trade_date} 入池</div>
                  </td>
                  <td style={{padding:'3px 6px',textAlign:'right'}}>{item.auction_pct == null ? '--' : `${item.auction_pct > 0 ? '+' : ''}${item.auction_pct.toFixed(2)}%`}</td>
                  <td style={{padding:'3px 6px',textAlign:'right'}}>{(item.open_pct ?? 0).toFixed(2)}% / {item.pct == null ? '--' : `${item.pct > 0 ? '+' : ''}${item.pct.toFixed(2)}%`}</td>
                  <td style={{padding:'3px 6px',textAlign:'right'}}>{item.volume_frac ? `${(item.volume_frac * 100).toFixed(0)}%` : '--'}</td>
                  <td style={{padding:'3px 6px'}}>{fmtSeal(item.first_seal)}{item.break_count ? ` · 开板 ${item.break_count}` : ''}</td>
                  <td style={{padding:'3px 6px',color:tone,fontWeight:600}}>{item.verdict}{item.action !== item.verdict ? `（${item.action}）` : ''}</td>
                  <td style={{padding:'3px 6px'}}>{item.ai_verdict ? <span><b>{item.ai_verdict}</b><div style={{opacity:.65,fontSize:10}}>{item.ai_reason}</div></span> : <span style={{opacity:.5}}>--</span>}</td>
                  <td style={{padding:'3px 6px',opacity:.75}}>{item.hint}</td>
                </tr>
              })}
            </tbody>
          </table>
        </div>
        <div className="md:hidden" style={{marginTop:6}}>
          {decisionVisible.map(item => {
            const tone = item.tone === 'buy' ? '#ef4444' : item.tone === 'sell' ? '#10b981' : item.tone === 'watch' ? '#f59e0b' : '#94a3b8'
            const watchItem = items.find(row => row.symbol === item.symbol)
            return <div key={item.symbol} style={{borderTop:'1px solid hsl(var(--border))',padding:'6px 0'}}>
              <div style={{display:'flex',alignItems:'baseline',gap:6,flexWrap:'wrap'}}>
                <button className="cd-stock-link" onClick={() => watchItem && openStock(watchItem)}><b>{item.name}</b></button>
                {item.pct != null && <span style={{fontWeight:600,color:item.pct > 0 ? '#ef4444' : item.pct < 0 ? '#10b981' : 'inherit'}}>{item.pct > 0 ? '+' : ''}{item.pct.toFixed(2)}%</span>}
                <span style={{marginLeft:'auto',color:tone,fontWeight:600}}>{item.verdict}{item.action !== item.verdict ? `（${item.action}）` : ''}</span>
              </div>
              <div style={{opacity:.65,fontSize:10}}>{item.symbol} · {item.trade_date} 入池</div>
              <div style={{display:'grid',gridTemplateColumns:'1fr 1fr',gap:2,marginTop:3,fontSize:11}}>
                <span>竞价 {item.auction_pct == null ? '--' : `${item.auction_pct > 0 ? '+' : ''}${item.auction_pct.toFixed(2)}%`}</span>
                <span>开盘 {(item.open_pct ?? 0).toFixed(2)}%</span>
                <span>现价 {item.pct == null ? '--' : `${item.pct > 0 ? '+' : ''}${item.pct.toFixed(2)}%`}</span>
                <span>量能 {item.volume_frac ? `${(item.volume_frac * 100).toFixed(0)}%` : '--'}</span>
                <span>首封 {fmtSeal(item.first_seal)}</span>
                <span>开板 {item.break_count}</span>
              </div>
              {item.ai_verdict && <div style={{marginTop:3,fontSize:11}}><b>AI：{item.ai_verdict}</b><span style={{opacity:.65}}> {item.ai_reason}</span></div>}
              <div style={{marginTop:3,fontSize:10.5,opacity:.75}}>{item.hint}</div>
            </div>
          })}
        </div>
        </>}
      </div>}

      <details style={{marginTop:6}}>
        <summary style={{cursor:'pointer',opacity:.8}}>结论怎么判断</summary>
        <ol style={{margin:'4px 0 0',paddingLeft:18,lineHeight:1.8,opacity:.8}}>
          <li>先看打板环境：炸板率、断板数、1→2 晋级率；环境为「空仓/观察」时，个股再强也只观察。</li>
          <li>9:25 竞价定级：2–5% 健康溢价；5–7% 等回封；&gt;7% 一致加速不追；±2% 等弱转强；低开 &gt;2% 放弃。</li>
          <li>9:30–9:35 看承接：现价站上开盘价、翻红、量能占 5 日均量 6% 以上 → 弱转强买点。</li>
          <li>9:35–10:00 看封板：已封板为「封板确认」；触板后打开为「炸板」；跌破分时均价且转绿为「放弃」。</li>
          <li>一字板只能竞价排队；盘中无法买入，单独标为「排队」。</li>
        </ol>
      </details>
    </details>}
    <div style={{margin:'4px 0 8px',fontSize:12}}>
      <b>{automation?.plan_mode === 'candidate' ? '候选池打板提醒' : '计划提醒'}{alerts.length > 0 ? `（${alerts.length}）` : ''}</b>
      {alerts.length > 0 ? <ul style={{margin:'2px 0 0',paddingLeft:18}}>
        {alerts.slice(0, 5).map(alert => <li key={alert.id}>
          <span style={{opacity:.7}}>{alert.created_at.slice(5, 16).replace('T', ' ')}</span>{' '}
          <b>{alert.name || alert.symbol}</b> {alert.label}：{alert.signal}
        </li>)}
      </ul> : <p style={{margin:'2px 0 0',opacity:.7}}>
        交易日 9:26 竞价、9:30–15:00 盘中触发后在这里显示；当前还没有触发提醒。
      </p>}
    </div>
    {failed && <p role="alert">跟踪记录更新失败。 <button onClick={() => void reload()}>重新读取</button></p>}
    {reviewError && <p role="alert">{reviewError}</p>}
    {loading && <p role="status">正在读取跟踪记录…</p>}
    {!loading && !failed && !items.length && <p>在候选详情点「跟踪本次候选」，记录会显示在这里。</p>}
    {sections.filter(section => section.id !== 'archived' || showArchive).map(section => {
      const rows = items.filter(item => status(item) === section.id).sort((a,b)=>b.trade_date.localeCompare(a.trade_date) || b.id-a.id)
      if (!rows.length) return null
      return <section className="cd-track-group" key={section.id} aria-label={section.name}>
        <h3>{section.name} <small>{rows.length} 条</small></h3>
        {rows.map(item => {
          const pct = item.latest?.pct
          return <article key={item.id} className="cd-track-row">
            <div><button className="cd-stock-link" onClick={() => openStock(item)}>{item.name} <small>{item.symbol}</small></button>
              <p>{item.trade_date} 入池{item.observation_date && ` → ${item.observation_date} 观察`}</p>
              <small>{item.theme || '题材待确认'} · {item.source_label}{item.level ? ` · ${item.level} 连板` : ''}</small></div>
            <div><b>{item.latest?.label || (item.archived ? '已归档' : '待同步观察结果')}</b>
              {item.latest?.time && <small className="ml-2">{formatTime(item.latest.time)}</small>}
              {pct != null && <span className={'ml-2 tabular-nums '+(pct>0?'text-stock-up':pct<0?'text-stock-down':'')}>{pct > 0 ? '+' : ''}{pct.toFixed(2)}%</span>}
              {['waiting', 'live'].includes(status(item)) && <div style={{marginTop:4,maxWidth:280}}>
                <IntradayMini
                  symbol={item.symbol}
                  date={item.observation_date && item.observation_date <= new Date().toLocaleDateString('sv-SE', { timeZone: 'Asia/Shanghai' }) ? item.observation_date : undefined}
                  showPattern
                  compact
                />
              </div>}
              {(item.ai_view || !item.archived) && <details><summary>个股 AI 研判</summary>
                {item.ai_view ? <p>{item.ai_view}</p> : <button disabled={reviewing !== null} onClick={() => void review(item.id)}>
                  {reviewing === item.id ? '研判中…' : '开始研判'}</button>}
              </details>}
              {item.plan_id ? <details><summary>操作计划 · 提醒 {item.plan_alert_count || 0} 条</summary>
                <p>{item.plan_summary || '计划已生成'}</p>
                <p style={{fontSize:11}}>
                  <button onClick={() => void openPlan(item.plan_id!)}>查看/编辑计划</button>
                  {' · '}<button disabled={planning !== null} onClick={() => void makePlan(item)}>{planning === item.id ? '生成中…' : '重新生成'}</button>
                </p>
              </details> : item.ai_view ? <p style={{fontSize:11}}><button disabled={planning !== null} onClick={() => void makePlan(item)}>{planning === item.id ? '生成中…' : '生成操作计划'}</button></p> : null}
            </div>
            <div className="cd-actions">
              {item.has_candidate && <button className="cd-accent" onClick={() => openCandidate(item)}>回到对照</button>}
              <button disabled={watchlist.has(item.symbol) || busy !== null} onClick={() => addStock(item)}>{watchlist.has(item.symbol) ? '已在自选' : '加入自选'}</button>
              <button disabled={busy !== null} onClick={() => change(item)}>{item.archived ? '恢复跟踪' : '归档'}</button>
            </div>
          </article>
        })}
      </section>
    })}

    {planOpen && <div role="dialog" aria-modal="true" style={{position:'fixed',inset:0,zIndex:60,background:'rgba(0,0,0,.55)',display:'flex',alignItems:'center',justifyContent:'center',padding:16}} onClick={() => setPlanOpen(false)}>
      <div style={{width:'min(760px,100%)',maxHeight:'84vh',overflow:'auto',background:'hsl(var(--card))',border:'1px solid hsl(var(--border))',borderRadius:10,padding:16}} onClick={event => event.stopPropagation()}>
        <div style={{display:'flex',alignItems:'baseline',gap:10}}>
          <h3 style={{fontSize:15,fontWeight:600}}>{planDetail?.stock_name || '操作计划'} <small style={{opacity:.6}}>{planDetail?.stock_symbol}</small></h3>
          <span style={{fontSize:11,opacity:.65}}>{planDetail?.plan_date}</span>
          <button style={{marginLeft:'auto'}} onClick={() => setPlanOpen(false)}>关闭</button>
        </div>
        {planLoading && <p style={{fontSize:12}}>读取中…</p>}
        {planDetail && <>
          <p style={{fontSize:12,margin:'8px 0'}}><b>总体判断：</b>{planDetail.overall_judgment || '--'}</p>
          <p style={{fontSize:12,margin:'4px 0'}}><b>总结：</b>{planDetail.summary || '--'}</p>
          <p style={{fontSize:12,margin:'4px 0',opacity:.8}}><b>风险：</b>{planDetail.risk_warning || '--'}</p>
          <h4 style={{fontSize:12,fontWeight:600,margin:'10px 0 4px'}}>情景与价位</h4>
          <ul style={{fontSize:11,lineHeight:1.7,paddingLeft:16}}>
            {(planDetail.scenarios || []).map((scenario, index) => <li key={index}>
              <b>{scenario.title}</b>（{scenario.action_type}）{scenario.condition}
              {scenario.entry_low > 0 && <span> · 买入 {scenario.entry_low}-{scenario.entry_high}</span>}
              {scenario.stop_loss_num > 0 && <span> · 止损 {scenario.stop_loss_num}</span>}
              {scenario.target1_low > 0 && <span> · 目标 {scenario.target1_low}{scenario.target1_high ? `-${scenario.target1_high}` : ''}</span>}
            </li>)}
          </ul>
          <h4 style={{fontSize:12,fontWeight:600,margin:'10px 0 4px'}}>计划提炼与状态</h4>
          <div style={{display:'flex',gap:8,alignItems:'center',fontSize:11}}>
            <select value={planStatus} onChange={event => setPlanStatus(event.target.value)} style={{height:28,border:'1px solid hsl(var(--border))',borderRadius:6,background:'transparent'}}>
              <option value="pending">待执行</option><option value="executing">执行中</option><option value="completed">已完成</option><option value="expired">已过期</option>
            </select>
            <input value={planRemarks} onChange={event => setPlanRemarks(event.target.value)} placeholder="备注" style={{flex:1,height:28,border:'1px solid hsl(var(--border))',borderRadius:6,background:'transparent',padding:'0 8px'}} />
            <button disabled={planBusy} onClick={() => void savePlan()}>{planBusy ? '保存中…' : '保存'}</button>
          </div>
          <h4 style={{fontSize:12,fontWeight:600,margin:'12px 0 4px'}}>价格提醒（{planAlerts.length}）</h4>
          {!planAlerts.length && <p style={{fontSize:11,opacity:.7}}>这份计划还没有价格提醒</p>}
          <table style={{width:'100%',fontSize:11,borderCollapse:'collapse'}}>
            <tbody>
              {planAlerts.map(rule => {
                const item = rule.condition_group?.items?.[0]
                const value = item?.value
                return <tr key={rule.id} style={{borderTop:'1px solid hsl(var(--border))'}}>
                  <td style={{padding:'4px 2px'}}>{rule.source_label || rule.name}</td>
                  <td style={{padding:'4px 2px',whiteSpace:'nowrap'}}>{item?.type} {item?.op}</td>
                  <td style={{padding:'4px 2px'}}>
                    {Array.isArray(value) ? <span>
                      <input type="number" defaultValue={Number(value[0])} style={{width:64}} onBlur={event => void updatePlanAlert(rule.id, { ...rule.condition_group, items: [{ ...item!, value: [Number(event.target.value), Number(value[1])] }] })} />
                      {' - '}
                      <input type="number" defaultValue={Number(value[1])} style={{width:64}} onBlur={event => void updatePlanAlert(rule.id, { ...rule.condition_group, items: [{ ...item!, value: [Number(value[0]), Number(event.target.value)] }] })} />
                    </span> : <input type="number" defaultValue={Number(value)} style={{width:80}} onBlur={event => void updatePlanAlert(rule.id, { ...rule.condition_group, items: [{ ...item!, value: Number(event.target.value) }] })} />}
                  </td>
                  <td style={{padding:'4px 2px'}}><label><input type="checkbox" checked={rule.enabled} onChange={event => void togglePlanAlert(rule.id, event.target.checked)} /> 启用</label></td>
                  <td style={{padding:'4px 2px'}}><button onClick={() => void deletePlanAlert(rule.id)}>删除</button></td>
                </tr>
              })}
            </tbody>
          </table>
        </>}
      </div>
    </div>}
  </section>
}
