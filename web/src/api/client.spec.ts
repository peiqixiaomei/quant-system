import { afterEach, describe, expect, it, vi } from 'vitest'
import { api, ApiError } from './client'

function mockFetch(body: unknown, status = 200) {
  vi.stubGlobal(
    'fetch',
    vi.fn(async () => new Response(JSON.stringify(body), { status })),
  )
}

afterEach(() => vi.unstubAllGlobals())

describe('api client', () => {
  it('breadth 带上 date 参数并解析 11 档', async () => {
    const payload = {
      date: '2026-12-04',
      sample: 2,
      source: 'seed',
      buckets: { '-1~1': 1, '>=10': 1 },
      sum_matches_sample: true,
    }
    mockFetch(payload)
    const r = await api.breadth('2026-12-04')
    const url = (vi.mocked(fetch).mock.calls[0][0] as string)
    expect(url).toContain('/api/market/breadth')
    expect(url).toContain('date=2026-12-04')
    expect(r.sample).toBe(2)
  })

  it('daily 404 抛 ApiError 且带状态码', async () => {
    mockFetch({ detail: 'no data' }, 404)
    await expect(api.daily('999999.SH')).rejects.toBeInstanceOf(ApiError)
    await expect(api.daily('999999.SH')).rejects.toMatchObject({ status: 404 })
  })

  it('signals 未实现时抛 404', async () => {
    mockFetch({}, 404)
    await expect(api.signals()).rejects.toMatchObject({ status: 404 })
  })
})
