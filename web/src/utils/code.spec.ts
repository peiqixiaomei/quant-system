import { describe, expect, it } from 'vitest'
import { normalizeCode } from './code'

describe('normalizeCode', () => {
  it('纯数字补交易所后缀', () => {
    expect(normalizeCode('600000')).toBe('600000.SH')
    expect(normalizeCode('000001')).toBe('000001.SZ')
    expect(normalizeCode('300001')).toBe('300001.SZ')
    expect(normalizeCode('430001')).toBe('430001.BJ')
    expect(normalizeCode('900901')).toBe('900901.SH')
  })
  it('已带后缀原样（统一大写）', () => {
    expect(normalizeCode('600000.sh')).toBe('600000.SH')
    expect(normalizeCode('000001.sz')).toBe('000001.SZ')
  })
  it('空与非法输入', () => {
    expect(normalizeCode('   ')).toBe('')
    expect(normalizeCode('abc')).toBe('ABC')
  })
})
