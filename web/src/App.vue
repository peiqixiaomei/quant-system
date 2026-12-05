<script setup lang="ts">
import { RouterLink, RouterView } from 'vue-router'
</script>

<template>
  <div class="layout">
    <header class="topbar">
      <strong class="brand">Quant System</strong>
      <nav>
        <RouterLink to="/">指挥台</RouterLink>
        <RouterLink to="/market">行情</RouterLink>
        <RouterLink to="/signals">信号</RouterLink>
      </nav>
      <span class="research-tag">研究参考 · 不可执行 · 未回测</span>
    </header>
    <main class="content">
      <RouterView />
    </main>
  </div>
</template>
