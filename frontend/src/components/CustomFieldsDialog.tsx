import { useEffect, useState } from 'react'
import { fetchAPI } from '@panwatch/api'

type Field = {
  key: string
  label: string
  unit?: string
  group?: string
  kind?: string
  expr: string
  description?: string
}

type Point = { date: string; close: number; value: number | null }

const EMPTY: Field = { key: '', label: '', unit: '', group: '自定义', kind: 'number', expr: '', description: '' }

export default function CustomFieldsDialog({
  open,
  onClose,
  symbol = '000001',
  market = 'CN',
}: {
  open: boolean
  onClose: () => void
  symbol?: string
  market?: string
}) {
  const [items, setItems] = useState<Field[]>([])
  const [form, setForm] = useState<Field>(EMPTY)
  const [editing, setEditing] = useState<number | null>(null)
  const [points, setPoints] = useState<Point[] | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [idea, setIdea] = useState('')
  const [genBusy, setGenBusy] = useState(false)

  useEffect(() => {
    if (!open) return
    setError('')
    void fetchAPI<{ items: Field[] }>('/strategy/custom-fields')
      .then((data) => setItems(data.items || []))
      .catch((err) => setError(String((err as Error).message || err)))
  }, [open])

  if (!open) return null


  const generate = async () => {
    if (!idea.trim()) return
    setGenBusy(true)
    setError('')
    try {
      const data = await fetchAPI<{ item: Field; points: Point[] }>('/strategy/custom-fields/ai', {
        method: 'POST',
        body: JSON.stringify({ text: idea.trim(), symbol, market }),
      })
      setForm({
        key: data.item.key,
        label: data.item.label,
        unit: data.item.unit || '',
        group: data.item.group || '自定义',
        kind: data.item.kind || 'number',
        expr: data.item.expr,
        description: data.item.description || '',
      })
      setEditing(null)
      setPoints(data.points || [])
    } catch (err) {
      setError(String((err as Error).message || err))
    } finally {
      setGenBusy(false)
    }
  }

  const save = async () => {
    setBusy(true)
    setError('')
    try {
      const next = editing === null ? [...items, form] : items.map((item, index) => (index === editing ? form : item))
      const data = await fetchAPI<{ items: Field[] }>('/strategy/custom-fields', {
        method: 'PUT',
        body: JSON.stringify({ items: next }),
      })
      setItems(data.items || next)
      setForm(EMPTY)
      setEditing(null)
      setPoints(null)
    } catch (err) {
      setError(String((err as Error).message || err))
    } finally {
      setBusy(false)
    }
  }

  const preview = async () => {
    setBusy(true)
    setError('')
    try {
      const data = await fetchAPI<{ points: Point[] }>('/strategy/custom-fields/preview', {
        method: 'POST',
        body: JSON.stringify({ expr: form.expr, symbol, market, days: 12 }),
      })
      setPoints(data.points || [])
    } catch (err) {
      setError(String((err as Error).message || err))
      setPoints(null)
    } finally {
      setBusy(false)
    }
  }

  const remove = async (index: number) => {
    setBusy(true)
    try {
      const next = items.filter((_, i) => i !== index)
      const data = await fetchAPI<{ items: Field[] }>('/strategy/custom-fields', {
        method: 'PUT',
        body: JSON.stringify({ items: next }),
      })
      setItems(data.items || next)
      if (editing === index) {
        setEditing(null)
        setForm(EMPTY)
      }
    } catch (err) {
      setError(String((err as Error).message || err))
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/50 p-4" role="dialog" aria-label="自定义字段管理">
      <div className="max-h-[86vh] w-full max-w-4xl overflow-y-auto rounded-2xl border border-border bg-card p-5 shadow-xl">
        <div className="mb-3 flex items-start justify-between gap-3">
          <div>
            <h2 className="text-lg font-semibold">自定义字段</h2>
            <p className="mt-1 text-xs text-muted-foreground">
              用表达式组合已有字段，保存后即可在条件编辑器的下拉里选到。试算基于 {symbol} 的真实行情。
            </p>
          </div>
          <button type="button" className="rounded-lg border border-border px-3 py-1 text-sm" onClick={onClose}>
            关闭
          </button>
        </div>

        {!!error && <p className="mb-3 rounded-lg border border-red-500/40 bg-red-500/10 px-3 py-2 text-xs text-red-500">{error}</p>}

        <div className="mb-4 overflow-x-auto rounded-xl border border-border">
          <table className="w-full text-sm">
            <thead className="bg-muted/40 text-xs text-muted-foreground">
              <tr>
                <th className="px-3 py-2 text-left">字段</th>
                <th className="px-3 py-2 text-left">表达式</th>
                <th className="px-3 py-2 text-left">单位</th>
                <th className="px-3 py-2" />
              </tr>
            </thead>
            <tbody>
              {items.map((item, index) => (
                <tr key={item.key} className="border-t border-border/60">
                  <td className="px-3 py-2">
                    <div className="font-medium">{item.label}</div>
                    <div className="text-xs text-muted-foreground">{item.key}</div>
                  </td>
                  <td className="px-3 py-2 font-mono text-xs">{item.expr}</td>
                  <td className="px-3 py-2 text-xs">{item.unit || '-'}</td>
                  <td className="px-3 py-2 text-right">
                    <button type="button" className="mr-2 text-xs text-muted-foreground hover:text-foreground"
                      onClick={() => { setEditing(index); setForm(item); setPoints(null) }}>编辑</button>
                    <button type="button" className="text-xs text-red-500" disabled={busy} onClick={() => void remove(index)}>删除</button>
                  </td>
                </tr>
              ))}
              {!items.length && (
                <tr><td className="px-3 py-4 text-center text-xs text-muted-foreground" colSpan={4}>还没有自定义字段</td></tr>
              )}
            </tbody>
          </table>
        </div>

        <div className="mb-4 rounded-xl border border-dashed border-border p-4">
          <h3 className="mb-2 text-sm font-medium">用一句话让 AI 写字段</h3>
          <p className="mb-2 text-xs text-muted-foreground">
            比如「最近一次涨停当天的收盘价」「涨停后第 3 天的回调幅度」「股价站上 20 日线且放量」。
          </p>
          <textarea rows={2} className="w-full rounded-lg border border-border bg-background px-2 py-1.5 text-sm"
            value={idea} onChange={(e) => setIdea(e.target.value)} placeholder="用中文描述你要的字段" />
          <button type="button" className="mt-2 rounded-lg bg-primary px-3 py-1.5 text-sm text-primary-foreground"
            disabled={genBusy || !idea.trim()} onClick={() => void generate()}>
            {genBusy ? 'AI 正在写表达式…' : 'AI 生成字段'}
          </button>
        </div>

        <div className="rounded-xl border border-border p-4">
          <h3 className="mb-3 text-sm font-medium">{editing === null ? '新增字段' : `编辑 ${items[editing]?.key}`}</h3>
          <div className="grid gap-3 sm:grid-cols-2">
            <label className="space-y-1 text-xs">
              <span>字段 key（英文，唯一）</span>
              <input className="w-full rounded-lg border border-border bg-background px-2 py-1.5" value={form.key}
                onChange={(e) => setForm({ ...form, key: e.target.value })} placeholder="pullback_from_limit_pct" />
            </label>
            <label className="space-y-1 text-xs">
              <span>显示名</span>
              <input className="w-full rounded-lg border border-border bg-background px-2 py-1.5" value={form.label}
                onChange={(e) => setForm({ ...form, label: e.target.value })} placeholder="距涨停价回撤" />
            </label>
            <label className="space-y-1 text-xs">
              <span>单位（可选）</span>
              <input className="w-full rounded-lg border border-border bg-background px-2 py-1.5" value={form.unit || ''}
                onChange={(e) => setForm({ ...form, unit: e.target.value })} placeholder="% / 元 / 天" />
            </label>
            <label className="space-y-1 text-xs">
              <span>说明（可选）</span>
              <input className="w-full rounded-lg border border-border bg-background px-2 py-1.5" value={form.description || ''}
                onChange={(e) => setForm({ ...form, description: e.target.value })} />
            </label>
          </div>
          <label className="mt-3 block space-y-1 text-xs">
            <span>表达式</span>
            <textarea rows={2} className="w-full rounded-lg border border-border bg-background px-2 py-1.5 font-mono"
              value={form.expr} onChange={(e) => setForm({ ...form, expr: e.target.value })}
              placeholder="(limit_up_price - low) / limit_up_price * 100" />
            <span className="text-muted-foreground">
              可用：已有字段、last_when(条件,值)、bars_since(条件)、shift、roll_mean/max/min、where、abs、四则与比较
            </span>
          </label>

          <div className="mt-3 flex flex-wrap gap-2">
            <button type="button" className="rounded-lg border border-border px-3 py-1.5 text-sm" disabled={busy || !form.expr}
              onClick={() => void preview()}>试算最近 12 天</button>
            <button type="button" className="rounded-lg bg-primary px-3 py-1.5 text-sm text-primary-foreground"
              disabled={busy || !form.key || !form.label || !form.expr} onClick={() => void save()}>
              {editing === null ? '保存字段' : '保存修改'}
            </button>
            {editing !== null && (
              <button type="button" className="rounded-lg border border-border px-3 py-1.5 text-sm"
                onClick={() => { setEditing(null); setForm(EMPTY); setPoints(null) }}>取消编辑</button>
            )}
          </div>

          {!!points?.length && (
            <div className="mt-3 overflow-x-auto rounded-lg border border-border">
              <table className="w-full text-xs">
                <thead className="bg-muted/40 text-muted-foreground">
                  <tr><th className="px-2 py-1 text-left">日期</th><th className="px-2 py-1 text-right">收盘</th><th className="px-2 py-1 text-right">字段值</th></tr>
                </thead>
                <tbody>
                  {points.map((point) => (
                    <tr key={point.date} className="border-t border-border/60">
                      <td className="px-2 py-1">{point.date}</td>
                      <td className="px-2 py-1 text-right">{point.close}</td>
                      <td className="px-2 py-1 text-right">{point.value === null ? '—' : Math.round(point.value * 100) / 100}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>
      </div>
    </div>
  )
}
