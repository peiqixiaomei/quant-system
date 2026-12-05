import { ref, type Ref } from 'vue'
import { ApiError } from '../api/client'

export type AsyncStatus = 'idle' | 'loading' | 'success' | 'error'

export interface AsyncState<T> {
  data: Ref<T | null>
  status: Ref<AsyncStatus>
  error: Ref<string>
  /** 后端返回 404 = 该查询无数据，属空态而非错误。 */
  notFound: Ref<boolean>
  /** 最近一次失败的 HTTP 状态码；成功/未请求为 0。页面据此区分 503 等语义。 */
  statusCode: Ref<number>
  run: () => Promise<void>
}

/**
 * 统一三态：loading / success / error。
 * 404 视为 success + notFound=true（契约里「无数据」也是 404），
 * 页面据此渲染空态，不把无数据当故障。
 */
export function useAsync<T>(loader: () => Promise<T>): AsyncState<T> {
  const data = ref<T | null>(null) as Ref<T | null>
  const status = ref<AsyncStatus>('idle')
  const error = ref('')
  const notFound = ref(false)
  const statusCode = ref(0)

  async function run() {
    status.value = 'loading'
    error.value = ''
    notFound.value = false
    statusCode.value = 0
    try {
      data.value = await loader()
      status.value = 'success'
    } catch (e) {
      data.value = null
      if (e instanceof ApiError && e.status === 404) {
        notFound.value = true
        status.value = 'success'
        return
      }
      if (e instanceof ApiError) statusCode.value = e.status
      status.value = 'error'
      error.value =
        e instanceof ApiError ? `${e.message}（${e.path}）` : e instanceof Error ? e.message : String(e)
    }
  }

  return { data, status, error, notFound, statusCode, run }
}
