import { createRouter, createWebHistory, type RouteRecordRaw } from 'vue-router'

const routes: RouteRecordRaw[] = [
  { path: '/', redirect: '/templates' },
  { path: '/dashboard', name: 'dashboard', component: () => import('../components/DashboardPanel.vue') },
  { path: '/scheduler', name: 'scheduler', component: () => import('../components/SchedulerPanel.vue') },
  { path: '/logs', name: 'logs', component: () => import('../components/LogPanel.vue') },
  { path: '/templates', name: 'templates', component: () => import('../components/TemplatePanel.vue') },
  { path: '/editor/templates', name: 'manage-templates', component: () => import('../components/TemplatePanel.vue') },
  { path: '/variables', name: 'variables', component: () => import('../components/VariablePanel.vue') },
  { path: '/properties', name: 'properties', component: () => import('../components/PropertyPanel.vue') },
  { path: '/live', name: 'live', component: () => import('../components/LiveVarsPanel.vue') },
]

export const router = createRouter({
  history: createWebHistory(import.meta.env.BASE_URL),
  routes,
})

export const tabRoutes = [
  { id: 'dashboard', label: '概览', to: '/dashboard' },
  { id: 'scheduler', label: '调度', to: '/scheduler' },
  { id: 'logs', label: '日志', to: '/logs' },
  { id: 'templates', label: '模板管理', to: '/editor/templates' },
  { id: 'variables', label: '变量', to: '/variables' },
  { id: 'properties', label: '属性', to: '/properties' },
  { id: 'live', label: '实时变量', to: '/live' },
]

const pathToId: Record<string, string> = {
  '/dashboard': 'dashboard',
  '/scheduler': 'scheduler',
  '/logs': 'logs',
  '/editor/templates': 'templates',
  '/variables': 'variables',
  '/properties': 'properties',
  '/live': 'live',
  '/': 'properties',
}
export function pathToTab(path: string): string | null {
  return pathToId[path] ?? null
}
