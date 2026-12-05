/**
 * 主题：默认跟随 prefers-color-scheme；用户手动切换后写 localStorage。
 * 通过 html[data-theme] 切换 tokens.css 的两套变量。
 */
import { ref, type Ref } from 'vue'

export type Theme = 'dark' | 'light'

const STORAGE_KEY = 'quant-theme'

export function systemTheme(): Theme {
  if (typeof window === 'undefined' || !window.matchMedia) return 'dark'
  return window.matchMedia('(prefers-color-scheme: light)').matches ? 'light' : 'dark'
}

export function storedTheme(): Theme | null {
  try {
    const v = localStorage.getItem(STORAGE_KEY)
    return v === 'dark' || v === 'light' ? v : null
  } catch {
    return null
  }
}

export function applyTheme(theme: Theme): void {
  if (typeof document === 'undefined') return
  document.documentElement.setAttribute('data-theme', theme)
}

export function initTheme(): Theme {
  const theme = storedTheme() ?? systemTheme()
  applyTheme(theme)
  return theme
}

const current: Ref<Theme> = ref(typeof document === 'undefined' ? 'dark' : initTheme())

export function useTheme() {
  function setTheme(theme: Theme) {
    current.value = theme
    applyTheme(theme)
    try {
      localStorage.setItem(STORAGE_KEY, theme)
    } catch {
      /* 隐私模式下写不进去，忽略 */
    }
  }

  function toggle() {
    setTheme(current.value === 'dark' ? 'light' : 'dark')
  }

  return { theme: current, setTheme, toggle }
}
