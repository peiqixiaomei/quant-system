/**
 * 契约类型：对齐 contracts/openapi.yaml v0.3 + 后端实际返回。
 * 仅描述前端消费到的字段，不臆造后端未声明的业务计算。
 */

export type SignalStatus = 'draft' | 'backtested' | 'retired'

/** 参数声明：signals/base.py 的 params spec。 */
export interface ParamSpec {
  type: 'int' | 'float' | 'bool' | 'str'
  default?: unknown
  min?: number
  max?: number
  choices?: string[]
}

/**
 * GET /signals 实际返回字段（backend/app/signals_api.py `_LIST_FIELDS`）：
 * id / name / status / version / params / disclaimer。
 * 后端不返回 as_of_rule / output / sample_gate —— 不声明、不渲染、不伪造。
 */
export interface Signal {
  id: string
  name: string
  status: SignalStatus
  version: string
  params: Record<string, ParamSpec>
  disclaimer: string
}

export interface HealthResponse {
  status: string
  db: string
  backend?: string
  stock_daily_rows?: number
  source?: string
  source_db?: string
  tables?: Record<string, number>
}

/**
 * /market/breadth：11 档，左闭右开，合计 = sample。
 * 另含真实涨跌家数（pct_chg >0 / <0 / =0 / NULL），与 11 档口径不同、互不影响：
 * up_count + down_count + flat_count === sample，再加 null_count === 当日全部行数。
 */
export interface BreadthResponse {
  date: string
  sample: number
  source: string
  buckets: Record<string, number>
  sum_matches_sample: boolean
  up_count: number
  down_count: number
  flat_count: number
  null_count: number
}

export interface DailyRow {
  code: string
  trade_date: string
  open: number | null
  high: number | null
  low: number | null
  close: number | null
  pre_close: number | null
  pct_chg: number | null
  volume: number | null
  amount: number | null
  is_st?: number | boolean | null
}

export interface DailyResponse {
  code: string
  count: number
  source: string
  rows: DailyRow[]
}

/* ------------------------------------------------------------ /signals/{id}/run */

export interface SignalRunHit {
  code: string
  trade_date: string
  direction: number
  score: number | null
  reason: string
}

/** RunResult.to_dict()，status 可为 ok / no_data / data_unavailable 等。 */
export interface SignalRunResponse {
  signal_id: string
  signal_version: string
  trade_date: string
  status: string
  disclaimer: string
  params: Record<string, unknown>
  count: number
  results: SignalRunHit[]
  /** no_data 时含 reason；data_unavailable 时含 error。原样展示，不美化。 */
  meta: Record<string, unknown>
}

/* -------------------------------------------------------------------- /alerts */

/**
 * GET /alerts 返回的 alert 行（contracts/openapi.yaml v0.4 `Alert`）。
 * severity 取值域为 alerts/base.py SEVERITIES：info|low|medium|high。
 * evidence / params 为后端反序列化后的对象，原样展示。
 */
export interface Alert {
  alert_id: string
  rule_id: string
  rule_version: string
  trade_date: string
  symbol: string
  severity: 'info' | 'low' | 'medium' | 'high'
  evidence_key: string
  reason: string
  evidence: Record<string, unknown>
  params: Record<string, unknown>
  disclaimer: string
}

/**
 * GET /alerts 响应（contracts/openapi.yaml v0.4 `AlertList`）。
 * source=missing 表示预警库不存在（尚未跑过批量），是空态而非错误。
 */
export interface AlertListResponse {
  count: number
  source: 'db' | 'missing'
  store: string
  disclaimer: string
  alerts: Alert[]
}

/* -------------------------------------------------------------- /paper/accounts */

export interface PaperAccount {
  account_id: string
  name: string
  cash: number
  created_at: string
}

export interface PaperOrder {
  order_id: string
  account_id: string
  code: string
  side: 'buy' | 'sell'
  qty: number
  price: number
  status: string
  trade_date: string
  created_at: string
}

export interface PaperPosition {
  account_id: string
  code: string
  qty: number
  avg_cost: number
}

export interface PaperOrdersResponse {
  account: PaperAccount
  orders: PaperOrder[]
  trades: PaperOrder[]
  positions: PaperPosition[]
}

/** 11 档顺序（后端 buckets.py BUCKETS 的顺序，前端只做展示排序） */
export const BUCKET_ORDER = [
  '<=-10',
  '-10~-7',
  '-7~-5',
  '-5~-3',
  '-3~-1',
  '-1~1',
  '1~3',
  '3~5',
  '5~7',
  '7~10',
  '>=10',
] as const

/** 档位 -> 涨跌符号（仅展示着色；边界档按 A 股习惯归入涨/跌） */
export function bucketSign(name: string): -1 | 0 | 1 {
  if (name === '<=-10') return -1
  if (name === '>=10') return 1
  if (name === '-1~1') return 0
  const lo = Number(name.split('~')[0])
  if (Number.isNaN(lo)) return 0
  return lo >= 1 ? 1 : -1
}
