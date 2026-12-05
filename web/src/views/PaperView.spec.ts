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

describe('PaperView', () => {
  it('未输入账户 id 时提示需要账户', () => {
    vi.stubGlobal('fetch', vi.fn())
    const w = mount(PaperView)
    expect(w.text()).toContain('需要账户 id')
    expect(vi.mocked(fetch)).not.toHaveBeenCalled()
  })

  it('404 走空态，说明业务库暂无该账户', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => new Response(JSON.stringify({ detail: 'unknown account' }), { status: 404 })))
    const w = mount(PaperView)
    await w.find('.acc-input').setValue('nope')
    await w.find('form').trigger('submit')
    await settle()
    expect(w.text()).toContain('业务库暂无该账户')
  })

  it('展示账户现金/持仓/委托/成交，盈亏位写接口未提供，不做估算', async () => {
    const payload = {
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
          trade_date: '2026-11-27',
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
          trade_date: '2026-11-27',
          created_at: '2026-11-27T15:00:00',
        },
      ],
      positions: [{ account_id: 'acc_demo', code: '600000.SH', qty: 1000, avg_cost: 8.01 }],
    }
    vi.stubGlobal('fetch', vi.fn(async () => new Response(JSON.stringify(payload), { status: 200 })))
    const w = mount(PaperView)
    await w.find('.acc-input').setValue('acc_demo')
    await w.find('form').trigger('submit')
    await settle()
    const text = w.text()
    expect(text).toContain('演示账户')
    expect(text).toContain('98,765.43')
    expect(text).toContain('600000.SH')
    expect(text).toContain('8.01')
    // 盈亏不估算
    expect(text).toContain('接口未提供')
    expect(text).toContain('/paper/accounts/{id}/pnl')
    expect(text).not.toContain('估算浮动盈亏')
  })

  it('日期列按事实命名：成交表为「成交日」，委托表为「日期」并说明 pending/filled 语义', async () => {
    const payload = {
      account: { account_id: 'acc_demo', name: '演示账户', cash: 1, created_at: '2026-12-01T10:00:00' },
      orders: [
        {
          order_id: 'ord_pending',
          account_id: 'acc_demo',
          code: '600000.SH',
          side: 'buy',
          qty: 100,
          price: 8.0,
          status: 'pending',
          trade_date: '2026-11-27',
          created_at: '2026-11-27T15:00:00',
        },
        {
          order_id: 'ord_filled',
          account_id: 'acc_demo',
          code: '600000.SH',
          side: 'buy',
          qty: 100,
          price: 8.1,
          status: 'filled',
          trade_date: '2026-11-30',
          created_at: '2026-11-27T15:00:00',
        },
      ],
      trades: [
        {
          order_id: 'ord_filled',
          account_id: 'acc_demo',
          code: '600000.SH',
          side: 'buy',
          qty: 100,
          price: 8.1,
          status: 'filled',
          trade_date: '2026-11-30',
          created_at: '2026-11-27T15:00:00',
        },
      ],
      positions: [],
    }
    vi.stubGlobal('fetch', vi.fn(async () => new Response(JSON.stringify(payload), { status: 200 })))
    const w = mount(PaperView)
    await w.find('.acc-input').setValue('acc_demo')
    await w.find('form').trigger('submit')
    await settle()

    const headers = w.findAll('th').map((n) => n.text())
    // 成交表列名是「成交日」，委托表是「日期」，不再出现「决策日」
    expect(headers).toContain('成交日')
    expect(headers).toContain('日期')
    expect(headers).not.toContain('决策日')
    expect(w.text()).toContain('pending')
    expect(w.text()).toContain('决策日')
    expect(w.text()).toContain('成交日（撮合日）')
  })
})
