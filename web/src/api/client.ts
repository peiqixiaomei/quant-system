/**
 * 请求层：只消费后端 API，不直连数据库。
 * 统一处理超时、HTTP 错误、非 JSON 响应，抛 ApiError 供页面区分空态/错误态。
 */
import type {
  BreadthResponse,
  DailyResponse,
  HealthResponse,
  Signal,
} from './types'

const BASE = '/api'
const TIMEOUT_MS = 10_000

export class ApiError extends Error {
  constructor(
    message: string,
    readonly status: number,
    readonly path: string,
  ) {
    super(message)
    this.name = 'ApiError'
  }
}

async function request<T>(path: string, params?: Record<string, string>): Promise<T> {
  const url = new URL(BASE + path, window.location.origin)
  for (const [k, v] of Object.entries(params ?? {})) url.searchParams.set(k, v)

  const ctrl = new AbortController()
  const timer = setTimeout(() => ctrl.abort(), TIMEOUT_MS)
  try {
    const res = await fetch(url.pathname + url.search, { signal: ctrl.signal })
    if (!res.ok) {
      throw new ApiError(`HTTP ${res.status}`, res.status, path)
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

  breadth: (date: string) =>
    request<BreadthResponse>('/market/breadth', { date }),

  daily: (code: string, start?: string, end?: string) => {
    const params: Record<string, string> = { code }
    if (start) params.start = start
    if (end) params.end = end
    return request<DailyResponse>('/market/daily', params)
  },

  signals: () => request<Signal[]>('/signals'),
}
