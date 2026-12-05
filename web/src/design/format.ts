/**
 * 数字格式规范：所有页面统一调用这里，禁止另写一份。
 * 铁律：缺失显示「—」，绝不显示 0 / NaN / null / undefined。
 */

const EMPTY = '—'

function isNum(v: unknown): v is number {
  return typeof v === 'number' && Number.isFinite(v)
}

/** 千分位，2 位小数。缺失 → —。 */
export function fmtMoney(v: number | null | undefined, digits = 2): string {
  if (!isNum(v)) return EMPTY
  return v.toLocaleString('zh-CN', {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  })
}

/** 带 %，正数带 +。缺失 → —。 */
export function fmtPct(v: number | null | undefined, digits = 2): string {
  if (!isNum(v)) return EMPTY
  const sign = v > 0 ? '+' : ''
  return `${sign}${v.toFixed(digits)}%`
}

/** 正负号，固定小数位。缺失 → —。 */
export function fmtSigned(v: number | null | undefined, digits = 2): string {
  if (!isNum(v)) return EMPTY
  const sign = v > 0 ? '+' : ''
  return `${sign}${v.toFixed(digits)}`
}

/** 万 / 亿 缩写（如 1.23 亿）。缺失 → —。 */
export function fmtVolume(v: number | null | undefined): string {
  if (!isNum(v)) return EMPTY
  const abs = Math.abs(v)
  const sign = v < 0 ? '-' : ''
  if (abs >= 1e8) return `${sign}${(abs / 1e8).toFixed(2)} 亿`
  if (abs >= 1e4) return `${sign}${(abs / 1e4).toFixed(2)} 万`
  return `${sign}${Math.round(abs).toLocaleString('zh-CN')}`
}

/** 整数千分位（计数用）。缺失 → —。 */
export function fmtInt(v: number | null | undefined): string {
  if (!isNum(v)) return EMPTY
  return Math.round(v).toLocaleString('zh-CN')
}

export type Tone = 'up' | 'down' | 'flat' | 'none'

/** 仅用于着色，不做任何业务计算。缺失 → none。 */
export function tone(v: number | null | undefined): Tone {
  if (!isNum(v)) return 'none'
  if (v > 0) return 'up'
  if (v < 0) return 'down'
  return 'flat'
}
