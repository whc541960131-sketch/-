// F0-MIG.2 — vue-flow 节点规格注册表
// 在现有 specs.ts（vue-flow 规格，单一数据源）之上派生 vue-flow 所需的
// 节点类型、handle 描述与调色板。F0-MIG.4 统一迁移时只改这一层与 specs.ts。
import { NODE_SPECS, SPEC_BY_KIND, type NodeSpec } from './specs'
import { categoryColor } from '../theme-store'

// 所有节点共用一个 vue-flow 自定义节点类型，由 data.kind 区分具体行为
export const SHADOW_NODE_TYPE = 'shadow'

export interface PortDef {
  id: string
  label: string
}

export interface ShadowNodeData {
  kind: string
  label: string
  category: string
  params: Record<string, unknown>
  status?: string
}

// 由 spec 推导输入 handle（target，左侧）
export function inputPorts(spec: NodeSpec): PortDef[] {
  return spec.inputs.map((label, i) => ({ id: `in-${i}`, label: label || `in${i}` }))
}

// 由 spec 推导输出 handle（source，右侧）
export function outputPorts(spec: NodeSpec): PortDef[] {
  return spec.outputs.map((label, i) => ({ id: `out-${i}`, label: label || `out${i}` }))
}

// 由 spec 的 widget 默认值构造初始参数表
export function defaultParams(spec: NodeSpec): Record<string, unknown> {
  const p: Record<string, unknown> = {}
  for (const w of spec.widgets) p[w.name] = w.default
  return p
}

export interface PaletteGroup {
  category: string
  color: string
  items: NodeSpec[]
}

// 按分类聚合，供画布左侧调色板渲染
export function buildPalette(): PaletteGroup[] {
  const groups = new Map<string, NodeSpec[]>()
  for (const s of NODE_SPECS) {
    if (!groups.has(s.category)) groups.set(s.category, [])
    groups.get(s.category)!.push(s)
  }
  return [...groups.entries()].map(([category, items]) => ({
    category,
    color: categoryColor(category),
    items,
  }))
}

// 给定 kind 生成一个带默认参数的节点 data（新增节点时调用）
export function makeNodeData(kind: string): ShadowNodeData {
  const spec = SPEC_BY_KIND[kind]
  if (!spec) throw new Error(`unknown node kind: ${kind}`)
  return {
    kind,
    label: spec.label,
    category: spec.category,
    params: defaultParams(spec),
  }
}

export { NODE_SPECS, SPEC_BY_KIND }
