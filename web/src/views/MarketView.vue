<script setup lang="ts">
import { computed, ref } from 'vue'
import { api } from '../api/client'
import type { DailyResponse, DailyRow } from '../api/types'
import { useAsync } from '../composables/useAsync'
import StateBlock from '../components/StateBlock.vue'

const code = ref('600000.SH')
const start = ref('')
const end = ref('')
const submitted = ref('')

const daily = useAsync<DailyResponse>(() =>
  api.daily(submitted.value, start.value || undefined, end.value || undefined),
)

function search() {
  const c = code.value.trim().toUpperCase()
  if (!c) return
  submitted.value = c
  daily.run()
}

const rows = computed<DailyRow[]>(() => daily.data.value?.rows ?? [])

// 只做展示用折线：按收盘价等距取点，不做任何指标计算。
const chart = computed(() => {
  const closes = rows.value
    .map((r) => r.close)
    .filter((v): v is number => typeof v === 'number')
  if (closes.length < 2) return null
  const w = 900
  const h = 220
  const pad = 8
  const min = Math.min(...closes)
  const max = Math.max(...closes)
  const span = max - min || 1
  const step = (w - pad * 2) / (closes.length - 1)
  const points = closes.map((v, i) => {
    const x = pad + i * step
    const y = pad + (1 - (v - min) / span) * (h - pad * 2)
    return `${x.toFixed(1)},${y.toFixed(1)}`
  })
  const rising = closes[closes.length - 1] >= closes[0]
  return { w, h, points: points.join(' '), min, max, rising }
})

function fmt(v: number | null, digits = 2) {
  return v === null || v === undefined ? '—' : v.toFixed(digits)
}

function pctClass(v: number | null) {
  if (v === null) return ''
  return v > 0 ? 'up' : v < 0 ? 'down' : ''
}
</script>

<template>
  <div>
    <h1>行情</h1>

    <form class="toolbar" @submit.prevent="search">
      <input v-model="code" type="text" placeholder="代码，如 600000.SH" />
      <input v-model="start" type="date" title="起始日" />
      <input v-model="end" type="date" title="结束日" />
      <button type="submit" :disabled="daily.status.value === 'loading'">查询</button>
      <span class="muted">日线数据来自 /market/daily</span>
    </form>

    <section class="panel" style="margin-bottom: 16px">
      <h2>收盘价走势（SVG，仅展示）</h2>
      <StateBlock
        :status="daily.status.value"
        :error="daily.error.value"
        :empty="daily.status.value === 'success' && rows.length === 0"
        empty-text="该代码/区间无日线数据"
      >
        <svg
          v-if="chart"
          :viewBox="`0 0 ${chart.w} ${chart.h}`"
          width="100%"
          height="220"
          preserveAspectRatio="none"
        >
          <polyline
            :points="chart.points"
            fill="none"
            :stroke="chart.rising ? '#e05b5b' : '#3fa86a'"
            stroke-width="1.6"
          />
        </svg>
        <div v-else class="state">数据点不足，无法绘制走势</div>
        <div v-if="chart" class="muted" style="margin-top: 8px">
          区间 {{ rows[0]?.trade_date }} ~ {{ rows[rows.length - 1]?.trade_date }} ·
          收盘 {{ fmt(chart.min) }} ~ {{ fmt(chart.max) }} · 共 {{ rows.length }} 根
        </div>
      </StateBlock>
    </section>

    <section class="panel">
      <h2>日线明细</h2>
      <StateBlock
        :status="daily.status.value"
        :error="daily.error.value"
        :empty="daily.status.value === 'success' && rows.length === 0"
        empty-text="该代码/区间无日线数据"
      >
        <div class="table-wrap">
          <table>
            <thead>
              <tr>
                <th>日期</th>
                <th>开</th>
                <th>高</th>
                <th>低</th>
                <th>收</th>
                <th>涨跌幅%</th>
                <th>成交量</th>
                <th>成交额</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="r in rows" :key="r.trade_date">
                <td>{{ r.trade_date }}</td>
                <td>{{ fmt(r.open) }}</td>
                <td>{{ fmt(r.high) }}</td>
                <td>{{ fmt(r.low) }}</td>
                <td>{{ fmt(r.close) }}</td>
                <td :class="pctClass(r.pct_chg)">{{ fmt(r.pct_chg) }}</td>
                <td>{{ r.volume === null ? '—' : Math.round(r.volume).toLocaleString() }}</td>
                <td>{{ r.amount === null ? '—' : Math.round(r.amount).toLocaleString() }}</td>
              </tr>
            </tbody>
          </table>
        </div>
      </StateBlock>
    </section>
  </div>
</template>
