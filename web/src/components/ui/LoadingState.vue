<script setup lang="ts">
withDefaults(defineProps<{ text?: string; compact?: boolean }>(), {
  text: '加载中',
  compact: false,
})
</script>

<template>
  <div class="loading" :class="{ compact }" role="status" aria-live="polite">
    <span class="spinner" aria-hidden="true" />
    <span>{{ text }}</span>
  </div>
</template>

<style scoped>
.loading {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: var(--sp-8);
  padding: var(--sp-32) var(--sp-16);
  color: var(--color-text-mute);
  font-size: var(--fs-12);
}
.loading.compact { padding: var(--sp-16); }
.spinner {
  width: 12px;
  height: 12px;
  border: 2px solid var(--color-line);
  border-top-color: var(--color-accent);
  border-radius: 50%;
  animation: spin 0.7s linear infinite;
}
@keyframes spin { to { transform: rotate(360deg); } }
</style>
