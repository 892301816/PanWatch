import { useState, type ReactNode } from 'react'

export type FlowStep = {
  id: string
  name: string
  hint: string
  chips?: string[]
  body: ReactNode
}

const Chip = ({ children, tone = 'neutral' }: { children: ReactNode; tone?: 'neutral' | 'accent' }) => (
  <span className={`inline-flex items-center rounded border px-1.5 py-0.5 text-[10px] leading-none ${
    tone === 'accent' ? 'border-primary/35 bg-primary/10 text-primary' : 'border-border/60 bg-muted/30 text-muted-foreground'
  }`}>
    {children}
  </span>
)

export const FlowRule = ({ label, value }: { label: string; value: ReactNode }) => (
  <div className="border-b border-border/40 py-1.5 last:border-b-0">
    <div className="text-[10px] leading-none text-muted-foreground">{label}</div>
    <div className="mt-1 text-[11.5px] leading-relaxed text-foreground">{value}</div>
  </div>
)

export default function ProcessFlow({
  title,
  note,
  steps,
  defaultOpen = false,
  accentSteps = [],
}: {
  title: string
  note?: string
  steps: FlowStep[]
  defaultOpen?: boolean
  accentSteps?: string[]
}) {
  const [open, setOpen] = useState(defaultOpen)
  const [active, setActive] = useState(steps[0]?.id || '1')
  const current = steps.find(step => step.id === active) || steps[0]

  return (
    <section className="mb-3 rounded-lg border border-border/60 bg-card/60 px-2.5 py-2 sm:px-3">
      <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
        <span className="text-[12px] font-medium">{title}</span>
        <button
          type="button"
          aria-expanded={open}
          className="text-[11px] text-muted-foreground transition-colors hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/60"
          onClick={() => setOpen(!open)}
        >
          {open ? '收起说明' : '展开说明'}
        </button>
        {note && <span className="ml-auto hidden text-[10.5px] text-muted-foreground sm:inline">{note}</span>}
      </div>

      <div className="-mx-1 mt-1.5 overflow-x-auto pb-0.5 sm:mx-0 sm:overflow-visible">
        <ol className="flex w-max min-w-full items-center gap-1 px-1 sm:w-auto sm:flex-wrap sm:px-0">
          {steps.map((step, index) => {
            const selected = step.id === active && open
            return (
              <li key={step.id} className="flex shrink-0 items-center gap-1">
                <button
                  type="button"
                  aria-pressed={selected}
                  onClick={() => { setActive(step.id); setOpen(true) }}
                  className={`whitespace-nowrap rounded px-1.5 py-0.5 text-[11px] transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/60 ${
                    selected ? 'bg-primary/15 font-medium text-primary' : 'text-muted-foreground hover:bg-muted/40 hover:text-foreground'
                  }`}
                >
                  {index + 1} {step.name}
                </button>
                {index < steps.length - 1 && <span aria-hidden className="text-[10px] text-border">›</span>}
              </li>
            )
          })}
        </ol>
      </div>

      {open && current && (
        <div className="mt-2 border-t border-border/50 pt-2">
          <div className="flex flex-wrap items-center gap-2">
            <span className="rounded-full bg-primary/15 px-1.5 py-0.5 text-[10.5px] font-semibold text-primary">{current.id}</span>
            <span className="text-[12px] font-medium">{current.name}</span>
            <span className="text-[10.5px] text-muted-foreground">{current.hint}</span>
            {!!current.chips?.length && (
              <span className="ml-auto flex flex-wrap gap-1">
                {current.chips.map(chip => (
                  <Chip key={chip} tone={accentSteps.includes(current.id) ? 'accent' : 'neutral'}>{chip}</Chip>
                ))}
              </span>
            )}
          </div>
          <div className="mt-1.5 grid gap-x-6 sm:grid-cols-2">{current.body}</div>
        </div>
      )}
    </section>
  )
}
