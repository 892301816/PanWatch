import { useEffect, useMemo, useState } from 'react'
import { insightApi } from '@panwatch/api'

type StockRef = { symbol: string; name: string }
type Review = { observed: string; visible: string; data: { text: string } }
type MonitorNote = { id: number; created_at: string; action_label: string; signal: string; reason: string }
type Props = {
  stock: StockRef
  members: StockRef[]
  reviews: Review[]
  observationDate: string
  evidenceTime?: string
  asOf?: string
  waiting: boolean
  atIntake: boolean
  openStock: (stock: StockRef) => void
}

const sectionNames: Record<string, string> = {
  较上一轮: '这一轮有什么变化',
  本轮变化: '这一轮有什么变化',
  同组强弱: '同组谁更强',
  反证: '哪里有风险',
  风险: '哪里有风险',
  下一观察: '接下来盯什么',
  下一观察条件: '接下来盯什么',
  注: '证据说明',
}

function reviewSections(text: string) {
  const headings = [...text.matchAll(/(?:\*\*)?(较上一轮|本轮变化|同组强弱|下一观察条件|下一观察|反证|风险|注)[：:](?:\*\*)?/g)]
  if (!headings.length) return [{ heading: '', body: text }]
  const parts = headings.map((heading, index) => ({
    heading: sectionNames[heading[1]],
    body: text.slice(heading.index! + heading[0].length, headings[index + 1]?.index).trim(),
  }))
  const intro = text.slice(0, headings[0].index).trim()
  return intro ? [{ heading: '', body: intro }, ...parts] : parts
}

function NamedStocks({ text, stocks, openStock }: {
  text: string; stocks: Map<string, StockRef>; openStock: Props['openStock']
}) {
  const pieces = []
  let offset = 0
  for (const token of text.matchAll(/(?:（(\d{6})）|\((\d{6})\)|\b(\d{6})\b)/g)) {
    const stock = stocks.get(token[1] || token[2] || token[3])
    if (!stock || stock.name === stock.symbol) continue
    let prefix = text.slice(offset, token.index)
    const trimmed = prefix.trimEnd()
    if (trimmed.endsWith(stock.name)) prefix = trimmed.slice(0, -stock.name.length)
    pieces.push(prefix, <button key={token.index} type="button" className="cd-inline-stock"
      aria-label={`查看 ${stock.name} ${stock.symbol}`} title={stock.symbol}
      onClick={() => openStock(stock)}>{stock.name}</button>)
    offset = token.index! + token[0].length
  }
  return <>{pieces}{text.slice(offset)}</>
}

function reviewTime(value: string) {
  return new Intl.DateTimeFormat('zh-CN', { timeZone: 'Asia/Shanghai', hour: '2-digit', minute: '2-digit', hourCycle: 'h23' })
    .format(new Date(value))
}

export default function CandidateAnalysis({ stock, members, reviews, observationDate, evidenceTime,
  asOf, waiting, atIntake, openStock }: Props) {
  const [monitor, setMonitor] = useState<{ key: string; notes: MonitorNote[]; error: boolean }>()
  const key = [stock.symbol, observationDate, asOf].join('|')
  const linkedNotes = monitor?.key === key ? monitor.notes : undefined
  const failed = monitor?.key === key && monitor.error
  const names = useMemo(() => new Map(members.map(member => [member.symbol, member])), [members])
  const latest = reviews[reviews.length - 1]

  useEffect(() => {
    if (waiting || atIntake) return
    let active = true
    let running = false
    async function load() {
      if (running) return
      running = true
      try {
        const notes = await insightApi.suggestions<MonitorNote[]>(stock.symbol, {
          market: 'CN', agent_name: 'intraday_monitor', observation_date: observationDate,
          before: asOf, include_expired: true, limit: 3,
        })
        if (active) setMonitor({ key, notes, error: false })
      } catch {
        if (active) setMonitor({ key, notes: [], error: true })
      } finally {
        running = false
      }
    }
    void load()
    const timer = window.setInterval(() => { if (!document.hidden) void load() }, 60000)
    return () => { active = false; window.clearInterval(timer) }
  }, [key, stock.symbol, observationDate, asOf, waiting, atIntake])

  function renderReview(review: Review) {
    return <article key={review.observed}>
      <small>{review.observed} 行情 · {reviewTime(review.visible)} 生成</small>
      <div className="cd-review-sections">{reviewSections(review.data.text).map(({ heading, body }, index) =>
        <div key={index}>{heading && <h4>{heading}</h4>}<p><NamedStocks text={body} stocks={names} openStock={openStock}/></p></div>
      )}</div>
    </article>
  }

  return <div className="cd-analysis">
    <section aria-label="同组研判">
      <div className="cd-heading"><h3>同组研判</h3><small>同一题材和板位的竞争结果</small></div>
      <p className="cd-analysis-time">行情截至 {evidenceTime || '暂无'} · AI 研判依据 {latest?.observed || '暂无'}</p>
      {latest ? <>
        {renderReview(latest)}
        {reviews.length > 1 && <details><summary>更早的 {reviews.length - 1} 次研判</summary>
          {reviews.slice(0, -1).reverse().map(renderReview)}
        </details>}
      </> : <p>{waiting ? `等待 ${observationDate} 观察日` : atIntake ? '入池日视图只显示当时已知证据。' : '所选时点暂无同组研判。'}</p>}
    </section>
    <section aria-label="个股盘中监测">
      <div className="cd-heading">
        <h3>个股盘中监测 <span className="cd-analysis-name">{stock.name}</span></h3>
        <button onClick={() => openStock(stock)}>查看个股详情</button>
      </div>
      <p className="cd-analysis-time">{observationDate} · 来自理财工作台的盘中监测记录</p>
      {waiting ? <p>观察日还未开始。</p> : atIntake ? <p>切到观察日证据可查看监测。</p> :
        failed ? <p role="alert">盘中监测读取失败。</p> :
        !linkedNotes ? <p role="status">正在读取监测记录…</p> :
        !linkedNotes.length ? <p>所选时点暂无监测记录。已启用盘中监测的股票会在有记录后显示。</p> :
        linkedNotes.map(note => <article key={note.id}>
          <small>{reviewTime(note.created_at)} · {note.action_label}</small>
          {note.signal && <p>{note.signal}</p>}
          {note.reason && note.reason !== note.signal && <p>{note.reason}</p>}
        </article>)}
    </section>
  </div>
}
