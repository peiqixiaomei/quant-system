<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { api } from '../api/client'
import { BUCKET_ORDER, type BreadthResponse, type HealthResponse, type Signal } from '../api/types'
import { useAsync } from '../composables/useAsync'
import StateBlock from '../components/StateBlock.vue'

// 默认展示上一自然日（收盘后批量口径）；无数据时由空态提示改选交易日。
const yesterday = new Date(Date.now() - 86_400_000).toISOString().slice(0, 10)
const date = ref(yesterday)

const health = useAsync<HealthResponse>(() => api.health())
const breadth = useAsync<BreadthResponse>(() => api.breadth(date.value))
// /signals 尚未在 backend 实现（契约已冻结）。失败时显式展示「接口未就绪」，不伪造数据。
const signals = useAsync<Signal[]>(() => api.signals())

onMounted(() => {
  health.run()
  breadth.run()
  signals.run()
})

watch(date, () => breadth.run())

const maxCount = computed(() =>
  Math.max(1, ...Object.values(breadth.data.value?.buckets ?? {})),
)

const orderedBuckets = computed(() => {
  const b = breadth.data.value?.buckets
  if (!b) return []
  return BUCKET_ORDER.map((name) => ({ name, count: b[name] ?? 0 }))
})

function barClass(name: string) {
  if (name.startsWith('>=')) return 'pos'
  if (name.startsWith('<=')) return 'neg'
  const [lo] = name.split('~')
  const n = Number(lo)
  if (Number.isNaN(n) || n === 0) return ''
  return n > 0 ? 'pos' : 'neg'
}

const healthOk = computed(() => health.data.value?.status === 'ok')
</script>

<template>
  <div>
    <h1>指挥台</h1>

    <div class="grid cols-2" style="margin-bottom: 16px">
      <!-- 数据健康 -->
      <section class="panel">
        <h2>数据健康 /health</h2>
        <StateBlock :status="health.status.value" :error="health.error.value">
          <div class="stat" :class="healthOk ? 'down' : 'up'">
            {{ healthOk ? '正常' : '异常' }}
          </div>
          <div class="muted">
            状态：{{ health.data.value?.status }} · 后端：{{ health.data.value?.backend ?? '—' }}
          </div>
          <div class="muted">
            日线行数：{{ health.data.value?.stock_daily_rows ?? '—' }} · 数据源：{{
              health.data.value?.source ?? '—'
            }}
          </div>
        </StateBlock>
      </section>

      <!-- 今日信号数 -->
      <section class="panel">
        <h2>今日信号数 /signals</h2>
        <StateBlock
          :status="signals.status.value"
          :error="signals.error.value"
          :empty="signals.status.value === 'success' && (signals.data.value?.length ?? 0) === 0"
          :empty-text="signals.notFound.value ? '信号接口尚未就绪（/signals 404）' : '今日无信号'"
        >
          <div class="stat">{{ signals.data.value?.length ?? 0 }}<span class="stat-unit">条</span></div>
          <div class="muted">仅统计后端返回条目，均为研究参考</div>
        </StateBlock>
      </section>
    </div>

    <!-- 涨跌分布 -->
    <section class="panel">
      <div class="toolbar">
        <h2 style="margin: 0">市场涨跌分布 /market/breadth</h2>
        <input v-model="date" type="date" style="margin-left: auto" />
      </div>

      <StateBlock
        :status="breadth.status.value"
        :error="breadth.error.value"
        :empty="breadth.status.value === 'success' && (breadth.data.value?.sample ?? 0) === 0"
        empty-text="该交易日无涨跌样本（后端 404 或无数据）"
      >
        <div class="bars">
          <div v-for="b in orderedBuckets" :key="b.name" class="bar-col">
            <span class="bar-value">{{ b.count }}</span>
            <div
              class="bar"
              :class="barClass(b.name)"
              :style="{ height: `${(b.count / maxCount) * 100}%` }"
            ></div>
            <span class="bar-label">{{ b.name }}</span>
          </div>
        </div>
        <div class="muted" style="margin-top: 12px">
          样本 {{ breadth.data.value?.sample }} 只 · 合计校验
          {{ breadth.data.value?.sum_matches_sample ? '通过' : '不通过' }} · 源
          {{ breadth.data.value?.source }}
        </div>
      </StateBlock>
    </section>
  </div>
</template>
