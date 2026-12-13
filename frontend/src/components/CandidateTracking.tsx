import { useEffect, useState } from 'react'
import { fetchAPI, operationPlansApi, screenerApi, type OperationPlan, type WatchTrackItem } from '@panwatch/api'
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
    const timer = window.setInterval(refreshAlerts, 60000)
    return () => window.clearInterval(timer)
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
    {automation?.plan_mode === 'candidate' && candidateRules.length > 0 && <details style={{fontSize:11,margin:'0 0 8px'}}>
      <summary style={{cursor:'pointer',opacity:.8}}>候选池竞价打法（9:25 分级）</summary>
      <button style={{marginLeft:8,fontSize:11}} disabled={testingAlert} onClick={() => void testAlert()}>{testingAlert ? '生成中…' : '触发一条测试提醒'}</button>
      <table style={{width:'100%',borderCollapse:'collapse',marginTop:4}}>
        <tbody>
          {candidateRules.map(rule => <tr key={rule.id} style={{borderTop:'1px solid hsl(var(--border))'}}>
            <td style={{padding:'3px 4px',whiteSpace:'nowrap',fontWeight:600}}>{rule.title}</td>
            <td style={{padding:'3px 4px'}}>{rule.action}</td>
            <td style={{padding:'3px 4px',opacity:.7}}>{rule.detail}</td>
          </tr>)}
        </tbody>
      </table>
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
