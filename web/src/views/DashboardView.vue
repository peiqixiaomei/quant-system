<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { api } from '../api/client'
import {
  BUCKET_ORDER,
  bucketSign,
  type BreadthResponse,
  type HealthResponse,
  type LatestTradeDate,
  type Signal,
} from '../api/types'
import { useAsync } from '../composables/useAsync'
import { fmtInt } from '../design/format'
import Panel from '../components/ui/Panel.vue'
import Stat from '../components/ui/Stat.vue'
import Chart from '../components/ui/Chart.vue'
import type { BarPoint } from '../components/ui/chart-types'
import Badge from '../components/ui/Badge.vue'
import LoadingState from '../components/ui/LoadingState.vue'
import ErrorState from '../components/ui/ErrorState.vue'
import EmptyState from '../components/ui/EmptyState.vue'

/**
 * 默认日期来自 GET /market/latest-trade-date（库内最新交易日）。
 * has_data=false 时不发 breadth 请求，直接走「行情库暂无数据」空态。
 * 用户手动改日期时以用户选择为准（watch 触发 breadth）。
 */
const date = ref('')

const health = useAsync<HealthResponse>(() => api.health())
const latest = useAsync<LatestTradeDate>(() => api.latestTradeDate())
const breadth = useAsync<BreadthResponse>(() => api.breadth(date.value))
const signals = useAsync<Signal[]>(() => api.signals())

/** 行情库为空：不发 breadth，页面展示空态。 */
const noMarketData = computed(
  () => latest.status.value === 'success' && latest.data.value?.has_data === false,
)

onMounted(async () => {
  health.run()
  signals.run()
  await latest.run()
  const d = latest.data.value
  if (d?.has_data && d.trade_date) {
    date.value = d.trade_date
  }
})

watch(date, (d) => {
  if (!d) return
  breadth.run()
})

const notClosed = computed(() => latest.data.value?.has_data === true && latest.data.value.is_closed === false)

async function reloadLatest() {
  await latest.run()
  const d = latest.data.value
  if (d?.has_data && d.trade_date) date.value = d.trade_date
}

const buckets = computed(() => breadth.data.value?.buckets ?? {})

function sumOf(names: readonly string[]): number {
  return names.reduce((acc, n) => acc + (buckets.value[n] ?? 0), 0)
}

/**
 * 两套口径并存，都对，但语义不同：
 *  - KPI「上涨/下跌/平盘家数」用后端的真实计数 up_count/down_count/flat_count
 *    （pct_chg >0 / <0 / =0），覆盖全部个股，含 0<pct<1 与 -1<pct<0；
 *  - 11 档柱状图与「涨幅≥10% / 跌幅≤-10%」用 buckets 档位语义：
 *    正档合计是「涨幅 ≥1%」，负档合计是「跌幅 ≤-1%」，都小于真实涨/跌家数；
 *    '-1~1' 是 -1% ≤ 涨跌幅 < 1%，不是平盘(=0)；边界档含非涨跌停个股。
 * 不要把档位合计当成涨跌家数，也不要把平盘计数当成 '-1~1' 档。
 */
const upCount = computed(() => breadth.data.value?.up_count)
const downCount = computed(() => breadth.data.value?.down_count)
const flatCount = computed(() => breadth.data.value?.flat_count)
const withinOnePct = computed(() => sumOf(BUCKET_ORDER.filter((n) => bucketSign(n) === 0)))
const gain10Plus = computed(() => buckets.value['>=10'] ?? 0)
const loss10Minus = computed(() => buckets.value['<=-10'] ?? 0)
const sample = computed(() => breadth.data.value?.sample ?? 0)

/**
 * 自洽校验：up + down + flat === sample，且 11 档合计 === sample。
 * null_count 不计入 sample（pct_chg IS NULL），故当日全部行数 = sample + null_count；
 * 前端拿不到独立的总行数，只能校验这两条恒等式。不自洽时不静默显示错数。
 */
const breadthConsistent = computed(() => {
  const d = breadth.data.value
  if (!d) return false
  const counts = d.up_count + d.down_count + d.flat_count
  const bucketSum = BUCKET_ORDER.reduce((acc, n) => acc + (d.buckets[n] ?? 0), 0)
  return counts === d.sample && bucketSum === d.sample
})

watch(breadth.data, (d) => {
  if (!d) return
  const counts = d.up_count + d.down_count + d.flat_count
  const bucketSum = BUCKET_ORDER.reduce((acc, n) => acc + (d.buckets[n] ?? 0), 0)
  if (counts !== d.sample || bucketSum !== d.sample) {
    console.warn('[breadth] 口径不自洽，KPI 暂不显示', {
      up: d.up_count,
      down: d.down_count,
      flat: d.flat_count,
      null: d.null_count,
      sample: d.sample,
      bucketSum,
    })
  }
})

/** 不自洽时三个计数显示「—」，避免把错数当真相。 */
function countText(v: number | undefined): string {
  return breadthConsistent.value ? fmtInt(v) : '—'
}

const barPoints = computed<BarPoint[]>(() =>
  BUCKET_ORDER.map((name) => ({
    label: name,
    value: buckets.value[name] ?? 0,
    sign: bucketSign(name),
  })),
)

const healthOk = computed(() => health.data.value?.status === 'ok')

const signalDefs = computed<Signal[]>(() => signals.data.value ?? [])
const allDraft = computed(
  () => signalDefs.value.length > 0 && signalDefs.value.every((s) => s.status === 'draft'),
)

const breadthEmpty = computed(
  () =>
    noMarketData.value ||
    (breadth.status.value === 'success' && (breadth.notFound.value || sample.value === 0)),
)
</script>

<template>
  <div class="dash">
    <div class="page-head">
      <h1>指挥台</h1>
      <div class="toolbar">
        <label class="date-label">交易日</label>
        <input v-model="date" type="date" :disabled="noMarketData" />
        <Badge v-if="notClosed" variant="warn" label="当日未收盘" />
        <span v-if="latest.data.value?.trade_date" class="muted latest-hint mono">
          最新交易日 {{ latest.data.value.trade_date }}
        </span>
      </div>
    </div>

    <!-- KPI 一行 -->
    <Panel dense class="kpi-panel">
      <LoadingState
        v-if="latest.status.value === 'loading' || latest.status.value === 'idle'"
        compact
        text="读取最新交易日"
      />
      <ErrorState
        v-else-if="latest.status.value === 'error'"
        compact
        title="最新交易日读取失败"
        :message="latest.error.value"
        retryable
        @retry="reloadLatest()"
      />
      <EmptyState
        v-else-if="noMarketData"
        compact
        text="行情库暂无数据"
        hint="后端 /market/latest-trade-date 返回 has_data=false：stock_daily 为空，暂无可展示的涨跌分布。"
      />
      <LoadingState
        v-else-if="breadth.status.value === 'loading' || breadth.status.value === 'idle'"
        compact
        text="涨跌分布加载中"
      />
      <ErrorState
        v-else-if="breadth.status.value === 'error'"
        compact
        title="涨跌分布加载失败"
        :message="breadth.error.value"
        retryable
        @retry="breadth.run()"
      />
      <EmptyState
        v-else-if="breadthEmpty"
        compact
        text="该交易日无涨跌样本"
        hint="请换一个交易日（后端 /market/breadth 对无数据返回 404）"
      />
      <div v-else class="kpi-row">
        <Stat label="样本数" :value="fmtInt(sample)" />
        <Stat label="上涨家数" :value="countText(upCount)" color="up" hint="pct_chg > 0" />
        <Stat label="下跌家数" :value="countText(downCount)" color="down" hint="pct_chg < 0" />
        <Stat label="平盘家数" :value="countText(flatCount)" color="flat" hint="pct_chg = 0" />
        <Stat label="±1% 内" :value="fmtInt(withinOnePct)" color="flat" hint="-1~1 档" />
        <Stat label="涨幅≥10%" :value="fmtInt(gain10Plus)" color="up" hint="含非涨停" />
        <Stat label="跌幅≤-10%" :value="fmtInt(loss10Minus)" color="down" hint="含非跌停" />
      </div>
    </Panel>

    <div class="grid cols-3 main-grid">
      <!-- 11 档分布 -->
      <Panel title="涨跌分布 · 11 档" subtitle="/market/breadth" class="span-2">
        <LoadingState
          v-if="latest.status.value === 'loading' || latest.status.value === 'idle'"
          compact
        />
        <EmptyState
          v-else-if="noMarketData"
          compact
          text="行情库暂无数据"
          hint="stock_daily 为空，无涨跌分布可展示。"
        />
        <LoadingState
          v-else-if="breadth.status.value === 'loading' || breadth.status.value === 'idle'"
          compact
        />
        <ErrorState
          v-else-if="breadth.status.value === 'error'"
          compact
          :message="breadth.error.value"
          retryable
          @retry="breadth.run()"
        />
        <EmptyState
          v-else-if="breadthEmpty"
          compact
          text="该交易日无涨跌样本"
          hint="请换一个交易日"
        />
        <template v-else>
          <Chart type="bar" :bars="barPoints" :height="260" />
          <div class="breadth-foot">
            <span>
              合计校验
              <Badge
                :variant="breadth.data.value?.sum_matches_sample ? 'success' : 'danger'"
                :label="breadth.data.value?.sum_matches_sample ? '通过' : '不通过'"
                dot
              />
            </span>
            <span class="muted">样本 {{ fmtInt(sample) }} · 源 {{ breadth.data.value?.source }}</span>
          </div>
        </template>
      </Panel>

      <!-- 数据健康 -->
      <Panel title="数据健康" subtitle="/health">
        <LoadingState
          v-if="health.status.value === 'loading' || health.status.value === 'idle'"
          compact
        />
        <ErrorState
          v-else-if="health.status.value === 'error'"
          compact
          :message="health.error.value"
          retryable
          @retry="health.run()"
        />
        <div v-else class="health">
          <div class="health-status">
            <Badge
              :variant="healthOk ? 'success' : 'danger'"
              :label="healthOk ? '正常' : '异常'"
              dot
            />
            <span class="muted">{{ health.data.value?.status }}</span>
          </div>
          <dl class="kv">
            <div><dt>db</dt><dd class="mono ellipsis" :title="health.data.value?.db">{{ health.data.value?.db ?? '—' }}</dd></div>
            <div><dt>backend</dt><dd>{{ health.data.value?.backend ?? '—' }}</dd></div>
            <div><dt>日线行数</dt><dd class="num">{{ fmtInt(health.data.value?.stock_daily_rows) }}</dd></div>
            <div><dt>source</dt><dd>{{ health.data.value?.source ?? '—' }}</dd></div>
          </dl>
        </div>
      </Panel>
    </div>

    <!-- 信号清单 -->
    <Panel title="已注册信号" subtitle="/signals · 定义清单，非今日命中">
      <template #actions>
        <span v-if="allDraft" class="muted">均为 draft</span>
      </template>
      <LoadingState
        v-if="signals.status.value === 'loading' || signals.status.value === 'idle'"
        compact
      />
      <ErrorState
        v-else-if="signals.status.value === 'error'"
        compact
        :message="signals.error.value"
        retryable
        @retry="signals.run()"
      />
      <EmptyState
        v-else-if="signals.notFound.value || signalDefs.length === 0"
        compact
        text="注册表暂无信号定义"
        hint="后端 /signals 返回 404 或空列表"
      />
      <template v-else>
        <div class="signal-count">
          <span class="big num">{{ signalDefs.length }}</span>
          <span class="muted">个信号定义</span>
        </div>
        <ul class="signal-list">
          <li v-for="s in signalDefs" :key="s.id">
            <span class="s-name">{{ s.name }}</span>
            <Badge :variant="s.status" :label="s.status" />
            <span class="s-id mono muted">{{ s.id }}</span>
            <span class="s-ver mute num">v{{ s.version }}</span>
          </li>
        </ul>
        <div class="muted signal-note">本面板展示信号定义，非今日命中结果；命中需在「信号」页单信号试跑。</div>
      </template>
    </Panel>
  </div>
</template>

<style scoped>
.page-head {
  display: flex;
  align-items: center;
  gap: var(--sp-16);
  margin-bottom: var(--sp-16);
  flex-wrap: wrap;
}
.page-head h1 { margin: 0; }
.page-head .toolbar { margin-left: auto; }
.date-label { font-size: var(--fs-12); color: var(--color-text-dim); }
.latest-hint { font-size: var(--fs-11); }

.kpi-panel { margin-bottom: var(--sp-16); }
.kpi-row {
  display: grid;
  grid-template-columns: repeat(7, minmax(0, 1fr));
  gap: var(--sp-16);
}
.main-grid { margin-bottom: var(--sp-16); }
.span-2 { grid-column: span 2; }

.breadth-foot {
  display: flex;
  align-items: center;
  gap: var(--sp-16);
  margin-top: var(--sp-12);
  font-size: var(--fs-12);
  color: var(--color-text-dim);
}
.breadth-foot span { display: inline-flex; align-items: center; gap: var(--sp-8); }

.health { display: flex; flex-direction: column; gap: var(--sp-12); }
.health-status { display: flex; align-items: center; gap: var(--sp-8); }
.kv { display: grid; grid-template-columns: 1fr; gap: var(--sp-8); margin: 0; }
.kv > div { display: flex; gap: var(--sp-12); align-items: baseline; min-width: 0; }
.kv dt { color: var(--color-text-mute); font-size: var(--fs-11); width: 66px; flex: none; }
.kv dd { margin: 0; font-size: var(--fs-12); min-width: 0; }
.ellipsis { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }

.signal-count { display: flex; align-items: baseline; gap: var(--sp-8); margin-bottom: var(--sp-8); }
.big { font-size: var(--fs-34); font-weight: 700; }
.signal-list { list-style: none; margin: 0; padding: 0; display: flex; flex-direction: column; }
.signal-list li {
  display: flex;
  align-items: center;
  gap: var(--sp-12);
  padding: var(--sp-8) 0;
  border-bottom: 1px solid var(--color-line-soft);
  min-width: 0;
}
.signal-list li:last-child { border-bottom: 0; }
.s-name { font-weight: 600; }
.s-id { min-width: 0; overflow: hidden; text-overflow: ellipsis; }
.s-ver { margin-left: auto; flex: none; }
.signal-note { margin-top: var(--sp-8); }

@media (max-width: 1279px) {
  .kpi-row { grid-template-columns: repeat(3, minmax(0, 1fr)); }
  .span-2 { grid-column: span 1; }
}
@media (max-width: 767px) {
  .kpi-row { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
</style>
