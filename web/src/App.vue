<script setup lang="ts">
import { RouterLink, RouterView } from 'vue-router'
import { useTheme } from './design/theme'

const { theme, toggle } = useTheme()
</script>

<template>
  <div class="layout">
    <header class="topbar">
      <strong class="brand"><span class="dot">◆</span> QUANT SYSTEM</strong>
      <nav>
        <RouterLink to="/">指挥台</RouterLink>
        <RouterLink to="/market">行情</RouterLink>
        <RouterLink to="/signals">信号</RouterLink>
        <RouterLink to="/paper">模拟盘</RouterLink>
        <RouterLink to="/alerts">预警</RouterLink>
        <RouterLink to="/reports">报告</RouterLink>
      </nav>
      <span class="research-tag">研究参考 · 不可执行 · 未回测</span>
      <button
        class="ghost theme-toggle"
        type="button"
        :title="theme === 'dark' ? '切换到浅色' : '切换到深色'"
        :aria-label="theme === 'dark' ? '切换到浅色主题' : '切换到深色主题'"
        @click="toggle"
      >
        {{ theme === 'dark' ? '☾ 深色' : '☀ 浅色' }}
      </button>
    </header>
    <main class="content">
      <RouterView />
    </main>
  </div>
</template>

<style scoped>
.theme-toggle { margin-left: auto; font-size: var(--fs-12); padding: 5px 12px; white-space: nowrap; }
</style>
