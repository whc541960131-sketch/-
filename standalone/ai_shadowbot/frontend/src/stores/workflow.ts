import { defineStore } from 'pinia'
import { ref } from 'vue'
import type { NodeLog } from '../api-service'

// 当前工作流共享状态（跨组件共享：App / CanvasFlow / 各 Panel）
export const useWorkflowStore = defineStore('workflow', () => {
  const currentId = ref<string | null>(null)
  const workflowName = ref('')
  const executing = ref(false)
  const logs = ref<NodeLog[]>([])

  function reset() {
    currentId.value = null
    workflowName.value = '未命名'
    logs.value = []
    executing.value = false
  }

  function setCurrent(id: string | null, name = '') {
    currentId.value = id
    workflowName.value = name
  }

  function setLogs(next: NodeLog[]) {
    logs.value = next
  }

  function appendLogs(next: NodeLog[]) {
    logs.value = next
  }

  return { currentId, workflowName, executing, logs, reset, setCurrent, setLogs, appendLogs }
})
