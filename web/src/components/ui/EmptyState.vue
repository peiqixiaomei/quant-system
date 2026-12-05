<script setup lang="ts">
withDefaults(
  defineProps<{
    text?: string
    hint?: string
    compact?: boolean
  }>(),
  { text: '暂无数据', hint: '', compact: false },
)
</script>

<template>
  <div class="empty" :class="{ compact }">
    <div class="empty-icon" aria-hidden="true">◇</div>
    <div class="empty-text">{{ text }}</div>
    <div v-if="hint" class="empty-hint">{{ hint }}</div>
    <div v-if="$slots.actions" class="empty-actions"><slot name="actions" /></div>
  </div>
</template>

<style scoped>
.empty {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: var(--sp-4);
  padding: var(--sp-32) var(--sp-16);
  color: var(--color-text-dim);
  text-align: center;
}
.empty.compact { padding: var(--sp-16) var(--sp-8); }
.empty-icon { font-size: var(--fs-20); color: var(--color-text-mute); }
.empty-text { font-size: var(--fs-13); }
.empty-hint { font-size: var(--fs-12); color: var(--color-text-mute); max-width: 460px; line-height: 1.6; }
.empty-actions { margin-top: var(--sp-8); }
</style>
