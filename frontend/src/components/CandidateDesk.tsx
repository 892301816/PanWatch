import { useEffect, useMemo, useRef, useState } from 'react'
import { fetchAPI, type CandidateItem, type CandidateLeaderTag, type CandidatesResponse } from '@panwatch/api'
import { Dialog, DialogContent, DialogTitle, DialogDescription } from '@panwatch/base-ui/components/ui/dialog'
import { CandleSpark, type SparkBar } from './CandleSpark'
import IntradayMini from './IntradayMini'
import CandidateCustomStocks from './CandidateCustomStocks'
import CandidateAnalysis from './CandidateAnalysis'
import LeaderTags from './LeaderTags'
import {
  buildCandidateRows,
  candidateModes as modes,
  groupCandidateEntries,
  type CandidateMode,
} from './candidateRows'
import './candidate-desk.css'

type Mode = CandidateMode
const labels = { yijiner: '一进二', erjinsan: '二进三', weak_to_strong: '弱转强', weak_pullback: '回调弱转强' }
type Quote = {pct: number; price: number; at_limit: boolean; time?:string; open?:number; high?:number; low?:number; amount?:number; volume?:number; seal_events?:{at:string;event:string}[]; events: {at:string;event:string}[]}
type Evidence = {status:string;cycle:string;quotes:Record<string,Quote>;reconstructed?:boolean;covered?:number;theme_count?:number;follow:Record<string,{before:number;after:number;at:string;market_after?:number}|null>}
type Entry<T> = {observed:string;visible:string;data:T}
type Metrics = {
  open?: number | null; high?: number | null; low?: number | null; close?: number | null
  amount?: number | null; turnover?: number | null; turnover_estimated?: boolean; level?: number | null
  first_seal?: string | null; last_seal?: string | null; breaks?: number | null
  seal_fund?: number | null
}
type History = {
  rounds: Entry<Evidence>[]; reviews: Entry<{text:string}>[]; minutes: number
  baseline?: Record<string, Metrics>; closing?: Record<string, Metrics>
}
const pct = (n?:number|null) => n == null ? '—' : (n>0?'+':'') + n.toFixed(2)+'%'
const money = (n?: number | null) => n == null ? '—' : n >= 1e8 ? (n / 1e8).toFixed(2) + ' 亿' : (n / 1e4).toFixed(1) + ' 万'
const rate = (n?: number | null) => n == null ? '—' : n.toFixed(2) + '%'
const turnover = (m?: Metrics) => (m?.turnover_estimated ? '约 ' : '') + rate(m?.turnover)
const price = (n?: number | null) => n == null ? '—' : n.toFixed(2)
const color = (n?: number | null) => n == null || n === 0 ? '' : n > 0 ? 'text-stock-up' : 'text-stock-down'
const clockText = (time?: string | null) => {
  const clock = (time || '').replace(/:/g, '')
  return /^\d{4}(\d{2})?$/.test(clock) ? clock.match(/.{2}/g)!.join(':') : time || '—'
}
const errorText = (e:unknown) => e instanceof Error ? e.message : '请求失败'
export type CandidateTarget = { day: string; symbol: string; groupKey?: string }

type Props = {data:CandidatesResponse; onDay:(day:string)=>void; openChart:(s:string,date:string)=>void;
 openStock:(s:{symbol:string;name:string}, initialMiniMode?: 'kline' | 'intraday')=>void; watched:Set<string>; busy:string|null; target?:CandidateTarget; toggle:(r:CandidateItem,m:Mode,groupKey:string)=>void}

export default function CandidateDesk({data,onDay,openChart,openStock,watched,busy,target,toggle}:Props) {
  const [mode, setMode] = useState<'全部' | Mode>('全部')
  const [theme, setTheme] = useState('')
  const [query, setQuery] = useState('')
  const [selected, select] = useState('')
  const [node,setNode]=useState('全部节点')
  const [groupKey, setGroup] = useState(() => sessionStorage.getItem('pw:candidate:group') || '')
  const [slot,setSlot]=useState('latest'),[mobile,setMobile]=useState(false)
  const [history,setHistory]=useState<History|null>(null),[err,setErr]=useState(''),[saving,setSaving]=useState(false)
  const [retry, setRetry] = useState(0)
  const [detailTab,setDetailTab]=useState<'evidence'|'ai'>('evidence')
  const [showAll,setShowAll]=useState(false)
  const requestId=useRef(0)
  const candidateGroups = useMemo(() => groupCandidateEntries(data), [data])
  const search = query.trim().toLocaleLowerCase()
  const themes = useMemo(() => {
    const counts = new Map<string, Set<string>>()
    for (const group of data.groups) {
      const topic = group.theme_code || 'unknown'
      const symbols = counts.get(topic) || new Set<string>()
      group.candidates.forEach(symbol => symbols.add(symbol))
      counts.set(topic, symbols)
    }
    return [...counts].map(([code, symbols]) => ({
      code, count: symbols.size,
      name: code === 'unknown' ? '题材待确认' : data.groups.find(g => g.theme_code === code)?.theme || code,
    })).sort((a,b) => b.count - a.count || a.name.localeCompare(b.name, 'zh-CN'))
  }, [data])
  const activeTheme = themes.some(t => t.code === theme) ? theme : ''
  const matchingGroups = data.groups.filter(g => (!activeTheme || (g.theme_code || 'unknown') === activeTheme) &&
    (node === '全部节点' || (node === '首次分歧' ? g.cycle === node : g.members.length >= 2)))
  const groupsBySymbol = new Map<string, CandidatesResponse['groups'][number][]>()
  for (const candidateGroup of matchingGroups) {
    for (const symbol of candidateGroup.candidates) {
      const groups = groupsBySymbol.get(symbol)
      if (groups) groups.push(candidateGroup)
      else groupsBySymbol.set(symbol, [candidateGroup])
    }
  }
  const groupFor = (symbol: string, wantedMode?: Mode) => {
    const groups = groupsBySymbol.get(symbol) || []
    const saved = groups.find(candidateGroup => candidateGroup.key === groupKey)
    if (wantedMode) {
      const modeGroup = groups.find(candidateGroup => candidateGroup.mode === wantedMode)
      if (modeGroup) return saved?.mode === modeGroup.mode ? saved : modeGroup
    }
    return saved || groups[0]
  }
  const rows = buildCandidateRows(candidateGroups, mode, search)
    .filter(row => groupsBySymbol.has(row.r.symbol))
  const item = rows.find(({r}) => r.symbol === selected) || rows[0]
  const sym = item?.r.symbol
  const group = sym ? groupFor(sym, item?.m) : undefined
  const key = group?.key
  const [capturing, setCapturing] = useState(false)
  const [baseAuctionOpen, setBaseAuctionOpen] = useState<Record<string, { open: number | null; pct: number | null }>>({})
  useEffect(() => {
    const symbols = (group?.members || []).map(member => member.symbol).slice(0, 24)
    if (!symbols.length) {
      setBaseAuctionOpen({})
      return
    }
    let alive = true
    fetchAPI<{ items: Record<string, Array<{ trade_date: string; open_price?: number | null; pct?: number | null }>> }>(
      '/screener/auction/history?' + new URLSearchParams({ symbols: symbols.join(','), days: '2', date: data.trade_date }),
    )
      .then(res => {
        if (!alive) return
        const next: Record<string, { open: number | null; pct: number | null }> = {}
        for (const [symbol, rows] of Object.entries(res.items || {})) {
          const row = (rows || []).find(item => item.trade_date === data.trade_date)
          next[symbol] = { open: row?.open_price ?? null, pct: row?.pct ?? null }
        }
        setBaseAuctionOpen(next)
      })
      .catch(() => { if (alive) setBaseAuctionOpen({}) })
    return () => { alive = false }
  }, [key, data.trade_date])

  const backfillAuction = async () => {
    setCapturing(true)
    try {
      await fetchAPI('/screener/auction/backfill?date=' + encodeURIComponent(data.trade_date), { method: 'POST' })
      onDay(data.trade_date)
    } finally {
      setCapturing(false)
    }
  }
  const panelRef = useRef<HTMLElement>(null)
  useEffect(() => {
    if (key) sessionStorage.setItem('pw:candidate:group', key)
    panelRef.current?.scrollTo({top:0})
  }, [key, sym])
  useEffect(() => {
    if (target?.day !== data.trade_date) return
    const savedGroup = data.groups.find(g => g.key === target.groupKey && g.candidates.includes(target.symbol)) ||
      data.groups.find(g => g.candidates.includes(target.symbol))
    if (!savedGroup) return
    setMode(savedGroup.mode && modes.includes(savedGroup.mode) ? savedGroup.mode : '全部')
    setTheme(savedGroup.theme_code || 'unknown')
    setQuery('')
    setNode('全部节点')
    setGroup(savedGroup.key)
    select(target.symbol)
    setSlot('latest')
    setDetailTab('evidence')
    if (window.matchMedia('(max-width: 700px)').matches) setMobile(true)
  }, [target, data.trade_date])
  useEffect(()=>{
    let alive=true, loading=false
    const id=++requestId.current
    setHistory(null);setErr('');setSlot('latest');setSaving(false)
    if(!key)return
    async function load(){
      if(loading)return
      loading=true
      try {
        const h=await fetchAPI<History>('/screener/desk/history?'+new URLSearchParams({day:data.trade_date,key:key!}))
        if(alive&&id===requestId.current){setHistory(h);setErr('')}
      } catch(e){if(alive)setErr(errorText(e))}
      finally{loading=false}
    }
    void load()
    const timer=window.setInterval(()=>{if(!document.hidden)void load()},60000)
    return ()=>{alive=false;clearInterval(timer)}
  },[data.trade_date,key,retry])
  async function cadence(minutes:number){
    if(!key)return
    const id=requestId.current
    setSaving(true)
    try{await fetchAPI('/screener/desk/cadence',{method:'PUT',body:JSON.stringify({key,minutes})})
      if(id===requestId.current)setHistory(h=>h?{...h,minutes}:h)
    }catch(e){if(id===requestId.current)setErr(errorText(e))}
    finally{if(id===requestId.current)setSaving(false)}
  }
  const rounds = history?.rounds || []
  const round = slot === 'latest' ? rounds[rounds.length - 1] : rounds.find(r => r.observed === slot)
  const auctionVisible = slot !== 'base' && !!group && Object.keys(group.auctions || {}).length > 0
  const quotes = round?.data.quotes || {}
  const quote = sym ? quotes[sym] : undefined
  const auction = sym && auctionVisible ? group?.auctions?.[sym] : undefined
  const beforeObservation = data.observation_date > new Date().toLocaleDateString('sv-SE',{ timeZone:'Asia/Shanghai' })
  const showObservation = !beforeObservation && slot !== 'base'
  const isClose = round?.observed === '15:00'
  const selectedMetrics = sym ? history?.baseline?.[sym] : undefined
  const selectedClosing = isClose && sym ? history?.closing?.[sym] : undefined
  const visibleReviews = (history?.reviews || []).filter(a => slot === 'latest' || round && a.observed <= round.observed)
  const promoted = Object.values(quotes).filter(q => q.at_limit).length
  const observed = Object.keys(quotes).length
  const members = [...(group?.members || [])].sort((a,b) =>
    Number(b.symbol === sym) - Number(a.symbol === sym) ||
    Number(!!quotes[b.symbol]?.at_limit) - Number(!!quotes[a.symbol]?.at_limit) ||
    (quotes[b.symbol]?.pct ?? -Infinity) - (quotes[a.symbol]?.pct ?? -Infinity))
  const isWeak = item?.m === 'weak_to_strong'
  const isPullback = item?.m === 'weak_pullback'
  const block = group?.theme_code ? group.theme : '题材待核对'
  const position = isWeak ? `断板前 ${group?.level ?? '—'} 连板` : isPullback ? `回调前 ${group?.level ?? '—'} 连板` : `${group?.level ?? '—'} 连板`
  const selectedResult = !quote ? auction?.pct != null ? '已取到竞价' : '待行情' :
    isWeak ? quote.at_limit ? isClose ? '收盘涨停' : '触及涨停价' : '观察断板后承接' :
    isPullback ? quote.at_limit ? isClose ? '收盘涨停' : '触及涨停价' : '观察转强' :
    isClose ? quote.at_limit ? `晋级 ${(group?.level ?? 0) + 1} 板` : '断板，未晋级' :
    quote.at_limit ? '触及涨停价' : '暂未封板'
  const groupResult = !round ? auctionVisible ? '集合竞价观察' : '等待观察日行情' :
    isWeak ? '断板股承接观察' : isPullback ? '回调弱转强观察' : !isClose ? '盘中竞争，收盘确认晋级' :
    members.length < 2 ? '组内只有 1 只' :
    observed < members.length ? '部分成员缺收盘数据' :
    promoted > 1 ? `${promoted} 只同时晋级` : promoted === 1 ? '本组仅 1 只晋级' : '全组未晋级'
  const events = [...(quote?.events || []), ...(quote?.seal_events || [])]
  const eventKeys = new Set(events.map(event => `${clockText(event.at)}|${event.event}`))
  if (isClose && selectedClosing) {
    for (const [time, event] of [[selectedClosing.first_seal, '首封'], [selectedClosing.breaks ? selectedClosing.last_seal : null, '回封']]) {
      if (time && event && !eventKeys.has(`${clockText(time)}|${event}`)) events.push({at:time,event})
    }
  }
  events.sort((a,b)=>clockText(a.at).localeCompare(clockText(b.at)))
  const comparableRows = showAll ? members : members.slice(0, 8)
  const [peers, setPeers] = useState<{ symbol: string; name: string; change_pct: number; amount?: number | null; observe_pct?: number | null; observe_amount?: number | null; leader_tags?: CandidateLeaderTag[] }[] | null>(null)
  const peersLoaded = useRef(false)

  const [sparks, setSparks] = useState<Record<string, SparkBar[]>>({})
  const [sparkTried, setSparkTried] = useState<Record<string, true>>({})
  const sparkLoading = useRef<Record<string, true>>({})
  const sparkSymbols = useMemo(() => {
    const list = [
      ...(group?.members || []).map(member => member.symbol),
      ...((peers || []).map(peer => peer.symbol)),
    ]
    return Array.from(new Set(list)).slice(0, 40)
  }, [group?.key, peers])

  useEffect(() => {
    const need = sparkSymbols.filter(symbol => !sparkTried[symbol] && !sparkLoading.current[symbol])
    if (!need.length) return
    need.forEach(symbol => { sparkLoading.current[symbol] = true })
    fetchAPI<{ data: Record<string, SparkBar[]> }>(
      `/dataset/spark-ohlc?symbols=${need.join(',')}&days=20&fallback=false&include_live=true`,
    )
      .then(res => setSparks(prev => ({ ...prev, ...(res.data || {}) })))
      .catch(() => {})
      .finally(() => {
        need.forEach(symbol => { delete sparkLoading.current[symbol] })
        setSparkTried(prev => {
          const next: Record<string, true> = { ...prev }
          need.forEach(symbol => { next[symbol] = true })
          return next
        })
      })
  }, [sparkSymbols.join(','), sparkTried])

  async function loadPeers() {
    if (peersLoaded.current || !group?.theme_code) return
    peersLoaded.current = true
    try {
      const result = await fetchAPI<{ items: { symbol: string; name: string; change_pct: number; amount?: number | null; observe_pct?: number | null; observe_amount?: number | null; leader_tags?: CandidateLeaderTag[] }[] }>(
        `/screener/desk/strong-peers?date=${data.trade_date}&theme=${encodeURIComponent(group.theme_code)}&exclude=${members.map(m => m.symbol).join(',')}&observe=${data.observation_date}&limit=8`
      )
      setPeers(result.items || [])
    } catch {
      setPeers([])
    }
  }

  function pick(symbol:string) {
    select(symbol)
    setSlot('latest')
    setDetailTab('evidence')
    setShowAll(false)
    if (window.matchMedia('(max-width: 700px)').matches) setMobile(true)
  }

  const detail = item && group ? <div className="cd-detail">
    <header className="cd-heading">
      <div>
        <small>当前选中</small>
        <h2>{item.r.name} <small>{sym}</small></h2>
        <LeaderTags tags={item.r.leader_tags} className="cd-detail-tags" />
      </div>
      <div className="cd-actions">
        <button className="cd-accent" onClick={() => openStock(item.r)}>个股详情</button>
        <button disabled={busy !== null} aria-pressed={watched.has(sym!)} title={watched.has(sym!) ? "归档本次跟踪" : undefined} onClick={() => toggle(item.r,item.m,group.key)}>{watched.has(sym!) ? '✓ 已跟踪' : '＋ 跟踪本次候选'}</button>
      </div>
    </header>
    <section className="cd-basis" aria-label="分组依据">
      <h3>分组依据 <strong>{block} <span>×</span> {position}</strong></h3>
      <p>{!group.theme_code ? "暂缺题材归属，本组仅展示该候选的记录。" : isWeak
        ? `${data.trade_date} 的弱转强观察票按题材和断板前板位分组，共 ${members.length} 只。`
        : isPullback
          ? `${data.trade_date} 收盘时，同属「${block}」、同为回调前 ${group.level} 连板的回调弱转强候选，共 ${members.length} 只。`
          : `${data.trade_date} 收盘时，同属「${block}」、同为 ${group.level} 连板的涨停股，共 ${members.length} 只。含未达到候选评分门槛的对手。`}</p>
      {isPullback && item.r.pullback && <p className="cd-source-note">
        涨停日 {item.r.pullback.zt_date}（{item.r.pullback.board_label}）· 回调 {item.r.pullback.days} 天 {pct(item.r.pullback.pct)} · 缩量比 {item.r.pullback.vol_ratio} · 支撑 {price(item.r.pullback.support_price)}（涨停日低点 {price(item.r.pullback.zt_low)} / MA10 {price(item.r.pullback.ma10)}）
        {item.r.pullback.actionable ? ' · 今日可买（评分前 2）' : ''}
      </p>}
      <small>题材归属日 {data.concept_date || '未知'} · 入池日题材阶段 {group.cycle || '未知'}</small>
      <details className="cd-score">
        <summary>入池评分依据 <strong>{item.r.score == null ? '弱转强观察' : `${item.r.score} 分`}</strong></summary>
        {item.r.factors?.length ? <dl>{item.r.factors.map((factor, index) => <div key={factor.key + index}>
          <dt>{factor.label}</dt>
          <dd>{factor.missing ? '未知' : factor.points > 0 ? `+${factor.points}` : factor.points}</dd>
          <dd>{factor.detail}</dd>
        </div>)}</dl> : <p>{isWeak ? '弱转强按断板日涨跌幅筛选。' : isPullback ? '按涨停基因 / 回调质量 / 止跌蓄势 / 题材 / 市场环境评分。' : '该候选暂无分项评分记录。'}</p>}
      </details>
    </section>
    <div className="cd-controls">
      <label>观察时点<select aria-label="观察时点" value={slot} onChange={e=>setSlot(e.target.value)}>
        <option value="latest">最新证据</option><option value="base">入池日收盘</option>
        {Object.keys(group.auctions || {}).length > 0 && <option value="auction">集合竞价</option>}
        {rounds.map(r => <option key={r.observed} value={r.observed}>{r.observed}{r.data.reconstructed ? ' · 收盘日 K 补算' : ''}</option>)}
      </select></label>
      <div className="cd-actions">
        <button onClick={() => openChart(item.r.symbol, round || auctionVisible ? data.observation_date : data.trade_date)}>看当日 K 线 ↗</button>
        <a className="cd-backtest-link" target="_blank" rel="noopener" href={'/opportunities?' + new URLSearchParams({
          view: 'backtest', list: '1', symbol: item.r.symbol, candidate_date: data.trade_date,
        })}>策略回测 ↗</a>
      </div>
    </div>
    <div className="cd-tabs">{(['evidence','ai'] as const).map(v => <button key={v} aria-pressed={detailTab === v} onClick={() => setDetailTab(v)}>{v === 'ai' ? 'AI 研判' : '竞争证据'}</button>)}</div>
    {err && <p role="alert">{err} <button onClick={() => setRetry(n=>n+1)}>重试</button></p>}
    {detailTab === 'evidence' ? <>
      <section className="cd-summary" aria-label="当前个股和分组结果">
        <div><small>{!showObservation ? '入池日表现' : `${data.observation_date} 个股结果`}</small>
          <h3>{!showObservation ? `${position} · ${labels[item.m]}` : selectedResult} {showObservation && <span className={color(quote?.pct ?? auction?.pct)}>{pct(quote?.pct ?? auction?.pct)}</span>}</h3>
          <p>{quote ? `${isClose ? "收盘" : "现价"} ${price(quote.price)} · 开盘 ${price(selectedClosing?.open ?? quote.open ?? auction?.open_price)} · 成交额 ${money(selectedClosing?.amount ?? quote.amount)} · 换手 ${turnover(selectedClosing)}` : `入池日首封 ${clockText(selectedMetrics?.first_seal ?? item.r.first_seal_time)} · 换手 ${rate(selectedMetrics?.turnover ?? item.r.turnover_rate)}`}</p>
        </div>
        <div><small>整组结果</small><h3>{beforeObservation ? `等待 ${data.observation_date.slice(5)} 观察` : groupResult}</h3><p>{round ? `${observed}/${members.length} 只行情已核对 · ${promoted} 只${isClose && !isWeak && !isPullback ? '晋级' : '在涨停价'}` : beforeObservation ? `${members.length} 只 · 收盘名单已确定` : `${members.length} 只 · ${Object.keys(group.auctions || {}).length} 只有竞价记录`}</p></div>
        {selectedClosing?.turnover_estimated && <p className="cd-source-note">换手率标「约」时，以当日成交量和流通股数估算。</p>}
        {round?.data.reconstructed && <p className="cd-source-note">收盘日 K 补算 · 用当日收盘价补出是否涨停。竞价和盘中开板、回封过程仅在有独立记录时显示。</p>}
      </section>
      <section className="cd-timeline">
        <h3>证据时间线 <small>{item.r.name}</small></h3>
        <ol>
          <li><time>{data.trade_date.slice(5)} 收盘</time><div>{labels[item.m]}入池{item.r.score != null ? ` · ${item.r.score} 分` : ''}<small>首封 {clockText(selectedMetrics?.first_seal ?? item.r.first_seal_time)} · 换手 {rate(selectedMetrics?.turnover ?? item.r.turnover_rate)}</small></div></li>
          {showObservation && <li><time>{data.observation_date.slice(5)} 竞价</time><div>{auction ? `竞价 ${pct(auction.pct)} · 成交额 ${money(auction.amount)}` : '未取得该股竞价快照'}</div></li>}
          {showObservation && slot !== 'auction' && <li><time>盘中</time><div>{events.length ? <ul>{events.slice(0,4).map((event,i) => <li key={i}>{clockText(event.at)}　{event.event}</li>)}</ul> : quote && !round?.data.reconstructed ? '当前记录内未见触板状态变化' : '暂无盘中事件记录'}
          {events.length > 4 && <details><summary>展开其余 {events.length-4} 条事件</summary><ul>{events.slice(4).map((event,i) => <li key={i}>{clockText(event.at)}　{event.event}</li>)}</ul></details>}</div></li>}
          {showObservation && slot !== 'auction' && <li><time>{isClose ? '15:00 收盘' : round?.observed || '收盘核对'}</time><div>{quote ? selectedResult : isClose ? '缺该股收盘行情' : '待采集观察日行情'}{quote ? ` · ${pct(quote.pct)}` : ''}</div></li>}
        </ol>
        {sym && round?.data.follow?.[sym] && <p>同题材触板家数 · 前十分钟 {round.data.follow[sym]!.before} / 后十分钟 {round.data.follow[sym]!.after}（不含所选股）。</p>}
      </section>
      <p className="cd-source-note">分时图盘前回退上一交易日，交易时段每 30 秒自动刷新；点击任一分时图可在个股概览中查看完整分时。</p>
      <details className="cd-comparison" open>
        <summary className="cd-heading"><h3>{isPullback ? '同题材同板位回调股对照' : '涨停板同身位对照'} <small>{isPullback ? '同题材、同回调前板位的回调弱转强候选' : '仅含当日涨停/断板的同题材同板位票'}</small></h3><small>{members.length} 只 · 所选票置顶</small></summary>
        <div className="cd-auction-actions">
          <button className="cd-expand" disabled={capturing} onClick={() => void backfillAuction()}>
            {capturing ? '补抓中…' : '补抓当日竞价'}
          </button>
          <span>盘后可用（东财分时 / 腾讯逐笔），补抓后刷新即可看到柱子</span>
        </div>
        <table className="cd-table"><thead><tr><th scope="col">股票</th><th scope="col">分时图</th>{showObservation ? <th scope="col">成交 / 换手</th> : <th scope="col">入池日成交额</th>}<th scope="col">近20日K线</th></tr></thead>
          <tbody>{comparableRows.map(m => {
            const q = quotes[m.symbol]
            const a = auctionVisible ? group.auctions?.[m.symbol] : undefined
            const base = history?.baseline?.[m.symbol]
            const close = isClose ? history?.closing?.[m.symbol] : undefined
            const chartDate = showObservation ? data.observation_date : data.trade_date
            const sealTime = showObservation
              ? (close?.first_seal
                || (q?.seal_events || []).find(event => /封|板/.test(event.event))?.at
                || (q?.events || []).find(event => /封|板/.test(event.event))?.at)
              : base?.first_seal
            const auctionPrice = showObservation ? (a?.open_price ?? null) : (baseAuctionOpen[m.symbol]?.open ?? null)
            const auctionPct = showObservation ? (a?.pct ?? null) : (baseAuctionOpen[m.symbol]?.pct ?? null)
            const shownPct = showObservation ? (q?.pct ?? a?.pct ?? null) : (a?.pct ?? null)
            return <tr key={m.symbol} className={m.symbol === sym ? 'cd-current' : ''}>
              <th scope="row">
                <span className="cd-compare-name">
                  <button className="cd-stock-link" aria-label={`查看 ${m.name} 个股详情`} onClick={() => openStock(m)}>{m.name}</button>
                  {shownPct != null && <span className={`tabular-nums ${color(shownPct)}`}>{pct(shownPct)}</span>}
                </span>
                <small>{m.symbol}{m.symbol === sym ? ' · 所选票' : ''}</small>
                <LeaderTags tags={m.leader_tags} />
              </th>
              <td data-label="分时图"><IntradayMini symbol={m.symbol} date={chartDate} auctionPrice={auctionPrice} auctionPct={auctionPct} sealTime={sealTime} pct={shownPct} showPattern onOpen={() => openStock({ symbol: m.symbol, name: m.name }, 'intraday')} /></td>
              {showObservation ? <td data-label="成交 / 换手"><span>{money(close?.amount ?? q?.amount)}</span><small>换手 {turnover(close)}</small></td> : <td data-label="入池日成交额">{money(base?.amount)}</td>}
              <td data-label="近20日K线"><div className="cd-kline"><CandleSpark bars={sparks[m.symbol]} pending={!sparkTried[m.symbol]} /></div></td>
            </tr>
          })}</tbody></table>
        {members.length > 8 && <button className="cd-expand" onClick={() => setShowAll(!showAll)}>{showAll ? '收起其余对手' : `查看全部 ${members.length} 只对手`}</button>}
      </details>

      <details className="cd-comparison" open onToggle={event => { if ((event.target as HTMLDetailsElement).open) void loadPeers() }}>
        <summary className="cd-heading"><h3>同题材较强（非涨停）对照 <small>同题材、今日上涨、未被涨停的参考票</small></h3><small>{peers === null ? '展开后加载' : `${peers.length} 只`}</small></summary>
        <p className="cd-source-note">这些票今天没涨停，不属于上面的涨停板同身位；列在这里是为了看清题材里谁在走强、龙头是不是在绕异动。</p>
        {peers === null && <p>正在加载…</p>}
        {peers !== null && peers.length === 0 && <p>该题材今日没有可比的上涨票。</p>}
        {peers !== null && peers.length > 0 && (
          <table className="cd-table"><thead><tr><th scope="col">股票</th><th scope="col">分时图</th><th scope="col">成交额</th><th scope="col">近20日K线</th></tr></thead>
            <tbody>{peers.map(peer => {
              const peerAuction = showObservation ? group.auctions?.[peer.symbol] : undefined
              const peerPct = showObservation ? (peer.observe_pct ?? null) : null
              return <tr key={peer.symbol}>
                <th scope="row">
                  <span className="cd-compare-name">
                    <button className="cd-stock-link" onClick={() => openStock({ symbol: peer.symbol, name: peer.name } as CandidateItem)}>{peer.name}</button>
                    {peerPct != null && <span className={`tabular-nums ${color(peerPct)}`}>{pct(peerPct)}</span>}
                  </span>
                  <small>{peer.symbol}</small>
                  <LeaderTags tags={peer.leader_tags} />
                </th>
                <td data-label="分时图">
                  <IntradayMini
                    symbol={peer.symbol}
                    date={showObservation ? data.observation_date : data.trade_date}
                    auctionPrice={peerAuction?.open_price ?? null}
                    auctionPct={peerAuction?.pct ?? null}
                    pct={peerPct}
                    showPattern
                    onOpen={() => openStock({ symbol: peer.symbol, name: peer.name }, 'intraday')}
                  />
                </td>
                <td data-label="成交额">{money(showObservation ? (peer.observe_amount ?? undefined) : (peer.amount ?? undefined))}</td>
                <td data-label="近20日K线"><div className="cd-kline"><CandleSpark bars={sparks[peer.symbol]} pending={!sparkTried[peer.symbol]} /></div></td>
              </tr>
            })}</tbody></table>
        )}
      </details>
      <CandidateCustomStocks openStock={openStock} />
    </>:<>
      <div className="cd-controls"><span>同组研判频率</span><label>本组 AI<select aria-label="本组AI频率" disabled={!history||saving} value={history?.minutes??30} onChange={e=>void cadence(+e.target.value)}><option value={30}>每 30 分钟</option><option value={10}>每 10 分钟</option><option value={0}>关闭</option></select></label></div>
      <CandidateAnalysis
        stock={item.r}
        members={group.members}
        reviews={visibleReviews}
        observationDate={data.observation_date}
        evidenceTime={round ? round.observed : auctionVisible ? '09:25' : undefined}
        asOf={slot === 'auction' ? `${data.observation_date}T09:29:59+08:00`
          : slot !== 'latest' && round ? `${data.observation_date}T${round.observed}:59+08:00` : undefined}
        waiting={beforeObservation}
        atIntake={slot === 'base'}
        openStock={openStock}
      />
    </>}
  </div>:<p className="cd-empty">当前筛选下没有候选。</p>
  return <section className="candidate-desk">
    <header className="cd-heading"><div><h2>接力候选池</h2><p>选一只收盘候选，对比它与同题材、同板位个股在下一交易日的表现。</p>
      <small className="cd-leader-tags-note">{data.leader_tags_date
        ? `龙头标签：${data.leader_tags_date} 题材版图口径（连板 / 5日领涨 / 24h热榜人气）`
        : '龙头标签仅在候选日与题材版图同一交易日时展示'}</small></div>
    <label>候选日期<select aria-label="候选日期" value={data.trade_date} onChange={e=>onDay(e.target.value)}>{data.dates.map(d=><option key={d}>{d}</option>)}</select></label></header>
    <div className="cd-dates"><span><small>入池日 · 收盘筛选</small><strong>{data.trade_date}</strong></span>
      <span><small>观察日 · 竞价和晋级</small><strong>{data.observation_date}</strong></span>
      <span><small>竞价覆盖</small><strong>{data.auction_count ? `${data.auction_count} 只有快照` : '暂无快照'}</strong></span></div>
    <div className="cd-layout">
      <section className="cd-list" aria-label="题材与候选">
        <header className="cd-list-head">
          <div className="cd-heading"><h3>候选股票 <small>{rows.length} 只</small></h3><small>观察日涨跌</small></div>
          <input className="cd-search" type="search" aria-label="搜索候选股票" placeholder="搜名称或代码" value={query} onChange={e => setQuery(e.target.value)} />
          <div className="cd-filters">
            <label>题材<select aria-label="题材筛选" value={activeTheme} onChange={e => {setTheme(e.target.value);setShowAll(false)}}>
              <option value="">全部题材</option>{themes.map(t=><option key={t.code} value={t.code}>{t.name} · {t.count} 只</option>)}
            </select></label>
            <label>模式<select aria-label="候选模式" value={mode} onChange={e=>setMode(e.target.value as '全部' | Mode)}><option>全部</option>{modes.map(m=><option key={m} value={m}>{labels[m]}</option>)}</select></label>
            <label>节点<select aria-label="研究节点" value={node} onChange={e=>setNode(e.target.value)}>{['全部节点','首次分歧','同身位竞争'].map(n=><option key={n}>{n}</option>)}</select></label>
          </div>
        </header>
        <div className="cd-stock-list">
          {rows.map(({r,m,modes: applicableModes}) => {
            const change = data.observation_changes?.[r.symbol]
            const membership = groupFor(r.symbol, m)
            const blockName = membership?.theme_code ? membership.theme : (r.concept || '板块待确认')
            const changeTime = change?.source === 'close' ? '收盘' : change?.time || (beforeObservation ? '待观察' : '暂无行情')
            return <button className="cd-row" key={r.symbol} aria-pressed={sym === r.symbol} onClick={() => pick(r.symbol)}>
              <span className="cd-row-stock">
                <strong>{r.name}</strong>
                <small>{r.symbol} · {applicableModes.map(itemMode => labels[itemMode]).join(' / ')}{m === 'weak_pullback' && r.pullback?.actionable ? ' · 可买' : ''}{watched.has(r.symbol) ? ' · 已跟踪' : ''}</small>
                <LeaderTags tags={r.leader_tags} />
                <span className="cd-row-theme" title={blockName}>{blockName}</span>
              </span>
              <span className="cd-row-kpis">
                <strong className={change && change.pct > 0 ? 'text-rose-500' : change && change.pct < 0 ? 'text-emerald-500' : 'text-muted-foreground'}>{pct(change?.pct)}</strong>
                <small>{changeTime}</small>
                <small>{r.score != null ? `${r.score} 分` : '断板观察'}</small>
              </span>
            </button>
          })}
          {!rows.length && <p className="cd-empty">没有符合条件的候选。</p>}
        </div>
      </section>
      <section className="cd-aside" ref={panelRef} aria-label="同组对照">{!mobile && detail}</section>
    </div>
    <Dialog open={mobile} onOpenChange={open => {setMobile(open);if (!open) setDetailTab('evidence')}}><DialogContent className="candidate-desk cd-mobile"><DialogTitle>候选详情</DialogTitle><DialogDescription>{data.observation_date} · 当时可见证据</DialogDescription>{detail}</DialogContent></Dialog>
  </section>
}
