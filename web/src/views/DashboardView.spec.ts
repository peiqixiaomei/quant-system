import { afterEach, describe, expect, it, vi } from 'vitest'
import { mount } from '@vue/test-utils'
import { nextTick } from 'vue'
import DashboardView from './DashboardView.vue'

const SIGNALS = [
  {
    id: 'longtou_shouyin',
    name: '龙头首阴',
    status: 'draft',
    version: '0.1.0',
    params: { lookback: { type: 'int', default: 10 } },
    disclaimer: '研究参考 · 不可执行 · 未回测',
  },
  {
    id: 'yiyang_chuansixian',
    name: '一阳穿四线',
    status: 'draft',
    version: '0.1.0',
    params: { advanced: { type: 'bool', default: false } },
    disclaimer: '研究参考 · 不可执行 · 未回测',
  },
]

const BUCKETS = {
  '<=-10': 1,
  '-10~-7': 2,
  '-7~-5': 3,
  '-5~-3': 4,
  '-3~-1': 5,
  '-1~1': 6,
  '1~3': 7,
  '3~5': 8,
  '5~7': 9,
  '7~10': 10,
  '>=10': 11,
}

// 11 档合计 = 66；真实计数 up+down+flat = 66，null 不计入 sample。
// 故意让 up/down 与「正档/负档合计」(45/15) 不同，以证明 KPI 读的是真实计数。
const UP = 52
const DOWN = 9
const FLAT = 5
const NULL = 4

function breadthPayload(overrides: Record<string, unknown> = {}) {
  return {
    date: '2026-12-04',
    sample: 66,
    source: 'db',
    buckets: BUCKETS,
    sum_matches_sample: true,
    up_count: UP,
    down_count: DOWN,
    flat_count: FLAT,
    null_count: NULL,
    ...overrides,
  }
}

const LATEST = {
  trade_date: '2026-12-04',
  has_data: true,
  is_closed: true,
  as_of: '2026-12-04T15:30:00',
  source: 'db',
}

function routeFetch(breadth = breadthPayload(), latest: Record<string, unknown> = LATEST) {
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string) => {
      if (url.includes('/health')) {
        return new Response(
          JSON.stringify({ status: 'ok', db: 'q.duckdb', backend: 'duckdb', stock_daily_rows: 1064264, source: 'db' }),
          { status: 200 },
        )
      }
      if (url.includes('/market/latest-trade-date')) {
        return new Response(JSON.stringify(latest), { status: 200 })
      }
      if (url.includes('/market/breadth')) {
        return new Response(JSON.stringify(breadth), { status: 200 })
      }
      if (url.includes('/signals')) {
        return new Response(JSON.stringify(SIGNALS), { status: 200 })
      }
      return new Response('{}', { status: 404 })
    }),
  )
}

/** 取某个 KPI 标签对应的数值文本。 */
function statValue(w: ReturnType<typeof mount>, label: string): string {
  const stat = w.findAll('.stat').find((n) => n.find('.stat-label').text().includes(label))
  return stat ? stat.find('.stat-value').text() : ''
}

async function settle() {
  await nextTick()
  await new Promise((r) => setTimeout(r, 0))
  await nextTick()
}

afterEach(() => vi.unstubAllGlobals())

describe('DashboardView', () => {
  it('信号面板标题是「已注册信号」且明确非今日命中', async () => {
    routeFetch()
    const w = mount(DashboardView)
    await settle()
    const text = w.text()
    expect(text).toContain('已注册信号')
    expect(text).not.toContain('今日信号数')
    expect(text).toContain('2')
    expect(text).toContain('均为 draft')
    expect(text).toContain('本面板展示信号定义，非今日命中结果')
    expect(text).toContain('龙头首阴')
    expect(text).toContain('一阳穿四线')
  })

  it('三个 KPI 分别显示 up_count / down_count / flat_count 的真实计数', async () => {
    routeFetch()
    const w = mount(DashboardView)
    await settle()
    expect(statValue(w, '上涨家数')).toBe('52')
    expect(statValue(w, '下跌家数')).toBe('9')
    expect(statValue(w, '平盘家数')).toBe('5')
    // 真实计数不等于正/负档合计（45 / 15），确认没有回退到档位求和
    expect(statValue(w, '上涨家数')).not.toBe('45')
    expect(statValue(w, '下跌家数')).not.toBe('15')
  })

  it('KPI 标签不再出现「涨幅≥1% 家数 / 跌幅≤-1% 家数」', async () => {
    routeFetch()
    const w = mount(DashboardView)
    await settle()
    const labels = w.findAll('.stat-label').map((n) => n.text())
    expect(labels.some((t) => t.includes('上涨家数'))).toBe(true)
    expect(labels.some((t) => t.includes('下跌家数'))).toBe(true)
    expect(labels.some((t) => t.includes('平盘家数'))).toBe(true)
    expect(labels.some((t) => t.includes('涨幅≥1% 家数'))).toBe(false)
    expect(labels.some((t) => t.includes('跌幅≤-1% 家数'))).toBe(false)
    expect(labels.some((t) => t.includes('涨停数'))).toBe(false)
    expect(labels.some((t) => t.includes('跌停数'))).toBe(false)
    // 档位语义 KPI 保留
    expect(labels.some((t) => t.includes('±1% 内'))).toBe(true)
    expect(labels.some((t) => t.includes('涨幅≥10%'))).toBe(true)
    expect(labels.some((t) => t.includes('跌幅≤-10%'))).toBe(true)
  })

  it('柱状图仍按 buckets 渲染 11 档', async () => {
    routeFetch()
    const w = mount(DashboardView)
    await settle()
    const chart = w.findComponent({ name: 'Chart' })
    const bars = chart.props('bars') as { label: string; value: number }[]
    expect(bars).toHaveLength(11)
    expect(bars.map((b) => b.label)).toEqual([
      '<=-10', '-10~-7', '-7~-5', '-5~-3', '-3~-1', '-1~1',
      '1~3', '3~5', '5~7', '7~10', '>=10',
    ])
    expect(bars.map((b) => b.value)).toEqual([1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11])
  })

  it('计数不自洽时三个 KPI 显示「—」并 warn，不静默显示错数', async () => {
    const warn = vi.spyOn(console, 'warn').mockImplementation(() => {})
    // up+down+flat = 66 但 sample 写成 99，故意不自洽
    routeFetch(breadthPayload({ sample: 99 }))
    const w = mount(DashboardView)
    await settle()
    expect(statValue(w, '上涨家数')).toBe('—')
    expect(statValue(w, '下跌家数')).toBe('—')
    expect(statValue(w, '平盘家数')).toBe('—')
    expect(warn).toHaveBeenCalled()
    warn.mockRestore()
  })

  it('数据健康显示 status/db/backend/行数/source', async () => {
    routeFetch()
    const w = mount(DashboardView)
    await settle()
    const text = w.text()
    expect(text).toContain('正常')
    expect(text).toContain('duckdb')
    expect(text).toContain('1,064,264')
    expect(text).toContain('db')
  })

  it('breadth 404 走空态并提示换交易日', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async (url: string) => {
        if (url.includes('/market/latest-trade-date')) return new Response(JSON.stringify(LATEST), { status: 200 })
        if (url.includes('/market/breadth')) return new Response(JSON.stringify({ detail: 'no data' }), { status: 404 })
        if (url.includes('/health')) return new Response(JSON.stringify({ status: 'ok', db: 'x' }), { status: 200 })
        return new Response(JSON.stringify([]), { status: 200 })
      }),
    )
    const w = mount(DashboardView)
    await settle()
    expect(w.text()).toContain('该交易日无涨跌样本')
    expect(w.text()).toContain('换一个交易日')
  })

  it('默认日期取 /market/latest-trade-date 的 trade_date', async () => {
    routeFetch()
    const w = mount(DashboardView)
    await settle()
    const input = w.find('input[type="date"]')
    expect((input.element as HTMLInputElement).value).toBe('2026-12-04')
    const urls = vi.mocked(fetch).mock.calls.map((c) => c[0] as string)
    expect(urls.some((u) => u.includes('/market/latest-trade-date'))).toBe(true)
    expect(urls.some((u) => u.includes('/market/breadth') && u.includes('date=2026-12-04'))).toBe(true)
  })

  it('has_data=false 时展示行情库暂无数据，且不发 breadth 请求', async () => {
    routeFetch(breadthPayload(), { trade_date: null, has_data: false, is_closed: false, as_of: null, source: 'db' })
    const w = mount(DashboardView)
    await settle()
    expect(w.text()).toContain('行情库暂无数据')
    const urls = vi.mocked(fetch).mock.calls.map((c) => c[0] as string)
    expect(urls.some((u) => u.includes('/market/breadth'))).toBe(false)
  })

  it('is_closed=false 时标注「当日未收盘」，但不改数据', async () => {
    routeFetch(breadthPayload(), { ...LATEST, is_closed: false })
    const w = mount(DashboardView)
    await settle()
    expect(w.text()).toContain('当日未收盘')
    expect(statValue(w, '上涨家数')).toBe('52')
  })
})
