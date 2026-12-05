import { afterEach, describe, expect, it, vi } from 'vitest'
import { mount } from '@vue/test-utils'
import { nextTick } from 'vue'
import PaperView from './PaperView.vue'

async function settle() {
  await nextTick()
  await new Promise((r) => setTimeout(r, 0))
  await nextTick()
}

afterEach(() => vi.unstubAllGlobals())

const ORDERS_PAYLOAD = {
  account: { account_id: 'acc_demo', name: '演示账户', cash: 98765.43, created_at: '2026-12-01T10:00:00' },
  orders: [
    {
      order_id: 'ord_1',
      account_id: 'acc_demo',
      code: '600000.SH',
      side: 'buy',
      qty: 1000,
      price: 8.0,
      status: 'filled',
      order_date: '2026-11-27',
      fill_date: '2026-11-28',
      created_at: '2026-11-27T15:00:00',
    },
  ],
  trades: [
    {
      order_id: 'ord_1',
      account_id: 'acc_demo',
      code: '600000.SH',
      side: 'buy',
      qty: 1000,
      price: 8.0,
      status: 'filled',
      order_date: '2026-11-27',
      fill_date: '2026-11-28',
      created_at: '2026-11-27T15:00:00',
    },
  ],
  positions: [{ account_id: 'acc_demo', code: '600000.SH', qty: 1000, avg_cost: 8.01 }],
}

const PNL_PAYLOAD = {
  account_id: 'acc_demo',
  as_of: '2026-12-04',
  cash: 12000,
  market_value: 8300,
  total_assets: 20300,
  realized_pnl: 500,
  unrealized_pnl: 300,
  total_pnl: 800,
  total_return: 0.04,
  initial_cash: 19500,
  positions: [
    {
      code: '600000.SH',
      qty: 1000,
      avg_cost: 8.01,
      cost_basis: 8010,
      close: 8.3,
      market_value: 8300,
      unrealized_pnl: 290,
    },
  ],
  missing_closes: [] as string[],
}

function routeFetch(pnl: unknown = PNL_PAYLOAD, status = 200) {
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string) => {
      if (url.includes('/pnl')) return new Response(JSON.stringify(pnl), { status })
      if (url.includes('/orders')) return new Response(JSON.stringify(ORDERS_PAYLOAD), { status: 200 })
      return new Response('{}', { status: 404 })
    }),
  )
}

async function submit(w: ReturnType<typeof mount>) {
  await w.find('.acc-input').setValue('acc_demo')
  await w.find('form').trigger('submit')
  await settle()
}

describe('PaperView', () => {
  it('未输入账户 id 时提示需要账户', () => {
    vi.stubGlobal('fetch', vi.fn())
    const w = mount(PaperView)
    expect(w.text()).toContain('需要账户 id')
    expect(vi.mocked(fetch)).not.toHaveBeenCalled()
  })

  it('404 走空态，说明业务库暂无该账户', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => new Response(JSON.stringify({ detail: 'unknown account' }), { status: 404 })),
    )
    const w = mount(PaperView)
    await submit(w)
    expect(w.text()).toContain('业务库暂无该账户')
  })

  it('展示 P&L 数字、收益率按百分比格式化，不再出现「接口未提供」', async () => {
    routeFetch()
    const w = mount(PaperView)
    await submit(w)
    const text = w.text()
    expect(text).toContain('演示账户')
    expect(text).toContain('20,300.00') // total_assets
    expect(text).toContain('12,000.00') // cash
    expect(text).toContain('8,300.00') // market_value
    expect(text).toContain('500.00') // realized
    expect(text).toContain('300.00') // unrealized
    expect(text).toContain('800.00') // total_pnl
    expect(text).toContain('+4.00%') // total_return
    expect(text).not.toContain('接口未提供')
    expect(text).not.toContain('/paper/accounts/{id}/pnl')
    // 持仓表来自 pnl.positions
    expect(text).toContain('8.30') // close
  })

  it('missing_closes 非空时明示缺收盘价并按成本估值', async () => {
    routeFetch({ ...PNL_PAYLOAD, missing_closes: ['600000.SH', '000001.SZ'] })
    const w = mount(PaperView)
    await submit(w)
    const text = w.text()
    expect(text).toContain('缺收盘价')
    expect(text).toContain('按成本估值')
    expect(text).toContain('600000.SH')
    expect(text).toContain('000001.SZ')
  })

  it('503 走「行情库无可用数据」空态，不编造数字', async () => {
    routeFetch({ detail: 'market db has no usable data' }, 503)
    const w = mount(PaperView)
    await submit(w)
    const text = w.text()
    expect(text).toContain('行情库无可用数据，无法估值')
    expect(text).not.toContain('20,300.00')
  })

  it('委托表分列展示 order_date（决策日）与 fill_date（成交日）', async () => {
    routeFetch()
    const w = mount(PaperView)
    await submit(w)
    const headers = w.findAll('th').map((n) => n.text())
    expect(headers).toContain('决策日')
    expect(headers).toContain('成交日')
    expect(w.text()).toContain('order_date')
    expect(w.text()).toContain('fill_date')
  })
})
