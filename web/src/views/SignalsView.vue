<script setup lang="ts">
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { api, ApiError } from '../api/client'
import type { ParamSpec, Signal, SignalRunResponse } from '../api/types'
import { useAsync } from '../composables/useAsync'
import Panel from '../components/ui/Panel.vue'
import Badge from '../components/ui/Badge.vue'
import DataTable from '../components/ui/DataTable.vue'
import type { Column } from '../components/ui/types'
import LoadingState from '../components/ui/LoadingState.vue'
import ErrorState from '../components/ui/ErrorState.vue'
import EmptyState from '../components/ui/EmptyState.vue'

const DISCLAIMER = '研究参考 · 不可执行 · 未回测'

const signals = useAsync<Signal[]>(() => api.signals())
onMounted(() => signals.run())

const list = computed<Signal[]>(() => signals.data.value ?? [])

const selectedId = ref('')
watch(
  list,
  (ls) => {
    if (!selectedId.value && ls.length > 0) selectSignal(ls[0].id)
  },
  { immediate: true },
)

const selected = computed<Signal | null>(() => list.value.find((s) => s.id === selectedId.value) ?? null)

/* ------------------------------------------------------------ 参数表单 */
const paramValues = reactive<Record<string, unknown>>({})

function selectSignal(id: string) {
  selectedId.value = id
  const sig = list.value.find((s) => s.id === id)
  for (const k of Object.keys(paramValues)) delete paramValues[k]
  if (sig) {
    for (const [k, spec] of Object.entries(sig.params ?? {})) {
      paramValues[k] = spec.default ?? defaultFor(spec)
    }
  }
  runResult.value = null
  runError.value = ''
  runStatus.value = 'idle'
}

function defaultFor(spec: ParamSpec): unknown {
  if (spec.type === 'bool') return false
  if (spec.type === 'str') return spec.choices?.[0] ?? ''
  return spec.min ?? 0
}

function paramKeys(): string[] {
  return Object.keys(selected.value?.params ?? {})
}

/** 提交时按 spec.type 转换，int/float 空串不提交（保留后端默认）。 */
function collectParams(): Record<string, unknown> {
  const out: Record<string, unknown> = {}
  const specs = selected.value?.params ?? {}
  for (const [k, spec] of Object.entries(specs)) {
    const raw = paramValues[k]
    if (spec.type === 'bool') {
      out[k] = Boolean(raw)
    } else if (spec.type === 'int') {
      if (raw === '' || raw === null || raw === undefined) continue
      out[k] = Number.parseInt(String(raw), 10)
    } else if (spec.type === 'float') {
      if (raw === '' || raw === null || raw === undefined) continue
      out[k] = Number.parseFloat(String(raw))
    } else {
      out[k] = String(raw ?? '')
    }
  }
  return out
}

/* ---------------------------------------------------------------- 试跑 */
const runDate = ref(new Date(Date.now() - 86_400_000).toISOString().slice(0, 10))
const runResult = ref<SignalRunResponse | null>(null)
const runError = ref('')
const runStatus = ref<'idle' | 'loading' | 'done' | 'error'>('idle')

async function run() {
  if (!selected.value) return
  runStatus.value = 'loading'
  runError.value = ''
  runResult.value = null
  try {
    runResult.value = await api.signalRun(selected.value.id, {
      date: runDate.value,
      params: collectParams(),
    })
    runStatus.value = 'done'
  } catch (e) {
    runStatus.value = 'error'
    if (e instanceof ApiError) {
      if (e.status === 404) runError.value = `信号不存在（404）：${e.message}`
      else if (e.status === 422) runError.value = `参数或数据不合法（422）：${e.message}`
      else runError.value = `${e.message}（${e.path}）`
    } else {
      runError.value = e instanceof Error ? e.message : String(e)
    }
  }
}

const hitColumns: Column<Record<string, unknown>>[] = [
  { key: 'code', label: '代码', mono: true, width: '110px' },
  { key: 'trade_date', label: '交易日', mono: true, width: '110px' },
  {
    key: 'direction',
    label: '方向',
    align: 'right',
    width: '64px',
    format: (v) => (v === 1 ? '+1' : v === -1 ? '-1' : String(v ?? '—')),
  },
  {
    key: 'score',
    label: 'score',
    align: 'right',
    width: '80px',
    format: (v) => (typeof v === 'number' ? v.toFixed(4) : '—'),
  },
  { key: 'reason', label: 'reason', width: 'auto' },
]

const metaEntries = computed(() => {
  const meta = runResult.value?.meta ?? {}
  return Object.entries(meta)
    // reason / error 已单独醒目展示，这里不再重复
    .filter(([k]) => k !== 'reason' && k !== 'error')
    .map(([k, v]) => ({
      key: k,
      value: typeof v === 'string' ? v : JSON.stringify(v, null, 0),
    }))
})

const noData = computed(() => {
  const r = runResult.value
  return !!r && r.status !== 'ok'
})

const emptyHits = computed(() => {
  const r = runResult.value
  return !!r && r.status === 'ok' && r.count === 0
})

const statusVariant = computed(() => {
  const s = runResult.value?.status
  if (s === 'ok') return 'success' as const
  if (s === 'no_data') return 'warn' as const
  return 'danger' as const
})
</script>

<template>
  <div>
    <div class="page-head">
      <h1>信号</h1>
      <span class="research-tag">研究参考 · 不可执行 · 未回测</span>
    </div>

    <div class="disclaimer mb">
      全部信号均为研究参考 · 不可执行 · 未回测。status 为 draft 时不具备执行资格，本页不构成任何投资建议。
    </div>

    <LoadingState v-if="signals.status.value === 'loading' || signals.status.value === 'idle'" />
    <ErrorState
      v-else-if="signals.status.value === 'error'"
      title="信号列表加载失败"
      :message="signals.error.value"
      retryable
      @retry="signals.run()"
    />
    <EmptyState
      v-else-if="signals.notFound.value || list.length === 0"
      text="注册表暂无信号定义"
      hint="后端 /signals 返回 404 或空列表"
    />

    <div v-else class="grid layout-2">
      <!-- 信号清单 -->
      <Panel title="信号清单" :subtitle="`/signals · ${list.length} 个`" class="list-panel">
        <ul class="sig-list">
          <li
            v-for="s in list"
            :key="s.id"
            :class="{ active: s.id === selectedId }"
            @click="selectSignal(s.id)"
          >
            <div class="sig-top">
              <span class="sig-name">{{ s.name }}</span>
              <Badge :variant="s.status" :label="s.status" />
            </div>
            <div class="sig-meta">
              <span class="mono muted">{{ s.id }}</span>
              <span class="mute num">v{{ s.version }}</span>
              <span class="mute">{{ Object.keys(s.params ?? {}).length }} 个参数</span>
            </div>
            <div class="sig-disclaimer">{{ s.disclaimer || DISCLAIMER }}</div>
          </li>
        </ul>
      </Panel>

      <!-- 试跑 -->
      <div class="run-col">
        <Panel v-if="selected" :title="`单信号试跑 · ${selected.name}`" subtitle="POST /signals/{id}/run">
          <template #actions>
            <Badge :variant="selected.status" :label="selected.status" />
          </template>

          <div class="run-form">
            <label class="field">
              <span class="field-label">交易日</span>
              <input v-model="runDate" type="date" />
            </label>
            <label v-for="key in paramKeys()" :key="key" class="field">
              <span class="field-label">
                {{ key }}
                <span class="field-type">{{ selected.params[key].type }}</span>
              </span>

              <select v-if="selected.params[key].type === 'bool'" v-model="paramValues[key]">
                <option :value="true">true</option>
                <option :value="false">false</option>
              </select>

              <select
                v-else-if="selected.params[key].choices"
                v-model="paramValues[key]"
              >
                <option v-for="c in selected.params[key].choices" :key="c" :value="c">{{ c }}</option>
              </select>

              <input
                v-else-if="selected.params[key].type === 'int' || selected.params[key].type === 'float'"
                v-model="paramValues[key]"
                type="number"
                :min="selected.params[key].min"
                :max="selected.params[key].max"
                :step="selected.params[key].type === 'float' ? 'any' : 1"
              />

              <input v-else v-model="paramValues[key]" type="text" />
              <span class="field-hint mute">
                <template v-if="selected.params[key].min !== undefined">min {{ selected.params[key].min }}</template>
                <template v-if="selected.params[key].max !== undefined"> · max {{ selected.params[key].max }}</template>
              </span>
            </label>
          </div>

          <div class="run-actions">
            <button type="button" :disabled="runStatus === 'loading'" @click="run">
              {{ runStatus === 'loading' ? '运行中…' : '运行信号' }}
            </button>
            <span class="muted">参数按后端 params spec 校验；不合法由后端返回 422。</span>
          </div>

          <div class="disclaimer mt">研究参考 · 不可执行 · 未回测</div>

          <LoadingState v-if="runStatus === 'loading'" compact text="信号计算中" />
          <ErrorState
            v-else-if="runStatus === 'error'"
            class="mt"
            title="运行失败"
            :message="runError"
          />

          <template v-else-if="runResult">
            <div class="run-summary">
              <Badge :variant="statusVariant" :label="runResult.status" dot />
              <span class="muted">命中 <b class="num">{{ runResult.count }}</b> 条</span>
              <span class="mute mono">v{{ runResult.signal_version }}</span>
              <span class="mute">{{ runResult.trade_date }}</span>
            </div>

            <!-- no_data / 非 ok：必须显式展示 meta.reason，不能当空列表 -->
            <div v-if="noData" class="no-data">
              <div class="no-data-title">状态：{{ runResult.status }} — 未产出命中</div>
              <div v-if="runResult.meta.reason" class="no-data-reason">{{ runResult.meta.reason }}</div>
              <div v-if="runResult.meta.error" class="no-data-reason">{{ runResult.meta.error }}</div>
              <dl v-if="metaEntries.length" class="meta-list">
                <div v-for="m in metaEntries" :key="m.key">
                  <dt class="mono">{{ m.key }}</dt>
                  <dd>{{ m.value }}</dd>
                </div>
              </dl>
            </div>

            <EmptyState
              v-else-if="emptyHits"
              compact
              text="本次运行命中 0 条"
              hint="status=ok 但无命中；如需排查请检查参数与交易日"
            />

            <template v-else>
              <DataTable
                :columns="hitColumns"
                :rows="runResult.results as unknown as Record<string, unknown>[]"
                row-key="code"
                :max-height="420"
                dense
                empty-text="无命中"
              >
                <template #cell-reason="{ value }">
                  <span class="reason-cell">{{ value }}</span>
                </template>
              </DataTable>
            </template>

            <details class="meta-block">
              <summary class="muted">运行参数与 meta（原样）</summary>
              <pre class="json">{{ JSON.stringify({ params: runResult.params, meta: runResult.meta }, null, 2) }}</pre>
            </details>
          </template>

          <EmptyState
            v-else
            compact
            text="尚未运行"
            hint="选择交易日、调整参数后点击「运行信号」"
          />
        </Panel>
      </div>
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
.mt { margin-top: var(--sp-12); }

.layout-2 {
  grid-template-columns: minmax(300px, 380px) minmax(0, 1fr);
  align-items: start;
}
.list-panel { position: sticky; top: 64px; }
.sig-list { list-style: none; margin: 0; padding: 0; display: flex; flex-direction: column; gap: var(--sp-8); }
.sig-list li {
  padding: var(--sp-8) var(--sp-12);
  border: 1px solid var(--color-line-soft);
  border-radius: var(--r-6);
  cursor: pointer;
  transition: border-color 0.15s ease, background 0.15s ease;
}
.sig-list li:hover { border-color: var(--color-line); background: var(--color-panel-2); }
.sig-list li.active { border-color: var(--color-accent); background: var(--color-accent-soft); }
.sig-top { display: flex; align-items: center; gap: var(--sp-8); }
.sig-name { font-weight: 600; font-size: var(--fs-13); }
.sig-meta { display: flex; gap: var(--sp-12); font-size: var(--fs-11); margin-top: 2px; flex-wrap: wrap; }
.sig-disclaimer { font-size: var(--fs-11); color: var(--color-warn); margin-top: 4px; }

.run-form {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: var(--sp-12);
  margin-bottom: var(--sp-12);
}
.field { display: flex; flex-direction: column; gap: var(--sp-4); min-width: 0; }
.field-label { font-size: var(--fs-11); color: var(--color-text-dim); display: flex; align-items: baseline; gap: var(--sp-4); }
.field-type { color: var(--color-text-mute); font-size: 10px; }
.field-hint { font-size: 10px; }
.run-actions { display: flex; align-items: center; gap: var(--sp-12); flex-wrap: wrap; }

.run-summary {
  display: flex;
  align-items: center;
  gap: var(--sp-12);
  margin-top: var(--sp-12);
  margin-bottom: var(--sp-8);
  font-size: var(--fs-12);
  flex-wrap: wrap;
}
.run-summary b { color: var(--color-text); }

.no-data {
  margin-top: var(--sp-8);
  padding: var(--sp-12);
  border: 1px solid color-mix(in srgb, var(--color-warn) 40%, transparent);
  background: var(--color-warn-soft);
  border-radius: var(--r-6);
}
.no-data-title { font-size: var(--fs-12); font-weight: 600; color: var(--color-warn); margin-bottom: var(--sp-4); }
.no-data-reason { font-size: var(--fs-12); color: var(--color-text); line-height: 1.7; white-space: pre-wrap; word-break: break-word; }
.meta-list { margin: var(--sp-8) 0 0; display: flex; flex-direction: column; gap: 4px; }
.meta-list > div { display: flex; gap: var(--sp-8); font-size: var(--fs-11); }
.meta-list dt { color: var(--color-text-mute); flex: none; min-width: 120px; }
.meta-list dd { margin: 0; color: var(--color-text-dim); word-break: break-word; }

.reason-cell { white-space: normal; line-height: 1.6; display: inline-block; max-width: 520px; word-break: break-word; }

.meta-block { margin-top: var(--sp-12); }
.meta-block summary { cursor: pointer; font-size: var(--fs-12); }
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

@media (max-width: 1023px) {
  .layout-2 { grid-template-columns: minmax(0, 1fr); }
  .list-panel { position: static; }
}
@media (max-width: 767px) {
  .run-form { grid-template-columns: minmax(0, 1fr); }
}
</style>
