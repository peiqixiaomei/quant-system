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
  /** 本次返回行数（分页后） */
  count: number
  /** 过滤条件下总行数（不受 limit/offset 影响） */
  total: number
  /** 生效的 limit；不分页时为 null */
  limit: number | null
  /** 生效的 offset；默认 0 */
  offset: number
  source: string
  rows: DailyRow[]
}

/** GET /market/latest-trade-date（契约 v0.7 LatestTradeDate）。 */
export interface LatestTradeDate {
  /** 库空时为 null */
  trade_date: string | null
  /** false 表示库空，前端走空态 */
  has_data: boolean
  /** 该日最晚 as_of 是否 >= 15:00；无 as_of 时为 false */
  is_closed: boolean
  as_of: string | null
  source: string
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

/**
 * 委托行（契约 v0.8 PaperOrder）。语义随状态变化：
 * `order_date` 是决策日（永不改写），`fill_date` 是成交日（pending/rejected 为 null）。
 * v0.8 起不再有 trade_date 字段。
 */
export interface PaperOrder {
  order_id: string
  account_id: string
  code: string
  side: 'buy' | 'sell'
  qty: number
  price: number
  status: string
  order_date: string | null
  fill_date: string | null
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

/** 盈亏持仓明细（FIFO 口径，契约 v0.7 PaperPnlPosition）。 */
export interface PaperPnlPosition {
  code: string
  qty: number
  /** FIFO 剩余批次加权单位成本（含买入费用） */
  avg_cost: number
  /** FIFO 剩余批次总成本（含买入费用） */
  cost_basis: number
  /** 估值收盘价；缺行情时退回成本 */
  close: number
  market_value: number
  unrealized_pnl: number
}

/**
 * GET /paper/accounts/{id}/pnl（契约 v0.7 PaperPnl）。
 * 数值全部由后端重算，前端只格式化展示。
 */
export interface PaperPnl {
  account_id: string
  as_of: string
  cash: number
  market_value: number
  total_assets: number
  realized_pnl: number
  unrealized_pnl: number
  total_pnl: number
  /** total_assets / initial_cash - 1 */
  total_return: number
  initial_cash: number
  positions: PaperPnlPosition[]
  /** 缺收盘价的持仓代码；这些持仓按成本估值 */
  missing_closes: string[]
}

/* ------------------------------------------------------------------- /reports */

export type ReportType = 'daily_review' | 'research'

/**
 * report 表行（契约 v0.6 Report）。
 * content 键随 report_type 不同，前端原样展示，不做计算。
 */
export interface Report {
  trade_date: string
  report_type: ReportType
  schema_version: string
  data_as_of: string
  has_data: boolean
  disclaimer: string
  content: Record<string, unknown>
  markdown: string
  generated_at: string
}

/** GET /reports/{date}（契约 ReportBundle）；source=missing 是空态而非错误。 */
export interface ReportBundle {
  trade_date: string
  count: number
  source: 'db' | 'missing'
  store: string
  disclaimer: string
  reports: Report[]
}

/** GET /reports（契约 ReportList）。 */
export interface ReportList {
  count: number
  source: 'db' | 'missing'
  store: string
  disclaimer: string
  reports: Report[]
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
