<script setup lang="ts">
import { computed, reactive, ref } from 'vue'
import { api, type AlertQuery } from '../api/client'
import type { Alert, AlertListResponse } from '../api/types'
import { useAsync } from '../composables/useAsync'
import Panel from '../components/ui/Panel.vue'
import Badge from '../components/ui/Badge.vue'
type BadgeVariant = 'draft' | 'backtested' | 'retired' | 'success' | 'warn' | 'danger' | 'info' | 'neutral'
import DataTable from '../components/ui/DataTable.vue'
import type { Column } from '../components/ui/types'
import LoadingState from '../components/ui/LoadingState.vue'
import ErrorState from '../components/ui/ErrorState.vue'
import EmptyState from '../components/ui/EmptyState.vue'

const DISCLAIMER = '研究参考 · 不可执行 · 未回测'
const DEFAULT_LIMIT = 200

/* ------------------------------------------------------------ 筛选表单 */
const filters = reactive({
  trade_date: '',
  rule_id: '',
  symbol: '',
  limit: DEFAULT_LIMIT,
})

/** 当前已提交的查询（点「查询」才生效，避免逐键请求）。 */
const query = ref<AlertQuery>({ limit: DEFAULT_LIMIT })

const alerts = useAsync<AlertListResponse>(() => api.alerts(query.value))

function search() {
  const q: AlertQuery = { limit: filters.limit || DEFAULT_LIMIT }
  if (filters.trade_date) q.date = filters.trade_date
  if (filters.rule_id.trim()) q.rule_id = filters.rule_id.trim()
  if (filters.symbol.trim()) q.symbol = filters.symbol.trim()
  query.value = q
  alerts.run()
}

function reset() {
  filters.trade_date = ''
  filters.rule_id = ''
  filters.symbol = ''
  filters.limit = DEFAULT_LIMIT
  search()
}

// 首屏加载最近一批（不设日期，后端按 trade_date DESC 排序）
search()

/* -------------------------------------------------------------- 展示映射 */
/**
 * severity → Badge 色调。这是信息严重度，不是涨跌语义：
 * high 最强调（danger），info 最弱（neutral）。
 */
const SEVERITY_VARIANT: Record<Alert['severity'], BadgeVariant> = {
  high: 'danger',
  medium: 'warn',
  low: 'info',
  info: 'neutral',
}

function severityVariant(s: Alert['severity']): BadgeVariant {
  return SEVERITY_VARIANT[s] ?? 'neutral'
}

const data = computed<AlertListResponse | null>(() => alerts.data.value)
const list = computed<Alert[]>(() => data.value?.alerts ?? [])
const isMissing = computed(() => data.value?.source === 'missing')

const columns: Column<Alert>[] = [
  { key: 'trade_date', label: '交易日', mono: true, width: '104px' },
  { key: 'symbol', label: '代码', mono: true, width: '104px' },
  {
    key: 'rule_id',
    label: '规则',
    width: 'auto',
    format: (_v, row) => `${row.rule_id}@${row.rule_version}`,
  },
  { key: 'severity', label: '严重度', width: '76px' },
  { key: 'reason', label: '原因', width: 'auto' },
]

/** 选中行展示 evidence / params 原文。 */
const selected = ref<Alert | null>(null)

function toggleDetail(a: Alert) {
  selected.value = selected.value?.alert_id === a.alert_id ? null : a
}

function detailJson(a: Alert): string {
  return JSON.stringify({ evidence: a.evidence, params: a.params }, null, 2)
}
</script>

<template>
  <div>
    <div class="page-head">
      <h1>预警</h1>
      <span class="research-tag">{{ DISCLAIMER }}</span>
    </div>

    <div class="disclaimer mb">
      收盘后批量预警结果，仅供研究参考。预警不是交易指令，不可执行，未回测。
    </div>

    <Panel title="筛选" subtitle="GET /alerts · query params">
      <form class="toolbar filters" @submit.prevent="search">
        <label class="field">
          <span class="field-label">交易日</span>
          <input v-model="filters.trade_date" type="date" />
        </label>
        <label class="field">
          <span class="field-label">规则 rule_id</span>
          <input v-model="filters.rule_id" type="text" placeholder="如 limit_up_open" />
        </label>
        <label class="field">
          <span class="field-label">代码 symbol</span>
          <input v-model="filters.symbol" type="text" placeholder="如 600000.SH / MARKET" />
        </label>
        <label class="field field-narrow">
          <span class="field-label">limit</span>
          <input v-model.number="filters.limit" type="number" min="1" max="5000" step="1" />
        </label>
        <div class="filter-actions">
          <button type="submit" :disabled="alerts.status.value === 'loading'">
            {{ alerts.status.value === 'loading' ? '查询中…' : '查询' }}
          </button>
          <button type="button" class="ghost" @click="reset">重置</button>
        </div>
      </form>
    </Panel>

    <div class="mt">
      <LoadingState v-if="alerts.status.value === 'loading' || alerts.status.value === 'idle'" text="加载预警" />
      <ErrorState
        v-else-if="alerts.status.value === 'error'"
        title="预警查询失败"
        :message="alerts.error.value"
        retryable
        @retry="alerts.run()"
      />
      <!-- source=missing：预警库不存在，是空态而非错误 -->
      <EmptyState
        v-else-if="isMissing"
        text="预警库尚未生成"
        hint="后端返回 source=missing，表示尚未跑过收盘后批量预警；不是查询错误。"
      />

      <Panel
        v-else
        title="预警列表"
        :subtitle="`${data?.count ?? 0} 条 · source=${data?.source ?? '—'} · ${data?.store ?? ''}`"
      >
        <DataTable
          :columns="columns"
          :rows="list"
          row-key="alert_id"
          :max-height="560"
          dense
          empty-text="当前筛选条件下无预警"
        >
          <template #cell-severity="{ value }">
            <Badge :variant="severityVariant(value)" :label="String(value)" dot />
          </template>
          <template #cell-reason="{ row }">
            <button type="button" class="reason-btn" :title="row.reason" @click="toggleDetail(row)">
              {{ row.reason }}
            </button>
          </template>
        </DataTable>

        <div v-if="selected" class="detail">
          <div class="detail-head">
            <span class="mono">{{ selected.alert_id }}</span>
            <button type="button" class="ghost detail-close" @click="selected = null">收起</button>
          </div>
          <div class="detail-reason">{{ selected.reason }}</div>
          <pre class="json">{{ detailJson(selected) }}</pre>
        </div>

        <div class="foot-disclaimer">{{ DISCLAIMER }} · 预警不是交易指令</div>
      </Panel>
    </div>
  </div>
</template>

<style scoped>
.page-head {
  display: flex;
  align-items: center;
  gap: var(--sp-16);
  margin-bottom: var(--sp-12);
  flex-wrap: wrap;
}
.page-head h1 { margin: 0; }
.page-head .research-tag { margin-left: auto; }
.mb { margin-bottom: var(--sp-16); }
.mt { margin-top: var(--sp-16); }

.filters { align-items: flex-end; }
.field { display: flex; flex-direction: column; gap: var(--sp-4); min-width: 150px; }
.field-narrow { min-width: 90px; max-width: 110px; }
.field-label { font-size: var(--fs-11); color: var(--color-text-dim); }
.filter-actions { display: flex; gap: var(--sp-8); margin-left: auto; }

.reason-btn {
  display: block;
  max-width: 560px;
  padding: 0;
  border: 0;
  background: none;
  color: var(--color-text);
  font: inherit;
  text-align: left;
  white-space: normal;
  line-height: 1.6;
  cursor: pointer;
  overflow: hidden;
  text-overflow: ellipsis;
}
.reason-btn:hover { color: var(--color-accent); }

.detail {
  margin-top: var(--sp-12);
  padding: var(--sp-12);
  border: 1px solid var(--color-line-soft);
  border-radius: var(--r-6);
  background: var(--color-panel-2);
}
.detail-head { display: flex; align-items: center; gap: var(--sp-12); font-size: var(--fs-11); }
.detail-close { margin-left: auto; font-size: var(--fs-11); padding: 2px 8px; }
.detail-reason { font-size: var(--fs-12); margin-top: var(--sp-8); line-height: 1.7; white-space: pre-wrap; }
.json {
  margin: var(--sp-8) 0 0;
  padding: var(--sp-12);
  background: var(--color-bg);
  border: 1px solid var(--color-line-soft);
  border-radius: var(--r-6);
  font-size: var(--fs-11);
  color: var(--color-text-dim);
  max-height: 260px;
  overflow: auto;
  white-space: pre-wrap;
  word-break: break-word;
}

.foot-disclaimer { margin-top: var(--sp-12); font-size: var(--fs-11); color: var(--color-warn); }

@media (max-width: 767px) {
  .field, .field-narrow { min-width: 0; max-width: none; width: 100%; }
  .filter-actions { margin-left: 0; }
}
</style>
