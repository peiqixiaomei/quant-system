import { describe, expect, it } from 'vitest'
import { fmtInt, fmtMoney, fmtPct, fmtSigned, fmtVolume, tone } from './format'

describe('format.fmtMoney', () => {
  it('千分位 + 2 位小数', () => {
    expect(fmtMoney(1234567.891)).toBe('1,234,567.89')
    expect(fmtMoney(0)).toBe('0.00')
    expect(fmtMoney(-1234.5)).toBe('-1,234.50')
  })
  it('缺失一律 —', () => {
    expect(fmtMoney(null)).toBe('—')
    expect(fmtMoney(undefined)).toBe('—')
    expect(fmtMoney(Number.NaN)).toBe('—')
    expect(fmtMoney(Number.POSITIVE_INFINITY)).toBe('—')
  })
})

describe('format.fmtPct', () => {
  it('正数带 +，负数带 -', () => {
    expect(fmtPct(3.214)).toBe('+3.21%')
    expect(fmtPct(-1.005)).toBe('-1.00%')
    expect(fmtPct(0)).toBe('0.00%')
  })
  it('digits 可配', () => {
    expect(fmtPct(1.23456, 3)).toBe('+1.235%')
  })
  it('缺失 —', () => {
    expect(fmtPct(null)).toBe('—')
    expect(fmtPct(Number.NaN)).toBe('—')
  })
})

describe('format.fmtSigned', () => {
  it('正负号', () => {
    expect(fmtSigned(1.5)).toBe('+1.50')
    expect(fmtSigned(-1.5)).toBe('-1.50')
    expect(fmtSigned(0)).toBe('0.00')
    expect(fmtSigned(2, 0)).toBe('+2')
  })
  it('缺失 —', () => {
    expect(fmtSigned(undefined)).toBe('—')
    expect(fmtSigned(Number.NaN)).toBe('—')
  })
})

describe('format.fmtVolume', () => {
  it('万 / 亿 缩写', () => {
    expect(fmtVolume(123_000_000)).toBe('1.23 亿')
    expect(fmtVolume(12_300)).toBe('1.23 万')
    expect(fmtVolume(999)).toBe('999')
  })
  it('负数保留符号', () => {
    expect(fmtVolume(-123_000_000)).toBe('-1.23 亿')
  })
  it('缺失 —', () => {
    expect(fmtVolume(null)).toBe('—')
    expect(fmtVolume(Number.NaN)).toBe('—')
  })
})

describe('format.fmtInt', () => {
  it('整数千分位', () => {
    expect(fmtInt(1234567)).toBe('1,234,567')
    expect(fmtInt(0)).toBe('0')
  })
  it('缺失 —', () => {
    expect(fmtInt(null)).toBe('—')
    expect(fmtInt(undefined)).toBe('—')
  })
})

describe('format.tone', () => {
  it('正负零与缺失', () => {
    expect(tone(1)).toBe('up')
    expect(tone(-1)).toBe('down')
    expect(tone(0)).toBe('flat')
    expect(tone(null)).toBe('none')
    expect(tone(undefined)).toBe('none')
    expect(tone(Number.NaN)).toBe('none')
  })
})
