import type { Tone } from '../../design/format'

export type Align = 'left' | 'right' | 'center'

/** 列定义。value 是 row[key]；format 只做展示格式化，不做业务计算。 */
export interface Column<T = Record<string, unknown>> {
  key: string
  label: string
  align?: Align
  width?: string
  mono?: boolean
  /** 'up-down'：按数值符号着色；也可直接给固定色 */
  tone?: 'up-down' | Tone
  format?: (value: unknown, row: T) => string
}
