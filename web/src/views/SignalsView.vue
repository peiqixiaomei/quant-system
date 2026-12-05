<script setup lang="ts">
import { computed, onMounted } from 'vue'
import { api } from '../api/client'
import type { Signal } from '../api/types'
import { useAsync } from '../composables/useAsync'
import StateBlock from '../components/StateBlock.vue'
import SignalBadge from '../components/SignalBadge.vue'

const DISCLAIMER = '研究参考 · 不可执行 · 未回测'

/**
 * 契约静态清单（contracts/signal-spec.md 首批信号）。
 * 仅在 /signals 未实现（HTTP 404）时作为占位展示，明确标注来源，不伪造运行结果。
 */
const CONTRACT_CATALOG: Signal[] = [
  { id: 'longtou_shouyin', name: '龙头首阴', status: 'draft', disclaimer: DISCLAIMER },
  { id: 'bottom_six', name: '底部六阶', status: 'draft', disclaimer: DISCLAIMER },
  { id: 'yiyang_chuansixian', name: '一阳穿四线', status: 'draft', disclaimer: DISCLAIMER },
  { id: 'xunlong', name: '寻龙主图', status: 'draft', disclaimer: DISCLAIMER },
  { id: 'rotation_five', name: '轮动主线五维', status: 'draft', disclaimer: DISCLAIMER },
]

const signals = useAsync<Signal[]>(() => api.signals())

onMounted(() => signals.run())

// /signals 尚未在后端实现（404）时，用契约静态清单占位并明确标注。
const notReady = computed(() => signals.notFound.value)

const list = computed<Signal[]>(() => {
  if (notReady.value) return CONTRACT_CATALOG
  return signals.data.value ?? []
})
</script>

<template>
  <div>
    <h1>信号</h1>

    <div class="disclaimer" style="margin-bottom: 16px">
      全部信号均为研究参考 · 不可执行 · 未回测。本页不构成任何投资建议，信号状态为 draft 时不具备执行资格。
    </div>

    <div v-if="notReady" class="state" style="margin-bottom: 16px; border-color: var(--warn); color: var(--warn)">
      /signals 接口尚未在后端实现（HTTP 404）。以下为契约 signal-spec.md 中的静态信号清单，非运行结果。
    </div>

    <StateBlock
      :status="notReady ? 'success' : signals.status.value"
      :error="signals.error.value"
      :empty="!notReady && signals.status.value === 'success' && list.length === 0"
      empty-text="暂无信号"
    >
      <div class="grid cols-2">
        <article v-for="s in list" :key="s.id" class="panel signal-card">
          <div class="signal-head">
            <strong>{{ s.name }}</strong>
            <SignalBadge :status="s.status" />
            <span class="muted" style="margin-left: auto">{{ s.id }}</span>
          </div>

          <!-- 契约要求：每条必须显示 disclaimer -->
          <div class="disclaimer">{{ s.disclaimer || DISCLAIMER }}</div>

          <div class="muted" v-if="s.version">版本 {{ s.version }}</div>
          <div class="muted" v-if="s.as_of_rule">时点规则：{{ s.as_of_rule }}</div>
          <div class="muted" v-if="s.sample_gate !== undefined">最小样本门槛：{{ s.sample_gate }}</div>

          <div v-if="s.status === 'draft'" class="muted">
            状态为 draft：仅供研究，未通过 walkforward 回测，不可执行。
          </div>
        </article>
      </div>
    </StateBlock>
  </div>
</template>
