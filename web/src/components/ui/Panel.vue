<script setup lang="ts">
withDefaults(
  defineProps<{
    title?: string
    subtitle?: string
    dense?: boolean
  }>(),
  { title: '', subtitle: '', dense: false },
)
</script>

<template>
  <section class="panel" :class="{ dense }">
    <header v-if="title || $slots.actions" class="panel-head">
      <div class="panel-title-wrap">
        <h2 class="panel-title">{{ title }}</h2>
        <span v-if="subtitle" class="panel-subtitle">{{ subtitle }}</span>
      </div>
      <div class="panel-actions">
        <slot name="actions" />
      </div>
    </header>
    <div class="panel-body">
      <slot />
    </div>
  </section>
</template>

<style scoped>
.panel {
  background: var(--color-panel);
  border: 1px solid var(--color-line);
  border-radius: var(--r-8);
  padding: var(--panel-pad);
  display: flex;
  flex-direction: column;
  min-width: 0;
  box-shadow: var(--shadow-sm);
}
.panel.dense { padding: var(--panel-pad-dense); }
.panel-head {
  display: flex;
  align-items: center;
  gap: var(--sp-12);
  margin-bottom: var(--sp-12);
  min-height: 22px;
}
.panel-title-wrap { display: flex; align-items: baseline; gap: var(--sp-8); min-width: 0; }
.panel-title {
  font-size: var(--fs-13);
  color: var(--color-text);
  font-weight: 600;
  margin: 0;
  white-space: nowrap;
}
.panel-subtitle { font-size: var(--fs-11); color: var(--color-text-mute); }
.panel-actions { margin-left: auto; display: flex; gap: var(--sp-8); align-items: center; }
.panel-body { flex: 1; min-width: 0; }
</style>
