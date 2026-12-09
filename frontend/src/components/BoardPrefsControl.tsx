import { useEffect, useMemo, useRef, useState } from 'react'
import { X } from 'lucide-react'
import { fetchAPI } from '@panwatch/api'

interface Prefs {
  mode: 'theme' | 'all'
  hide: string[]
  prefer: string[]
}

const DEFAULT: Prefs = { mode: 'theme', hide: [], prefer: [] }

interface Props {
  onChange?: () => void
  /** 当前可用的板块名，用于输入联想 */
  options?: string[]
}

function Chips({
  names,
  onRemove,
  tone,
}: {
  names: string[]
  onRemove: (name: string) => void
  tone: 'muted' | 'primary'
}) {
  if (!names.length) return <span className="text-[11px] text-muted-foreground">未设置</span>
  return (
    <span className="flex flex-wrap gap-1">
      {names.map(name => (
        <span
          key={name}
          className={`inline-flex items-center gap-1 rounded-md px-1.5 py-0.5 text-[11px] ${
            tone === 'primary'
              ? 'border border-primary/40 bg-primary/10 text-primary'
              : 'border border-border bg-muted/50 text-muted-foreground'
          }`}
        >
          {name}
          <button type="button" aria-label={`移除 ${name}`} onClick={() => onRemove(name)}>
            <X size={10} />
          </button>
        </span>
      ))}
    </span>
  )
}

/** 连涨天梯「今日强势板块」的显示配置。 */
export default function BoardPrefsControl({ onChange, options = [] }: Props) {
  const [prefs, setPrefs] = useState<Prefs>(DEFAULT)
  const [open, setOpen] = useState(false)
  const [hideDraft, setHideDraft] = useState('')
  const [preferDraft, setPreferDraft] = useState('')
  const [saving, setSaving] = useState(false)
  const [message, setMessage] = useState('')
  const hideRef = useRef<HTMLInputElement | null>(null)
  const preferRef = useRef<HTMLInputElement | null>(null)

  useEffect(() => {
    let cancelled = false
    fetchAPI<Prefs>('/screener/board-prefs')
      .then(data => {
        if (!cancelled) setPrefs(data)
      })
      .catch(() => undefined)
    return () => {
      cancelled = true
    }
  }, [])

  const datalistId = useMemo(() => `board-prefs-${Math.random().toString(36).slice(2, 8)}`, [])

  const save = async (next: Prefs) => {
    setSaving(true)
    setMessage('')
    try {
      const saved = await fetchAPI<Prefs>('/screener/board-prefs', {
        method: 'PUT',
        body: JSON.stringify(next),
      })
      setPrefs(saved)
      setMessage('已保存')
      onChange?.()
    } catch (err: any) {
      setMessage(err?.message || '保存失败')
    } finally {
      setSaving(false)
    }
  }

  const addName = (field: 'hide' | 'prefer') => {
    const raw = field === 'hide' ? hideDraft : preferDraft
    const name = raw.trim()
    if (field === 'hide') setHideDraft('')
    else setPreferDraft('')
    if (!name) return
    if (prefs[field].includes(name) || prefs[field].length >= 30) return
    const next = { ...prefs, [field]: [...prefs[field], name] }
    setPrefs(next)
    void save(next)
    ;(field === 'hide' ? hideRef : preferRef).current?.focus()
  }

  const removeName = (field: 'hide' | 'prefer', name: string) => {
    const next = { ...prefs, [field]: prefs[field].filter(item => item !== name) }
    setPrefs(next)
    void save(next)
  }

  return (
    <div className="ml-auto">
      <button
        type="button"
        className="rounded-md border border-border px-2 py-0.5 text-[10.5px] text-muted-foreground hover:bg-muted/60"
        onClick={() => setOpen(value => !value)}
      >
        {open ? '收起显示设置' : '显示设置'}
      </button>

      {open && (
        <div className="mt-2 w-full max-w-2xl rounded-xl border border-border bg-card p-3 text-[11.5px] shadow-sm">
          <div className="flex flex-wrap items-center gap-2">
            <span className="text-muted-foreground">板块范围</span>
            <span className="flex overflow-hidden rounded-lg border border-border">
              {[
                ['theme', '只看主题题材'],
                ['all', '主题 + 风格'],
              ].map(([value, label]) => (
                <button
                  key={value}
                  type="button"
                  aria-pressed={prefs.mode === value}
                  className={`px-2.5 py-1 text-[11px] ${
                    prefs.mode === value ? 'bg-primary text-primary-foreground' : 'text-muted-foreground hover:bg-muted/60'
                  }`}
                  onClick={() => {
                    const next = { ...prefs, mode: value as Prefs['mode'] }
                    setPrefs(next)
                    void save(next)
                  }}
                >
                  {label}
                </button>
              ))}
            </span>
            <span className="ml-auto text-[10.5px] text-muted-foreground">{message || '改动即时保存'}</span>
          </div>

          <div className="mt-3 grid gap-3 sm:grid-cols-2">
            <div>
              <div className="mb-1 text-muted-foreground">隐藏板块</div>
              <Chips names={prefs.hide} tone="muted" onRemove={name => removeName('hide', name)} />
              <div className="mt-1.5 flex items-center gap-1">
                <input
                  ref={hideRef}
                  list={datalistId}
                  value={hideDraft}
                  onChange={event => setHideDraft(event.target.value)}
                  onKeyDown={event => {
                    if (event.key === 'Enter') addName('hide')
                  }}
                  placeholder="输入板块名后回车"
                  className="w-full rounded-md border border-border bg-background px-1.5 py-1 text-[11px] outline-none"
                />
                <button
                  type="button"
                  className="rounded-md bg-muted px-2 py-1 text-[11px] text-muted-foreground"
                  onClick={() => addName('hide')}
                >
                  添加
                </button>
              </div>
            </div>
            <div>
              <div className="mb-1 text-muted-foreground">置顶板块</div>
              <Chips names={prefs.prefer} tone="primary" onRemove={name => removeName('prefer', name)} />
              <div className="mt-1.5 flex items-center gap-1">
                <input
                  ref={preferRef}
                  list={datalistId}
                  value={preferDraft}
                  onChange={event => setPreferDraft(event.target.value)}
                  onKeyDown={event => {
                    if (event.key === 'Enter') addName('prefer')
                  }}
                  placeholder="输入板块名后回车"
                  className="w-full rounded-md border border-border bg-background px-1.5 py-1 text-[11px] outline-none"
                />
                <button
                  type="button"
                  className="rounded-md bg-primary/10 px-2 py-1 text-[11px] text-primary"
                  onClick={() => addName('prefer')}
                >
                  添加
                </button>
              </div>
            </div>
          </div>
          <datalist id={datalistId}>
            {options.map(name => (
              <option key={name} value={name} />
            ))}
          </datalist>
          {saving && <p className="mt-2 text-[10.5px] text-muted-foreground">保存中…</p>}
        </div>
      )}
    </div>
  )
}
