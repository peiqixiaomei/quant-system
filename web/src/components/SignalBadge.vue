<script setup lang="ts">
import type { SignalStatus } from '../api/types'

const props = defineProps<{ status: SignalStatus }>()

const LABEL: Record<SignalStatus, string> = {
  draft: 'draft · 未回测',
  backtested: 'backtested',
  retired: 'retired',
}
const label = LABEL[props.status] ?? props.status
</script>

<template>
  <span class="badge" :class="status">{{ label }}</span>
</template>
