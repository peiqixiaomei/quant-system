<script setup lang="ts">
import type { AsyncStatus } from '../composables/useAsync'

defineProps<{
  status: AsyncStatus
  error?: string
  empty?: boolean
  emptyText?: string
}>()
</script>

<template>
  <div v-if="status === 'loading'" class="state loading">加载中</div>
  <div v-else-if="status === 'error'" class="state error">
    <div>加载失败</div>
    <div class="muted">{{ error }}</div>
  </div>
  <div v-else-if="empty" class="state">{{ emptyText ?? '暂无数据' }}</div>
  <slot v-else />
</template>
