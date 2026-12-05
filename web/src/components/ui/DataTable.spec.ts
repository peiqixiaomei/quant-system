import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'
import DataTable from './DataTable.vue'
import type { Column } from './types'
import { fmtPct } from '../../design/format'

type Row = Record<string, unknown>

const columns: Column<Row>[] = [
  { key: 'code', label: '代码' },
  { key: 'close', label: '收盘', align: 'right' },
  { key: 'pct', label: '涨跌幅', align: 'right', tone: 'up-down', format: (v) => fmtPct(v as number | null) },
]

const rows: Row[] = [
  { code: '600000.SH', close: 8.05, pct: 3.21 },
  { code: '000001.SZ', close: 11.7, pct: -6.4 },
  { code: '300001.SZ', close: 29.2, pct: null },
]

describe('DataTable', () => {
  it('数字列右对齐，文本列左对齐', () => {
    const w = mount(DataTable, { props: { columns, rows, rowKey: 'code' } })
    const firstRow = w.findAll('tbody tr')[0]
    const tds = firstRow.findAll('td')
    expect(tds[0].attributes('data-align')).toBe('left')
    expect(tds[1].attributes('data-align')).toBe('right')
    expect(tds[2].attributes('data-align')).toBe('right')
    expect(tds[1].classes()).toContain('num')
  })

  it('tone=up-down 按符号着色', () => {
    const w = mount(DataTable, { props: { columns, rows, rowKey: 'code' } })
    const tds = w.findAll('tbody tr').map((tr) => tr.findAll('td')[2])
    expect(tds[0].classes()).toContain('up')
    expect(tds[1].classes()).toContain('down')
    // null -> none，文本为 —
    expect(tds[2].classes()).toContain('none')
    expect(tds[2].text()).toBe('—')
  })

  it('format 生效', () => {
    const w = mount(DataTable, { props: { columns, rows, rowKey: 'code' } })
    expect(w.findAll('tbody tr')[0].findAll('td')[2].text()).toBe('+3.21%')
  })

  it('空数据渲染空态', () => {
    const w = mount(DataTable, { props: { columns, rows: [], emptyText: '无数据' } })
    expect(w.text()).toContain('无数据')
  })

  it('loading 优先于空态', () => {
    const w = mount(DataTable, { props: { columns, rows: [], loading: true } })
    expect(w.text()).toContain('加载中')
  })
})
