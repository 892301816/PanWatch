import { useEffect, useState } from 'react'
import { ChevronDown, ChevronRight, Copy, Loader2 } from 'lucide-react'
import { forkStrategyTemplate, fetchStrategyTemplates, type StrategyTemplate } from '@panwatch/api'
import { Button } from '@panwatch/base-ui/components/ui/button'

interface Props {
  onCreated?: () => void
}

function ParamChips({ template }: { template: StrategyTemplate }) {
  if (!template.params?.length) return null
  return (
    <div className="mt-1.5 flex flex-wrap gap-1.5">
      {template.params.slice(0, 6).map(param => (
        <span
          key={param.id}
          className="rounded-md border border-border bg-muted/50 px-1.5 py-0.5 text-[10.5px] text-muted-foreground"
        >
          {param.label || param.id}
          {param.default !== undefined ? ` = ${String(param.default)}` : ''}
        </span>
      ))}
      {template.params.length > 6 && (
        <span className="text-[10.5px] text-muted-foreground">+{template.params.length - 6}</span>
      )}
    </div>
  )
}

/** 内置模板：列出真实参数，可一键 fork 成草稿（内置定义永不修改）。 */
export default function TemplateCatalog({ onCreated }: Props) {
  const [items, setItems] = useState<StrategyTemplate[]>([])
  const [open, setOpen] = useState(false)
  const [loading, setLoading] = useState(false)
  const [busyId, setBusyId] = useState('')
  const [message, setMessage] = useState('')
  const [error, setError] = useState('')

  useEffect(() => {
    if (!open || items.length) return
    let cancelled = false
    setLoading(true)
    fetchStrategyTemplates()
      .then(result => {
        if (!cancelled) setItems(result.items)
      })
      .catch((err: Error) => {
        if (!cancelled) setError(err?.message || '模板加载失败')
      })
      .finally(() => {
        if (!cancelled) setLoading(false)
      })
    return () => {
      cancelled = true
    }
  }, [open, items.length])

  const fork = async (template: StrategyTemplate) => {
    setBusyId(template.id)
    setMessage('')
    setError('')
    try {
      const result = await forkStrategyTemplate(template.id, { scope: 'global' })
      const name = (result.draft as { name?: string })?.name || template.name
      setMessage(`已生成草稿「${name}」，可在「我的策略」里继续编辑并启用。`)
      onCreated?.()
    } catch (err: any) {
      setError(err?.message || '复制失败')
    } finally {
      setBusyId('')
    }
  }

  return (
    <section className="mb-4 rounded-xl border border-border/60 bg-card p-3">
      <button
        type="button"
        className="flex w-full items-center gap-2 text-left"
        onClick={() => setOpen(value => !value)}
      >
        {open ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
        <span className="text-[13px] font-semibold">内置模板</span>
        <span className="text-[11.5px] text-muted-foreground">
          26 套内置规则，参数与加分项可查看；复制后是草稿，不会自动启用
        </span>
      </button>

      {open && (
        <div className="mt-3 space-y-2">
          {loading && (
            <p className="flex items-center gap-2 text-[12px] text-muted-foreground">
              <Loader2 size={12} className="animate-spin" /> 正在读取模板…
            </p>
          )}
          {error && <p className="text-[12px] text-rose-600 dark:text-rose-400">{error}</p>}
          {message && <p className="text-[12px] text-emerald-600 dark:text-emerald-400">{message}</p>}
          {items.map(template => (
            <article key={template.id} className="rounded-lg border border-border/60 p-2.5">
              <div className="flex flex-wrap items-baseline gap-2">
                <span className="text-[13px] font-medium">{template.name}</span>
                {template.tags?.slice(0, 3).map(tag => (
                  <span key={tag} className="text-[10.5px] text-muted-foreground">
                    #{tag}
                  </span>
                ))}
                <Button
                  className="ml-auto"
                  variant="ghost"
                  disabled={busyId === template.id}
                  onClick={() => void fork(template)}
                >
                  {busyId === template.id ? (
                    <Loader2 size={12} className="mr-1 animate-spin" />
                  ) : (
                    <Copy size={12} className="mr-1" />
                  )}
                  复制成草稿
                </Button>
              </div>
              {template.description && (
                <p className="mt-1 text-[11.5px] leading-5 text-muted-foreground">{template.description}</p>
              )}
              <ParamChips template={template} />
              <p className="mt-1 text-[10.5px] text-muted-foreground">
                止损 {template.stop_loss ?? '—'} · 最长持有 {template.max_hold_days ?? '—'} 个交易日
                {Object.keys(template.scoring || {}).length
                  ? ` · 评分因子 ${Object.keys(template.scoring).length} 个`
                  : ''}
              </p>
            </article>
          ))}
        </div>
      )}
    </section>
  )
}
