import { afterEach, describe, expect, it, vi } from 'vitest'
import { mount } from '@vue/test-utils'
import { nextTick } from 'vue'
import SignalsView from './SignalsView.vue'

const SIGNALS = [
  {
    id: 'longtou_shouyin',
    name: '龙头首阴',
    status: 'draft',
    version: '0.1.0',
    params: {
      lookback: { type: 'int', default: 10, min: 3, max: 60 },
      scope: { type: 'str', default: 'sector', choices: ['sector', 'market', 'all'] },
      exclude_st: { type: 'bool', default: true },
    },
    disclaimer: '研究参考 · 不可执行 · 未回测',
  },
]

const RUN_NO_DATA = {
  signal_id: 'longtou_shouyin',
  signal_version: '0.1.0',
  trade_date: '2026-12-04',
  status: 'no_data',
  disclaimer: '研究参考 · 不可执行 · 未回测',
  params: { lookback: 10 },
  count: 0,
  results: [],
  meta: { reason: '涨停池在窗口内无 limit_type=up 数据', st_source: 'snapshot' },
}

const RUN_OK = {
  signal_id: 'longtou_shouyin',
  signal_version: '0.1.0',
  trade_date: '2026-12-04',
  status: 'ok',
  disclaimer: '研究参考 · 不可执行 · 未回测',
  params: { lookback: 10 },
  count: 1,
  results: [
    {
      code: '600001.SH',
      trade_date: '2026-12-04',
      direction: 1,
      score: 0.8123,
      reason: '连板高度 3，断板日 2026-12-02，首阴日 2026-12-03，当日涨跌幅 -4.2%；这是一段很长的原始 reason 文本，用于验证不截断。',
    },
  ],
  meta: {},
}

async function settle() {
  await nextTick()
  await new Promise((r) => setTimeout(r, 0))
  await nextTick()
}

afterEach(() => vi.unstubAllGlobals())

describe('SignalsView 单信号试跑', () => {
  it('按实际返回渲染 version 与 params 参数表单，不渲染 as_of_rule/output/sample_gate', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async (url: string) => {
        if (url.includes('/signals')) return new Response(JSON.stringify(SIGNALS), { status: 200 })
        return new Response('{}', { status: 404 })
      }),
    )
    const w = mount(SignalsView)
    await settle()
    const text = w.text()
    expect(text).toContain('龙头首阴')
    expect(text).toContain('v0.1.0')
    expect(text).toContain('3 个参数')
    // 参数表单按 spec 渲染
    expect(w.find('input[type="number"]').exists()).toBe(true)
    expect(w.findAll('select').length).toBeGreaterThanOrEqual(1)
    // 后端不返回的字段不渲染
    expect(text).not.toContain('时点规则')
    expect(text).not.toContain('最小样本门槛')
  })

  it('no_data 必须展示 meta.reason，而非空列表', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async (url: string, init?: RequestInit) => {
        if (url.includes('/signals/') && init?.method === 'POST') {
          return new Response(JSON.stringify(RUN_NO_DATA), { status: 200 })
        }
        if (url.includes('/signals')) return new Response(JSON.stringify(SIGNALS), { status: 200 })
        return new Response('{}', { status: 404 })
      }),
    )
    const w = mount(SignalsView)
    await settle()
    await w.find('.run-actions button').trigger('click')
    await settle()
    const text = w.text()
    expect(text).toContain('no_data')
    expect(text).toContain('涨停池在窗口内无 limit_type=up 数据')
    expect(text).toContain('未产出命中')
  })

  it('ok 结果原样完整展示 reason，不截断', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async (url: string, init?: RequestInit) => {
        if (url.includes('/signals/') && init?.method === 'POST') {
          return new Response(JSON.stringify(RUN_OK), { status: 200 })
        }
        if (url.includes('/signals')) return new Response(JSON.stringify(SIGNALS), { status: 200 })
        return new Response('{}', { status: 404 })
      }),
    )
    const w = mount(SignalsView)
    await settle()
    await w.find('.run-actions button').trigger('click')
    await settle()
    const reason = w.find('.reason-cell')
    expect(reason.exists()).toBe(true)
    expect(reason.text()).toBe(RUN_OK.results[0].reason)
    expect(w.text()).toContain('600001.SH')
  })

  it('422 展示可读错误，不吞', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async (url: string, init?: RequestInit) => {
        if (url.includes('/signals/') && init?.method === 'POST') {
          return new Response(JSON.stringify({ detail: 'signal error: 参数 lookback=1 < min 3' }), { status: 422 })
        }
        if (url.includes('/signals')) return new Response(JSON.stringify(SIGNALS), { status: 200 })
        return new Response('{}', { status: 404 })
      }),
    )
    const w = mount(SignalsView)
    await settle()
    await w.find('.run-actions button').trigger('click')
    await settle()
    const text = w.text()
    expect(text).toContain('422')
    expect(text).toContain('参数 lookback=1 < min 3')
  })
})
