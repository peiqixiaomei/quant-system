<script setup lang="ts">
/**
 * 统一图表封装，纯 SVG，不引图表库。
 * 三种类型：
 *  - candle：K 线（开高低收）+ 成交量副图，红涨绿跌
 *  - bar：分布柱状图（按 sign 分色，零轴虚线）
 *  - line：折线
 * 只做展示，不做任何指标计算。
 */
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { fmtPct, fmtVolume } from '../../design/format'
import type { BarPoint, CandlePoint, LinePoint } from './chart-types'

const props = withDefaults(
  defineProps<{
    type: 'candle' | 'bar' | 'line'
    candles?: CandlePoint[]
    bars?: BarPoint[]
    series?: LinePoint[]
    height?: number
    emptyText?: string
  }>(),
  {
    candles: () => [],
    bars: () => [],
    series: () => [],
    height: 360,
    emptyText: '暂无图表数据',
  },
)

const wrap = ref<HTMLDivElement | null>(null)
const width = ref(720)
let ro: ResizeObserver | null = null

onMounted(() => {
  if (!wrap.value) return
  const measure = () => {
    width.value = Math.max(320, wrap.value?.clientWidth ?? 720)
  }
  measure()
  if (typeof ResizeObserver === 'undefined') return
  ro = new ResizeObserver(measure)
  ro.observe(wrap.value)
})
onBeforeUnmount(() => ro?.disconnect())

const PAD_L = 10
const PAD_R = 58
const PAD_T = 12
const PAD_B = 22

const innerW = computed(() => Math.max(10, width.value - PAD_L - PAD_R))

/* ------------------------------------------------------------------ candle */
const validCandles = computed(() =>
  props.candles.filter(
    (c) => c.open !== null && c.high !== null && c.low !== null && c.close !== null,
  ),
)

const candleGeom = computed(() => {
  const rows = validCandles.value
  if (rows.length === 0) return null
  const H = props.height
  const volH = Math.round((H - PAD_T - PAD_B) * 0.22)
  const gap = 8
  const priceTop = PAD_T
  const priceBottom = H - PAD_B - volH - gap
  const priceH = Math.max(10, priceBottom - priceTop)

  const lows = rows.map((r) => r.low as number)
  const highs = rows.map((r) => r.high as number)
  let min = Math.min(...lows)
  let max = Math.max(...highs)
  if (min === max) {
    min -= 1
    max += 1
  }
  const padY = (max - min) * 0.05
  min -= padY
  max += padY
  const span = max - min || 1

  const vols = rows.map((r) => r.volume ?? 0)
  const maxVol = Math.max(1, ...vols)

  const n = rows.length
  const step = innerW.value / n
  const bodyW = Math.max(1, Math.min(12, step * 0.62))

  const y = (v: number) => priceTop + (1 - (v - min) / span) * priceH
  const volY = (v: number) => H - PAD_B - (v / maxVol) * volH

  const candles = rows.map((r, i) => {
    const cx = PAD_L + step * i + step / 2
    const o = r.open as number
    const c = r.close as number
    const up = c >= o
    return {
      i,
      cx,
      x: cx - bodyW / 2,
      bodyW,
      yHigh: y(r.high as number),
      yLow: y(r.low as number),
      yOpen: y(o),
      yClose: y(c),
      bodyY: Math.min(y(o), y(c)),
      bodyH: Math.max(1, Math.abs(y(o) - y(c))),
      up,
      volY: volY(r.volume ?? 0),
      volH: H - PAD_B - volY(r.volume ?? 0),
      row: r,
    }
  })

  // 价格轴刻度（5 条）
  const ticks = Array.from({ length: 5 }, (_, k) => {
    const v = min + (span * k) / 4
    return { v, y: y(v) }
  })

  // 日期标签：最多 6 个
  const labelEvery = Math.max(1, Math.ceil(n / 6))
  const dateTicks = rows
    .map((r, i) => ({ label: r.label, x: PAD_L + step * i + step / 2, i }))
    .filter((t) => t.i % labelEvery === 0 || t.i === n - 1)

  return { H, priceTop, priceBottom, priceH, volH, step, candles, ticks, dateTicks, min, max, volTop: H - PAD_B - volH }
})

const hover = ref<number | null>(null)

function onCandleMove(ev: MouseEvent) {
  const g = candleGeom.value
  if (!g || !wrap.value) return
  const rect = wrap.value.getBoundingClientRect()
  const x = ev.clientX - rect.left - PAD_L
  const idx = Math.floor(x / g.step)
  hover.value = idx >= 0 && idx < g.candles.length ? idx : null
}

const hoverCandle = computed(() => {
  const g = candleGeom.value
  if (!g || hover.value === null) return null
  return g.candles[hover.value] ?? null
})

/* --------------------------------------------------------------------- bar */
const barGeom = computed(() => {
  if (props.bars.length === 0) return null
  const H = props.height
  const top = PAD_T
  const bottom = H - PAD_B - 16
  const h = Math.max(10, bottom - top)
  const maxV = Math.max(1, ...props.bars.map((b) => b.value))
  const n = props.bars.length
  const step = innerW.value / n
  const bw = Math.max(2, Math.min(56, step * 0.6))
  const bars = props.bars.map((b, i) => {
    const bh = (b.value / maxV) * h
    return {
      ...b,
      x: PAD_L + step * i + (step - bw) / 2,
      y: bottom - bh,
      w: bw,
      h: Math.max(b.value > 0 ? 2 : 0, bh),
      cx: PAD_L + step * i + step / 2,
    }
  })
  // 零轴：位于「平盘」档（-1~1）正中，涨跌档在其两侧分色
  const flatIdx = props.bars.findIndex((b) => b.sign === 0)
  const zeroX =
    flatIdx >= 0 ? PAD_L + step * flatIdx + step / 2 : PAD_L + step * n * 0.5
  const grid = Array.from({ length: 4 }, (_, k) => ({
    v: Math.round((maxV * (k + 1)) / 4),
    y: bottom - (h * (k + 1)) / 4,
  }))
  return { H, top, bottom, bars, zeroX, grid, step }
})

const hoverBar = ref<number | null>(null)

function onBarMove(ev: MouseEvent) {
  const g = barGeom.value
  if (!g || !wrap.value) return
  const rect = wrap.value.getBoundingClientRect()
  const x = ev.clientX - rect.left - PAD_L
  const idx = Math.floor(x / g.step)
  hoverBar.value = idx >= 0 && idx < g.bars.length ? idx : null
}

const hoverBarItem = computed(() => {
  const g = barGeom.value
  if (!g || hoverBar.value === null) return null
  return g.bars[hoverBar.value] ?? null
})

/* -------------------------------------------------------------------- line */
const lineGeom = computed(() => {
  const pts = props.series.filter((p) => p.value !== null)
  if (pts.length < 2) return null
  const H = props.height
  const top = PAD_T
  const bottom = H - PAD_B - 16
  const h = Math.max(10, bottom - top)
  const vals = pts.map((p) => p.value as number)
  let min = Math.min(...vals)
  let max = Math.max(...vals)
  if (min === max) {
    min -= 1
    max += 1
  }
  const span = max - min || 1
  const n = pts.length
  const step = innerW.value / Math.max(1, n - 1)
  const y = (v: number) => top + (1 - (v - min) / span) * h
  const points = pts.map((p, i) => ({ x: PAD_L + i * step, y: y(p.value as number) }))
  const path = points.map((p, i) => `${i === 0 ? 'M' : 'L'}${p.x.toFixed(1)},${p.y.toFixed(1)}`).join(' ')
  const ticks = Array.from({ length: 4 }, (_, k) => {
    const v = min + (span * k) / 3
    return { v, y: y(v) }
  })
  return { H, path, points, ticks, min, max, step, top, bottom }
})

const isEmpty = computed(() => {
  if (props.type === 'candle') return validCandles.value.length === 0
  if (props.type === 'bar') return props.bars.length === 0
  return props.series.filter((p) => p.value !== null).length < 2
})

function tooltipStyle(x: number): Record<string, string> {
  const left = Math.min(Math.max(x, 90), width.value - 90)
  return { left: `${left}px` }
}

const upColor = 'var(--color-up)'
const downColor = 'var(--color-down)'
const flatColor = 'var(--color-flat)'
</script>

<template>
  <div ref="wrap" class="chart" :style="{ height: `${height}px` }">
    <svg
      v-if="!isEmpty"
      :width="width"
      :height="height"
      class="svg"
      @mouseleave="hover = null; hoverBar = null"
    >
      <!-- ---------------------------------------------------------- candle -->
      <template v-if="type === 'candle' && candleGeom">
        <!-- 价格网格 -->
        <g>
          <line
            v-for="t in candleGeom.ticks"
            :key="`pg-${t.v}`"
            :x1="PAD_L"
            :x2="PAD_L + innerW"
            :y1="t.y"
            :y2="t.y"
            stroke="var(--color-line-soft)"
            stroke-width="1"
          />
          <text
            v-for="t in candleGeom.ticks"
            :key="`pt-${t.v}`"
            :x="PAD_L + innerW + 6"
            :y="t.y + 3"
            fill="var(--color-text-mute)"
            font-size="10"
            class="num"
          >
            {{ t.v.toFixed(2) }}
          </text>
        </g>
        <!-- 成交量分隔 -->
        <line
          :x1="PAD_L"
          :x2="PAD_L + innerW"
          :y1="candleGeom.volTop"
          :y2="candleGeom.volTop"
          stroke="var(--color-line)"
          stroke-width="1"
        />
        <!-- K 线 -->
        <g>
          <g v-for="c in candleGeom.candles" :key="c.i">
            <line
              :x1="c.cx"
              :x2="c.cx"
              :y1="c.yHigh"
              :y2="c.yLow"
              :stroke="c.up ? upColor : downColor"
              stroke-width="1"
            />
            <rect
              :x="c.x"
              :y="c.bodyY"
              :width="c.bodyW"
              :height="c.bodyH"
              :fill="c.up ? upColor : downColor"
              :opacity="c.up ? 0.9 : 0.9"
            />
            <rect
              :x="c.x"
              :y="c.volY"
              :width="c.bodyW"
              :height="Math.max(0, c.volH)"
              :fill="c.up ? upColor : downColor"
              opacity="0.45"
            />
          </g>
        </g>
        <!-- 日期轴 -->
        <text
          v-for="t in candleGeom.dateTicks"
          :key="`dt-${t.i}`"
          :x="t.x"
          :y="height - 6"
          fill="var(--color-text-mute)"
          font-size="10"
          text-anchor="middle"
        >
          {{ t.label.slice(5) }}
        </text>
        <!-- hover 十字线 -->
        <line
          v-if="hoverCandle"
          :x1="hoverCandle.cx"
          :x2="hoverCandle.cx"
          :y1="candleGeom.priceTop"
          :y2="height - PAD_B"
          stroke="var(--color-text-mute)"
          stroke-width="1"
          stroke-dasharray="3 3"
        />
        <rect
          x="0"
          y="0"
          :width="PAD_L + innerW"
          :height="height"
          fill="transparent"
          @mousemove="onCandleMove"
        />
      </template>

      <!-- ------------------------------------------------------------- bar -->
      <template v-if="type === 'bar' && barGeom">
        <line
          v-for="g in barGeom.grid"
          :key="`bg-${g.v}`"
          :x1="PAD_L"
          :x2="PAD_L + innerW"
          :y1="g.y"
          :y2="g.y"
          stroke="var(--color-line-soft)"
          stroke-width="1"
        />
        <text
          v-for="g in barGeom.grid"
          :key="`bt-${g.v}`"
          :x="PAD_L + innerW + 6"
          :y="g.y + 3"
          fill="var(--color-text-mute)"
          font-size="10"
          class="num"
        >
          {{ g.v }}
        </text>
        <!-- 零轴：平盘档底色带 + 细虚线，避免穿过数值标签 -->
        <rect
          :x="barGeom.zeroX - barGeom.step / 2"
          :y="barGeom.top"
          :width="barGeom.step"
          :height="barGeom.bottom - barGeom.top"
          fill="var(--color-flat)"
          opacity="0.06"
        />
        <line
          :x1="barGeom.zeroX"
          :x2="barGeom.zeroX"
          :y1="barGeom.bottom"
          :y2="barGeom.bottom + 5"
          stroke="var(--color-text-mute)"
          stroke-width="1"
        />
        <g v-for="(b, i) in barGeom.bars" :key="b.label">
          <rect
            :x="b.x"
            :y="b.y"
            :width="b.w"
            :height="b.h"
            :fill="b.sign > 0 ? upColor : b.sign < 0 ? downColor : flatColor"
            :opacity="hoverBar === i ? 1 : 0.82"
            rx="2"
          />
          <text
            :x="b.cx"
            :y="b.y - 4"
            fill="var(--color-text-dim)"
            font-size="10"
            text-anchor="middle"
            class="num"
          >
            {{ b.value }}
          </text>
          <text
            :x="b.cx"
            :y="height - 6"
            fill="var(--color-text-mute)"
            font-size="10"
            text-anchor="middle"
          >
            {{ b.label }}
          </text>
        </g>
        <rect
          x="0"
          y="0"
          :width="PAD_L + innerW"
          :height="height"
          fill="transparent"
          @mousemove="onBarMove"
        />
      </template>

      <!-- ------------------------------------------------------------ line -->
      <template v-if="type === 'line' && lineGeom">
        <line
          v-for="t in lineGeom.ticks"
          :key="`lg-${t.v}`"
          :x1="PAD_L"
          :x2="PAD_L + innerW"
          :y1="t.y"
          :y2="t.y"
          stroke="var(--color-line-soft)"
          stroke-width="1"
        />
        <text
          v-for="t in lineGeom.ticks"
          :key="`lt-${t.v}`"
          :x="PAD_L + innerW + 6"
          :y="t.y + 3"
          fill="var(--color-text-mute)"
          font-size="10"
          class="num"
        >
          {{ t.v.toFixed(2) }}
        </text>
        <path :d="lineGeom.path" fill="none" stroke="var(--color-accent)" stroke-width="1.6" />
      </template>
    </svg>

    <div v-else class="chart-empty">{{ emptyText }}</div>

    <!-- tooltip: candle -->
    <div v-if="type === 'candle' && hoverCandle" class="tooltip" :style="tooltipStyle(hoverCandle.cx)">
      <div class="tt-title">{{ hoverCandle.row.label }}</div>
      <div class="tt-row"><span>开</span><b class="num">{{ hoverCandle.row.open?.toFixed(2) }}</b></div>
      <div class="tt-row"><span>高</span><b class="num">{{ hoverCandle.row.high?.toFixed(2) }}</b></div>
      <div class="tt-row"><span>低</span><b class="num">{{ hoverCandle.row.low?.toFixed(2) }}</b></div>
      <div class="tt-row"><span>收</span><b class="num">{{ hoverCandle.row.close?.toFixed(2) }}</b></div>
      <div class="tt-row">
        <span>涨跌</span>
        <b class="num" :class="(hoverCandle.row.pct ?? 0) >= 0 ? 'up' : 'down'">
          {{ fmtPct(hoverCandle.row.pct ?? null) }}
        </b>
      </div>
      <div class="tt-row"><span>量</span><b class="num">{{ fmtVolume(hoverCandle.row.volume) }}</b></div>
    </div>

    <!-- tooltip: bar -->
    <div v-if="type === 'bar' && hoverBarItem" class="tooltip" :style="tooltipStyle(hoverBarItem.cx)">
      <div class="tt-title">{{ hoverBarItem.label }}</div>
      <div class="tt-row"><span>只数</span><b class="num">{{ hoverBarItem.value }}</b></div>
    </div>
  </div>
</template>

<style scoped>
.chart { position: relative; width: 100%; }
.svg { display: block; overflow: visible; }
.chart-empty {
  height: 100%;
  display: grid;
  place-items: center;
  color: var(--color-text-mute);
  font-size: var(--fs-12);
  border: 1px dashed var(--color-line);
  border-radius: var(--r-6);
}
.tooltip {
  position: absolute;
  top: 8px;
  transform: translateX(-50%);
  pointer-events: none;
  background: var(--color-bg-elevated);
  border: 1px solid var(--color-line);
  border-radius: var(--r-6);
  box-shadow: var(--shadow-md);
  padding: var(--sp-8) var(--sp-12);
  font-size: var(--fs-11);
  z-index: var(--z-dropdown);
  min-width: 112px;
}
.tt-title { font-weight: 600; margin-bottom: 4px; color: var(--color-text); }
.tt-row { display: flex; justify-content: space-between; gap: var(--sp-16); color: var(--color-text-dim); line-height: 1.6; }
.tt-row b { color: var(--color-text); font-weight: 500; }
.tt-row b.up { color: var(--color-up); }
.tt-row b.down { color: var(--color-down); }
</style>
