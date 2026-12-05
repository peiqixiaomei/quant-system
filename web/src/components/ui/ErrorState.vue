<script setup lang="ts">
withDefaults(
  defineProps<{
    title?: string
    message?: string
    compact?: boolean
    /** 可重试时显示按钮 */
    retryable?: boolean
  }>(),
  { title: '加载失败', message: '', compact: false, retryable: false },
)

const emit = defineEmits<{ retry: [] }>()
</script>

<template>
  <div class="error" :class="{ compact }" role="alert">
    <div class="error-icon" aria-hidden="true">!</div>
    <div class="error-body">
      <div class="error-title">{{ title }}</div>
      <div v-if="message" class="error-msg">{{ message }}</div>
      <button v-if="retryable" class="ghost retry" type="button" @click="emit('retry')">重试</button>
    </div>
  </div>
</template>

<style scoped>
.error {
  display: flex;
  gap: var(--sp-12);
  align-items: flex-start;
  padding: var(--sp-16);
  border: 1px solid color-mix(in srgb, var(--color-danger) 40%, transparent);
  background: var(--color-danger-soft);
  border-radius: var(--r-6);
  color: var(--color-text);
}
.error.compact { padding: var(--sp-8) var(--sp-12); }
.error-icon {
  flex: none;
  width: 18px;
  height: 18px;
  border-radius: 50%;
  background: var(--color-danger);
  color: #fff;
  font-size: var(--fs-11);
  font-weight: 700;
  display: grid;
  place-items: center;
}
.error-body { min-width: 0; }
.error-title { font-size: var(--fs-13); font-weight: 600; color: var(--color-danger); }
.error-msg { font-size: var(--fs-12); color: var(--color-text-dim); margin-top: 2px; word-break: break-word; }
.retry { margin-top: var(--sp-8); font-size: var(--fs-12); padding: 4px 10px; }
</style>
