import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'
import Badge from './Badge.vue'

const CASES = [
  ['draft', 'draft'],
  ['backtested', 'backtested'],
  ['retired', 'retired'],
  ['success', '正常'],
  ['warn', '警告'],
  ['danger', '异常'],
  ['info', 'info'],
  ['neutral', '—'],
] as const

describe('Badge 状态映射', () => {
  for (const [variant, label] of CASES) {
    it(`${variant} -> ${label}`, () => {
      const w = mount(Badge, { props: { variant } })
      expect(w.text()).toBe(label)
      expect(w.classes()).toContain(variant)
      expect(w.attributes('data-variant')).toBe(variant)
    })
  }

  it('自定义 label 覆盖默认', () => {
    const w = mount(Badge, { props: { variant: 'draft', label: 'draft · 未回测' } })
    expect(w.text()).toBe('draft · 未回测')
  })

  it('dot 渲染圆点', () => {
    const w = mount(Badge, { props: { variant: 'success', dot: true } })
    expect(w.find('.dot').exists()).toBe(true)
  })
})
