/** Chart.vue 的输入类型（单独文件，便于页面与测试引用）。 */

export interface CandlePoint {
  label: string
  open: number | null
  high: number | null
  low: number | null
  close: number | null
  volume: number | null
  pct?: number | null
}

export interface BarPoint {
  label: string
  value: number
  /** -1 跌 / 0 平 / 1 涨，仅用于着色 */
  sign: -1 | 0 | 1
}

export interface LinePoint {
  label: string
  value: number | null
}
