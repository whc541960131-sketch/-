<script setup lang="ts">
// F0-MIG.4.1 — vue-flow 画布，契约对齐 GraphCanvas（供 App 主画布切换）
import { ref, nextTick, watch } from 'vue'
import {
  VueFlow,
  useVueFlow,
  type Connection,
  type Edge,
  type Node,
  type NodeMouseEvent
} from '@vue-flow/core'
import { Background } from '@vue-flow/background'
import { Controls } from '@vue-flow/controls'
import { MiniMap } from '@vue-flow/minimap'
import '@vue-flow/core/dist/style.css'
import '@vue-flow/core/dist/theme-default.css'
import '@vue-flow/controls/dist/style.css'
import '@vue-flow/minimap/dist/style.css'
import ShadowNode from './ShadowNode.vue'
import PropertyPanel from './PropertyPanel.vue'
import {
  SHADOW_NODE_TYPE,
  buildPalette,
  makeNodeData,
  SPEC_BY_KIND,
  type ShadowNodeData
} from '../nodes/registry'
import { downloadGraph, readGraphFile, serializeGraph, deserializeGraph } from '../graph-io'
import type { Flow } from '../converters'

const nodeTypes = { [SHADOW_NODE_TYPE]: ShadowNode }

const nodes = ref<Node[]>([
  { id: 'n1', type: SHADOW_NODE_TYPE, position: { x: 40, y: 80 }, data: makeNodeData('start') },
  { id: 'n2', type: SHADOW_NODE_TYPE, position: { x: 360, y: 160 }, data: makeNodeData('click') },
  { id: 'n3', type: SHADOW_NODE_TYPE, position: { x: 680, y: 80 }, data: makeNodeData('end') }
])

const edges = ref<Edge[]>([
  { id: 'e1', source: 'n1', sourceHandle: 'out-0', target: 'n2', targetHandle: 'in-0' },
  { id: 'e2', source: 'n2', sourceHandle: 'out-0', target: 'n3', targetHandle: 'in-0' }
])

const { onConnect, onNodeClick, onPaneClick, fitView } = useVueFlow()

// ---- 兼容 App 属性面板的选中快照（结构同原 GraphCanvas.NodeSnapshot） ----
export interface NodeSnapshot {
  id: string
  kind: string
  label: string
  node_type: string
  widgets: { name: string; type: string; value: any }[]
}
const emit = defineEmits<{
  (e: 'select', node: NodeSnapshot | null): void
  (e: 'status-change', data: { nodeCount: number; linkCount: number }): void
}>()

const _props = defineProps<{ embedded?: boolean }>()

// 用极简类型切断 vue-flow Node 递归泛型（避免 TS2589：find/遍历直接实例化 Node 会过深）
type PlainNode = { id: string; data: Record<string, any> }
function allNodes(): PlainNode[] {
  return nodes.value as unknown as PlainNode[]
}

function toSnapshot(n: PlainNode): NodeSnapshot {
  const d = n.data as unknown as ShadowNodeData
  const spec = SPEC_BY_KIND[d.kind]
  return {
    id: n.id,
    kind: d.kind,
    label: d.label,
    node_type: spec?.node_type ?? 'atomic',
    widgets: (spec?.widgets ?? []).map((w) => ({
      name: w.name,
      type: w.type,
      value: (d.params as Record<string, any>)[w.name] ?? w.default
    }))
  }
}

onConnect((c: Connection) => {
  edges.value.push({
    id: `e-${c.source}-${c.target}-${Date.now()}`,
    source: c.source,
    target: c.target,
    sourceHandle: c.sourceHandle ?? undefined,
    targetHandle: c.targetHandle ?? undefined
  })
})

// 节点/连线数量变化通知 App（替代 GraphCanvas 的同名事件）
watch(
  [nodes, edges],
  () => emit('status-change', { nodeCount: nodes.value.length, linkCount: edges.value.length }),
  { immediate: true }
)

// 选中节点：更新内部属性面板 + 通知 App
const selectedData = ref<ShadowNodeData | null>(null)
onNodeClick((e: NodeMouseEvent) => {
  const n = allNodes().find((x) => x.id === e.node.id)
  selectedData.value = n ? (n.data as unknown as ShadowNodeData) : null
  emit('select', n ? toSnapshot(n) : null)
})
onPaneClick(() => {
  selectedData.value = null
  emit('select', null)
})

function onParamUpdate(name: string, value: unknown): void {
  if (!selectedData.value) return
  selectedData.value.params = { ...selectedData.value.params, [name]: value }
}

// 调色板新增节点（独立预览模式）
const palette = buildPalette()
let seq = 100
function addFromPalette(kind: string): void {
  const id = `n${++seq}`
  nodes.value.push({
    id,
    type: SHADOW_NODE_TYPE,
    position: { x: 160 + (seq % 6) * 36, y: 300 + (seq % 6) * 28 },
    data: makeNodeData(kind)
  })
}

// 导入 / 导出（后端兼容 JSON）
const fileInput = ref<HTMLInputElement | null>(null)
function onSave(): void {
  downloadGraph(nodes.value as unknown as Node[], edges.value as unknown as Edge[])
}
function onImportClick(): void {
  fileInput.value?.click()
}
async function onFile(e: Event): Promise<void> {
  const input = e.target as HTMLInputElement
  const file = input.files?.[0]
  if (!file) return
  try {
    const { nodes: ns, edges: es } = await readGraphFile(file)
    nodes.value = ns as unknown as Node[]
    edges.value = es as unknown as Edge[]
    selectedData.value = null
    emit('select', null)
    await nextTick()
    fitView({ padding: 0.2 })
  } catch (err) {
    console.error('导入失败', err)
    alert('导入失败：JSON 解析错误')
  } finally {
    input.value = ''
  }
}

// ===== 对外契约（对齐 GraphCanvas，供 App 主画布切换） =====
function getFlow(): Flow {
  return serializeGraph(nodes.value as unknown as Node[], edges.value as unknown as Edge[])
}

function loadFlow(flow: Flow): void {
  const { nodes: ns, edges: es } = deserializeGraph(flow)
  nodes.value = ns
  edges.value = es
  selectedData.value = null
  emit('select', null)
  nextTick(() => fitView({ padding: 0.2 }))
}

function clear(): void {
  nodes.value = []
  edges.value = []
  selectedData.value = null
  emit('select', null)
}

function updateNode(id: string, patch: { label?: string; widgets?: Record<string, any> }): void {
  const n = allNodes().find((x) => x.id === id)
  if (!n) return
  const d = n.data as unknown as ShadowNodeData
  if (patch.label !== undefined) d.label = patch.label
  if (patch.widgets) {
    const params = { ...d.params }
    for (const [k, v] of Object.entries(patch.widgets)) params[k] = v
    d.params = params
  }
}

function applyStatus(logs: { node_id: string; status: string }[]): void {
  for (const log of logs) {
    const n = allNodes().find((x) => x.id === log.node_id)
    if (!n) continue
    n.data.status = log.status
  }
}

function clearStatus(): void {
  for (const n of allNodes()) {
    delete n.data.status
  }
}

// 点击调色板添加（App 调色板走此接口，居中放置）
function addNode(kind: string): void {
  const id = `n${++seq}`
  nodes.value.push({
    id,
    type: SHADOW_NODE_TYPE,
    position: { x: 200 + (seq % 6) * 40, y: 320 + (seq % 6) * 30 },
    data: makeNodeData(kind)
  })
}

defineExpose({ getFlow, loadFlow, clear, clearStatus, updateNode, applyStatus, addNode })
</script>

<template>
  <div class="vf-layout">
    <aside class="vf-palette">
      <div class="pal-title">节点库</div>
      <div v-for="g in palette" :key="g.category" class="pal-group">
        <div class="pal-cat" :style="{ borderColor: g.color }">{{ g.category }}</div>
        <button
          v-for="item in g.items"
          :key="item.kind"
          class="pal-item"
          :title="item.kind"
          @click="addFromPalette(item.kind)"
        >
          {{ item.label }}
        </button>
      </div>
    </aside>

    <div class="vf-main">
      <div class="vf-toolbar">
        <button @click="onSave">导出 JSON</button>
        <button @click="onImportClick">导入 JSON</button>
        <input
          ref="fileInput"
          type="file"
          accept="application/json"
          style="display: none"
          @change="onFile"
        />
      </div>
      <div class="vf-wrap">
        <VueFlow :nodes="nodes" :edges="edges" :node-types="nodeTypes" fit-view-on-init>
          <Background :gap="16" />
          <Controls />
          <MiniMap />
        </VueFlow>
      </div>
    </div>

    <aside class="vf-inspector" v-if="!embedded">
      <div class="insp-title">属性</div>
      <PropertyPanel :data="selectedData" @update="onParamUpdate" />
    </aside>
  </div>
</template>

<style scoped>
.vf-layout {
  display: flex;
  width: 100%;
  height: 100%;
  min-height: 0;
}
.vf-palette {
  width: 168px;
  flex: none;
  border-right: 1px solid #e5e5e5;
  overflow-y: auto;
  padding: 8px;
  background: #fafafa;
}
.pal-title {
  font-weight: 600;
  font-size: 12px;
  color: #555;
  margin-bottom: 8px;
}
.pal-group {
  margin-bottom: 10px;
}
.pal-cat {
  font-size: 11px;
  color: #777;
  border-left: 3px solid #888;
  padding-left: 6px;
  margin-bottom: 4px;
}
.pal-item {
  display: block;
  width: 100%;
  text-align: left;
  font-size: 12px;
  padding: 5px 8px;
  margin-bottom: 3px;
  border: 1px solid #ddd;
  border-radius: 5px;
  background: #fff;
  cursor: pointer;
}
.pal-item:hover {
  background: #eef4ff;
  border-color: #9cc2ff;
}
.vf-main {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
}
.vf-toolbar {
  flex: none;
  padding: 6px 10px;
  border-bottom: 1px solid #e5e5e5;
  background: #fafafa;
}
.vf-toolbar button {
  font-size: 12px;
  padding: 4px 12px;
  margin-right: 6px;
  border: 1px solid #ccc;
  border-radius: 5px;
  background: #fff;
  cursor: pointer;
}
.vf-toolbar button:hover {
  background: #eef4ff;
}
.vf-wrap {
  flex: 1;
  min-height: 0;
}
.vf-inspector {
  width: 240px;
  flex: none;
  border-left: 1px solid #e5e5e5;
  background: #fff;
  overflow-y: auto;
}
.insp-title {
  font-weight: 600;
  font-size: 12px;
  color: #555;
  padding: 8px 10px;
  border-bottom: 1px solid #eee;
}
</style>
