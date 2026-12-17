<script setup lang="ts">
import { onMounted, onUnmounted, ref } from 'vue'
import { api, type LiveExecution } from '../api-service'

const executions = ref<LiveExecution[]>([])
const loading = ref(false)
const error = ref('')
let timer: number | undefined

async function refresh() {
  try {
    loading.value = true
    const data = await api.getLiveExecutions()
    executions.value = data.executions ?? []
    error.value = ''
  } catch (err: any) {
    error.value = err.message || String(err)
  } finally {
    loading.value = false
  }
}

onMounted(() => {
  refresh()
  timer = window.setInterval(refresh, 2000)
})
onUnmounted(() => {
  if (timer !== undefined) window.clearInterval(timer)
})

const statusLabel = (s: string) =>
  ({ paused: '已暂停', running: '执行中', completed: '已完成', failed: '失败', aborted: '已中止' })[s] ?? s
</script>

<template>
  <aside class="live-vars">
    <h3>实时变量 <span v-if="loading" class="spin">⟳</span></h3>
    <p v-if="error" class="err">加载失败：{{ error }}</p>
    <p v-if="!executions.length && !error" class="empty">暂无执行中的会话</p>
    <div v-for="ex in executions" :key="ex.id" class="exe">
      <div class="exe-head">
        <span class="badge" :class="ex.status">{{ statusLabel(ex.status) }}</span>
        <code class="eid">{{ ex.id.slice(0, 8) }}</code>
        <span class="node" v-if="ex.current_node_id">{{ ex.current_node_id }}</span>
        <span class="q" v-if="ex.query">{{ ex.query }}</span>
      </div>
      <table class="vars">
        <thead><tr><th>变量</th><th>值</th></tr></thead>
        <tbody>
          <tr v-for="(v, k) in ex.variables" :key="k">
            <td class="k">{{ k }}</td>
            <td class="v">{{ typeof v === 'object' ? JSON.stringify(v) : String(v) }}</td>
          </tr>
          <tr v-if="!Object.keys(ex.variables).length"><td colspan="2" class="empty">（暂无变量）</td></tr>
        </tbody>
      </table>
    </div>
  </aside>
</template>

<style scoped>
.live-vars { width: 260px; padding: 10px 12px; border-left: 1px solid #ddd; background: #fff; overflow-y: auto; font-size: 12px; }
.live-vars h3 { margin: 0 0 8px; font-size: 13px; }
.spin { display: inline-block; animation: r 1s linear infinite; }
@keyframes r { to { transform: rotate(360deg); } }
.err { color: #c00; }
.empty { color: #999; }
.exe { border: 1px solid #e3e3e3; border-radius: 6px; padding: 8px; margin-bottom: 8px; }
.exe-head { display: flex; gap: 6px; align-items: center; margin-bottom: 6px; }
.badge { padding: 1px 6px; border-radius: 9px; color: #fff; font-size: 11px; }
.badge.paused { background: #e6a23c; }
.badge.running { background: #409eff; }
.badge.completed { background: #67c23a; }
.badge.failed { background: #f56c6c; }
.badge.aborted { background: #909399; }
.eid { color: #888; }
.node { color: #409eff; }
.q { color: #888; flex: 1; text-align: right; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.vars { width: 100%; border-collapse: collapse; }
.vars th { text-align: left; font-weight: 600; color: #666; }
.vars td, .vars th { padding: 2px 4px; border-bottom: 1px dashed #eee; }
.vars .k { color: #444; font-family: monospace; }
.vars .v { color: #0a7; word-break: break-all; }
</style>
