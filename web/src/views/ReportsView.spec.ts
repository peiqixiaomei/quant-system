import { afterEach, describe, expect, it, vi } from 'vitest'
import { mount } from '@vue/test-utils'
import { nextTick } from 'vue'
import ReportsView from './ReportsView.vue'

async function settle() {
  await nextTick()
  await new Promise((r) => setTimeout(r, 0))
  await nextTick()
}

afterEach(() => vi.unstubAllGlobals())

const REPORT = {
  trade_date: '2026-12-04',
  report_type: 'daily_review',
  schema_version: '1.0',
  data_as_of: '2026-12-04',
  has_data: true,
  disclaimer: '研究参考 · 不可执行 · 未回测',
  content: { has_data: true, breadth: { sample: 66 } },
  markdown: '# 收盘复盘\n样本 66',
  generated_at: '2026-12-04T15:30:00Z',
}

const LIST = {
  count: 1,
  source: 'db',
  store: 'data/reports.sqlite',
  disclaimer: '研究参考 · 不可执行 · 未回测',
  reports: [REPORT],
}

const BUNDLE = {
  trade_date: '2026-12-04',
  count: 1,
  source: 'db',
  store: 'data/reports.sqlite',
  disclaimer: '研究参考 · 不可执行 · 未回测',
  reports: [REPORT],
}

function routeFetch(list: unknown = LIST, bundle: unknown = BUNDLE) {
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string) => {
      const u = new URL(url, 'http://x')
      if (u.pathname.endsWith('/reports')) return new Response(JSON.stringify(list), { status: 200 })
      if (u.pathname.includes('/reports/')) return new Response(JSON.stringify(bundle), { status: 200 })
      return new Response('{}', { status: 404 })
    }),
  )
}

describe('ReportsView', () => {
  it('列表展示交易日/类型/生成时刻/有数据，并固定展示免责声明', async () => {
    routeFetch()
    const w = mount(ReportsView)
    await settle()
    const text = w.text()
    expect(text).toContain('2026-12-04')
    expect(text).toContain('收盘复盘')
    expect(text).toContain('2026-12-04T15:30:00Z')
    expect(text).toContain('研究参考 · 不可执行 · 未回测')
  })

  it('report_type 过滤带上 query', async () => {
    routeFetch()
    const w = mount(ReportsView)
    await settle()
    const btn = w.findAll('button').find((b) => b.text() === '研究报告')
    await btn!.trigger('click')
    await settle()
    expect(vi.mocked(fetch).mock.calls.at(-1)![0] as string).toContain('report_type=research')
  })

  it('点击某日 → 请求 /reports/{date} 并展示 markdown', async () => {
    routeFetch()
    const w = mount(ReportsView)
    await settle()
    await w.find('.link-btn').trigger('click')
    await settle()
    expect(vi.mocked(fetch).mock.calls.at(-1)![0] as string).toContain('/reports/2026-12-04')
    expect(w.text()).toContain('样本 66')
  })

  it('详情 count=0 / source=missing 是空态，展示 disclaimer', async () => {
    routeFetch(LIST, {
      trade_date: '2026-12-04',
      count: 0,
      source: 'missing',
      store: 'data/reports.sqlite',
      disclaimer: '研究参考 · 不可执行 · 未回测',
      reports: [],
    })
    const w = mount(ReportsView)
    await settle()
    await w.find('.link-btn').trigger('click')
    await settle()
    expect(w.text()).toContain('无已落库报告')
    expect(w.text()).toContain('研究参考 · 不可执行 · 未回测')
  })

  it('同日两份报告行 key 不重复，且点击后高亮所选那份并置顶', async () => {
    const research = { ...REPORT, report_type: 'research', markdown: '# 研究报告' }
    const two = { ...LIST, count: 2, reports: [REPORT, research] }
    routeFetch(two, { ...BUNDLE, count: 2, reports: [REPORT, research] })
    const w = mount(ReportsView)
    await settle()

    const bodyRows = w.findAll('tbody tr')
    expect(bodyRows).toHaveLength(2)

    // 点第二行（研究报告）
    const links = w.findAll('.link-btn')
    await links[1].trigger('click')
    await settle()

    const articles = w.findAll('article.report')
    expect(articles).toHaveLength(2)
    // 被点的 research 置顶并带 picked 标识
    expect(articles[0].classes()).toContain('picked')
    expect(articles[0].text()).toContain('研究报告')
    expect(articles[0].text()).toContain('已选中')
    expect(w.text()).toContain('共 2 份')
  })

  it('列表 source=missing 且空数组时走空态', async () => {
    routeFetch({ count: 0, source: 'missing', store: 'x', disclaimer: '研究参考 · 不可执行 · 未回测', reports: [] })
    const w = mount(ReportsView)
    await settle()
    expect(w.text()).toContain('暂无已落库报告')
  })
})
