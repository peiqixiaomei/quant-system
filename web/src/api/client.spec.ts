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
    const url = vi.mocked(fetch).mock.calls[0][0] as string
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

  it('signalRun 用 POST 并带 date/params body', async () => {
    mockFetch({ status: 'ok', count: 0, results: [], meta: {} })
    await api.signalRun('longtou_shouyin', { date: '2026-12-04', params: { lookback: 10 } })
    const [url, init] = vi.mocked(fetch).mock.calls[0]
    expect(url).toContain('/api/signals/longtou_shouyin/run')
    expect(init?.method).toBe('POST')
    expect(JSON.parse(init?.body as string)).toEqual({ date: '2026-12-04', params: { lookback: 10 } })
  })

  it('422 detail 提取为可读文案', async () => {
    mockFetch({ detail: 'signal error: 参数 lookback=1 < min 3' }, 422)
    await expect(api.signalRun('x', { date: '2026-12-04' })).rejects.toMatchObject({
      status: 422,
      message: 'HTTP 422 · signal error: 参数 lookback=1 < min 3',
    })
  })

  it('alerts 只发送非空 query params，并解析 AlertList', async () => {
    mockFetch({ count: 0, source: 'missing', store: 'data/alerts.sqlite', disclaimer: 'x', alerts: [] })
    const r = await api.alerts({ date: '2026-12-04', rule_id: 'r1', limit: 200 })
    const url = vi.mocked(fetch).mock.calls[0][0] as string
    expect(url).toContain('/api/alerts')
    expect(url).toContain('date=2026-12-04')
    expect(url).toContain('rule_id=r1')
    expect(url).toContain('limit=200')
    expect(url).not.toContain('symbol=')
    expect(r.source).toBe('missing')
  })

  it('paperOrders 走 /paper/accounts/{id}/orders', async () => {
    mockFetch({ account: { account_id: 'a1' }, orders: [], trades: [], positions: [] })
    await api.paperOrders('a1')
    const url = vi.mocked(fetch).mock.calls[0][0] as string
    expect(url).toContain('/api/paper/accounts/a1/orders')
  })

  it('paperPnl 带 date 时传参，缺省不传 date', async () => {
    mockFetch({ account_id: 'a1', positions: [], missing_closes: [] })
    await api.paperPnl('a1', '2026-12-04')
    expect(vi.mocked(fetch).mock.calls[0][0] as string).toContain('/api/paper/accounts/a1/pnl?date=2026-12-04')

    await api.paperPnl('a1')
    expect(vi.mocked(fetch).mock.calls[1][0] as string).not.toContain('date=')
  })

  it('latestTradeDate 走 /market/latest-trade-date', async () => {
    mockFetch({ trade_date: null, has_data: false, is_closed: false, as_of: null, source: 'db' })
    const r = await api.latestTradeDate()
    expect(vi.mocked(fetch).mock.calls[0][0] as string).toContain('/api/market/latest-trade-date')
    expect(r.has_data).toBe(false)
  })

  it('daily 分页：limit=null 不传 limit，offset 传参', async () => {
    mockFetch({ code: '600000.SH', count: 0, total: 0, limit: null, offset: 0, source: 'db', rows: [] })
    await api.daily('600000.SH', { limit: null, offset: 200 })
    const url = vi.mocked(fetch).mock.calls[0][0] as string
    expect(url).toContain('offset=200')
    expect(url).not.toContain('limit=')
  })

  it('reports 带 report_type，report 走 /reports/{date}', async () => {
    mockFetch({ count: 0, source: 'missing', store: 'x', disclaimer: 'd', reports: [] })
    await api.reports({ report_type: 'research' })
    expect(vi.mocked(fetch).mock.calls[0][0] as string).toContain('/api/reports?report_type=research')

    await api.report('2026-12-04')
    expect(vi.mocked(fetch).mock.calls[1][0] as string).toContain('/api/reports/2026-12-04')
  })
})
