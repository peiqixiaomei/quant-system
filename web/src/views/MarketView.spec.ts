import { afterEach, describe, expect, it, vi } from 'vitest'
import { mount } from '@vue/test-utils'
import { nextTick } from 'vue'
import MarketView from './MarketView.vue'

async function settle() {
  await nextTick()
  await new Promise((r) => setTimeout(r, 0))
  await nextTick()
}

afterEach(() => vi.unstubAllGlobals())

function row(date: string) {
  return {
    code: '600000.SH',
    trade_date: date,
    open: 8,
    high: 8.5,
    low: 7.9,
    close: 8.3,
    pre_close: 8.1,
    pct_chg: 2.47,
    volume: 1000,
    amount: 8300,
    is_st: false,
  }
}

/** 按 offset/limit 返回分页响应，total 固定 250。 */
function routeFetch() {
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string) => {
      const u = new URL(url, 'http://x')
      const offset = Number(u.searchParams.get('offset') ?? '0')
      const limitParam = u.searchParams.get('limit')
      const limit = limitParam === null ? null : Number(limitParam)
      const total = 250
      const take = limit ?? total
      const rows = Array.from({ length: Math.max(0, Math.min(take, total - offset)) }, (_, i) =>
        row(`2026-12-${String(((offset + i) % 28) + 1).padStart(2, '0')}`),
      )
      return new Response(
        JSON.stringify({ code: '600000.SH', count: rows.length, total, limit, offset, source: 'db', rows }),
        { status: 200 },
      )
    }),
  )
}

function lastUrl(): string {
  const calls = vi.mocked(fetch).mock.calls
  return calls[calls.length - 1][0] as string
}

describe('MarketView 分页', () => {
  it('默认按 limit=100、offset=0 请求，并用 total/count/offset 展示页码', async () => {
    routeFetch()
    const w = mount(MarketView)
    await settle()
    expect(lastUrl()).toContain('limit=100')
    expect(lastUrl()).toContain('offset=0')
    expect(w.text()).toContain('1–100 / 共 250 行')
  })

  it('下一页按 limit 递增 offset', async () => {
    routeFetch()
    const w = mount(MarketView)
    await settle()
    const next = w.findAll('button').find((b) => b.text() === '下一页')
    expect(next).toBeTruthy()
    await next!.trigger('click')
    await settle()
    expect(lastUrl()).toContain('offset=100')
    expect(w.text()).toContain('101–200 / 共 250 行')
  })

  it('换代码时 offset 归零', async () => {
    routeFetch()
    const w = mount(MarketView)
    await settle()
    const next = w.findAll('button').find((b) => b.text() === '下一页')
    await next!.trigger('click')
    await settle()
    expect(lastUrl()).toContain('offset=100')

    await w.find('.code-input').setValue('000001')
    await w.find('form').trigger('submit')
    await settle()
    expect(lastUrl()).toContain('code=000001.SZ')
    expect(lastUrl()).toContain('offset=0')
  })

  it('切「全量」时不传 limit', async () => {
    routeFetch()
    const w = mount(MarketView)
    await settle()
    const all = w.findAll('button').find((b) => b.text() === '全量')
    await all!.trigger('click')
    await settle()
    expect(lastUrl()).not.toContain('limit=')
  })
})
