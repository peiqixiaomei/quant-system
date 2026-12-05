<script setup lang="ts">
import { computed, ref } from 'vue'
import { api } from '../api/client'
import type { Report, ReportBundle, ReportList, ReportType } from '../api/types'
import { useAsync } from '../composables/useAsync'
import { fmtInt } from '../design/format'
import Panel from '../components/ui/Panel.vue'
import Badge from '../components/ui/Badge.vue'
import DataTable from '../components/ui/DataTable.vue'
import type { Column } from '../components/ui/types'
import LoadingState from '../components/ui/LoadingState.vue'
import ErrorState from '../components/ui/ErrorState.vue'
import EmptyState from '../components/ui/EmptyState.vue'

/**
 * 报告页：只读已落库报告（/reports、/reports/{date}），不重算。
 * markdown 与 content 原样展示，前端不做业务计算。
 */
const TYPE_FILTERS: { label: string; value: ReportType | '' }[] = [
  { label: '全部', value: '' },
  { label: '收盘复盘', value: 'daily_review' },
  { label: '研究报告', value: 'research' },
]

const reportType = ref<ReportType | ''>('')
const selectedDate = ref('')

const list = useAsync<ReportList>(() =>
  api.reports(reportType.value ? { report_type: reportType.value } : {}),
)
const detail = useAsync<ReportBundle>(() => api.report(selectedDate.value))

list.run()

function changeFilter(v: ReportType | '') {
  reportType.value = v
  list.run()
}

/** 被点击的那份报告（同日可能有多份，详情里高亮）。 */
const selectedType = ref<ReportType | ''>('')

function openReport(r: Report) {
  selectedDate.value = r.trade_date
  selectedType.value = r.report_type
  detail.run()
}

/** 同日可能有 daily_review + research 两份，单字段 key 会重复，派生复合 key。 */
type ReportRow = Report & { rowKey: string }

const reports = computed<ReportRow[]>(() =>
  (list.data.value?.reports ?? []).map((r) => ({
    ...r,
    rowKey: `${r.trade_date}:${r.report_type}`,
  })),
)
const listEmpty = computed(
  () =>
    list.status.value === 'success' &&
    (list.notFound.value || reports.value.length === 0 || list.data.value?.source === 'missing'),
)
/** 被点击的那份置顶，其余按后端顺序（report_type 升序）保留。 */
const detailReports = computed(() => {
  const list = detail.data.value?.reports ?? []
  if (!selectedType.value) return list
  return [...list].sort((a, b) =>
    a.report_type === selectedType.value ? -1 : b.report_type === selectedType.value ? 1 : 0,
  )
})
const detailEmpty = computed(
  () =>
    detail.status.value === 'success' &&
    (detail.notFound.value ||
      detail.data.value?.count === 0 ||
      detail.data.value?.source === 'missing' ||
      detailReports.value.length === 0),
)

const DISCLAIMER = '研究参考 · 不可执行 · 未回测'

function typeLabel(t: ReportType | string): string {
  return t === 'daily_review' ? '收盘复盘' : t === 'research' ? '研究报告' : t
}

const columns: Column<ReportRow>[] = [
  { key: 'trade_date', label: '交易日', mono: true, width: '110px' },
  { key: 'report_type', label: '类型', width: '100px', format: (v) => typeLabel(v as string) },
  { key: 'generated_at', label: '生成时刻', mono: true },
  {
    key: 'has_data',
    label: '有数据',
    width: '80px',
    format: (v) => (v ? '是' : '否'),
    tone: 'flat',
  },
]

function contentText(r: Report): string {
  try {
    return JSON.stringify(r.content, null, 2)
  } catch {
    return String(r.content)
  }
}
</script>

<template>
  <div>
    <div class="page-head">
      <h1>报告</h1>
      <div class="toolbar">
        <div class="range-switch">
          <button
            v-for="f in TYPE_FILTERS"
            :key="f.value"
            type="button"
            class="ghost"
            :class="{ active: reportType === f.value }"
            @click="changeFilter(f.value)"
          >
            {{ f.label }}
          </button>
        </div>
        <span class="muted mono">/reports</span>
      </div>
    </div>

    <div class="disclaimer mb">{{ DISCLAIMER }}（报告内容仅供研究，未回测、不可执行）</div>

    <div class="grid cols-2">
      <!-- 列表 -->
      <Panel title="已落库报告" :subtitle="`${reports.length} 份`">
        <template #actions>
          <Badge variant="neutral" label="只读 · 不重算" />
        </template>
        <LoadingState v-if="list.status.value === 'loading' || list.status.value === 'idle'" compact />
        <ErrorState
          v-else-if="list.status.value === 'error'"
          compact
          title="报告列表加载失败"
          :message="list.error.value"
          retryable
          @retry="list.run()"
        />
        <EmptyState
          v-else-if="listEmpty"
          compact
          text="暂无已落库报告"
          hint="后端 /reports 返回 source=missing：报告库尚未生成过，可先跑 alerts/report_runner。"
        />
        <template v-else>
          <p class="col-note muted">点击行查看该日报告详情。</p>
          <DataTable
            :columns="columns"
            :rows="reports"
            row-key="rowKey"
            :max-height="520"
            dense
            empty-text="暂无报告"
          >
            <template #cell-trade_date="{ row }">
              <button type="button" class="link-btn mono" @click="openReport(row as ReportRow)">
                {{ (row as ReportRow).trade_date }}
              </button>
            </template>
          </DataTable>
        </template>
      </Panel>

      <!-- 详情 -->
      <Panel title="报告详情" :subtitle="selectedDate ? `/reports/${selectedDate}` : '选择左侧报告'">
        <template #actions>
          <Badge variant="warn" :label="DISCLAIMER" />
        </template>
        <EmptyState v-if="!selectedDate" compact text="尚未选择报告" hint="点击左侧列表中的交易日查看详情。" />
        <LoadingState v-else-if="detail.status.value === 'loading'" compact />
        <ErrorState
          v-else-if="detail.status.value === 'error'"
          compact
          title="报告详情加载失败"
          :message="detail.error.value"
          retryable
          @retry="detail.run()"
        />
        <EmptyState
          v-else-if="detailEmpty"
          compact
          :text="`${selectedDate} 无已落库报告`"
          :hint="detail.data.value?.disclaimer ?? '后端 count=0 / source=missing：该日尚无报告，不是错误。'"
        />
        <div v-else class="reports">
          <div class="detail-head">
            <span class="mono">{{ detail.data.value?.trade_date }}</span>
            <span class="muted">共 {{ fmtInt(detail.data.value?.count) }} 份</span>
            <span class="muted mono">source={{ detail.data.value?.source }}</span>
          </div>
          <p class="detail-disclaimer">{{ detail.data.value?.disclaimer }}</p>
          <article
            v-for="r in detailReports"
            :key="r.report_type"
            class="report"
            :class="{ picked: r.report_type === selectedType }"
          >
            <header class="report-head">
              <h3>{{ typeLabel(r.report_type) }}</h3>
              <Badge v-if="r.report_type === selectedType" variant="info" label="已选中" />
              <Badge :variant="r.has_data ? 'success' : 'warn'" :label="r.has_data ? '有数据' : '无行情数据'" />
              <span class="muted mono">schema {{ r.schema_version }}</span>
              <span class="muted mono">as_of {{ r.data_as_of }}</span>
              <span class="muted mono">生成 {{ r.generated_at }}</span>
            </header>
            <pre class="markdown">{{ r.markdown }}</pre>
            <details class="content">
              <summary class="muted">content 原样（JSON）</summary>
              <pre class="json">{{ contentText(r) }}</pre>
            </details>
          </article>
        </div>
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
.page-head .toolbar { margin-left: auto; display: flex; align-items: center; gap: var(--sp-12); }
.range-switch { display: inline-flex; gap: 0; }
.range-switch button { border-radius: 0; border-right-width: 0; }
.range-switch button:first-child { border-radius: var(--r-6) 0 0 var(--r-6); }
.range-switch button:last-child { border-radius: 0 var(--r-6) var(--r-6) 0; border-right-width: 1px; }
.range-switch button.active {
  color: var(--color-text);
  background: var(--color-accent-soft);
  border-color: var(--color-accent);
}
.mb { margin-bottom: var(--sp-16); }
.col-note { font-size: var(--fs-11); margin: 0 0 var(--sp-8); }
.link-btn {
  background: none;
  border: 0;
  padding: 0;
  color: var(--color-accent);
  cursor: pointer;
  font-size: inherit;
}
.link-btn:hover { text-decoration: underline; }

.detail-head { display: flex; align-items: baseline; gap: var(--sp-12); flex-wrap: wrap; font-size: var(--fs-12); }
.detail-disclaimer {
  margin: var(--sp-8) 0 var(--sp-12);
  font-size: var(--fs-11);
  color: var(--color-warn);
}
.report { border-top: 1px solid var(--color-line-soft); padding-top: var(--sp-12); margin-top: var(--sp-12); }
.report:first-of-type { border-top: 0; margin-top: 0; padding-top: 0; }
.report.picked {
  border-left: 2px solid var(--color-accent);
  padding-left: var(--sp-12);
  margin-left: calc(var(--sp-12) * -1);
}
.report-head { display: flex; align-items: center; gap: var(--sp-8); flex-wrap: wrap; margin-bottom: var(--sp-8); }
.report-head h3 { font-size: var(--fs-13); margin: 0; }
.markdown, .json {
  margin: 0;
  padding: var(--sp-12);
  background: var(--color-panel-2);
  border: 1px solid var(--color-line-soft);
  border-radius: var(--r-6);
  font-family: var(--font-mono);
  font-size: var(--fs-11);
  line-height: 1.6;
  white-space: pre-wrap;
  word-break: break-word;
  max-height: 420px;
  overflow: auto;
}
.json { max-height: 260px; margin-top: var(--sp-8); }
.content { margin-top: var(--sp-8); }
.content summary { cursor: pointer; font-size: var(--fs-11); }
</style>
