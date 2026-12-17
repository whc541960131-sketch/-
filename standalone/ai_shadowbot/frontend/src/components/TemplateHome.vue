<template>
  <div ref="surface" class="console-viewport">
  <div class="radar-background" aria-hidden="true">
    <div class="radar-scope"><div class="radar-sweep"></div></div>
  </div>
  <main class="template-home workbench-theme">
    <header class="template-header">
      <div class="heading">
        <h1>采集控制台</h1>
        <p class="system-status" :class="{ live: activeCount > 0 }">
          <span></span>{{ activeCount ? `${activeCount} 台手机采集中` : '待命' }}
        </p>
      </div>
      <dl class="dashboard-kpis">
        <div><dt>在线设备</dt><dd>{{ online ? onlineCount : '—' }} / {{ workers.length }}</dd></div>
        <div><dt>运行任务</dt><dd>{{ activeCount }}</dd></div>
        <div><dt>今日归档</dt><dd>{{ todayCollected ?? '—' }}</dd></div>
        <div><dt>异常事件</dt><dd>{{ alerts.length }}</dd></div>
      </dl>
      <div class="header-actions">
        <details class="notifications">
          <summary>通知 <span v-if="alerts.length">{{ alerts.length }}</span></summary>
          <ul v-if="alerts.length"><li v-for="entry in alerts.slice(0,12)" :key="entry.id">{{ entry.time }} · {{ entry.brand }} · {{ entry.message }}</li></ul>
          <p v-else>暂无异常</p>
        </details>
        <div class="zone-time"><span>洛杉矶 {{ localClock('America/Los_Angeles') }}</span><span>北京 {{ localClock('Asia/Shanghai') }}</span></div>

        <button v-if="fullscreenAvailable" @click="toggleFullscreen">{{ fullscreen ? '退出全屏' : '全屏' }}</button>
        <router-link to="/properties">打开编辑器</router-link>
      </div>
    </header>
    <section v-if="originProgress" class="origin-progress" aria-label="产地标扫描">
      <strong>产地标扫描 · {{ originProgress.done ? '已完成' : originProgress.stopped ? '已中断' : '扫描中' }}</strong>
      <span>{{ originProgress.checked }} / {{ originProgress.total }} 件 · 已归类 {{ productCounts[originGallery] ?? originProgress.matches }} 件</span>
      <progress :value="originProgress.checked" :max="originProgress.total" aria-label="已扫描商品数量"></progress>
    </section>
    <div id="console-transfers" class="console-transfers"></div>

    <p v-if="fullscreenError" role="status">{{ fullscreenError }}</p>
    <p v-if="loading" role="status">正在加载模板…</p>
    <p v-else-if="loadError" role="alert">{{ loadError }} <button @click="load">重试</button></p>
    <p v-else-if="!templates.length">暂无模板</p>
    <template v-else>
      <div class="monitor-layout">
      <section class="device-monitor" aria-label="设备状态">
        <div class="device-heading">
          <h2>设备状态</h2>
          <span>{{ workers.length }} / {{ deviceCapacity }} 个设备位</span>
        </div>
        <dl class="device-totals">
          <div><dt>品牌</dt><dd>{{ templates.length }}</dd></div>
          <div><dt>采集中</dt><dd>{{ workers.filter(worker => worker.task).length }}</dd></div>
          <div><dt>未分配任务</dt><dd>{{ workers.filter(worker => worker.online && !worker.task).length }}</dd></div>
        </dl>
        <div class="device-grid" @pointermove="moveDeviceLight">
          <article v-for="worker in workers" :key="worker.serial" :class="{ 'worker-active': !!worker.task }">
            <header>
              <strong>{{ worker.number }} 号采集机</strong>
              <span class="worker-status" :class="{ live: !!worker.task, offline: worker.online === false }"><i></i>{{ worker.online === false ? '离线' : worker.task ? '运行中' : worker.online ? '待命' : '连接未知' }}</span>
            </header>
            <div class="worker-identity">
              <span class="phone-symbol" aria-hidden="true"></span>
              <div>{{ worker.model }}<small>设备尾号 {{ worker.serial.slice(-4) }}</small></div>
            </div>
            <p v-if="worker.task"><strong>{{ galleryBrand(worker.task) }}</strong> · 已完成 {{ worker.completed }} 件</p>
            <p v-if="worker.task" class="worker-step">{{ worker.step }}</p>
            <p v-else class="worker-step">暂无运行任务</p>
            <dl v-if="worker.timing" class="run-metrics">
              <div><dt>{{ worker.timing.partial ? '已观察' : '运行用时' }}</dt><dd>{{ duration((worker.timing.ended ?? clock) - worker.timing.started) }}</dd></div>
              <div><dt>平均每件</dt><dd>{{ average(worker.timing) }}</dd></div>
            </dl>
            <div v-if="worker.online" class="device-storage">
              <span v-if="storage[worker.serial]" :title="'手机存储总量 ' + bytesLabel(storage[worker.serial].total)">
                剩余 {{ bytesLabel(storage[worker.serial].free) }} / {{ bytesLabel(storage[worker.serial].total) }}
              </span>
              <span v-else>存储容量暂不可用</span>
              <progress v-if="storage[worker.serial]?.total" :value="storage[worker.serial].free" :max="storage[worker.serial].total" aria-label="剩余存储空间"></progress>
              <button :disabled="!!worker.task || cleaning[worker.serial]" @click="cleanPhone(worker.serial)">
                {{ cleaning[worker.serial] ? '核对并清理中…' : '清理已归档图片' }}
              </button>
              <p v-if="cleanupMessages[worker.serial]" role="status">{{ cleanupMessages[worker.serial] }}</p>
            </div>
          </article>
          <div v-for="slot in vacantSlots" :key="slot" class="device-vacancy">
            <span class="phone-symbol" aria-hidden="true"></span><span>{{ slot }} 号 · 待接入</span>
          </div>
        </div>
      </section>
      <section class="console-log" aria-label="实时日志">
        <div class="log-heading">
          <h2>实时日志</h2>
          <select v-model="logDevice" aria-label="按设备筛选日志">
            <option value="">全部设备</option>
            <option v-for="worker in workers" :key="worker.serial" :value="worker.serial">{{ worker.number }} 号 · {{ worker.model }}</option>
          </select>
          <select v-model="logLevel" aria-label="按级别筛选日志">
            <option value="">全部级别</option><option>INFO</option><option>WARN</option><option>ERROR</option>
          </select>
          <input v-model.trim="logQuery" placeholder="搜索日志" aria-label="搜索日志">
          <button :disabled="!filteredEntries.length" @click="exportLogs">导出日志</button>
        </div>
        <div class="log-tabs" aria-label="日志状态">
          <button v-for="tab in logTabs" :key="tab" :aria-pressed="logStatus === tab" @click="logStatus = tab">{{ tab }}</button>
        </div>
        <p v-if="!filteredEntries.length">暂无日志</p>
        <ul v-else aria-live="polite">
          <li v-for="entry in visibleLogEntries" :key="entry.id" :class="entry.level.toLowerCase()">
            <i aria-hidden="true"></i><strong>{{ entry.level }} · {{ entry.brand }}</strong><span>{{ entry.message }}</span><time>{{ entry.time }}</time>
          </li>
        </ul>
        <button v-if="visibleLogEntries.length < filteredEntries.length" class="older-logs" @click="logLimit += 60">显示更早日志</button>
      </section>
      </div>
      <section class="results" aria-label="已采集商品">
        <nav class="brand-nav" aria-label="采集品牌">
          <button v-for="template in templates" :key="template.id" :aria-pressed="selectedTemplate === template.id"
            @click="selectedTemplate = template.id">
            <span>{{ galleryBrand(template) }}</span><small>{{ productCounts[template.id] == null ? '—' : productCounts[template.id] + ' 件' }}</small>
          </button>
          <button :aria-pressed="selectedTemplate === originGallery" @click="selectedTemplate = originGallery">
            <span>{{ originGallery }}</span><small>{{ productCounts[originGallery] ?? '—' }}</small>
          </button>
        </nav>
        <div class="brand-content">
        <CollectionGallery v-show="selectedTemplate === originGallery" :brand="originGallery"
          :live="true" :enabled="true" @product-ids="originProductIds = $event" :expanded-by-default="true" read-only
          @count="productCounts[originGallery] = $event" />
        <CollectionGallery v-for="template in templates" v-show="template.id === selectedTemplate" :key="template.id"
          :brand="galleryBrand(template)" :origin-ids="originProductIds" :live="selectedTemplate === template.id || isRunning(template)" :enabled="!pendingBrand(template)" :expanded-by-default="true"
          @count="productCounts[template.id] = $event">
          <div class="brand-controls">
        <div>
          <p v-if="devices[template.id]" class="device-label">{{ devices[template.id] }}</p>
          <p v-if="!isRunning(template) && messages[template.id]" role="status">{{ messages[template.id] }}</p>
        </div>
        <div class="run-controls">
          <label v-if="isCollection(template)" class="quantity">
            <span>采集件数</span>
            <input type="number" min="0" step="1" inputmode="numeric" placeholder="不限"
              :value="counts[template.id] ?? ''" :disabled="isRunning(template) || starting[template.id]"
              @input="setCount(template.id, $event)">
            <small>留空或填 0 不限</small>
          </label>
          <label v-if="isCollection(template)" class="today-mode"
            :title="todaySupported ? '使用电脑本地日期' : '服务更新后可用'">
            <input type="checkbox" v-model="todayOnly[template.id]"
              :disabled="!todaySupported || isRunning(template) || starting[template.id]">
            只采今天更新
          </label>
        <button
          v-if="isRunning(template)"
          class="stop"
          :disabled="stopping[template.id]"
          @click="stop(template)"
        >{{ stopping[template.id] ? '正在停止…' : '停止' }}</button>
        <button v-else :disabled="starting[template.id] || deviceBusy(template) || deviceOffline(template) || pendingBrand(template)" @click="start(template)">
          {{ starting[template.id] ? '正在启动…' : pendingBrand(template) ? '待更新' : deviceBusy(template) ? '手机忙' : deviceOffline(template) ? '设备离线' : '开始' }}
        </button>
        <button v-if="!isRunning(template) && isCollection(template)" class="resume-button"
          :disabled="starting[template.id] || deviceBusy(template) || deviceOffline(template) || pendingBrand(template)"
          title="手机停留在该品牌的商品详情或同行市场列表时使用"
          @click="start(template, true)">断点继续</button>
        </div>
          </div>
        </CollectionGallery>
        </div>
      </section>
    </template>
  </main>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, onUnmounted, reactive, ref, watch, watchEffect } from 'vue'
import { api, type TemplateSummary } from '../api-service'
import CollectionGallery from './CollectionGallery.vue'

const templates = ref<TemplateSummary[]>([])
const activeIds = ref<string[]>([])
const selectedTemplate = ref('')
const originGallery = '带有产地标的'
const originProductIds = ref<string[]>([])
const originProgress = ref<{ checked: number; total: number; matches: number; done: boolean; stopped?: boolean }>()
async function refreshOriginProgress() {
  try {
    const response = await fetch('/assets/origin-scan.json', { cache: 'no-store' })
    if (response.ok) originProgress.value = await response.json()
  } catch { /* Preserve the last measured scan progress. */ }
}
const productCounts = reactive<Record<string, number>>({})
const logDevice = ref('')
const logLevel = ref('')
const logTabs = ['全部', '等待', '完成', '报错'] as const
const logStatus = ref<(typeof logTabs)[number]>('全部')
const logQuery = ref('')
const logLimit = ref(60)
watch([logDevice, logLevel, logStatus, logQuery], () => { logLimit.value = 60 })
const online = ref<string[] | null>(null)
const todayCollected = ref<number | null>(null)
const progress = ref<Record<string, { step: string; completed: number }>>({})
const workflowIds = reactive<Record<string, string>>({})
const messages = reactive<Record<string, string>>({})
const loading = ref(true)
const surface = ref<HTMLElement | null>(null)
const fullscreen = ref(false)
const fullscreenAvailable = document.fullscreenEnabled
const fullscreenError = ref('')

function syncFullscreen() {
  fullscreen.value = document.fullscreenElement === surface.value
}

async function toggleFullscreen() {
  if (!surface.value) return
  fullscreenError.value = ''
  try {
    if (fullscreen.value) await document.exitFullscreen()
    else await surface.value.requestFullscreen()
  } catch {
    fullscreenError.value = '当前浏览器无法进入网页全屏，可按 F11 切换浏览器全屏'
  }
}
const loadError = ref('')
const starting = reactive<Record<string, boolean>>({})
const stopping = reactive<Record<string, boolean>>({})
const running = reactive<Record<string, boolean>>({})
const devices = reactive<Record<string, string>>({})
const deviceIds = reactive<Record<string, string>>({})
const newBrands = ['LV', 'DIOR', 'FENDI']
const newBrandsReady = ref(false)
const brandNames = ['Hermes', 'CHANEL', ...newBrands]
const activeCount = computed(() => templates.value.filter(isRunning).length)
const workerDevices = ref([
  { serial: 'EXAMPLE_DEVICE_B', number: 1, model: 'PYS110' },
  { serial: 'EXAMPLE_DEVICE_A', number: 2, model: '华为 NCO-AL00' },
])
const deviceRegistryKey = 'shadowbot.devices.v1'
const registeredSerials = new Set(workerDevices.value.map(device => device.serial))

function registerDevice(serial: string) {
  if (registeredSerials.has(serial)) return
  workerDevices.value.push({ serial, number: workerDevices.value.length + 1, model: '新接入设备' })
  registeredSerials.add(serial)
}

try {
  const saved: unknown = JSON.parse(localStorage.getItem(deviceRegistryKey) || '[]')
  if (Array.isArray(saved)) {
    for (const serial of saved) {
      if (typeof serial === 'string' && /^[a-zA-Z0-9._:-]{1,80}$/.test(serial)) registerDevice(serial)
    }
  }
} catch { /* Default device slots remain available. */ }

const deviceCapacity = computed(() => Math.max(12, workerDevices.value.length))
const vacantSlots = computed(() => Array.from(
  { length: deviceCapacity.value - workerDevices.value.length },
  (_, index) => workerDevices.value.length + index + 1,
))
const workers = computed(() => workerDevices.value.map(device => {
  const task = templates.value.find(template =>
    deviceIds[template.id] === device.serial && isRunning(template))
  const state = task && progress.value[workflowIds[task.id]]
  return {
    ...device, task, online: online.value === null ? null : online.value.includes(device.serial),
    completed: state ? state.completed : 0,
    timing: task ? timings[task.id] : undefined,
    step: task && stopping[task.id] ? '正在停止' : (state ? state.step : '正在启动'),
  }
}))

type Entry = { id: number; time: string; brand: string; message: string; device?: string; level: 'INFO' | 'WARN' | 'ERROR' }
const entries = ref<Entry[]>([])
try { entries.value = JSON.parse(localStorage.getItem('shadowbot.logs.v2') || '[]') as Entry[] } catch { /* Start with an empty log. */ }
function matchesLogStatus(entry: Entry) {
  switch (logStatus.value) {
    case '等待': return entry.level !== 'ERROR' && /等待|排队/.test(entry.message)
    case '完成': return entry.level === 'INFO' && /已完成|采集完成|成功归档|保存完成/.test(entry.message)
    case '报错': return entry.level === 'ERROR'
    default: return true
  }
}

const filteredEntries = computed(() => entries.value.filter(entry =>
  matchesLogStatus(entry) && (!logDevice.value || entry.device === logDevice.value) && (!logLevel.value || entry.level === logLevel.value)
  && (!logQuery.value || (entry.brand + ' ' + entry.message).toLowerCase().includes(logQuery.value.toLowerCase()))))
const visibleLogEntries = computed(() => filteredEntries.value.slice(0, logLimit.value))
const alerts = computed(() => entries.value.filter(entry => entry.level === 'ERROR' || entry.level === 'WARN'))
const onlineCount = computed(() => workerDevices.value.filter(device => online.value?.includes(device.serial)).length)

function localClock(zone: string) {
  return new Date(clock.value).toLocaleTimeString('zh-CN', { hour12: false, timeZone: zone })
}

function exportLogs() {
  const text = filteredEntries.value.map(entry => `${entry.time} [${entry.level}] ${entry.brand}: ${entry.message}`).join('\n')
  const url = URL.createObjectURL(new Blob([text], { type: 'text/plain;charset=utf-8' }))
  const link = document.createElement('a')
  link.href = url; link.download = '采集日志.txt'; link.click()
  setTimeout(() => URL.revokeObjectURL(url), 1000)
}

function moveDeviceLight(event: PointerEvent) {
  if (event.pointerType !== 'mouse' || !(event.target instanceof Element)) return
  const card = event.target.closest<HTMLElement>('.device-grid article')
  if (!card) return
  const bounds = card.getBoundingClientRect()
  card.style.setProperty('--light-x', `${event.clientX - bounds.left}px`)
  card.style.setProperty('--light-y', `${event.clientY - bounds.top}px`)
}

const storage = reactive<Record<string, { total: number; free: number }>>({})
const cleaning = reactive<Record<string, boolean>>({})
const cleanupMessages = reactive<Record<string, string>>({})
let storageCheckedAt = 0

function bytesLabel(bytes: number) {
  const gib = 1024 ** 3
  return bytes >= gib ? `${(bytes / gib).toFixed(1)} GB` : `${(bytes / 1024 ** 2).toFixed(1)} MB`
}

async function refreshStorage(serial: string) {
  try {
    const response = await fetch('/api/workbench/devices/' + encodeURIComponent(serial) + '/storage', { cache: 'no-store' })
    if (response.ok) storage[serial] = await response.json()
  } catch { /* Retain the last measurement. */ }
}

async function cleanPhone(serial: string) {
  if (cleaning[serial] || workers.value.some(worker => worker.serial === serial && worker.task)) return
  if (!window.confirm('清理这台手机中与电脑归档完全一致的奢当家图片？手机上的已核对副本将被永久删除。')) return
  cleaning[serial] = true
  cleanupMessages[serial] = ''
  try {
    const response = await fetch('/api/workbench/devices/' + encodeURIComponent(serial) + '/clean-archived', { method: 'POST' })
    const result = await response.json()
    if (!response.ok) throw new Error(typeof result.detail === 'string' ? result.detail : '清理失败')
    cleanupMessages[serial] = `已清理 ${result.removed} 张，释放 ${bytesLabel(result.reclaimed)}`
  } catch (error) {
    cleanupMessages[serial] = error instanceof Error ? error.message : '清理失败'
  } finally {
    cleaning[serial] = false
    void refreshStorage(serial)
  }
}

let deviceStatusAvailable = true
async function refreshDevices() {
  if (!deviceStatusAvailable || document.hidden) return
  try {
    const response = await fetch('/api/workbench/devices', { cache: 'no-store' })
    if (response.status === 404) deviceStatusAvailable = false
    if (!response.ok) return
    const details = await response.json() as { online: string[]; today: number }
    for (const device of workerDevices.value) {
      if (online.value?.includes(device.serial) && !details.online.includes(device.serial)) {
        appendLog(device.model, '设备已断开 ADB', device.serial, 'ERROR')
      }
    }
    const deviceCount = workerDevices.value.length
    for (const serial of details.online) registerDevice(serial)
    if (workerDevices.value.length !== deviceCount) {
      try {
        const serials = workerDevices.value.slice(2).map(device => device.serial)
        localStorage.setItem(deviceRegistryKey, JSON.stringify(serials))
      } catch { /* Newly detected devices remain visible in this session. */ }
    }
    const now = Date.now()
    const refreshAllStorage = now - storageCheckedAt >= 30000
    if (refreshAllStorage) storageCheckedAt = now
    for (const serial of details.online) {
      if (refreshAllStorage || !online.value?.includes(serial)) void refreshStorage(serial)
    }
    online.value = details.online
    todayCollected.value = details.today
  } catch { /* Keep the last confirmed device status. */ }
}

function deviceOffline(template: TemplateSummary) {
  const serial = deviceIds[template.id]
  return !!serial && online.value !== null && !online.value.includes(serial)
}
const lastLog = new Map<string, string>()
let entryId = entries.value[0]?.id ?? 0

function appendLog(brand: string, message: string, device: string | undefined, level: Entry['level']) {
  entries.value.unshift({ id: ++entryId, time: new Date().toLocaleString('zh-CN', {
    timeZone: 'America/Los_Angeles', month: '2-digit', day: '2-digit',
    hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false,
  }) + ' LA', brand, message, device, level })
  if (entries.value.length > 500) entries.value.pop()
  try { localStorage.setItem('shadowbot.logs.v2', JSON.stringify(entries.value)) } catch { /* Keep using the in-memory log. */ }
}

function galleryBrand(template: TemplateSummary) {
  return template.name === 'Hermes采集' ? '爱马仕' : template.name.replace(/采集$/, '')
}



const counts = reactive<Record<string, string>>({})
const todayOnly = reactive<Record<string, boolean>>({})
const todaySupported = ref(false)
interface Timing {
  started: number
  completed: number
  baseline: number
  lastCompletion: number
  partial: boolean
  ended?: number
}
const timings = reactive<Record<string, Timing>>({})
const clock = ref(Date.now())
let timer: ReturnType<typeof setInterval> | undefined
let ticker: ReturnType<typeof setInterval> | undefined
let deviceTimer: ReturnType<typeof setInterval> | undefined

function duration(ms: number) {
  const seconds = Math.max(0, Math.floor(ms / 1000))
  const minutes = Math.floor(seconds / 60)
  const hours = Math.floor(minutes / 60)
  return [hours ? `${hours} 小时` : '', minutes ? `${minutes % 60} 分` : '', `${seconds % 60} 秒`].filter(Boolean).join(' ')
}

function average(timing: Timing) {
  const measured = timing.completed - timing.baseline
  return measured > 0 ? duration((timing.lastCompletion - timing.started) / measured) : '—'
}

function remember(id: string, timing: Timing) {
  sessionStorage.setItem('shadowbot.collection.time.' + id, JSON.stringify(timing))
}

function observeRuns() {
  const now = Date.now()
  clock.value = now
  for (const template of templates.value) {
    const id = workflowIds[template.id]
    const info = progress.value[id]
    let timing = timings[template.id]
    if (!info) {
      if (timing && timing.ended === undefined && !running[template.id]) {
        timing.ended = now
        remember(id, timing)
      }
      continue
    }
    if (!timing || timing.ended !== undefined) {
      const stored = sessionStorage.getItem('shadowbot.collection.time.' + id)
      const previous = stored ? JSON.parse(stored) as Timing : null
      timing = timings[template.id] = previous && previous.ended === undefined && previous.completed <= info.completed
        ? previous
        : { started: now, completed: info.completed, baseline: info.completed, lastCompletion: now, partial: true }
    }
    if (info.completed > timing.completed) {
      timing.completed = info.completed
      timing.lastCompletion = now
    }
    remember(id, timing)
  }
}

function explain(error: unknown) {
  return error instanceof Error ? error.message : '请求失败'
}

function pendingBrand(template: TemplateSummary) {
  return !newBrandsReady.value && newBrands.some(brand => template.name === brand + '采集')
}

async function load() {
  loading.value = true
  loadError.value = ''
  try {
    const [all, workflows, active] = await Promise.all([
      api.listTemplates(), api.listWorkflows(), api.activeWorkflowRuns(),
    ])
    try {
      newBrandsReady.value = (await fetch('/workbench?brand=LV&data=true', { cache: 'no-store' })).ok
    } catch {
      newBrandsReady.value = false
    }
    templates.value = brandNames
      .flatMap(brand => all.filter(template => template.name === brand + '采集').slice(0, 1))
    for (const template of templates.value) {
      const workflow = workflows.find(item => item.name === template.name)
      if (workflow) workflowIds[template.id] = workflow.id
    }
    await Promise.all(templates.value.map(async template => {
      const id = workflowIds[template.id]
      if (!id) return
      const workflow = await api.getWorkflow(id)
      const serial = workflow.flow.nodes.find(
        node => node.data?.params?.atomic_action === 'adb_collect_market'
      )?.data?.params?.device
      if (typeof serial === 'string' && serial) {
        deviceIds[template.id] = serial
        devices[template.id] = serial === 'EXAMPLE_DEVICE_A' ? '华为 NCO-AL00 · 8167'
          : serial === 'EXAMPLE_DEVICE_B' ? '第二台手机 PYS110 · 0000'
          : '手机 · ' + serial.slice(-4)
      }
    }))
    if (!templates.value.some(template => template.id === selectedTemplate.value)) {
      selectedTemplate.value = templates.value.find(template => active.ids.includes(workflowIds[template.id]))?.id || templates.value[0]?.id || ''
    }
    activeIds.value = active.ids
    progress.value = active.progress
    todaySupported.value = active.today_only_supported === true
    observeRuns()
  } catch (error) {
    loadError.value = explain(error)
  } finally {
    loading.value = false
  }
}

function isRunning(template: TemplateSummary) {
  return running[template.id] || activeIds.value.includes(workflowIds[template.id])
}

let refreshingActive = false
async function refreshActive() {
  if (refreshingActive || document.hidden) return
  refreshingActive = true
  try {
    const previous = activeIds.value
    const active = await api.activeWorkflowRuns()
    activeIds.value = active.ids
    progress.value = active.progress
    observeRuns()
    for (const template of templates.value) {
      if (stopping[template.id] && !running[template.id] && previous.includes(workflowIds[template.id])
        && !activeIds.value.includes(workflowIds[template.id])) {
        messages[template.id] = '已停止'
        stopping[template.id] = false
      }
    }
  } catch {
    // A temporary polling error does not change the last known run state.
  } finally {
    refreshingActive = false
  }
}

function isCollection(template: TemplateSummary) {
  return brandNames.some(brand => template.name === brand + '采集')
}

function setCount(id: string, event: Event) {
  counts[id] = (event.target as HTMLInputElement).value
}

function deviceBusy(template: TemplateSummary) {
  const serial = deviceIds[template.id]
  return !!serial && templates.value.some(other => other.id !== template.id
    && deviceIds[other.id] === serial && (starting[other.id] || isRunning(other)))
}

async function start(template: TemplateSummary, resume = false) {
  if (deviceBusy(template) || deviceOffline(template) || pendingBrand(template)) return
  const count = isCollection(template) ? Number(counts[template.id] || 0) : undefined
  if (count !== undefined && (!Number.isSafeInteger(count) || count < 0)) {
    messages[template.id] = '请输入非负整数'
    return
  }
  starting[template.id] = true
  messages[template.id] = ''
  try {
    let id = workflowIds[template.id]
    if (!id) {
      id = (await api.createFromTemplate(template.id)).id
      workflowIds[template.id] = id
    }
    const started = Date.now()
    clock.value = started
    timings[template.id] = { started, completed: 0, baseline: 0, lastCompletion: started, partial: false }
    remember(id, timings[template.id])
    const execution = api.execute(id, 'real', count, todaySupported.value && !!todayOnly[template.id], resume)
    running[template.id] = true
    starting[template.id] = false
    messages[template.id] = resume ? '正在从手机页面恢复' : '运行中'
    const result = await execution
    const timing = timings[template.id]
    if (result.execution.success && count) {
      timing.completed = count
      timing.lastCompletion = Date.now()
    }
    messages[template.id] = result.execution.final_state === 'ABORTED'
      ? '已停止'
      : result.execution.success ? '已完成' : (result.execution.node_logs.find(node => node.error)?.error || '运行失败，请在编辑器中查看日志')
  } catch (error) {
    messages[template.id] = explain(error)
  } finally {
    const timing = timings[template.id]
    if (timing) {
      timing.ended = Date.now()
      remember(workflowIds[template.id], timing)
    }
    starting[template.id] = false
    running[template.id] = false
    stopping[template.id] = false 
    void refreshActive()
  }
}

async function stop(template: TemplateSummary) {
  stopping[template.id] = true
  try {
    const result = await api.stopWorkflow(workflowIds[template.id])
    if (result.stopping) messages[template.id] = '正在停止，等待当前操作退出'
    else stopping[template.id] = false
  } catch (error) {
    stopping[template.id] = false
    messages[template.id] = explain(error)
  }
}

watchEffect(() => {
  for (const template of templates.value) {
    const state = progress.value[workflowIds[template.id]]
    const message = stopping[template.id] ? '正在停止'
      : state ? `${state.step} · 已完成 ${state.completed} 件`
      : messages[template.id] || (isRunning(template) ? '正在启动' : '')
    if (!message && !lastLog.has(template.id)) continue
    const status = message || '采集已结束'
    if (lastLog.get(template.id) === status) continue
    lastLog.set(template.id, status)
    const level = /失败|断开|错误|非法|未找到|无法/.test(status) ? 'ERROR'
      : /超时|重试/.test(status) ? 'WARN' : 'INFO'
    appendLog(galleryBrand(template), status, deviceIds[template.id], level)
  }
})

onMounted(() => {
  document.addEventListener("fullscreenchange", syncFullscreen)
  void load()
  void refreshDevices()
  void refreshOriginProgress()
  deviceTimer = setInterval(() => {
    void refreshDevices()
    void refreshOriginProgress()
  }, 8000)
  timer = setInterval(refreshActive, 1500)
  ticker = setInterval(() => { clock.value = Date.now() }, 1000)
})
onUnmounted(() => {
  document.removeEventListener("fullscreenchange", syncFullscreen)
  clearInterval(timer)
  clearInterval(ticker)
  clearInterval(deviceTimer)
})
</script>

<style scoped>
 .console-viewport {
  --light-x: 55vw;
  --light-y: 25vh;
  width: 100%;
  height: 100%;
  overflow-x: hidden;
  overflow-y: auto;
  overscroll-behavior-y: contain;
  isolation: isolate;
  scrollbar-color: #647eac #101b37;
  background: #070a14;
  color: #e5e7eb;
}
.console-viewport::before, .console-viewport::after {
  content: '';
  position: fixed;
  inset: 0;
  pointer-events: none;
  z-index: -1;
}
 .console-viewport::before {
  z-index:-3;
  inset:-12%;
  background:
    radial-gradient(ellipse at 22% 25%, #34547065, transparent 44%),
    radial-gradient(ellipse at 75% 55%, #285d6259, transparent 47%),
    radial-gradient(ellipse at 45% 75%, #233e663f, transparent 50%),
    linear-gradient(165deg, #070a14d4 16%, #0e1629a1 50%, #070a14f5 94%),
    url('/workbench-background.png') center 44% / cover;
  animation: nebula-drift 18s ease-in-out infinite alternate;
}
.console-viewport::after {
  background: repeating-linear-gradient(90deg, #a1c5ff06 0 1px, transparent 1px 56px),
    repeating-linear-gradient(0deg, #a1c5ff06 0 1px, transparent 1px 56px);
}
@keyframes nebula-drift {
  from { transform:translate(-2%, -1%) scale(1) }
  to { transform:translate(3%, 2%) scale(1.065) }
}
@media (prefers-reduced-motion:reduce) { .console-viewport::before { animation:none } }
.template-home {
  width: 100%;
  min-height: 100%;
  padding: clamp(22px, 4vh, 48px) clamp(12px, 2.4vw, 36px) 32px;
}
:focus-visible { outline:2px solid #38bdf8; outline-offset:2px }
.dashboard-kpis { display:flex; flex-wrap:wrap; gap:8px; margin:0 }
.dashboard-kpis div { min-width:90px; padding:8px 12px; border:1px solid #60a5fa40; background:#101828b8; border-radius:10px }
.dashboard-kpis dt { font-size:11px; color:#b6c3da }
.dashboard-kpis dd { font-size:19px; margin:0; font-variant-numeric:tabular-nums }
.zone-time { display:grid; gap:2px; font:12px Consolas,monospace; color:#c6d2e7 }
.notifications { position:relative; font-size:12px }
.notifications summary { cursor:pointer }
.notifications ul { position:absolute; right:0; z-index:4; width:280px; max-height:280px; overflow:auto; padding:12px 16px 12px 30px; border:1px solid #60a5fa55; border-radius:10px; background:#101828; box-shadow:0 8px 24px #0009 }
.worker-status.offline { color:#fca5a5 } .worker-status.offline i { background:#ef4444 }
.console-log li.error { background:#ef44441a; color:#fecaca }
.console-log li.warn { color:#fbbf24 }
.log-heading input { width:108px; color:#e5e7eb; background:#16233e; border:1px solid #a9c6f062; border-radius:6px; padding:5px }
@media(max-width:1060px) { .template-header { flex-wrap:wrap } }
.header-actions { display:flex; flex-wrap:wrap; justify-content:flex-end; align-items:center; gap:8px }
.template-header { display:flex; align-items:center; justify-content:space-between; gap:18px }
.template-header { margin-bottom: 24px }
h1 { margin:0; font-size:clamp(26px,3vw,42px); letter-spacing:.035em; line-height:1.15; text-shadow:0 4px 28px #030817 }
h2 { margin:0; font-size:clamp(17px,2.6vw,23px); letter-spacing:.025em }
.system-status { display:flex; align-items:center; gap:8px; color:#c5d4ef; margin:12px 0 0; font-size:13px }
.system-status span { width:7px; height:7px; border-radius:50%; background:#7fbbff; box-shadow:0 0 13px #5caaff }
.system-status.live span { background:#67faca; box-shadow:0 0 14px #67faca; animation:pulse 1.7s ease-in-out infinite }
.template-header a { color:#e4efff; white-space:nowrap; text-decoration:none; border:1px solid #a7c7ff48; border-radius:9px; padding:9px 13px; background:#111d3bba }
.template-header a:hover, .template-header a:focus-visible { border-color:#9ed8ff; background:#263d68 }
 .brand-controls { display:flex; align-items:center; justify-content:flex-end; flex-wrap:wrap; gap:14px }
.brand-controls p { margin:3px 0; color:#b8cae9; font-size:13px }
 .monitor-layout { display:grid; grid-template-columns:minmax(0, 1fr) minmax(365px,.9fr); gap:14px; align-items:stretch }
.device-monitor { padding:14px 16px; border:1px solid #a4c5ff4f; border-radius:12px; background:#101a35df }
.device-monitor h2 { font-size:17px; margin:0 0 8px }
.device-totals { display:grid; grid-template-columns:repeat(3,minmax(0,1fr)); gap:6px; margin:0 0 9px }
.device-totals div { padding:6px 8px; border:1px solid #aec9ff32; background:#aac8ff0c; border-radius:7px }
.device-totals dt { color:#a9bfdf; font-size:11px }
.device-totals dd { margin:1px 0 0; font-size:18px; font-weight:650; font-variant-numeric:tabular-nums }
.device-grid { display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:7px }
.device-grid article { min-width:0; border:1px solid #aac7ff37; border-radius:8px; padding:8px; background:#2035549e }
.device-grid article.worker-active { border-color:#65deb178; box-shadow:inset 0 0 14px #65deb10f }
.device-grid header { display:flex; align-items:center; justify-content:space-between; flex-wrap:wrap; gap:4px; font-size:12px }
.worker-status { display:inline-flex; align-items:center; gap:4px; color:#b7c9e3; background:#7594be26; border-radius:999px; padding:2px 6px; font-size:10px }
.worker-status i { width:6px; height:6px; border-radius:50%; background:#9aaac0 }
.worker-status.live { color:#aef9dd; background:#4acc9d22 }
.worker-status.live i { background:#68f1bd; box-shadow:0 0 8px #68f1bd }
.worker-identity { display:flex; align-items:center; gap:9px; margin:8px 0; font-size:12px }
.worker-identity small { display:block; color:#a9bfdf; font-size:10px }
.phone-symbol { display:block; width:17px; height:28px; flex:none; border:1px solid #8bb9ed; border-radius:4px; position:relative; background:linear-gradient(145deg,#6c93c463,#0a182e) }
.phone-symbol::after { content:''; position:absolute; bottom:2px; width:7px; left:4px; border-top:1px solid #a0c5ee }
.device-grid p { font-size:11px; margin:3px 0 0; overflow-wrap:anywhere }
.worker-step { color:#becce4 }
@media(max-width:840px) { .monitor-layout { grid-template-columns:minmax(0,1fr) } }
.console-log { padding:14px 18px; border:1px solid #a4c5ff4f; border-radius:12px; background:#101a35df }
 .log-heading { display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:5px; margin-bottom:8px }
.console-log h2 { font-size:17px; margin:0 }
.log-heading select { background:#16233e; color:#e8f1ff; border:1px solid #a9c6f062; padding:4px 6px; border-radius:6px; }
.brand-nav { display:flex; flex-direction:column; gap:6px; padding:10px; border-right:1px solid #a4c5ff32; background:#101a34 }
.brand-nav button { display:flex; align-items:center; justify-content:space-between; gap:7px; width:100%; background:#172643; border-color:transparent; box-shadow:none; text-align:left }
.brand-nav button[aria-pressed="true"] { background:#2a4a75; border-color:#8fc7ff77 }
.brand-nav small { color:#c3d4ed; font-size:11px; white-space:nowrap }
.brand-content { min-width:0; background:#101a35 }
@media(max-width:670px) {
  .results { grid-template-columns:minmax(0,1fr)!important }
  .brand-nav { flex-direction:row; flex-wrap:wrap; border-right:0; border-bottom:1px solid #a4c5ff32 }
  .brand-nav button { width:auto; min-width:auto }
}
.console-log p, .console-log li { font-size:13px; margin:0 }
.console-log ul { list-style:none; margin:0; padding:0; max-height:156px; overflow:auto }
.console-log li { display:grid; grid-template-columns:auto minmax(110px, 230px) 1fr; gap:12px; padding:5px 0; border-top:1px solid #a4c5ff20 }
.console-log time { color:#a5badb; font-variant-numeric:tabular-nums }
button { min-width:84px; white-space:nowrap; padding:9px 15px; border-radius:8px; color:#e9f6ff; background:linear-gradient(145deg,#28649d,#253e78); border:1px solid #9ed5ff80; box-shadow:inset 0 1px #d0efff40,0 5px 16px #081d4d; transition:filter .2s,transform .2s }
button:hover:not(:disabled) { filter:brightness(1.23) }
button:active:not(:disabled) { transform:translateY(2px) }
button:disabled { opacity:.46 }
.run-controls { display:flex; gap:8px; align-items:end; flex-wrap:wrap; justify-content:flex-end }
.quantity { display:grid; gap:4px; color:#c4d6f3; font-size:12px }
.today-mode { display:flex; gap:5px; align-items:center; font-size:12px; color:#c4d6f3; min-height:36px }
.quantity small { color:#a9bfdf; white-space:nowrap }
.quantity input { width:84px; min-height:36px; color:#eef5ff; background:#162a4e; border:1px solid #9ed5ff60; border-radius:8px; padding:5px 8px }
.resume-button { background:#1b3453; border-color:#8cc9be8c }
.stop { background:linear-gradient(140deg,#a82f58,#692645); border-color:#ffaac18a }
.device-label { color:#a9c8ff!important }
.live-step { color:#9df4da!important }
.run-metrics { display:flex; gap:14px; flex-wrap:wrap; margin:10px 0 0 }
.run-metrics dt { font-size:11px; color:#a9bfdf }
.run-metrics dd { margin:2px 0 0; color:#eef5ff; font-size:13px; font-variant-numeric:tabular-nums }
.pending-brands { padding:0 20px; color:#a9bfdf; font-size:13px }
.results { display:grid; grid-template-columns:156px minmax(0,1fr); margin-top:22px; border:1px solid #a4c5ff4f; border-radius:16px; overflow:hidden; background:#101a35c9; box-shadow:inset 0 1px #d7e7ff33,0 22px 54px #02050ecc; backdrop-filter:blur(12px) }
.collection-workbench { display:block; width:100%; height:max(410px,56vh); border:0; background:transparent }
@keyframes pulse { 50% { opacity:.55 } }
@media (max-width:480px) { .template-header { gap:9px } .template-header a { font-size:12px } }
@media (prefers-reduced-motion:reduce) { *, *::before, *::after { animation:none!important; transition:none!important } }

.workbench-theme {
  --panel: #13213bd4;
  --card: #293c5666;
  --raised: #344b68;
  --line: #bacff52b;
  --accent: #7aa8c7;
  --running: #8fe3d2;
  --muted: #98a1ac;
  --price: #d9b98a;
  color: #e8eaed;
}
.template-header { padding: 16px; background: var(--panel); border: 1px solid var(--line); border-radius: 8px }
h1 { font-size: clamp(24px, 2.4vw, 34px); text-shadow: none }
.dashboard-kpis div { border: 0; border-left: 1px solid var(--line); border-radius: 0; background: none; min-width: 0 }
.dashboard-kpis dt, .zone-time, .system-status, .brand-controls p, .worker-step, .run-metrics dt { color: var(--muted) }
.dashboard-kpis dd { color: var(--running); font-variant-numeric: tabular-nums }
.monitor-layout { grid-template-columns: minmax(0, 1.45fr) minmax(0, 1fr); grid-template-areas: "log devices" }
.console-log { grid-area: log }
.device-monitor { grid-area: devices }
.console-log, .device-monitor, .results, .brand-content, .brand-nav {
  background: var(--panel); border-color: var(--line); border-radius: 8px; backdrop-filter: none;
  box-shadow: 0 4px 16px #0005;
}
.brand-content, .brand-nav { background: transparent; border-radius: 0; box-shadow: none }
.older-logs { margin-top: 8px; padding: 4px 9px; font-size: 12px }
.device-grid article, .device-totals div { background: var(--card); border-color: var(--line) }
.device-grid article.worker-active { border-color: var(--line); box-shadow: none }
.device-grid article:has(.offline) { opacity: .72 }
.worker-status.live { color: var(--running); background: #8fe3d214 }
.worker-status.live i { animation: pulse 1.7s ease-in-out infinite }
.log-tabs { display: flex; flex-wrap: wrap; gap: 5px; margin: 0 0 8px }
.log-tabs button { min-width: 0; padding: 4px 9px }
.log-tabs button[aria-pressed="true"], .brand-nav button[aria-pressed="true"] { border-color: var(--accent); color: #c3e0f2; background: var(--raised) }
.console-log li { grid-template-columns: 6px minmax(65px, auto) minmax(0, 1fr) auto; align-items: baseline; gap: 8px; padding: 6px; border-color: var(--line) }
.console-log li i { width: 5px; height: 5px; border-radius: 50%; background: var(--accent) }
.console-log li.error i { background: #d95d66 }
.console-log li.warn i { background: #d9a84e }
.console-log time { color: var(--muted); font: 11px Consolas, monospace }
button, .template-header a, .log-heading select, .log-heading input, .quantity input {
  background: var(--card); border: 1px solid var(--line); border-radius: 6px; color: #e8eaed; box-shadow: none;
}
button:hover:not(:disabled), .template-header a:hover { background: var(--raised); border-color: var(--accent) }
.run-controls button:not(.stop):not(.resume-button):not(:disabled) { border-color: var(--accent) }
button.stop { color: #ffd5ab; border-color: #a56d47; background: #39261d }
.brand-nav button { background: var(--card) }
.notifications ul { background: var(--raised); border-color: var(--line) }
@media (max-width: 840px) {
  .monitor-layout { grid-template-columns: minmax(0,1fr); grid-template-areas: "log" "devices" }
}
@media (max-width: 530px) {
  .console-log li { grid-template-columns: 6px minmax(0,1fr) auto }
  .console-log li span { grid-area: 2 / 2 / 3 / 4 }
}
@media (prefers-reduced-motion: reduce) {
  .worker-status.live i, .system-status.live span { animation: none }
}
.device-heading { display: flex; align-items: baseline; justify-content: space-between; gap: 10px }
.device-heading span { color: var(--muted); font-size: 12px; white-space: nowrap }
.device-grid {
  grid-template-columns: repeat(auto-fit, minmax(min(100%, 145px), 1fr));
  align-items: start; max-height: 265px; overflow-y: auto; overscroll-behavior: contain;
  padding-right: 3px;
}
.device-vacancy {
  display: flex; gap: 6px; align-items: center; min-height: 32px; padding: 4px 8px;
  border: 1px dashed var(--line); border-radius: 6px; color: var(--muted); font-size: 11px;
}
.device-vacancy .phone-symbol { width: 9px; height: 15px; border-radius: 2px; opacity: .45; background: none }
.device-vacancy .phone-symbol::after { display: none }
.log-heading { justify-content: flex-start }
.log-heading select { width: auto; max-width: 100% }
.log-heading button { margin-left: auto }
.console-transfers:not(:empty) { display: grid; gap: 8px; margin: 0 0 16px }
.device-storage { display: grid; gap: 5px; margin-top: 9px; padding-top: 7px; border-top: 1px solid var(--line); color: var(--muted); font-size: 11px }
.device-storage progress { width: 100%; height: 6px; accent-color: var(--running) }
.device-storage button { justify-self: start; min-width: 0; padding: 4px 6px; font-size: 11px; white-space: normal }

/* Radar, Spotlight Card and Shiny Text visual treatments for the Vue console. */
.radar-background {
  position: fixed;
  inset: 0;
  z-index: -2;
  overflow: hidden;
  pointer-events: none;
}
.radar-scope {
  position: absolute;
  top: 48%;
  left: 62%;
  width: min(110vw, 1100px);
  aspect-ratio: 1;
  transform: translate(-50%, -50%);
  border-radius: 50%;
  overflow: hidden;
  background:
    linear-gradient(90deg, transparent 49.9%, #6cedce33 50%, transparent 50.1%),
    linear-gradient(transparent 49.9%, #6cedce33 50%, transparent 50.1%),
    repeating-radial-gradient(circle closest-side, transparent 0 16%, #6cedce30 16.4% 16.7%);
}
.radar-sweep {
  position: absolute;
  inset: 0;
  border-radius: inherit;
  background: conic-gradient(from 0deg, #66f0c092, #35b4b659 14deg, transparent 76deg 360deg);
  animation: radar-turn 15s linear infinite;
}
@keyframes radar-turn { to { transform: rotate(360deg) } }
.console-viewport::before {
  animation: none;
  transform: none;
  background: radial-gradient(ellipse at 63% 40%, #174341, transparent 64%), linear-gradient(145deg, #101c30, #080f1c 76%);
}
.template-header h1 {
  color: #ddf7f4;
  background: linear-gradient(110deg, #bddce7 32%, #f4fff9 47%, #99e1d5 60%, #bddce7 72%) 100% / 220%;
  background-clip: text;
  -webkit-text-fill-color: transparent;
  animation: heading-sheen 10s ease-in-out infinite;
}
@keyframes heading-sheen { 60%, 100% { background-position: 0% } }
@media (hover: hover) {
  .device-grid article:hover, .device-grid article:focus-within {
    background: radial-gradient(ellipse at 20% 0%, #499e8f44, transparent 78%), var(--card);
    border-color: #92e8cf67;
  }
}
@media (prefers-reduced-motion: reduce) {
  .radar-sweep, .template-header h1 { animation: none }
}

.workbench-theme {
  --panel: #101c2b91;
  --card: #1a293980;
  --accent: #83e7d2;
  --line: #a6c8d430;
  --price: #e3c388;
}
.template-header, .console-log, .device-monitor, .results {
  border-radius: 14px;
  box-shadow: 0 10px 30px #05091442, inset 0 1px #e2fff013;
}
.template-header {
  background: linear-gradient(116deg, #1b30449e, #122a3191 58%, #101a29a6);
  border-top-color: #9fdad779;
}
.dashboard-kpis dd { font-size: clamp(18px, 2vw, 25px); color: #bbf3e7; letter-spacing: -.03em }
.dashboard-kpis div:last-child dd { color: #e3c388 }
.brand-nav button { border-radius: 9px; transition: background .18s, box-shadow .18s, transform .18s }
.brand-nav button[aria-pressed="true"] {
  background: linear-gradient(105deg, #275c58, #1b343e);
  box-shadow: inset 3px 0 var(--accent), 0 3px 14px #62eac328;
  color: #e0fff4;
}
.device-grid article.worker-active {
  border-color: #6aebc978;
  box-shadow: inset 0 2px #72e8c759, inset 0 0 24px #57d3ae19;
}
@media (hover: hover) {
  .device-grid article:hover {
    background: radial-gradient(160px circle at var(--light-x, 50%) var(--light-y, 0%), #7ceacf49, transparent), var(--card);
    border-color: #a1ecd68c;
  }
}
button:not(:disabled):active { transform: scale(.96) }
button:focus-visible, a:focus-visible, summary:focus-visible {
  outline: 2px solid #a3f9e3;
  outline-offset: 2px;
}
.console-log li:hover { background: #70dec311 }
.origin-progress { display: grid; grid-template-columns: 1fr auto; gap: 6px 12px; margin-bottom: 12px; padding: 10px 14px; border: 1px solid var(--line); border-radius: 8px; background: var(--panel); font-size: 12px }
.origin-progress progress { grid-column: 1 / -1; width: 100%; height: 8px; accent-color: var(--accent) }
</style>
