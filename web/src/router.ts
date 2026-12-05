import { createRouter, createWebHistory } from 'vue-router'
import DashboardView from './views/DashboardView.vue'
import MarketView from './views/MarketView.vue'
import SignalsView from './views/SignalsView.vue'

export default createRouter({
  history: createWebHistory(),
  routes: [
    { path: '/', name: 'dashboard', component: DashboardView, meta: { title: '指挥台' } },
    { path: '/market', name: 'market', component: MarketView, meta: { title: '行情' } },
    { path: '/signals', name: 'signals', component: SignalsView, meta: { title: '信号' } },
  ],
})
