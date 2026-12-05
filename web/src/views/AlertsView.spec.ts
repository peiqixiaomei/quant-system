import { afterEach, describe, expect, it, vi } from 'vitest'
import { mount } from '@vue/test-utils'
import { nextTick } from 'vue'
import AlertsView from './AlertsView.vue'

const DISCLAIMER = '研究参考 · 不可执行 · 未回测'

function alert(over: Record<string, unknown> = {}) {
  return {
    alert_id: 'a-1',
    rule_id: 'limit_up_open',
    rule_version: '0.1.0',
    trade_date: '2026-12-04',
    symbol: '600001.SH',
    severity: 'high',
    evidence_key: 'k1',
    reason: '一字板开盘后放量开板，换手率 18%',
    evidence: { turnover: 18.2 },
    params: { lookback: 10 },
    disclaimer: DISCLAIMER,
    ...over,
  }
}

function listPayload(alerts: unknown[], over: Record<string, unknown> = {}) {
  return {
    count: alerts.length,
    source: 'db',
    store: 'data/alerts.sqlite',
    disclaimer: DISCLAIMER,
    alerts,
    ...over,
  }
}

async function settle() {
  await nextTick()
  await new Promise((r) => setTimeout(r, 0))
  await nextTick()
}

function mockResponse(body: unknown, status = 200) {
  vi.stubGlobal(
    'fetch',
    vi.fn(async () => new Response(JSON.stringify(body), { status })),
  )
}

afterEach(() => vi.unstubAllGlobals())

describe('AlertsView 预警页', () => {
  it('渲染列表：交易日 / 代码 / 规则版本 / 原因，severity 映射为徽章色调', async () => {
    mockResponse(
      listPayload([
        alert({ alert_id: 'a-high', severity: 'high', symbol: '600001.SH' }),
        alert({ alert_id: 'a-low', severity: 'low', symbol: 'MARKET', reason: '市场级提示' }),
      ]),
    )
    const w = mount(AlertsView)
    await settle()

    const text = w.text()
    expect(text).toContain('600001.SH')
    expect(text).toContain('MARKET')
    expect(text).toContain('limit_up_open@0.1.0')
    expect(text).toContain('一字板开盘后放量开板')
    expect(text).toContain(DISCLAIMER)

    const badges = w.findAll('[data-variant]')
    // high → danger，low → info，info → neutral
    expect(badges.some((b) => b.attributes('data-variant') === 'danger')).toBe(true)
    expect(badges.some((b) => b.attributes('data-variant') === 'info')).toBe(true)
  })

  it('source=missing 显示「预警库尚未生成」EmptyState，而不是错误态', async () => {
    mockResponse(listPayload([], { source: 'missing', store: 'data/alerts.sqlite' }))
    const w = mount(AlertsView)
    await settle()

    const text = w.text()
    expect(text).toContain('预警库尚未生成')
    expect(text).not.toContain('预警查询失败')
    expect(w.find('[role="alert"]').exists()).toBe(false)
    // 不应渲染表格
    expect(w.find('table').exists()).toBe(false)
  })

  it('请求失败显示 ErrorState 且可重试', async () => {
    mockResponse({ detail: 'boom' }, 500)
    const w = mount(AlertsView)
    await settle()

    expect(w.find('[role="alert"]').exists()).toBe(true)
    const text = w.text()
    expect(text).toContain('预警查询失败')
    expect(text).toContain('HTTP 500')
    expect(w.text()).not.toContain('预警库尚未生成')
  })

  it('筛选走 query params：date / rule_id / symbol / limit', async () => {
    mockResponse(listPayload([alert()]))
    const w = mount(AlertsView)
    await settle()

    await w.find('input[type="date"]').setValue('2026-12-04')
    const textInputs = w.findAll('input[type="text"]')
    await textInputs[0].setValue('limit_up_open')
    await textInputs[1].setValue('600001.SH')
    await w.find('input[type="number"]').setValue('50')
    await w.find('form.filters').trigger('submit')
    await settle()

    const url = vi.mocked(fetch).mock.calls.at(-1)?.[0] as string
    expect(url).toContain('/api/alerts')
    expect(url).toContain('date=2026-12-04')
    expect(url).toContain('rule_id=limit_up_open')
    expect(url).toContain('symbol=600001.SH')
    expect(url).toContain('limit=50')
  })
})
