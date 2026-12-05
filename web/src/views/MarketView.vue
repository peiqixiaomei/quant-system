<script setup lang="ts">
import { computed, ref } from 'vue'
import { api } from '../api/client'
import type { DailyResponse, DailyRow } from '../api/types'
import { useAsync } from '../composables/useAsync'
import { normalizeCode } from '../utils/code'
import { fmtMoney, fmtPct, fmtVolume, tone } from '../design/format'
import Panel from '../components/ui/Panel.vue'
import Stat from '../components/ui/Stat.vue'
import Chart from '../components/ui/Chart.vue'
import type { CandlePoint } from '../components/ui/chart-types'
import DataTable from '../components/ui/DataTable.vue'
import type { Column } from '../components/ui/types'
import LoadingState from '../components/ui/LoadingState.vue'
import ErrorState from '../components/ui/ErrorState.vue'
import EmptyState from '../components/ui/EmptyState.vue'

const RANGES = [
  { label: '60 日', value: 60 },
  { label: '120 日', value: 120 },
  { label: '250 日', value: 250 },
] as const

const code = ref('600000.SH')
const range = ref<number>(60)
const submitted = ref('')
const normalized = ref('')

const daily = useAsync<DailyResponse>(() => api.daily(submitted.value))

function search() {
  const c = normalizeCode(code.value)
  if (!c) return
  code.value = c
  normalized.value = c
  submitted.value = c
  daily.run()
}

// 首屏默认查询一次
search()

const allRows = computed<DailyRow[]>(() => daily.data.value?.rows ?? [])
/** 区间只取尾部 N 根（升序数据）。 */
const rows = computed<DailyRow[]>(() => {
  const r = allRows.value
  return r.length > range.value ? r.slice(r.length - range.value) : r
})

const candles = computed<CandlePoint[]>(() =>
  rows.value.map((r) => ({
    label: r.trade_date,
    open: r.open,
    high: r.high,
    low: r.low,
    close: r.close,
    volume: r.volume,
    pct: r.pct_chg,
  })),
)

/* 指标条：全部由 /market/daily 行数据做展示汇总，不做业务指标计算。 */
const latest = computed<DailyRow | null>(() => rows.value[rows.value.length - 1] ?? null)

const rangeHigh = computed(() => {
  const hs = rows.value.map((r) => r.high).filter((v): v is number => typeof v === 'number')
  return hs.length ? Math.max(...hs) : null
})
const rangeLow = computed(() => {
  const ls = rows.value.map((r) => r.low).filter((v): v is number => typeof v === 'number')
  return ls.length ? Math.min(...ls) : null
})
/** 区间涨跌 = 末收盘相对首日 pre_close（首日无 pre_close 则用首日开盘），仅展示汇总。 */
const rangeChange = computed(() => {
  const first = rows.value[0]
  const last = latest.value
  if (!first || !last || last.close === null) return null
  const base = first.pre_close ?? first.open
  if (base === null || base === 0) return null
  return ((last.close - base) / base) * 100
})
const amountSum = computed(() => {
  const vals = rows.value.map((r) => r.amount).filter((v): v is number => typeof v === 'number')
  return vals.length ? vals.reduce((a, b) => a + b, 0) : null
})

const columns: Column<DailyRow>[] = [
  { key: 'trade_date', label: '日期', width: '110px', mono: true },
  { key: 'open', label: '开', align: 'right', format: (v) => fmtMoney(v as number | null) },
  { key: 'high', label: '高', align: 'right', format: (v) => fmtMoney(v as number | null) },
  { key: 'low', label: '低', align: 'right', format: (v) => fmtMoney(v as number | null) },
  { key: 'close', label: '收', align: 'right', format: (v) => fmtMoney(v as number | null) },
  { key: 'pct_chg', label: '涨跌幅', align: 'right', tone: 'up-down', format: (v) => fmtPct(v as number | null) },
  { key: 'volume', label: '成交量', align: 'right', format: (v) => fmtVolume(v as number | null) },
  { key: 'amount', label: '成交额', align: 'right', format: (v) => fmtVolume(v as number | null) },
]

const empty = computed(() => daily.notFound.value || (daily.status.value === 'success' && allRows.value.length === 0))
const rangeTone = computed(() => tone(rangeChange.value))
</script>

<template>
  <div>
    <div class="page-head">
      <h1>行情</h1>
      <form class="toolbar" @submit.prevent="search">
        <input v-model="code" type="text" placeholder="代码，如 600000 或 600000.SH" class="code-input" />
        <button type="submit" :disabled="daily.status.value === 'loading'">查询</button>
        <div class="range-switch">
          <button
            v-for="r in RANGES"
            :key="r.value"
            type="button"
            class="ghost"
            :class="{ active: range === r.value }"
            @click="range = r.value"
          >
            {{ r.label }}
          </button>
        </div>
      </form>
    </div>

    <div class="hint muted">
      输入纯数字自动补后缀（6/9 → .SH，0/2/3 → .SZ，4/8 → .BJ）；后端要求带后缀代码。
      <span v-if="normalized">当前查询：<b class="mono">{{ normalized }}</b></span>
    </div>

    <ErrorState
      v-if="daily.status.value === 'error'"
      title="行情加载失败"
      :message="daily.error.value"
      retryable
      class="mb"
      @retry="daily.run()"
    />
    <LoadingState
      v-else-if="daily.status.value === 'loading' || daily.status.value === 'idle'"
    />
    <EmptyState
      v-else-if="empty"
      text="该代码无日线数据"
      hint="请检查代码是否正确，或该股票在当前数据源中无记录（后端 404）"
    />

    <template v-else>
      <!-- 指标条 -->
      <Panel dense class="mb">
        <div class="metrics">
          <Stat label="最新收盘" :value="fmtMoney(latest?.close)" :hint="latest?.trade_date" />
          <Stat
            label="涨跌幅"
            :value="fmtPct(latest?.pct_chg)"
            :color="tone(latest?.pct_chg)"
            :hint="latest?.trade_date"
          />
          <Stat label="区间最高" :value="fmtMoney(rangeHigh)" />
          <Stat label="区间最低" :value="fmtMoney(rangeLow)" />
          <Stat label="区间涨跌" :value="fmtPct(rangeChange)" :color="rangeTone" :hint="`${rows.length} 根`" />
          <Stat label="成交额合计" :value="fmtVolume(amountSum)" hint="区间汇总" />
        </div>
      </Panel>

      <!-- K 线 + 成交量 -->
      <Panel title="K 线 · 日线" :subtitle="`${normalized} · ${rows.length} 根`" class="mb">
        <Chart type="candle" :candles="candles" :height="400" empty-text="数据点不足，无法绘制 K 线" />
        <div class="legend muted">
          <span class="lg"><i class="sw up" /> 涨（收 ≥ 开）</span>
          <span class="lg"><i class="sw down" /> 跌（收 &lt; 开）</span>
          <span>下方为成交量副图（同色，降透明度）</span>
        </div>
      </Panel>

      <!-- 明细 -->
      <Panel title="日线明细" :subtitle="`/market/daily · 区间 ${rows.length} 行（与 K 线同区间）`">
        <DataTable
          :columns="columns"
          :rows="[...rows].reverse()"
          row-key="trade_date"
          :max-height="520"
          dense
          empty-text="无日线数据"
        />
      </Panel>
    </template>
  </div>
</template>

<style scoped>
.page-head {
  display: flex;
  align-items: center;
  gap: var(--sp-16);
  margin-bottom: var(--sp-8);
  flex-wrap: wrap;
}
.page-head h1 { margin: 0; }
.page-head .toolbar { margin-left: auto; }
.code-input { width: 220px; }
.range-switch { display: inline-flex; gap: 0; }
.range-switch button { border-radius: 0; border-right-width: 0; }
.range-switch button:first-child { border-radius: var(--r-6) 0 0 var(--r-6); }
.range-switch button:last-child { border-radius: 0 var(--r-6) var(--r-6) 0; border-right-width: 1px; }
.range-switch button.active {
  color: var(--color-text);
  background: var(--color-accent-soft);
  border-color: var(--color-accent);
}
.hint { margin-bottom: var(--sp-16); }
.hint b { color: var(--color-text); }
.mb { margin-bottom: var(--sp-16); }
.metrics {
  display: grid;
  grid-template-columns: repeat(6, minmax(0, 1fr));
  gap: var(--sp-16);
}
.legend { display: flex; gap: var(--sp-16); margin-top: var(--sp-8); flex-wrap: wrap; }
.lg { display: inline-flex; align-items: center; gap: var(--sp-4); }
.sw { display: inline-block; width: 10px; height: 10px; border-radius: 2px; }
.sw.up { background: var(--color-up); }
.sw.down { background: var(--color-down); }

@media (max-width: 1279px) {
  .metrics { grid-template-columns: repeat(3, minmax(0, 1fr)); }
}
@media (max-width: 767px) {
  .metrics { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
</style>
