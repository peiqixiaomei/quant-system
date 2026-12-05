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

function routeFetch() {
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string) => {
      if (url.includes('/health')) {
        return new Response(
          JSON.stringify({ status: 'ok', db: 'q.duckdb', backend: 'duckdb', stock_daily_rows: 1064264, source: 'db' }),
          { status: 200 },
        )
      }
      if (url.includes('/market/breadth')) {
        return new Response(
          JSON.stringify({
            date: '2026-12-04',
            sample: 66,
            source: 'db',
            buckets: BUCKETS,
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

  it('KPI 由 11 档 buckets 直接求和：涨幅≥1%/跌幅≤-1%/±1% 内/涨幅≥10%/跌幅≤-10%', async () => {
    routeFetch()
    const w = mount(DashboardView)
    await settle()
    const text = w.text()
    // 涨幅≥1% = 1~3(7)+3~5(8)+5~7(9)+7~10(10)+>=10(11) = 45
    expect(text).toContain('45')
    // 跌幅≤-1% = 1+2+3+4+5 = 15
    expect(text).toContain('15')
    // ±1% 内 = -1~1 档 = 6（该档是 -1% ≤ 涨跌幅 < 1%，不是平盘 =0）
    expect(text).toContain('6')
    // 涨幅≥10% = >=10 = 11，跌幅≤-10% = <=-10 = 1
    expect(text).toContain('11')
    // 样本
    expect(text).toContain('66')
  })

  it('KPI 标签按档位事实命名，不写「平盘」「涨停数」「跌停数」「上涨家数」「下跌家数」', async () => {
    routeFetch()
    const w = mount(DashboardView)
    await settle()
    const labels = w.findAll('.stat-label').map((n) => n.text())
    expect(labels.some((t) => t.includes('涨幅≥1% 家数'))).toBe(true)
    expect(labels.some((t) => t.includes('跌幅≤-1% 家数'))).toBe(true)
    expect(labels.some((t) => t.includes('±1% 内'))).toBe(true)
    expect(labels.some((t) => t.includes('涨幅≥10%'))).toBe(true)
    expect(labels.some((t) => t.includes('跌幅≤-10%'))).toBe(true)
    expect(labels.some((t) => t.startsWith('平盘'))).toBe(false)
    expect(labels.some((t) => t.includes('涨停数'))).toBe(false)
    expect(labels.some((t) => t.includes('跌停数'))).toBe(false)
    // 真实涨跌家数（pct>0 / pct<0）当前后端不提供，不能标成「上涨家数/下跌家数」
    expect(labels.some((t) => t.includes('上涨家数'))).toBe(false)
    expect(labels.some((t) => t.includes('下跌家数'))).toBe(false)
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
})
