import { useState } from 'react'
import { screenerApi, type WatchTrackItem } from '@panwatch/api'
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
  </section>
}
