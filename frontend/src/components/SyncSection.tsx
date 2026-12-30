import { useCallback, useEffect, useRef, useState, type ElementType } from 'react'
import {
  AlertTriangle,
  CheckCircle2,
  Copy,
  FileSpreadsheet,
  ImagePlus,
  KeyRound,
  Loader2,
  RefreshCw,
  Smartphone,
  Upload,
} from 'lucide-react'
import {
  fetchAPI,
  patsApi,
  syncApi,
  type ImageCommitResult,
  type ImageExtract,
  type ImageRow,
  type ImportCommit,
  type ImportPreview,
  type SyncParsed,
  type SyncResult,
} from '@panwatch/api'
import { Button } from '@panwatch/base-ui/components/ui/button'
import { Input } from '@panwatch/base-ui/components/ui/input'
import { useToast } from '@panwatch/base-ui/components/ui/toast'

type AccountOption = { id: number; name: string }

const SAMPLE_TEXT =
  '【华泰证券】您尾号1234账户于2026年11月11日10:31:05以29.50元买入002943宇晶股份200股，成交手续费5.00元。'

function toBase64(buffer: ArrayBuffer): string {
  const bytes = new Uint8Array(buffer)
  let binary = ''
  const chunk = 0x8000
  for (let i = 0; i < bytes.length; i += chunk) {
    binary += String.fromCharCode(...bytes.subarray(i, i + chunk))
  }
  return btoa(binary)
}

function decodeText(buffer: ArrayBuffer): string {
  const utf8 = new TextDecoder('utf-8').decode(buffer)
  if (!utf8.includes('\uFFFD')) return utf8
  try {
    return new TextDecoder('gb18030').decode(buffer)
  } catch {
    return utf8
  }
}

function statusChip(status: string) {
  if (status === 'ok') return 'bg-stock-up/15 text-stock-up'
  if (status === 'new_stock') return 'bg-sky-500/15 text-sky-600'
  if (status === 'duplicate') return 'bg-amber-500/15 text-amber-600'
  return 'bg-stock-down/15 text-stock-down'
}

const STATUS_LABEL: Record<string, string> = {
  ok: '可导入',
  new_stock: '可导入（建自选）',
  duplicate: '重复',
  invalid: '跳过',
}

const POSITION_STATUS_LABEL: Record<string, string> = {
  create: '新建持仓',
  new_stock: '新建自选',
  update: '成本更新',
  add: '加仓',
  reduce: '减仓',
  unchanged: '无变化',
  close: '清仓',
  unresolved: '未识别',
}

const POSITION_STATUS_CHIP: Record<string, string> = {
  create: 'bg-stock-up/15 text-stock-up',
  new_stock: 'bg-sky-500/15 text-sky-600',
  update: 'bg-amber-500/15 text-amber-600',
  add: 'bg-stock-up/15 text-stock-up',
  reduce: 'bg-stock-down/15 text-stock-down',
  unchanged: 'bg-accent/40 text-muted-foreground',
  close: 'bg-stock-down/15 text-stock-down',
  unresolved: 'bg-amber-500/15 text-amber-600',
}

const moneyText = (value?: number | null) =>
  value == null || !Number.isFinite(value) ? '--' : value.toFixed(2)

const localToday = () => {
  const now = new Date()
  return `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, '0')}-${String(now.getDate()).padStart(2, '0')}`
}

/** 持仓差额流水的估算盈亏：仅卖出可计算，需有卖价与当前持仓成本。 */
const estimatedSellPnl = (row: ImageRow): number | null => {
  if (row.trade_action !== 'sell') return null
  const price = Number(row.trade_price)
  const cost = Number(row.current_cost)
  const quantity = Number(row.trade_quantity)
  const fee = Number(row.trade_fee ?? 0)
  if (
    !Number.isFinite(price) ||
    price <= 0 ||
    !Number.isFinite(cost) ||
    !Number.isFinite(quantity) ||
    quantity <= 0 ||
    !Number.isFinite(fee) ||
    fee < 0
  ) {
    return null
  }
  return Math.round(((price - cost) * quantity - fee) * 100) / 100
}

const signedMoney = (value: number) =>
  `${value > 0 ? '+' : value < 0 ? '-' : ''}${Math.abs(value).toFixed(2)}`

const PRICE_SOURCE: Record<string, string> = {
  implied_cost: '成本差反推估算', last_price: '现价估算', cost: '成本价估算', manual: '已手动核对',
}

/** 把截图压到最长边 1600、JPEG 0.85，降低上传与视觉模型 token。 */
async function imageToBase64(file: File, maxSide = 1600): Promise<string> {
  const dataUrl = await new Promise<string>((resolve, reject) => {
    const reader = new FileReader()
    reader.onload = () => resolve(String(reader.result || ''))
    reader.onerror = () => reject(reader.error || new Error('读取图片失败'))
    reader.readAsDataURL(file)
  })
  const fallback = dataUrl.includes(',') ? dataUrl.split(',')[1] || '' : ''
  try {
    const image = await new Promise<HTMLImageElement>((resolve, reject) => {
      const img = new Image()
      img.onload = () => resolve(img)
      img.onerror = () => reject(new Error('图片无法解码'))
      img.src = dataUrl
    })
    const scale = Math.min(1, maxSide / Math.max(image.width, image.height))
    const canvas = document.createElement('canvas')
    canvas.width = Math.max(1, Math.round(image.width * scale))
    canvas.height = Math.max(1, Math.round(image.height * scale))
    const ctx = canvas.getContext('2d')
    if (!ctx) return fallback
    ctx.drawImage(image, 0, 0, canvas.width, canvas.height)
    const jpeg = canvas.toDataURL('image/jpeg', 0.85)
    return jpeg.includes(',') ? jpeg.split(',')[1] || fallback : fallback
  } catch {
    return fallback
  }
}

/** 交易同步面板：令牌、文本试解析、交割单/截图导入（理财页弹窗内嵌，也可单独成卡片）。 */
export default function SyncSection({
  embedded = false,
  onSynced,
}: {
  embedded?: boolean
  onSynced?: () => void
} = {}) {
  const { toast } = useToast()
  const [accounts, setAccounts] = useState<AccountOption[]>([])
  const [accountId, setAccountId] = useState<number | null>(null)
  const [token, setToken] = useState<string | null>(null)
  const [tokenName, setTokenName] = useState('手机成交同步')
  const [creating, setCreating] = useState(false)

  const [text, setText] = useState('')
  const [parsed, setParsed] = useState<SyncParsed | null>(null)
  const [textResult, setTextResult] = useState<SyncResult | null>(null)
  const [textBusy, setTextBusy] = useState(false)

  const [fileName, setFileName] = useState('')
  const [filePayload, setFilePayload] = useState<{ content?: string; base64?: string; filename: string } | null>(null)
  const [preview, setPreview] = useState<ImportPreview | null>(null)
  const [commitResult, setCommitResult] = useState<ImportCommit | null>(null)
  const [importBusy, setImportBusy] = useState(false)
  const fileRef = useRef<HTMLInputElement>(null)

  // 截图导入：持仓截图 or 成交截图
  const [shotMode, setShotMode] = useState<'positions' | 'trades'>('positions')
  const [shot, setShot] = useState<ImageExtract | null>(null)
  const [shotResult, setShotResult] = useState<ImageCommitResult | null>(null)
  const [shotBusy, setShotBusy] = useState(false)
  const [shotName, setShotName] = useState('')
  const [removeMissing, setRemoveMissing] = useState(false)
  const [syncCash, setSyncCash] = useState(true)
  const [recordTrades, setRecordTrades] = useState(true)
  const [syncAgents, setSyncAgents] = useState(true)
  const [shotDate, setShotDate] = useState(localToday)
  const shotRef = useRef<HTMLInputElement>(null)
  const shotRequest = useRef(0)
  const shotRows = shot ? [...shot.rows, ...(shot.mode === 'positions' && removeMissing ? shot.missing_rows ?? [] : [])] : []
  const agentPlan = removeMissing ? shot?.agent_plan_full : shot?.agent_plan

  useEffect(() => {
    shotRequest.current += 1
    setShot(null)
    setShotResult(null)
    setShotBusy(false)
    setRemoveMissing(false)
  }, [accountId])

  const selectShotMode = (mode: 'positions' | 'trades') => {
    if (mode === shotMode) return
    shotRequest.current += 1
    setShotMode(mode)
    setShot(null)
    setShotResult(null)
    setShotBusy(false)
    setRemoveMissing(false)
  }

  const loadAccounts = useCallback(async () => {
    try {
      const rows = await fetchAPI<AccountOption[]>('/accounts')
      setAccounts(rows || [])
      setAccountId((prev) => prev ?? rows?.[0]?.id ?? null)
    } catch (e) {
      toast(e instanceof Error ? e.message : '账户列表加载失败', 'error')
    }
  }, [toast])

  useEffect(() => {
    void loadAccounts()
  }, [loadAccounts])

  const createToken = async () => {
    setCreating(true)
    try {
      const created = await patsApi.create({
        name: tokenName.trim() || '手机成交同步',
        scopes: ['trade:write'],
        expires_in_days: 365,
      })
      setToken(created.token)
      toast('同步令牌已创建，明文只显示这一次', 'success')
    } catch (e) {
      toast(e instanceof Error ? e.message : '创建失败', 'error')
    } finally {
      setCreating(false)
    }
  }

  const copy = (value: string) => {
    navigator.clipboard?.writeText(value)
    toast('已复制到剪贴板', 'success')
  }

  const ingest = async (dryRun: boolean) => {
    if (!text.trim()) {
      toast('先粘贴一条成交短信/通知', 'error')
      return
    }
    setTextBusy(true)
    try {
      const result = await syncApi.ingest({
        text: text.trim(),
        account_id: accountId,
        dry_run: dryRun,
      })
      setTextResult(result)
      setParsed(result.parsed || null)
      if (!result.ok) {
        toast(result.reason || result.error || '解析失败', 'error')
        return
      }
      if (dryRun) {
        toast(result.duplicate ? '这笔成交已经记过（重复）' : '解析成功，确认后可记账', 'success')
        return
      }
      if (result.duplicate) {
        toast('这笔成交已经记过，未重复写入', 'success')
      } else {
        toast('已记账', 'success')
        setText('')
        setParsed(null)
        onSynced?.()
      }
    } catch (e) {
      toast(e instanceof Error ? e.message : '请求失败', 'error')
    } finally {
      setTextBusy(false)
    }
  }

  const pickFile = async (file: File) => {
    setFileName(file.name)
    setPreview(null)
    setCommitResult(null)
    const isBinary = /\.(xlsx|xls)$/i.test(file.name)
    const buffer = await file.arrayBuffer()
    const payload = isBinary
      ? { base64: toBase64(buffer), filename: file.name }
      : { content: decodeText(buffer), filename: file.name }
    setFilePayload(payload)
    await runPreview(payload)
  }

  const runPreview = async (payload = filePayload) => {
    if (!payload) return
    setImportBusy(true)
    try {
      const result = await syncApi.preview({ ...payload, account_id: accountId })
      setPreview(result)
      if (!result.summary.total) toast('文件里没有解析到成交行', 'error')
    } catch (e) {
      toast(e instanceof Error ? e.message : '预览失败', 'error')
    } finally {
      setImportBusy(false)
    }
  }

  const commit = async () => {
    if (!filePayload) return
    setImportBusy(true)
    try {
      const result = await syncApi.commit({ ...filePayload, account_id: accountId })
      setCommitResult(result)
      toast(`导入完成：新增 ${result.created}，重复 ${result.duplicate}，失败 ${result.failed}`, 'success')
      setPreview(null)
      onSynced?.()
    } catch (e) {
      toast(e instanceof Error ? e.message : '导入失败', 'error')
    } finally {
      setImportBusy(false)
    }
  }

  const runImagePreview = async (file: File) => {
    if (shotBusy) return
    if (accountId == null) {
      toast('请先选择记账账户', 'error')
      return
    }
    const request = ++shotRequest.current
    setShot(null)
    setShotResult(null)
    setShotName(file.name || '截图')
    setShotBusy(true)
    try {
      const base64 = await imageToBase64(file)
      if (request !== shotRequest.current) return
      if (!base64) {
        toast('图片读取失败，请换一张截图', 'error')
        return
      }
      const result = await syncApi.imagePreview({
        image_base64: base64,
        mode: shotMode,
        account_id: accountId,
      })
      if (request !== shotRequest.current) return
      setShot(result)
      if (result.mode !== shotMode) setShotMode(result.mode)
      setRemoveMissing(false)
      setShotDate(localToday())
      if (!result.ok) {
        toast(result.hint || result.warnings?.[0] || '没识别到数据行', 'error')
      }
    } catch (e) {
      if (request !== shotRequest.current) return
      toast(e instanceof Error ? e.message : '图片识别失败', 'error')
    } finally {
      if (request === shotRequest.current) setShotBusy(false)
    }
  }

  const commitImage = async () => {
    if (!shot || shot.rows.length === 0) return
    setShotBusy(true)
    try {
      const available =
        shot.mode === 'positions' && syncCash ? shot.account_summary?.available : undefined
      const result = await syncApi.imageCommit({
        mode: shot.mode,
        rows: shot.rows,
        account_id: accountId,
        remove_missing: shot.mode === 'positions' ? removeMissing : false,
        available_funds: typeof available === 'number' ? available : undefined,
        record_trades: shot.mode === 'positions' ? recordTrades : false,
        sync_agents: shot.mode === 'positions' ? syncAgents : false,
        missing_rows: shot.mode === 'positions' && removeMissing ? shot.missing_rows : undefined,
        expected_state_hash: shot.expected_state_hash,
        trade_date: shot.mode === 'positions' ? shotDate : undefined,
        account_summary: shot.mode === 'positions' ? shot.account_summary : undefined,
        snapshot_date: shot.mode === 'positions' ? localToday() : undefined,
      })
      setShotResult(result)
      const detail =
        shot.mode === 'positions'
          ? `新建 ${result.created}，更新 ${result.updated ?? 0}，买入 ${result.buy_trades ?? 0} 笔，卖出 ${result.sell_trades ?? 0} 笔，清仓 ${result.closed ?? 0}，失败 ${result.failed ?? 0}${result.removed ? `，清理 ${result.removed}` : ''}${result.cash_updated ? '，已同步可用资金' : ''}${result.snapshot_saved ? '，已保存收盘快照' : ''}`
          : `新增 ${result.created}，重复 ${result.duplicate ?? 0}，失败 ${result.failed ?? 0}`
      toast(`同步完成：${detail}`, 'success')
      setShot(null)
      onSynced?.()
    } catch (e) {
      toast(e instanceof Error ? e.message : '同步失败', 'error')
    } finally {
      setShotBusy(false)
    }
  }

  const updateShotRow = (index: number, patch: Partial<ImageRow>) => {
    setShot((prev) => {
      if (!prev) return prev
      if (index < prev.rows.length) return { ...prev, rows: prev.rows.map((row, i) => i === index ? { ...row, ...patch } : row) }
      return { ...prev, missing_rows: prev.missing_rows?.map((row, i) => i === index - prev.rows.length ? { ...row, ...patch } : row) }
    })
  }

  const onPasteImage = (event: React.ClipboardEvent) => {
    const item = Array.from(event.clipboardData.items).find((entry) => entry.type.startsWith('image/'))
    if (!item) return
    const file = item.getAsFile()
    if (!file) return
    event.preventDefault()
    void runImagePreview(file)
  }

  const onDropImage = (event: React.DragEvent) => {
    event.preventDefault()
    const file = Array.from(event.dataTransfer.files).find((entry) =>
      entry.type.startsWith('image/'),
    )
    if (file) void runImagePreview(file)
  }

  // 弹窗里任意位置 Ctrl+V 都能粘贴截图（不必先点中某个输入框）
  const runImageRef = useRef<(file: File) => void>(() => {})
  runImageRef.current = (file: File) => {
    void runImagePreview(file)
  }
  useEffect(() => {
    const handler = (event: ClipboardEvent) => {
      const items = event.clipboardData?.items
      if (!items) return
      const item = Array.from(items).find((entry) => entry.type.startsWith('image/'))
      const file = item?.getAsFile()
      if (!file) return
      event.preventDefault()
      runImageRef.current(file)
    }
    window.addEventListener('paste', handler)
    return () => window.removeEventListener('paste', handler)
    // runImageRef 每次渲染都会更新，监听只注册一次
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  const curlToken = token || 'pwmcp_你的同步令牌'
  const curl = `curl -X POST '${window.location.origin}/api/portfolio/trades/ingest' \\
  -H 'Authorization: Bearer ${curlToken}' \\
  -H 'Content-Type: application/json' \\
  -d '{"text":"${SAMPLE_TEXT}","account_id":${accountId ?? 1}}'`

  const Wrapper: ElementType = embedded ? 'div' : 'section'
  return (
    <Wrapper
      id={embedded ? undefined : 'sec-sync'}
      className={embedded ? 'space-y-4' : 'card p-4 md:p-6 lg:col-span-12'}
      onPaste={onPasteImage}
    >
      {!embedded && (
        <div className="mb-4 flex items-start gap-2">
          <Smartphone className="mt-0.5 h-4 w-4 shrink-0 text-primary" />
          <div>
            <h3 className="text-[12px] font-medium text-foreground md:text-[13px]">交易同步</h3>
            <p className="mt-1 text-[11px] leading-relaxed text-muted-foreground">
              把手机上的券商成交短信/推送或同花顺/券商导出的交割单同步进账本。写入的是「交易流水」，
              会按同一套费率与成本逻辑更新持仓和可用资金；不会下单。
            </p>
          </div>
        </div>
      )}

      {/* 账户 */}
      <div className="mb-4 flex flex-wrap items-center gap-2 text-[11px]">
        <span className="text-muted-foreground">记账账户</span>
        <select
          aria-label="截图记账账户"
          disabled={shotBusy}
          value={accountId ?? ''}
          onChange={(e) => setAccountId(e.target.value ? Number(e.target.value) : null)}
          className="rounded border bg-background px-2 py-1"
        >
          {accounts.length === 0 && <option value="">还没有账户</option>}
          {accounts.map((a) => (
            <option key={a.id} value={a.id}>
              {a.name}
            </option>
          ))}
        </select>
        <Button variant="ghost" size="sm" className="h-7 px-2" onClick={() => void loadAccounts()}>
          <RefreshCw className="h-3.5 w-3.5" />
        </Button>
        <span className="text-muted-foreground">只有一个账户时可省略 account_id</span>
      </div>

      {/* 令牌 */}
      <div className="mb-4 rounded-lg border border-border/60 bg-muted/20 p-3">
        <div className="flex flex-wrap items-center gap-2">
          <KeyRound className="h-3.5 w-3.5 text-primary" />
          <span className="text-[12px] font-medium">手机同步令牌</span>
          <span className="text-[10px] text-muted-foreground">scope: trade:write，只能写交易流水</span>
        </div>
        <div className="mt-2 flex flex-wrap items-center gap-2">
          <Input
            value={tokenName}
            onChange={(e) => setTokenName(e.target.value)}
            className="h-8 max-w-[220px] text-[12px]"
            placeholder="令牌备注"
          />
          <Button size="sm" className="h-8" onClick={() => void createToken()} disabled={creating}>
            {creating ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : '创建同步令牌'}
          </Button>
          {token && (
            <Button variant="secondary" size="sm" className="h-8" onClick={() => copy(token)}>
              <Copy className="h-3.5 w-3.5" /> 复制明文
            </Button>
          )}
        </div>
        {token && (
          <div className="mt-2 rounded bg-background/70 px-2 py-1 font-mono text-[11px] break-all">
            {token}
            <span className="ml-2 font-sans text-[10px] text-amber-600">只显示这一次，请保存到手机自动化里</span>
          </div>
        )}
        <div className="mt-2 text-[10px] text-muted-foreground">
          已有令牌可在「设置 → MCP 令牌」里查看/吊销；到期时间 365 天。
        </div>
      </div>

      {/* 文本试解析 */}
      <div className="mb-4">
        <div className="mb-1.5 flex items-center gap-2 text-[12px] font-medium">
          <CheckCircle2 className="h-3.5 w-3.5 text-primary" />
          粘贴短信/推送试解析
        </div>
        <textarea
          value={text}
          onChange={(e) => setText(e.target.value)}
          rows={3}
          placeholder={SAMPLE_TEXT}
          className="w-full rounded-lg border border-border bg-background px-2.5 py-2 text-[12px] leading-relaxed"
        />
        <div className="mt-2 flex flex-wrap items-center gap-2">
          <Button size="sm" variant="secondary" className="h-8" onClick={() => void ingest(true)} disabled={textBusy}>
            {textBusy ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : '解析预览'}
          </Button>
          <Button
            size="sm"
            className="h-8"
            onClick={() => void ingest(false)}
            disabled={textBusy || !parsed?.ok}
          >
            确认记账
          </Button>
          {textResult?.duplicate && <span className="text-[11px] text-amber-600">这笔已经记过</span>}
          {textResult && !textResult.ok && (
            <span className="text-[11px] text-stock-down">{textResult.reason || textResult.error}</span>
          )}
        </div>

        {parsed && (
          <div className="mt-2 rounded-lg border border-border/60 bg-background/50 p-2.5 text-[11px]">
            <div className="grid grid-cols-2 gap-x-3 gap-y-1 sm:grid-cols-4">
              <div>
                <span className="text-muted-foreground">方向：</span>
                {parsed.action === 'buy' ? '买入' : parsed.action === 'sell' ? '卖出' : '--'}
              </div>
              <div>
                <span className="text-muted-foreground">代码：</span>
                {parsed.symbol || '--'}
              </div>
              <div>
                <span className="text-muted-foreground">名称：</span>
                {parsed.name || '--'}
              </div>
              <div>
                <span className="text-muted-foreground">日期：</span>
                {parsed.trade_date}
                {parsed.time ? ` ${parsed.time}` : ''}
              </div>
              <div>
                <span className="text-muted-foreground">数量：</span>
                {parsed.quantity}
              </div>
              <div>
                <span className="text-muted-foreground">价格：</span>
                {parsed.price}
              </div>
              <div>
                <span className="text-muted-foreground">费用：</span>
                {parsed.fees?.total ?? 0}
              </div>
              <div>
                <span className="text-muted-foreground">置信度：</span>
                {Math.round((parsed.confidence || 0) * 100)}%
              </div>
            </div>
            {parsed.warnings?.length > 0 && (
              <div className="mt-1 flex items-start gap-1 text-[10px] text-amber-600">
                <AlertTriangle className="mt-0.5 h-3 w-3 shrink-0" />
                {parsed.warnings.join('；')}
              </div>
            )}
          </div>
        )}
      </div>

      {/* 交割单导入 */}
      <div>
        <div className="mb-1.5 flex items-center gap-2 text-[12px] font-medium">
          <FileSpreadsheet className="h-3.5 w-3.5 text-primary" />
          交割单导入
        </div>
        <div className="flex flex-wrap items-center gap-2 text-[11px]">
          <input
            ref={fileRef}
            type="file"
            accept=".csv,.txt,.tsv,.xls,.xlsx"
            className="hidden"
            onChange={(e) => {
              const file = e.target.files?.[0]
              if (file) void pickFile(file)
              e.target.value = ''
            }}
          />
          <Button size="sm" variant="secondary" className="h-8" onClick={() => fileRef.current?.click()}>
            <Upload className="h-3.5 w-3.5" /> 选择文件
          </Button>
          {fileName && <span className="text-muted-foreground">{fileName}</span>}
          <Button
            size="sm"
            variant="ghost"
            className="h-8"
            onClick={() => void runPreview()}
            disabled={!filePayload || importBusy}
          >
            <RefreshCw className="h-3.5 w-3.5" /> 重新预览
          </Button>
          <Button size="sm" className="h-8" onClick={() => void commit()} disabled={!preview || importBusy}>
            确认导入
          </Button>
          {importBusy && <Loader2 className="h-3.5 w-3.5 animate-spin text-muted-foreground" />}
        </div>
        <div className="mt-1 text-[10px] text-muted-foreground">
          支持 CSV/TSV、xlsx 与「伪装成 xls 的 HTML 表格」；老式二进制 .xls 需要服务器装有 xlrd，失败时请另存为 CSV。
          导入按成交时间排序，重复行自动跳过。
        </div>

        {preview && (
          <div className="mt-2">
            <div className="flex flex-wrap gap-2 text-[11px]">
              <span className="rounded bg-accent/40 px-1.5 py-0.5">共 {preview.summary.total} 行</span>
              <span className="rounded bg-stock-up/15 px-1.5 py-0.5 text-stock-up">
                可导入 {preview.summary.ok + preview.summary.new_stock}
              </span>
              <span className="rounded bg-amber-500/15 px-1.5 py-0.5 text-amber-600">
                重复 {preview.summary.duplicate}
              </span>
              <span className="rounded bg-stock-down/15 px-1.5 py-0.5 text-stock-down">
                跳过 {preview.summary.invalid}
              </span>
            </div>
            <div className="mt-1.5 max-h-64 overflow-auto rounded border border-border/50">
              <table className="w-full text-[11px]">
                <thead className="sticky top-0 bg-muted/60 text-[10px] text-muted-foreground">
                  <tr>
                    <th className="px-2 py-1 text-left font-normal">行</th>
                    <th className="px-2 py-1 text-left font-normal">日期</th>
                    <th className="px-2 py-1 text-left font-normal">代码</th>
                    <th className="px-2 py-1 text-left font-normal">名称</th>
                    <th className="px-2 py-1 text-left font-normal">方向</th>
                    <th className="px-2 py-1 text-right font-normal">数量</th>
                    <th className="px-2 py-1 text-right font-normal">价格</th>
                    <th className="px-2 py-1 text-right font-normal">费用</th>
                    <th className="px-2 py-1 text-left font-normal">状态</th>
                  </tr>
                </thead>
                <tbody>
                  {preview.rows.map((row) => (
                    <tr key={`${row.line}-${row.external_id}-${row.symbol}`} className="border-t border-border/40">
                      <td className="px-2 py-0.5 text-muted-foreground">{row.line}</td>
                      <td className="px-2 py-0.5">{row.trade_date}</td>
                      <td className="px-2 py-0.5 font-mono">{row.symbol}</td>
                      <td className="px-2 py-0.5">{row.name}</td>
                      <td className="px-2 py-0.5">
                        {row.action === 'buy' ? '买入' : row.action === 'sell' ? '卖出' : '--'}
                      </td>
                      <td className="px-2 py-0.5 text-right">{row.quantity}</td>
                      <td className="px-2 py-0.5 text-right">{row.price}</td>
                      <td className="px-2 py-0.5 text-right">{row.fees?.total ?? 0}</td>
                      <td className="px-2 py-0.5">
                        <span className={`rounded px-1 py-0.5 text-[10px] ${statusChip(row.status)}`}>
                          {STATUS_LABEL[row.status] || row.status}
                        </span>
                        {row.message && <span className="ml-1 text-[10px] text-muted-foreground">{row.message}</span>}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        )}

        {commitResult && (
          <div className="mt-2 rounded border border-border/60 bg-muted/20 p-2 text-[11px]">
            导入完成：新增 {commitResult.created}，重复 {commitResult.duplicate}，失败 {commitResult.failed}。
            {commitResult.failed > 0 && (
              <span className="ml-1 text-stock-down">
                {commitResult.results.filter((r) => r.status === 'error').slice(0, 2).map((r) => `第${r.line}行：${r.message}`).join('；')}
              </span>
            )}
          </div>
        )}
      </div>

      {/* 截图导入：持仓 / 成交 */}
      <div className="mt-4 rounded-lg border border-border/60 p-3">
        <div className="mb-2 flex flex-wrap items-center gap-2">
          <ImagePlus className="h-3.5 w-3.5 text-primary" />
          <span className="text-[12px] font-medium">截图导入</span>
          <span className="text-[10px] text-muted-foreground">AI 识别，预览后同步</span>
          <div className="ml-auto flex overflow-hidden rounded border border-border text-[10px]">
            <button
              type="button"
              className={`px-2 py-1 ${shotMode === 'positions' ? 'bg-primary text-primary-foreground' : 'text-muted-foreground'}`}
              disabled={shotBusy}
              onClick={() => selectShotMode('positions')}
            >
              持仓截图
            </button>
            <button
              type="button"
              className={`px-2 py-1 ${shotMode === 'trades' ? 'bg-primary text-primary-foreground' : 'text-muted-foreground'}`}
              disabled={shotBusy}
              onClick={() => selectShotMode('trades')}
            >
              成交截图
            </button>
          </div>
        </div>
        <div className="flex flex-wrap items-center gap-2 text-[11px]">
          <input
            ref={shotRef}
            type="file"
            accept="image/*"
            className="hidden"
            onChange={(e) => {
              const file = e.target.files?.[0]
              if (file) void runImagePreview(file)
              e.target.value = ''
            }}
          />
          <Button
            size="sm"
            variant="secondary"
            className="h-8"
            disabled={shotBusy}
            onClick={() => shotRef.current?.click()}
          >
            <ImagePlus className="h-3.5 w-3.5" /> 选择截图
          </Button>
          <span className="text-[10px] text-muted-foreground">手机可从相册/相机选；电脑可拖拽或 Ctrl+V 粘贴</span>
          {shotName && <span className="text-[10px] text-muted-foreground">{shotName}</span>}
          {shotBusy && <Loader2 className="h-3.5 w-3.5 animate-spin text-muted-foreground" />}
        </div>
        <div
          role="button"
          tabIndex={0}
          onClick={() => shotRef.current?.click()}
          onPaste={onPasteImage}
          onDrop={onDropImage}
          onDragOver={(event) => event.preventDefault()}
          onKeyDown={(event) => {
            if (event.key === 'Enter' || event.key === ' ') shotRef.current?.click()
          }}
          className="mt-2 cursor-pointer rounded-lg border border-dashed border-border/70 bg-muted/10 px-3 py-3 text-center text-[10px] text-muted-foreground transition-colors hover:border-primary/50 hover:text-primary"
        >
          拖拽截图到这里，或点这里选择；弹窗内任意位置按 Ctrl+V 也能粘贴
        </div>
        <div className="mt-1 text-[10px] leading-relaxed text-muted-foreground">
          截图会发送给你配置的 AI 视觉模型。AI 会先判断截图类型，选错模式时自动切换到持仓/成交预览；持仓截图按差异同步并可生成估算流水、同步可用资金、让 Agent 跟随持仓，成交截图按逐笔流水导入。
        </div>

        {shot?.warnings?.length ? (
          <div className="mt-1 flex items-start gap-1 text-[10px] text-amber-600">
            <AlertTriangle className="mt-0.5 h-3 w-3 shrink-0" />
            {shot.warnings.join('；')}
          </div>
        ) : null}

        {shot?.auto_switched && (
          <div className="mt-1 text-[10px] text-sky-600">
            已自动识别为{shot.mode === 'trades' ? '成交截图' : '持仓截图'}，并切换到对应预览。
          </div>
        )}

        {shot?.mode === 'positions' && shot.account_summary && (
          <div className="mt-2 grid grid-cols-2 gap-x-3 gap-y-1 rounded border border-border/60 bg-background/50 p-2 text-[11px] sm:grid-cols-4">
            <div>
              <span className="text-muted-foreground">券商：</span>
              {shot.account_summary.broker || '--'}
            </div>
            <div>
              <span className="text-muted-foreground">总资产：</span>
              {moneyText(shot.account_summary.total_assets)}
            </div>
            <div>
              <span className="text-muted-foreground">总市值：</span>
              {moneyText(shot.account_summary.market_value)}
            </div>
            <div>
              <span className="text-muted-foreground">可用：</span>
              {moneyText(shot.account_summary.available)}
            </div>
            <div>
              <span className="text-muted-foreground">可取：</span>
              {moneyText(shot.account_summary.withdrawable)}
            </div>
            <div>
              <span className="text-muted-foreground">浮动盈亏：</span>
              {moneyText(shot.account_summary.floating_pnl)}
            </div>
            <div>
              <span className="text-muted-foreground">当日盈亏：</span>
              {moneyText(shot.account_summary.daily_pnl)}
              {shot.account_summary.daily_pnl_pct != null
                ? `（${moneyText(shot.account_summary.daily_pnl_pct)}%）`
                : ''}
            </div>
            <div>
              <span className="text-muted-foreground">仓位：</span>
              {shot.account_summary.position_ratio != null
                ? `${moneyText(shot.account_summary.position_ratio)}%`
                : '--'}
            </div>
          </div>
        )}

        {shot && shot.rows.length > 0 && (
          <div className="mt-2">
            <div className="flex flex-wrap items-center gap-2 text-[11px]">
              <span className="rounded bg-accent/40 px-1.5 py-0.5">识别 {shot.rows.length} 行</span>
              {shot.mode === 'positions' ? (
                <>
                  <span className="rounded bg-stock-up/15 px-1.5 py-0.5 text-stock-up">
                    新建 {shot.summary.create ?? 0}
                  </span>
                  <span className="rounded bg-stock-up/15 px-1.5 py-0.5 text-stock-up">
                    加仓 {shot.summary.add ?? 0}
                  </span>
                  <span className="rounded bg-stock-down/15 px-1.5 py-0.5 text-stock-down">
                    减仓 {shot.summary.reduce ?? 0}
                  </span>
                  {(shot.summary.update ?? 0) > 0 && (
                    <span className="rounded bg-amber-500/15 px-1.5 py-0.5 text-amber-600">
                      成本更新 {shot.summary.update}
                    </span>
                  )}
                  <span className="rounded bg-accent/40 px-1.5 py-0.5 text-muted-foreground">
                    无变化 {shot.summary.unchanged ?? 0}
                  </span>
                  <span className="rounded bg-stock-down/15 px-1.5 py-0.5 text-stock-down">
                    清仓 {shot.summary.close ?? 0}
                  </span>
                  <span className="rounded bg-sky-500/15 px-1.5 py-0.5 text-sky-600">
                    新建自选 {shot.summary.new_stock ?? 0}
                  </span>
                </>
              ) : (
                <>
                  <span className="rounded bg-stock-up/15 px-1.5 py-0.5 text-stock-up">
                    可导入 {shot.summary.ok ?? 0}
                  </span>
                  <span className="rounded bg-amber-500/15 px-1.5 py-0.5 text-amber-600">
                    重复 {shot.summary.duplicate ?? 0}
                  </span>
                  <span className="rounded bg-stock-down/15 px-1.5 py-0.5 text-stock-down">
                    跳过 {shot.summary.invalid ?? 0}
                  </span>
                </>
              )}
              <div className="ml-auto flex flex-wrap items-center gap-2">
                <Button
                  size="sm"
                  className="h-8"
                  disabled={shotBusy || shot.rows.length === 0}
                  onClick={() => void commitImage()}
                >
                  确认同步
                </Button>
              </div>
            </div>
            {shot.mode === 'positions' && (
              <fieldset disabled={shotBusy} className="mt-1.5 flex flex-wrap items-center gap-x-4 gap-y-1 text-[10px] text-muted-foreground">
                <label className="flex items-center gap-1">
                  <input type="checkbox" checked={syncCash} onChange={(e) => setSyncCash(e.target.checked)} />
                  同步可用资金
                  {shot.account_summary?.available != null
                    ? `（设为 ${moneyText(shot.account_summary.available)}）`
                    : '（截图未识别到）'}
                </label>
                <label className="flex items-center gap-1">
                  <input
                    type="checkbox"
                    checked={recordTrades}
                    onChange={(e) => setRecordTrades(e.target.checked)}
                  />
                  按变动生成流水（新建/加仓/减仓/清仓）
                </label>
                <label className="flex items-center gap-1">
                  <input
                    type="checkbox"
                    checked={removeMissing}
                    onChange={(e) => setRemoveMissing(e.target.checked)}
                  />
                  清仓截图中未出现的持仓（仅完整持仓截图勾选）
                </label>
                <label className="flex items-center gap-1">
                  <input type="checkbox" checked={syncAgents} onChange={(e) => setSyncAgents(e.target.checked)} />
                  Agent 跟随持仓同步
                </label>
                {recordTrades && <label className="flex items-center gap-1">
                  变动记账日期
                  <input type="date" aria-label="变动记账日期" value={shotDate} max={localToday()} onChange={(e) => setShotDate(e.target.value)} className="rounded border border-border bg-background px-1 py-0.5" />
                </label>}
              </fieldset>
            )}
            {shot.mode === 'positions' && <p className="mt-1 text-[10px] text-muted-foreground">收盘快照按同步当天保存；变动记账日期仅影响估算流水的成交日期。</p>}
            {shot.mode === 'positions' && <div className="mt-2 space-y-1 text-[11px] text-muted-foreground">
              {recordTrades && <p><span className="font-medium text-amber-600">估算流水：</span>持仓差额只生成一笔估算买卖，无法还原期间的逐笔成交。卖价默认取截图现价，截图未提供时必须手动填写；费用可逐笔修改，盈亏按“（卖价－原持仓成本）× 数量－费用”估算，并标注为「持仓截图估算」，不代表券商实际成交与盈亏。需要真实成交请用“成交截图”。</p>}
              {!removeMissing && !!shot.missing_rows?.length && <p>另有 {shot.missing_rows.length} 只原持仓未出现在截图中，当前保留。整张换仓截图请勾选上方“清仓截图中未出现的持仓”。</p>}
              {syncAgents && agentPlan && <div role="region" aria-label="Agent 同步预览" className="rounded border border-border bg-background p-2">
                <p className="font-medium text-foreground">Agent 同步预览：新绑定 {agentPlan.attach.length}，解除 {agentPlan.detach.length}，保留 {agentPlan.retained.length}</p>
                {agentPlan.attach.map(item => <p key={`a-${item.symbol}-${item.agent_name}`}>绑定 {item.name}（{item.symbol}）· {item.agent_name}</p>)}
                {agentPlan.detach.map(item => <p key={`d-${item.symbol}-${item.agent_name}`}>解除 {item.name}（{item.symbol}）· {item.agent_name}</p>)}
                {agentPlan.retained.map(item => <p key={`r-${item.symbol}-${item.agent_name}`}>{item.name} · {item.agent_name}：{item.reason}</p>)}
                {agentPlan.warnings.map(message => <p key={message} className="text-amber-600">{message}</p>)}
                <p>保留调度、模型与通知配置；新股票已有的配置优先保留。其他账户仍持有的旧股票继续绑定。</p>
              </div>}
            </div>}
            <div className="mt-1.5 max-h-64 overflow-auto rounded border border-border/50">
              <table className="w-full text-[11px]">
                <thead className="sticky top-0 bg-background text-[10px] text-muted-foreground">
                  {shot.mode === 'positions' ? (
                    <tr>
                      <th className="px-2 py-1 text-left font-normal">代码</th>
                      <th className="px-2 py-1 text-left font-normal">名称</th>
                      <th className="px-2 py-1 text-right font-normal">当前→截图</th>
                      <th className="px-2 py-1 text-right font-normal">变动</th>
                      <th className="px-2 py-1 text-right font-normal">成本/现价</th>
                      <th className="px-2 py-1 text-right font-normal">卖价/推算价（可改）</th>
                      <th className="px-2 py-1 text-right font-normal">费用（可改）</th>
                      <th className="px-2 py-1 text-right font-normal">估算盈亏</th>
                      <th className="px-2 py-1 text-left font-normal">状态</th>
                    </tr>
                  ) : (
                    <tr>
                      <th className="px-2 py-1 text-left font-normal">日期</th>
                      <th className="px-2 py-1 text-left font-normal">代码</th>
                      <th className="px-2 py-1 text-left font-normal">名称</th>
                      <th className="px-2 py-1 text-left font-normal">方向</th>
                      <th className="px-2 py-1 text-right font-normal">数量</th>
                      <th className="px-2 py-1 text-right font-normal">价格</th>
                      <th className="px-2 py-1 text-right font-normal">费用</th>
                      <th className="px-2 py-1 text-left font-normal">状态</th>
                    </tr>
                  )}
                </thead>
                <tbody>
                  {shotRows.map((row, index) =>
                    shot.mode === 'positions' ? (
                      <tr key={`p-${row.symbol}-${index}`} className="border-t border-border/40">
                        <td className="px-2 py-0.5 font-mono">{row.symbol}</td>
                        <td className={`px-2 py-0.5 ${row.closing ? 'text-muted-foreground' : ''}`}>
                          {row.name}{row.missing && <span className="ml-1 text-amber-600">截图未出现</span>}
                        </td>
                        <td className="px-2 py-0.5 text-right text-muted-foreground">
                          {row.current_quantity ?? '--'} → {row.quantity}
                          {row.available != null ? `/${row.available}` : ''}
                        </td>
                        <td
                          className={`px-2 py-0.5 text-right ${
                            (row.delta ?? 0) > 0
                              ? 'text-stock-up'
                              : (row.delta ?? 0) < 0
                                ? 'text-stock-down'
                                : 'text-muted-foreground'
                          }`}
                        >
                          {row.closing
                            ? '清仓'
                            : row.delta
                              ? `${row.delta > 0 ? '+' : ''}${row.delta}`
                              : '--'}
                        </td>
                        <td className="px-2 py-0.5 text-right">
                          {row.cost_price} / {row.last_price ?? '--'}
                        </td>
                        <td className="px-2 py-0.5 text-right">
                          {row.trade_action ? (
                            <input
                              type="number"
                              aria-label={`${row.name || row.symbol}记账价格`}
                              disabled={shotBusy}
                              step="0.001"
                              value={row.trade_price ?? ''}
                              onChange={(e) =>
                                updateShotRow(index, {
                                  trade_price: e.target.value === '' ? null : Number(e.target.value),
                                  price_source: 'manual',
                                })
                              }
                              className="w-16 rounded border border-border bg-background px-1 py-0.5 text-right text-[11px]"
                            />
                          ) : (
                            <span className="text-muted-foreground">--</span>
                          )}
                          {row.trade_action && (
                            <div className="text-[10px] text-muted-foreground">
                              {PRICE_SOURCE[row.price_source || ''] || (row.trade_price ? '估算价' : '待核对卖价')}
                            </div>
                          )}
                        </td>
                        <td className="px-2 py-0.5 text-right">
                          {row.trade_action ? (
                            <input
                              type="number"
                              min="0"
                              step="0.01"
                              aria-label={`${row.name || row.symbol}记账费用`}
                              disabled={shotBusy}
                              value={row.trade_fee ?? 0}
                              onChange={(e) => {
                                const next = Number(e.target.value)
                                updateShotRow(index, {
                                  trade_fee: Number.isFinite(next) && next >= 0 ? next : 0,
                                })
                              }}
                              className="w-16 rounded border border-border bg-background px-1 py-0.5 text-right text-[11px]"
                            />
                          ) : (
                            <span className="text-muted-foreground">--</span>
                          )}
                        </td>
                        <td className="px-2 py-0.5 text-right">
                          {row.trade_action === 'sell' ? (
                            estimatedSellPnl(row) == null ? (
                              <span className="text-[10px] text-amber-600">
                                {row.trade_price ? '成本未知' : '需填卖价'}
                              </span>
                            ) : (
                              <span className="whitespace-nowrap">
                                <span
                                  className={`font-mono ${
                                    estimatedSellPnl(row)! >= 0 ? 'text-stock-up' : 'text-stock-down'
                                  }`}
                                >
                                  {signedMoney(estimatedSellPnl(row)!)}
                                </span>
                                <span className="ml-1 rounded bg-amber-500/15 px-1 py-0.5 text-[10px] text-amber-600">
                                  估算
                                </span>
                              </span>
                            )
                          ) : (
                            <span className="text-muted-foreground">--</span>
                          )}
                        </td>
                        <td className="px-2 py-0.5">
                          <span
                            className={`rounded px-1 py-0.5 text-[10px] ${
                              POSITION_STATUS_CHIP[row.status || ''] || 'bg-accent/40 text-muted-foreground'
                            }`}
                          >
                            {POSITION_STATUS_LABEL[row.status || ''] || row.status || '--'}
                          </span>
                        </td>
                      </tr>
                    ) : (
                      <tr key={`t-${row.symbol}-${index}`} className="border-t border-border/40">
                        <td className="px-2 py-0.5">{row.trade_date}</td>
                        <td className="px-2 py-0.5 font-mono">{row.symbol}</td>
                        <td className="px-2 py-0.5">{row.name}</td>
                        <td className="px-2 py-0.5">
                          {row.action === 'buy' ? '买入' : row.action === 'sell' ? '卖出' : '--'}
                        </td>
                        <td className="px-2 py-0.5 text-right">{row.quantity}</td>
                        <td className="px-2 py-0.5 text-right">{row.price}</td>
                        <td className="px-2 py-0.5 text-right">{row.fees?.total ?? 0}</td>
                        <td className="px-2 py-0.5">
                          <span className={`rounded px-1 py-0.5 text-[10px] ${statusChip(row.status || '')}`}>
                            {STATUS_LABEL[row.status || ''] || row.status || '--'}
                          </span>
                          {row.message && (
                            <span className="ml-1 text-[10px] text-muted-foreground">{row.message}</span>
                          )}
                        </td>
                      </tr>
                    ),
                  )}
                </tbody>
              </table>
            </div>
          </div>
        )}

        {shotResult && (
          <div className="mt-2 rounded border border-border/60 bg-muted/20 p-2 text-[11px]">
            {shotResult.mode === 'positions'
              ? `持仓同步完成：新建 ${shotResult.created}，更新 ${shotResult.updated ?? 0}，买入流水 ${shotResult.buy_trades ?? 0} 笔，卖出流水 ${shotResult.sell_trades ?? 0} 笔，清仓 ${shotResult.closed ?? 0}，失败 ${shotResult.failed ?? 0}${shotResult.removed ? `，清理 ${shotResult.removed}` : ''}${shotResult.snapshot_saved ? '，已保存当日收盘快照' : ''}。`
              : `成交同步完成：新增 ${shotResult.created}，重复 ${shotResult.duplicate ?? 0}，失败 ${shotResult.failed ?? 0}。`}
            {shotResult.mode === 'positions' && shotResult.cash_updated ? ' 可用资金已更新。' : ''}
            {shotResult.agents && <p>Agent：新绑定 {shotResult.agents.attached}，解除 {shotResult.agents.detached}，保留 {shotResult.agents.retained}。{shotResult.agents.warnings.join('；')}</p>}
          </div>
        )}
      </div>

      {/* curl 示例 */}
      <div className="mt-4">
        <div className="mb-1 text-[11px] font-medium">手机/电脑转发示例（curl）</div>
        <pre className="overflow-auto whitespace-pre-wrap break-all rounded-lg border border-border/60 bg-muted/30 p-2.5 text-[10px] leading-relaxed">
{curl}
        </pre>
        <div className="mt-1 flex items-center gap-2 text-[10px] text-muted-foreground">
          <Button variant="ghost" size="sm" className="h-6 px-1.5 text-[10px]" onClick={() => copy(curl)}>
            <Copy className="h-3 w-3" /> 复制
          </Button>
          iOS/Android 的自动化步骤见 docs/trade-sync-guide.md。
        </div>
      </div>
    </Wrapper>
  )
}
