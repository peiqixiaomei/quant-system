<script setup lang="ts">
import { computed } from 'vue'
import { fmtSigned, tone, type Tone } from '../../design/format'

const props = withDefaults(
  defineProps<{
    label: string
    value: string | number
    unit?: string
    delta?: number | null
    deltaDigits?: number
    /** 显式着色；不传则由 delta 决定 */
    color?: Tone
    hint?: string
  }>(),
  { unit: '', delta: null, deltaDigits: 2, color: 'none', hint: '' },
)

const toneClass = computed(() => {
  if (props.color !== 'none') return props.color
  return tone(props.delta)
})
const deltaText = computed(() =>
  props.delta === null || props.delta === undefined ? '' : fmtSigned(props.delta, props.deltaDigits),
)
</script>

<template>
  <div class="stat" :data-tone="toneClass">
    <div class="stat-label">
      {{ label }}
      <span v-if="hint" class="stat-hint">{{ hint }}</span>
    </div>
    <div class="stat-value-row">
      <span class="stat-value num" :class="toneClass">{{ value }}</span>
      <span v-if="unit" class="stat-unit">{{ unit }}</span>
      <span v-if="deltaText" class="stat-delta num" :class="toneClass">{{ deltaText }}</span>
    </div>
  </div>
</template>

<style scoped>
.stat { display: flex; flex-direction: column; gap: var(--sp-4); min-width: 0; }
.stat-label {
  font-size: var(--fs-11);
  color: var(--color-text-mute);
  text-transform: uppercase;
  letter-spacing: 0.4px;
  display: flex;
  align-items: baseline;
  gap: var(--sp-4);
}
.stat-hint { text-transform: none; letter-spacing: 0; color: var(--color-text-mute); }
.stat-value-row { display: flex; align-items: baseline; gap: var(--sp-4); }
.stat-value { font-size: var(--fs-26); font-weight: 650; line-height: 1.1; }
.stat-value.up { color: var(--color-up); }
.stat-value.down { color: var(--color-down); }
.stat-value.flat { color: var(--color-flat); }
.stat-value.none { color: var(--color-text); }
.stat-unit { font-size: var(--fs-12); color: var(--color-text-mute); }
.stat-delta { font-size: var(--fs-12); margin-left: var(--sp-4); }
.stat-delta.up { color: var(--color-up); }
.stat-delta.down { color: var(--color-down); }
.stat-delta.flat { color: var(--color-flat); }
</style>
