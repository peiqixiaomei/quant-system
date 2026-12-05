/**
 * 股票代码规范化：后端 /market/daily 要求带交易所后缀（如 600000.SH）。
 * 用户可输入 600000 或 600000.SH，这里只补后缀，不做任何行情计算。
 *
 * 规则（A 股常见前缀）：
 *  6xxxxx / 9xxxxx  -> .SH（上交所，含 B 股 900xxx）
 *  0xxxxx / 2xxxxx  -> .SZ（深交所，含 B 股 200xxx）
 *  3xxxxx           -> .SZ（创业板）
 *  4xxxxx / 8xxxxx  -> .BJ（北交所）
 * 已带 .SH/.SZ/.BJ 后缀时原样返回（统一大写）。
 */
const SUFFIX_RE = /^(.*)\.(SH|SZ|BJ)$/i

export function normalizeCode(raw: string): string {
  const s = raw.trim().toUpperCase()
  if (!s) return ''
  if (SUFFIX_RE.test(s)) return s
  if (/^\d{6}$/.test(s)) {
    const head = s[0]
    if (head === '6' || head === '9') return `${s}.SH`
    if (head === '0' || head === '2' || head === '3') return `${s}.SZ`
    if (head === '4' || head === '8') return `${s}.BJ`
  }
  return s
}
