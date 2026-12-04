import { Tabs, TabsContent, TabsList, TabsTrigger } from '@panwatch/base-ui/components/ui/tabs'

export interface BusinessResponse {
  symbol: string
  report_date: string
  groups: Array<{
    type: string
    label: string
    items: Array<{
      name: string
      income_yi: number | null
      ratio: number | null
      gross_margin: number | null
    }>
  }>
}

export default function StockBusinessBreakdown({ data }: { data: BusinessResponse }) {
  const groups = data.groups.filter(group => group.items.length)
  if (!groups.length) return null

  return <section className="card min-w-0 p-3 sm:p-4" aria-label="业务与收入结构">
    <header className="mb-3 flex flex-wrap items-baseline justify-between gap-x-3 gap-y-1">
      <h3 className="text-sm font-semibold">业务与收入结构</h3>
      {data.report_date && <p className="text-xs tabular-nums text-muted-foreground">报告期 <time dateTime={data.report_date}>{data.report_date}</time></p>}
    </header>
    <Tabs key={groups.map(group => group.type).join(',')} defaultValue={groups[0].type}>
      {groups.length > 1 && <TabsList aria-label="收入口径" className="gap-2">
        {groups.map(group => <TabsTrigger value={group.type} key={group.type} className="min-h-11 rounded-md px-3 text-xs sm:min-h-9">{group.label}</TabsTrigger>)}
      </TabsList>}
      {groups.map(group => <TabsContent value={group.type} key={group.type} className="overflow-hidden rounded-lg border border-border/70">
        <table className="w-full table-fixed text-left text-xs tabular-nums">
          <caption className="sr-only">{group.label}收入明细</caption>
          <colgroup><col className="w-[36%]" /><col className="w-[22%]" /><col className="w-[21%]" /><col className="w-[21%]" /></colgroup>
          <thead className="bg-accent/30 text-muted-foreground [&_th]:py-2.5 [&_th]:font-medium">
            <tr><th scope="col" className="pl-2 sm:pl-3">{group.label.replace(/^按/, '')}</th><th scope="col" className="text-right">收入（亿）</th><th scope="col" className="px-1 text-right sm:px-3">占比</th><th scope="col" className="pr-2 text-right sm:pr-3">毛利率</th></tr>
          </thead>
          <tbody className="divide-y divide-border/60">
            {group.items.map((item, index) => <tr key={`${item.name}-${index}`} className="hover:bg-accent/15">
              <th scope="row" className="break-words py-2.5 pl-2 pr-1 font-medium sm:pl-3">{item.name}</th>
              <td className="break-all py-2.5 text-right text-muted-foreground">{item.income_yi == null ? '—' : item.income_yi.toFixed(2)}</td>
              <td className="px-1 py-2 text-right sm:px-3">
                {item.ratio == null ? '—' : <>
                  <span className="font-medium">{item.ratio.toFixed(1)}%</span>
                  <div aria-hidden="true" className="ml-auto mt-1 h-1 w-full max-w-32 overflow-hidden rounded bg-accent">
                    <div className="h-full rounded bg-primary/85" style={{ width: `${Math.max(0, Math.min(100, item.ratio))}%` }} />
                  </div>
                </>}
              </td>
              <td className={`py-2.5 pr-2 text-right sm:pr-3 ${item.gross_margin != null && item.gross_margin < 0 ? 'text-emerald-500' : 'text-muted-foreground'}`}>{item.gross_margin == null ? '—' : `${item.gross_margin.toFixed(1)}%`}</td>
            </tr>)}
          </tbody>
        </table>
      </TabsContent>)}
    </Tabs>
  </section>
}
