import { useEffect, useRef, useState } from 'react'
import { Loader2, Search } from 'lucide-react'
import { fetchAPI } from '@panwatch/api'

export interface StockOption {
  symbol: string
  name: string
}

interface Props {
  onSelect: (item: StockOption) => void
}

/** 个股直达：支持代码前缀与名称片段，选中后打开个股详情。 */
export default function StockQuickSearch({ onSelect }: Props) {
  const [query, setQuery] = useState('')
  const [options, setOptions] = useState<StockOption[]>([])
  const [open, setOpen] = useState(false)
  const [busy, setBusy] = useState(false)
  const [active, setActive] = useState(0)
  const blurTimer = useRef<number | null>(null)

  useEffect(() => {
    const keyword = query.trim()
    if (!keyword) {
      setOptions([])
      setBusy(false)
      return
    }
    let cancelled = false
    setBusy(true)
    const timer = window.setTimeout(() => {
      fetchAPI<{ items: StockOption[] }>(
        `/screener/stock-search?q=${encodeURIComponent(keyword)}&limit=8`
      )
        .then(result => {
          if (cancelled) return
          setOptions(result.items || [])
          setActive(0)
          setOpen(true)
        })
        .catch(() => {
          if (!cancelled) setOptions([])
        })
        .finally(() => {
          if (!cancelled) setBusy(false)
        })
    }, 220)
    return () => {
      cancelled = true
      window.clearTimeout(timer)
    }
  }, [query])

  const choose = (item: StockOption) => {
    onSelect(item)
    setQuery('')
    setOptions([])
    setOpen(false)
  }

  return (
    <span className="relative inline-flex items-center">
      <span className="flex w-52 items-center gap-1 rounded-md border border-border bg-background px-2 py-1">
        {busy ? <Loader2 size={12} className="animate-spin text-muted-foreground" /> : <Search size={12} className="text-muted-foreground" />}
        <input
          value={query}
          aria-label="个股搜索"
          placeholder="个股直达：代码或名称"
          className="w-full bg-transparent text-[11.5px] text-foreground outline-none placeholder:text-muted-foreground"
          onChange={event => setQuery(event.target.value)}
          onFocus={() => { if (options.length) setOpen(true) }}
          onBlur={() => {
            blurTimer.current = window.setTimeout(() => setOpen(false), 120)
          }}
          onKeyDown={event => {
            if (event.key === 'ArrowDown') {
              event.preventDefault()
              setActive(index => Math.min(options.length - 1, index + 1))
            } else if (event.key === 'ArrowUp') {
              event.preventDefault()
              setActive(index => Math.max(0, index - 1))
            } else if (event.key === 'Enter') {
              event.preventDefault()
              const target = options[active] || options[0]
              if (target) choose(target)
            } else if (event.key === 'Escape') {
              setOpen(false)
            }
          }}
        />
      </span>
      {open && options.length > 0 && (
        <ul
          role="listbox"
          aria-label="个股搜索结果"
          className="absolute left-0 top-full z-30 mt-1 w-64 overflow-hidden rounded-lg border border-border bg-card shadow-lg"
        >
          {options.map((item, index) => (
            <li key={item.symbol}>
              <button
                type="button"
                role="option"
                aria-selected={index === active}
                className={`flex w-full items-center gap-2 px-2.5 py-1.5 text-left text-[12px] ${
                  index === active ? 'bg-primary/10 text-primary' : 'hover:bg-muted/60'
                }`}
                onMouseDown={event => {
                  event.preventDefault()
                  if (blurTimer.current) window.clearTimeout(blurTimer.current)
                  choose(item)
                }}
                onMouseEnter={() => setActive(index)}
              >
                <span className="font-mono text-[11px] text-muted-foreground">{item.symbol}</span>
                <span>{item.name}</span>
              </button>
            </li>
          ))}
        </ul>
      )}
    </span>
  )
}
