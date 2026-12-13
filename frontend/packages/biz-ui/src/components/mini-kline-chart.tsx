import { useRef } from 'react'

export type MiniKlineBar = {
  date: string
  open: number | string
  high: number | string
  low: number | string
  close: number | string
  volume?: number | string
}

const W = 320
const H = 190
const PAD_R = 34
const PRICE_TOP = 8
const PRICE_BOTTOM = 116
const VOL_TOP = 128
const VOL_BOTTOM = 172

export default function MiniKlineChart({
  bars,
  hoverIndex = null,
  onHover,
  onClick,
}: {
  bars: MiniKlineBar[]
  hoverIndex?: number | null
  onHover?: (index: number | null) => void
  onClick?: () => void
}) {
  const svgRef = useRef<SVGSVGElement>(null)
  if (!bars.length) return null

  const highs = bars.map(bar => Number(bar.high) || 0)
  const lows = bars.map(bar => Number(bar.low) || 0)
  const hi = Math.max(...highs)
  const lo = Math.min(...lows)
  const span = Math.max(0.01, hi - lo)
  const plotW = W - PAD_R
  const bw = plotW / bars.length
  const cw = Math.max(1.2, bw * 0.58)
  const y = (value: number) => PRICE_TOP + ((hi - value) / span) * (PRICE_BOTTOM - PRICE_TOP)
  const maxVol = Math.max(1, ...bars.map(bar => Number(bar.volume) || 0))

  const ma = (days: number) => {
    const out: Array<{ x: number; y: number }> = []
    for (let i = days - 1; i < bars.length; i += 1) {
      let sum = 0
      for (let j = 0; j < days; j += 1) sum += Number(bars[i - j].close) || 0
      out.push({ x: i * bw + bw / 2, y: y(sum / days) })
    }
    return out
  }
  const ma5 = ma(5)
  const ma10 = ma(10)

  const pick = (clientX: number) => {
    const svg = svgRef.current
    if (!svg) return
    const rect = svg.getBoundingClientRect()
    if (rect.width <= 0) return
    const ratio = Math.min(1, Math.max(0, ((clientX - rect.left) / rect.width) * (W / plotW)))
    const index = Math.floor(ratio * bars.length)
    onHover?.(Math.max(0, Math.min(bars.length - 1, index)))
  }

  return (
    <svg
      ref={svgRef}
      viewBox={`0 0 ${W} ${H}`}
      className="w-full cursor-crosshair"
      role="img"
      aria-label="个股简易K线"
      onClick={onClick}
      onMouseMove={event => pick(event.clientX)}
      onMouseLeave={() => onHover?.(null)}
    >
      {[0, 1, 2, 3].map(index => {
        const gy = PRICE_TOP + ((PRICE_BOTTOM - PRICE_TOP) * index) / 3
        return (
          <g key={index}>
            <line x1="0" y1={gy} x2={W - PAD_R} y2={gy} stroke="currentColor" className="text-border" strokeWidth="0.5" opacity="0.7" />
            <text x={W - PAD_R + 4} y={gy + 3} fontSize="9" className="fill-muted-foreground">
              {(hi - (span * index) / 3).toFixed(2)}
            </text>
          </g>
        )
      })}

      {hoverIndex != null && (
        <rect x={hoverIndex * bw} y={2} width={bw} height={VOL_BOTTOM - 2} fill="rgba(59,130,246,0.10)" />
      )}

      {bars.map((bar, index) => {
        const x = index * bw + bw / 2
        const open = Number(bar.open) || 0
        const close = Number(bar.close) || 0
        const high = Number(bar.high) || 0
        const low = Number(bar.low) || 0
        const rise = close >= open
        const color = rise ? '#E53935' : '#43A047'
        const top = y(Math.max(open, close))
        const height = Math.max(1, Math.abs(y(open) - y(close)))
        const volume = Number(bar.volume) || 0
        const vh = Math.max(0.8, (volume / maxVol) * (VOL_BOTTOM - VOL_TOP))
        return (
          <g key={`${bar.date}-${index}`}>
            <line x1={x} y1={y(high)} x2={x} y2={y(low)} stroke={color} strokeWidth="1" />
            <rect x={x - cw / 2} y={top} width={cw} height={height} fill={color} />
            <rect x={x - cw / 2} y={VOL_BOTTOM - vh} width={cw} height={vh} fill={color} opacity="0.45" />
          </g>
        )
      })}

      <polyline points={ma5.map(point => `${point.x},${point.y}`).join(' ')} fill="none" stroke="#e8b339" strokeWidth="1" />
      <polyline points={ma10.map(point => `${point.x},${point.y}`).join(' ')} fill="none" stroke="#5b9bd5" strokeWidth="1" />
      <text x="4" y="10" fontSize="9" fill="#e8b339">MA5</text>
      <text x="30" y="10" fontSize="9" fill="#5b9bd5">MA10</text>
      <text x="4" y={VOL_TOP - 3} fontSize="7" className="fill-muted-foreground" opacity="0.75">量</text>

      {hoverIndex != null && (
        <line
          x1={hoverIndex * bw + bw / 2}
          y1={4}
          x2={hoverIndex * bw + bw / 2}
          y2={VOL_BOTTOM}
          stroke="rgba(148,163,184,0.65)"
          strokeWidth="0.8"
          strokeDasharray="2 2"
        />
      )}
    </svg>
  )
}
