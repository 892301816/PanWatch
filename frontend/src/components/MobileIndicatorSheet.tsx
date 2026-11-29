import { useEffect, useState } from 'react'
import { createPortal } from 'react-dom'
import { ChevronDown, Plus, SlidersHorizontal, Trash2, X } from 'lucide-react'
import { KIND_LIST, defaultPlace, indicators, readStudies, titleOf, valid, type Kind, type Study } from '@/lib/studio-indicators'

/**
 * 手机版指标抽屉：图例在窄屏被隐藏，指标的增删改需要独立入口。
 * 直接读写 localStorage（与 StudioChart 共用 'pw:studies:v1'），改完通知宿主重建图表。
 */
export default function MobileIndicatorSheet({
  open,
  onClose,
  onChanged,
}: {
  open: boolean
  onClose: () => void
  onChanged: () => void
}) {
  const [studies, setStudies] = useState<Study[]>([])
  const [adding, setAdding] = useState(false)
  const [edits, setEdits] = useState<Record<string, string[]>>({})

  const specOf = (study: Study) =>
    indicators[study.kind] as unknown as {
      args?: string[]
      defaults?: number[]
      limits?: Array<[number, number]>
      decimal?: boolean[]
    }

  const argsText = (study: Study) => edits[study.id] ?? study.args.map((value) => String(value))

  const changeArg = (study: Study, index: number, raw: string) => {
    const next = [...argsText(study)]
    next[index] = raw
    setEdits((prev) => ({ ...prev, [study.id]: next }))
    const numbers = next.map((value) => Number(value))
    const candidate: Study = { ...study, args: numbers }
    if (valid(candidate)) {
      persist(studies.map((item) => (item.id === study.id ? candidate : item)))
    }
  }

  useEffect(() => {
    if (open) setStudies(readStudies())
  }, [open])

  if (!open) return null

  const persist = (next: Study[]) => {
    setStudies(next)
    try {
      localStorage.setItem('pw:studies:v1', JSON.stringify(next))
    } catch {
      /* 忽略存储失败 */
    }
    onChanged()
  }

  const add = (kind: Kind) => {
    // 注意：指标定义里参数名在 args，默认值在 defaults
    const spec = indicators[kind] as { defaults?: number[] }
    const args = Array.isArray(spec.defaults) ? [...spec.defaults] : []
    const study: Study = { id: `${kind}-${Date.now()}`, kind, args, place: defaultPlace(kind) }
    persist([...studies, study])
    setAdding(false)
  }

  const togglePlace = (id: string) => {
    persist(studies.map((study) => (study.id === id ? { ...study, place: study.place === 'pane' ? 'main' : 'pane' } : study)))
  }

  const remove = (id: string) => persist(studies.filter((study) => study.id !== id))

  const PANE_PRESETS: Array<[string, number]> = [['收起', 56], ['小', 100], ['中', 150], ['大', 220]]

  const readPaneHeights = (): Record<string, number> => {
    try {
      const saved = JSON.parse(localStorage.getItem('pw:studio:pane-h') || '{}')
      return saved && typeof saved === 'object' ? (saved as Record<string, number>) : {}
    } catch {
      return {}
    }
  }

  const paneHeight = (id: string) => readPaneHeights()[id]

  const setPaneHeight = (id: string, height: number) => {
    const map = readPaneHeights()
    if (height > 0) map[id] = height
    else delete map[id]
    try {
      localStorage.setItem('pw:studio:pane-h', JSON.stringify(map))
    } catch {
      /* 忽略 */
    }
    onChanged()
    setStudies([...studies])
  }


  return createPortal(
    <div className="fixed inset-0 flex items-end bg-black/50" style={{ zIndex: 80 }} role="dialog" aria-label="指标">
      <div className="flex max-h-[82vh] w-full flex-col rounded-t-2xl border-t border-border bg-card" style={{ paddingBottom: 'calc(64px + env(safe-area-inset-bottom, 0px))' }}>
        <div className="flex items-center justify-between px-4 pt-3 pb-2">
          <h2 className="flex items-center gap-2 text-base font-semibold">
            <SlidersHorizontal size={16} /> 指标
          </h2>
          <button type="button" aria-label="关闭" className="rounded-lg border border-border p-1.5" onClick={onClose}>
            <X size={16} />
          </button>
        </div>

        <div className="min-h-0 flex-1 space-y-2 overflow-y-auto px-4">
          {studies.length === 0 && <p className="text-sm text-muted-foreground">还没有指标，点下面「添加指标」。</p>}
          {studies.map((study) => (
            <div key={study.id} className="flex items-center justify-between rounded-xl border border-border px-3 py-2">
              <div className="min-w-0 flex-1">
                <p className="truncate text-sm font-medium">{titleOf(study)}</p>
                <p className="text-xs text-muted-foreground">{study.place === 'pane' ? '副图' : '主图叠加'}</p>
                {specOf(study).args?.length ? (
                  <div className="mt-1 flex flex-wrap items-center gap-1.5">
                    {specOf(study).args?.map((label, index) => {
                      const view = specOf(study)
                      const [min, max] = view.limits?.[index] ?? [2, 250]
                      const decimal = view.decimal?.[index] ?? false
                      return (
                        <label key={label} className="flex items-center gap-1 text-[11px] text-muted-foreground">
                          <span>{label}</span>
                          <input
                            aria-label={`${titleOf(study)} ${label}`}
                            className="w-14 rounded-lg border border-border bg-background px-1.5 py-1 text-center text-xs"
                            inputMode={decimal ? 'decimal' : 'numeric'}
                            min={min}
                            max={max}
                            step={decimal ? 0.1 : 1}
                            value={argsText(study)[index] ?? ''}
                            onChange={(event) => changeArg(study, index, event.target.value)}
                          />
                        </label>
                      )
                    })}
                  </div>
                ) : null}
                {study.place === 'pane' && (
                  <div className="mt-1 flex items-center gap-1 text-[11px] text-muted-foreground">
                    <span>高度</span>
                    <select
                      aria-label={`${titleOf(study)} 副图高度`}
                      className="rounded-lg border border-border bg-background px-1.5 py-1 text-xs"
                      value={String(paneHeight(study.id) ?? 0)}
                      onChange={(event) => setPaneHeight(study.id, Number(event.target.value))}
                    >
                      <option value="0">默认</option>
                      {PANE_PRESETS.map(([label, value]) => (
                        <option key={label} value={value}>{label}</option>
                      ))}
                    </select>
                  </div>
                )}
              </div>
              <div className="flex items-center gap-2">
                <button type="button" className="rounded-lg border border-border px-2 py-1 text-xs" onClick={() => togglePlace(study.id)}>
                  切到{study.place === 'pane' ? '主图' : '副图'}
                </button>
                <button type="button" aria-label="删除" className="rounded-lg border border-border p-1.5 text-red-500" onClick={() => remove(study.id)}>
                  <Trash2 size={14} />
                </button>
              </div>
            </div>
          ))}
        </div>

        <div className="border-t border-border px-4 pt-2 pb-3">
          {adding && (
            <div className="mb-2 grid grid-cols-4 gap-2">
              {KIND_LIST.map((kind) => (
                <button key={kind} type="button" className="rounded-lg border border-border px-2 py-2 text-xs"
                  onClick={() => add(kind)}>{kind}</button>
              ))}
            </div>
          )}
          <button type="button" className="flex w-full items-center justify-center gap-2 rounded-xl bg-primary px-3 py-2.5 text-sm text-primary-foreground"
            onClick={() => setAdding((value) => !value)}>
            <Plus size={15} /> {adding ? '收起' : '添加指标'} <ChevronDown size={14} />
          </button>
        </div>
      </div>
    </div>,
    document.body,
  )
}
