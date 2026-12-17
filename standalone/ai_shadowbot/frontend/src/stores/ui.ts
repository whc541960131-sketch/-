import { defineStore } from 'pinia'
import { ref } from 'vue'

// UI 状态：当前 Tab、加载对话框、toast 提示
export const useUiStore = defineStore('ui', () => {
  const activeTab = ref('properties')
  const showLoad = ref(false)
  const toast = ref('')

  let toastTimer: ReturnType<typeof setTimeout> | null = null
  function showToast(msg: string) {
    toast.value = msg
    if (toastTimer) clearTimeout(toastTimer)
    toastTimer = setTimeout(() => (toast.value = ''), 2200)
  }

  return { activeTab, showLoad, toast, showToast }
})
