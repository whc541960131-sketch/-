<script setup lang="ts">
// F0-MIG.2 — 通用 vue-flow 节点组件
// 单一组件按 data.kind 从规格渲染：分类色头部 + 参数摘要 + 动态 handle。
// 新增节点种类时无需改此组件，只要 specs.ts 有定义即可。
import { computed } from 'vue'
import { Handle, Position, type NodeProps } from '@vue-flow/core'
import { SPEC_BY_KIND, type ShadowNodeData } from '../nodes/registry'
import { categoryColor } from '../theme-store'

const props = defineProps<NodeProps<ShadowNodeData>>()

const data = computed(() => props.data)
const spec = computed(() => SPEC_BY_KIND[data.value.kind])
const color = computed(() => categoryColor(data.value.category))

// 执行状态着色（applyStatus 写入 data.status）
const status = computed(() => (data.value as Record<string, any>).status as string | undefined)
const statusColor = computed(() => {
  if (status.value === 'success') return '#2e7d32'
  if (status.value === 'failed') return '#c62828'
  if (status.value === 'running') return '#1565c0'
  return color.value
})

const inputs = computed(() =>
  spec.value.inputs.map((label, i) => ({ id: `in-${i}`, label: label || `in${i}` })),
)
const outputs = computed(() =>
  spec.value.outputs.map((label, i) => ({ id: `out-${i}`, label: label || `out${i}` })),
)

// 多个 handle 在同一侧需竖向均分，否则会重叠
function topStyle(i: number, count: number): Record<string, string> {
  if (count <= 1) return {}
  const pct = ((i + 1) / (count + 1)) * 100
  return { top: `${pct}%` }
}

const paramSummary = computed(() =>
  Object.entries(data.value.params)
    .slice(0, 3)
    .map(([k, v]) => `${k}: ${String(v) || '∅'}`)
    .join('  ·  '),
)
</script>

<template>
  <div class="shadow-node" :style="{ borderColor: statusColor }">
    <div class="sn-head" :style="{ background: statusColor }">
      {{ data.label }}
      <span v-if="status" class="sn-status">{{ status }}</span>
    </div>
    <div class="sn-body">
      <div class="sn-cat">{{ data.category }}</div>
      <div v-if="paramSummary" class="sn-params">{{ paramSummary }}</div>
    </div>
    <Handle
      v-for="(h, i) in inputs"
      :id="h.id"
      :key="h.id"
      type="target"
      :position="Position.Left"
      :style="topStyle(i, inputs.length)"
    />
    <Handle
      v-for="(h, i) in outputs"
      :id="h.id"
      :key="h.id"
      type="source"
      :position="Position.Right"
      :style="topStyle(i, outputs.length)"
    />
  </div>
</template>

<style scoped>
.shadow-node {
  min-width: 160px;
  border: 2px solid #888;
  border-radius: 8px;
  background: #fff;
  font-size: 12px;
  box-shadow: 0 1px 4px rgba(0, 0, 0, 0.12);
  overflow: visible;
}
.sn-head {
  color: #fff;
  font-weight: 600;
  padding: 4px 10px;
  border-radius: 6px 6px 0 0;
}
.sn-body {
  padding: 6px 10px 8px;
}
.sn-cat {
  color: #888;
  font-size: 11px;
}
.sn-status {
  float: right;
  font-size: 10px;
  font-weight: 700;
  text-transform: uppercase;
  opacity: 0.85;
}
.sn-params {
  margin-top: 4px;
  color: #333;
  font-family: ui-monospace, Menlo, Consolas, monospace;
  word-break: break-all;
}
</style>
