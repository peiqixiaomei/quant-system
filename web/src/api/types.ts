/**
 * 契约类型：对齐 contracts/openapi.yaml v0.1（冻结，不得修改）。
 * 仅描述前端消费到的字段，不臆造后端未声明的业务计算。
 */

export type SignalStatus = 'draft' | 'backtested' | 'retired'

/** components.schemas.Signal */
export interface Signal {
  id: string
  name: string
  status: SignalStatus
  disclaimer: string
  /** 以下为 signal-spec.md 声明字段，后端 /signals 就绪后可能返回 */
  version?: string
  inputs?: Array<{ dataset: string; fields: string[] }>
  params?: Record<string, unknown>
  as_of_rule?: string
  output?: { direction: string; score?: string; reason?: string }
  sample_gate?: number
}

export interface HealthResponse {
  status: string
  db: string
  backend?: string
  stock_daily_rows?: number
  source?: string
}

/** /market/breadth：11 档，左闭右开，合计 = sample */
export interface BreadthResponse {
  date: string
  sample: number
  source: string
  buckets: Record<string, number>
  sum_matches_sample: boolean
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
}

export interface DailyResponse {
  code: string
  count: number
  source: string
  rows: DailyRow[]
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
