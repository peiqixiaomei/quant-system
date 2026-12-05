/**
 * 请求层：只消费后端 API，不直连数据库。
 * 统一处理超时、HTTP 错误、非 JSON 响应，抛 ApiError 供页面区分空态/错误态。
 * 错误响应体（FastAPI detail）会尽量提取为可读文案，页面原样展示，不吞。
 */
import type {
  AlertListResponse,
  BreadthResponse,
  DailyResponse,
  HealthResponse,
  LatestTradeDate,
  PaperOrdersResponse,
  PaperPnl,
  ReportBundle,
  ReportList,
  ReportType,
  Signal,
  SignalRunResponse,
} from './types'

/** /alerts 查询参数（契约 query params，全部可选）。 */
export interface AlertQuery {
  date?: string
  start?: string
  end?: string
  rule_id?: string
  symbol?: string
  limit?: number
}

const BASE = '/api'
const TIMEOUT_MS = 20_000

export class ApiError extends Error {
  constructor(
    message: string,
    readonly status: number,
    readonly path: string,
    readonly detail?: unknown,
  ) {
    super(message)
    this.name = 'ApiError'
  }
}

/** 从 FastAPI 错误体里提取可读文案：detail 可能是 str 或 [{loc,msg,type}]。 */
function extractDetail(body: unknown): string {
  if (!body || typeof body !== 'object') return ''
  const detail = (body as { detail?: unknown }).detail
  if (typeof detail === 'string') return detail
  if (Array.isArray(detail)) {
    return detail
      .map((d) => {
        if (d && typeof d === 'object') {
          const item = d as { loc?: unknown[]; msg?: string }
          const loc = Array.isArray(item.loc) ? item.loc.join('.') : ''
          return loc ? `${loc}: ${item.msg ?? ''}` : (item.msg ?? '')
        }
        return String(d)
      })
      .filter(Boolean)
      .join('; ')
  }
  return ''
}

async function parseBody(res: Response): Promise<unknown> {
  const text = await res.text()
  if (!text) return null
  try {
    return JSON.parse(text)
  } catch {
    return text
  }
}

async function request<T>(
  path: string,
  opts: { params?: Record<string, string>; method?: string; body?: unknown } = {},
): Promise<T> {
  const url = new URL(BASE + path, window.location.origin)
  for (const [k, v] of Object.entries(opts.params ?? {})) url.searchParams.set(k, v)

  const ctrl = new AbortController()
  const timer = setTimeout(() => ctrl.abort(), TIMEOUT_MS)
  const init: RequestInit = { signal: ctrl.signal, method: opts.method ?? 'GET' }
  if (opts.body !== undefined) {
    init.headers = { 'Content-Type': 'application/json' }
    init.body = JSON.stringify(opts.body)
  }
  try {
    const res = await fetch(url.pathname + url.search, init)
    if (!res.ok) {
      const body = await parseBody(res)
      const detail = extractDetail(body)
      throw new ApiError(detail ? `HTTP ${res.status} · ${detail}` : `HTTP ${res.status}`, res.status, path, body)
    }
    return (await res.json()) as T
  } catch (e) {
    if (e instanceof ApiError) throw e
    if (e instanceof DOMException && e.name === 'AbortError') {
      throw new ApiError('请求超时', 0, path)
    }
    throw new ApiError(e instanceof Error ? e.message : String(e), 0, path)
  } finally {
    clearTimeout(timer)
  }
}

export const api = {
  health: () => request<HealthResponse>('/health'),

  breadth: (date: string) => request<BreadthResponse>('/market/breadth', { params: { date } }),

  /**
   * GET /market/daily —— 分页：limit=null 表示不分页（不传 limit）；
   * 只传 offset 时后端 limit 缺省 10000。
   */
  daily: (code: string, opts: { start?: string; end?: string; limit?: number | null; offset?: number } = {}) => {
    const params: Record<string, string> = { code }
    if (opts.start) params.start = opts.start
    if (opts.end) params.end = opts.end
    if (opts.limit !== null && opts.limit !== undefined) params.limit = String(opts.limit)
    if (opts.offset !== undefined) params.offset = String(opts.offset)
    return request<DailyResponse>('/market/daily', { params })
  },

  /** GET /market/latest-trade-date —— 库内最新交易日，has_data=false 表示库空。 */
  latestTradeDate: () => request<LatestTradeDate>('/market/latest-trade-date'),

  signals: () => request<Signal[]>('/signals'),

  /** POST /signals/{id}/run —— body: { date, params } */
  signalRun: (id: string, body: { date: string; params?: Record<string, unknown> }) =>
    request<SignalRunResponse>(`/signals/${encodeURIComponent(id)}/run`, {
      method: 'POST',
      body: { date: body.date, params: body.params ?? {} },
    }),

  /**
   * GET /alerts —— 收盘后批量预警结果。
   * 契约参数：date / start / end / rule_id / symbol / limit；空值不发送。
   */
  alerts: (params: AlertQuery = {}) => {
    const q: Record<string, string> = {}
    if (params.date) q.date = params.date
    if (params.start) q.start = params.start
    if (params.end) q.end = params.end
    if (params.rule_id) q.rule_id = params.rule_id
    if (params.symbol) q.symbol = params.symbol
    if (params.limit !== undefined) q.limit = String(params.limit)
    return request<AlertListResponse>('/alerts', { params: q })
  },

  /** GET /paper/accounts/{id}/orders */
  paperOrders: (accountId: string) =>
    request<PaperOrdersResponse>(`/paper/accounts/${encodeURIComponent(accountId)}/orders`),

  /**
   * GET /paper/accounts/{id}/pnl —— date 为估值日，缺省不传（后端取最新交易日）。
   * 503 表示行情库无可用数据、无法估值。
   */
  paperPnl: (accountId: string, date?: string) => {
    const params: Record<string, string> = {}
    if (date) params.date = date
    return request<PaperPnl>(`/paper/accounts/${encodeURIComponent(accountId)}/pnl`, { params })
  },

  /** GET /reports —— report_type 过滤（daily_review / research），limit 可选。 */
  reports: (opts: { report_type?: ReportType; limit?: number } = {}) => {
    const params: Record<string, string> = {}
    if (opts.report_type) params.report_type = opts.report_type
    if (opts.limit !== undefined) params.limit = String(opts.limit)
    return request<ReportList>('/reports', { params })
  },

  /** GET /reports/{date} —— 某交易日已落库报告；无记录时 count=0、source=missing。 */
  report: (date: string) => request<ReportBundle>(`/reports/${encodeURIComponent(date)}`),
}
