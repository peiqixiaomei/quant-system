/**
 * token 名与值的 TS 镜像，供 TS 逻辑与测试引用。
 * 值的唯一来源仍是 tokens.css；这里只做「名字清单 + 深色默认值」。
 */
export const COLOR_TOKENS = {
  bg: '#0b0d12',
  'bg-elevated': '#11141b',
  panel: '#141820',
  'panel-2': '#1b202b',
  line: '#262c39',
  'line-soft': '#1e2430',
  text: '#e8eaf0',
  'text-dim': '#9aa3b4',
  'text-mute': '#7d8595',
  accent: '#4f8cff',
  up: '#e05b5b',
  down: '#3fa86a',
  flat: '#8b93a5',
  warn: '#d9a441',
  danger: '#ff4d6d',
  success: '#2ea043',
  info: '#56b6c2',
} as const

export const LIGHT_COLOR_TOKENS = {
  bg: '#f5f6f8',
  'bg-elevated': '#ffffff',
  panel: '#ffffff',
  'panel-2': '#f0f2f5',
  line: '#dfe3ea',
  'line-soft': '#eaeef4',
  text: '#1a1d24',
  'text-dim': '#5a6270',
  'text-mute': '#656d7a',
  accent: '#2f6feb',
  up: '#c93636',
  down: '#1f7a4d',
  flat: '#6b7280',
  warn: '#9a6b00',
  danger: '#c81e3a',
  success: '#1a7f37',
  info: '#0b6e7a',
} as const

export type ColorToken = keyof typeof COLOR_TOKENS

export const FONT_SIZES = [11, 12, 13, 14, 16, 20, 26, 34] as const
export const SPACING = [2, 4, 8, 12, 16, 24, 32] as const
export const RADII = [4, 6, 8, 12] as const
export const Z_INDEX = {
  base: 0,
  sticky: 10,
  dropdown: 100,
  overlay: 200,
  modal: 300,
  toast: 400,
} as const

/** 取 CSS 变量名，如 cssVar('up') -> 'var(--color-up)'。 */
export function cssVar(token: ColorToken | string): string {
  return `var(--color-${token})`
}
