import { createRouter, createWebHistory } from 'vue-router'
import DashboardView from './views/DashboardView.vue'
import MarketView from './views/MarketView.vue'
import SignalsView from './views/SignalsView.vue'
import PaperView from './views/PaperView.vue'
import AlertsView from './views/AlertsView.vue'
import ReportsView from './views/ReportsView.vue'

export default createRouter({
  history: createWebHistory(),
  routes: [
    { path: '/', name: 'dashboard', component: DashboardView, meta: { title: '指挥台' } },
    { path: '/market', name: 'market', component: MarketView, meta: { title: '行情' } },
    { path: '/signals', name: 'signals', component: SignalsView, meta: { title: '信号' } },
    { path: '/paper', name: 'paper', component: PaperView, meta: { title: '模拟盘' } },
    { path: '/alerts', name: 'alerts', component: AlertsView, meta: { title: '预警' } },
    { path: '/reports', name: 'reports', component: ReportsView, meta: { title: '报告' } },
  ],
})
