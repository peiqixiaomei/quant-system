import { afterEach, describe, expect, it, vi } from 'vitest'
import { mount } from '@vue/test-utils'
import { nextTick } from 'vue'
import DashboardView from './DashboardView.vue'

const SIGNALS = [
  { id: 'longtou_shouyin', name: '龙头首阴', status: 'draft', disclaimer: '研究参考 · 不可执行 · 未回测' },
  { id: 'yiyang_chuansixian', name: '一阳穿四线', status: 'draft', disclaimer: '研究参考 · 不可执行 · 未回测' },
]

function routeFetch() {
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string) => {
      if (url.includes('/health')) {
        return new Response(
          JSON.stringify({ status: 'ok', backend: 'duckdb', stock_daily_rows: 1, source: 'db' }),
          { status: 200 },
        )
      }
      if (url.includes('/market/breadth')) {
        return new Response(
          JSON.stringify({
            date: '2026-12-04',
            sample: 1,
            source: 'db',
            buckets: { '-1~1': 1 },
            sum_matches_sample: true,
          }),
          { status: 200 },
        )
      }
      if (url.includes('/signals')) {
        return new Response(JSON.stringify(SIGNALS), { status: 200 })
      }
      return new Response('{}', { status: 404 })
    }),
  )
}

afterEach(() => vi.unstubAllGlobals())

describe('DashboardView 信号面板语义', () => {
  it('标题是「已注册信号」而不是「今日信号数」，并明确非今日命中', async () => {
    routeFetch()
    const wrapper = mount(DashboardView)
    await nextTick()
    await new Promise((r) => setTimeout(r, 0))
    await nextTick()

    const text = wrapper.text()
    expect(text).toContain('已注册信号')
    expect(text).not.toContain('今日信号数')
    expect(text).toContain('2个信号定义')
    expect(text).toContain('均为 draft')
    expect(text).toContain('本面板展示信号定义，非今日命中结果')
    expect(text).not.toContain('仅统计后端返回条目')
    // 每个定义都渲染 name + id
    expect(text).toContain('龙头首阴')
    expect(text).toContain('一阳穿四线')
  })
})
