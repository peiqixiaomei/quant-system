<script setup lang="ts">
/**
 * 状态徽标。语义 variant 与业务 status 解耦：
 * 页面把 SignalStatus 映射到 variant，避免把后端枚举写进样式。
 */
export type BadgeVariant =
  | 'draft'
  | 'backtested'
  | 'retired'
  | 'success'
  | 'warn'
  | 'danger'
  | 'info'
  | 'neutral'

const props = withDefaults(
  defineProps<{
    variant?: BadgeVariant
    label?: string
    dot?: boolean
  }>(),
  { variant: 'neutral', label: '', dot: false },
)

const DEFAULT_LABEL: Record<BadgeVariant, string> = {
  draft: 'draft',
  backtested: 'backtested',
  retired: 'retired',
  success: '正常',
  warn: '警告',
  danger: '异常',
  info: 'info',
  neutral: '—',
}

const text = props.label || DEFAULT_LABEL[props.variant]
</script>

<template>
  <span class="badge" :class="variant" :data-variant="variant">
    <span v-if="dot" class="dot" aria-hidden="true" />
    {{ text }}
  </span>
</template>

<style scoped>
.badge {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  font-size: var(--fs-11);
  line-height: 1.5;
  border-radius: var(--r-4);
  padding: 1px 7px;
  border: 1px solid;
  white-space: nowrap;
  font-weight: 500;
}
.dot { width: 5px; height: 5px; border-radius: 50%; background: currentColor; }

.draft { color: var(--color-warn); border-color: color-mix(in srgb, var(--color-warn) 45%, transparent); background: var(--color-warn-soft); }
.backtested { color: var(--color-accent); border-color: color-mix(in srgb, var(--color-accent) 45%, transparent); background: var(--color-accent-soft); }
.retired { color: var(--color-text-mute); border-color: var(--color-line); background: var(--color-panel-2); }
.success { color: var(--color-success); border-color: color-mix(in srgb, var(--color-success) 45%, transparent); background: var(--color-success-soft); }
.warn { color: var(--color-warn); border-color: color-mix(in srgb, var(--color-warn) 45%, transparent); background: var(--color-warn-soft); }
.danger { color: var(--color-danger); border-color: color-mix(in srgb, var(--color-danger) 45%, transparent); background: var(--color-danger-soft); }
.info { color: var(--color-info); border-color: color-mix(in srgb, var(--color-info) 45%, transparent); background: var(--color-info-soft); }
.neutral { color: var(--color-text-dim); border-color: var(--color-line); background: var(--color-panel-2); }
</style>
