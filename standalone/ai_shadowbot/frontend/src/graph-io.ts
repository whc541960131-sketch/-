// F0-MIG.3/F0-MIG.4 — 图序列化：vue-flow 节点 ⇄ 后端 canvas_api.py 的 Flow
// 后端约定（见 canvas_api.flow_to_workflow）：节点 data 需含 { label, node_type, params }，
// 顶层 type 取 node_type 值；边为 { id, source, target, label, sourceHandle, targetHandle }。
// 前端 vue-flow 节点的 data 为 ShadowNodeData（含 kind/category/status），序列化时折算成后端格式，
// 反序列化时由 atomic_action / type 还原 kind。Flow 类型统一取自 converters（单一来源）。
import type { Node, Edge } from '@vue-flow/core'
import type { Flow } from './converters'
import { SPEC_BY_KIND, SHADOW_NODE_TYPE, type ShadowNodeData } from './nodes/registry'

export function serializeGraph(nodes: Node[], edges: Edge[]): Flow {
  return {
    nodes: nodes.map((n) => {
      const d = n.data as unknown as ShadowNodeData
      const spec = d.kind ? SPEC_BY_KIND[d.kind] : undefined
      const nodeType = spec?.node_type ?? 'atomic'
      const params: Record<string, any> = { ...(d.params as Record<string, any>) }
      // 与 converters.graphToFlow 对齐：atomic 节点把 kind 塞进 atomic_action，
      // 这样后端 flow_to_workflow 与 deserializeGraph 都能还原具体动作
      if (nodeType === 'atomic') params.atomic_action = d.kind
      return {
        id: n.id,
        type: d.kind, // 与 graphToFlow 一致：type=kind，供反序列化还原
        position: n.position,
        data: {
          label: d.label,
          node_type: nodeType,
          params,
        },
      }
    }),
    edges: edges.map((e) => ({
      id: e.id,
      source: e.source,
      target: e.target,
      label: typeof e.label === 'string' ? e.label : '',
      sourceHandle: e.sourceHandle ?? null,
      targetHandle: e.targetHandle ?? null,
    })),
  }
}

export function deserializeGraph(flow: Flow): { nodes: Node[]; edges: Edge[] } {
  const nodes: Node[] = (flow.nodes ?? []).map((n) => {
    const data = (n.data ?? {}) as Record<string, unknown>
    const params: Record<string, any> = { ...((data.params as Record<string, any>) ?? {}) }
    const kind = (data.kind as string) || (params.atomic_action as string) || (n.type ?? 'atomic')
    const spec = SPEC_BY_KIND[kind]
    // 用 spec 默认值补齐缺失参数
    if (spec) for (const w of spec.widgets) if (!(w.name in params)) params[w.name] = w.default
    return {
      id: n.id,
      type: SHADOW_NODE_TYPE,
      position: n.position ?? { x: 0, y: 0 },
      data: {
        kind,
        label: (data.label as string) || spec?.label || kind,
        category: (data.category as string) || spec?.category || '',
        params,
      },
    }
  })
  const edges: Edge[] = (flow.edges ?? []).map((e) => ({
    id: e.id,
    source: e.source,
    target: e.target,
    label: e.label ?? '',
    sourceHandle: e.sourceHandle ?? undefined,
    targetHandle: e.targetHandle ?? undefined,
  }))
  return { nodes, edges }
}

export function downloadGraph(nodes: Node[], edges: Edge[]): void {
  const flow = serializeGraph(nodes, edges)
  const blob = new Blob([JSON.stringify(flow, null, 2)], { type: 'application/json' })
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = 'workflow.json'
  a.click()
  URL.revokeObjectURL(url)
}

export function readGraphFile(file: File): Promise<{ nodes: Node[]; edges: Edge[] }> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader()
    reader.onload = () => {
      try {
        const flow = JSON.parse(String(reader.result)) as Flow
        resolve(deserializeGraph(flow))
      } catch (err) {
        reject(err)
      }
    }
    reader.onerror = () => reject(reader.error)
    reader.readAsText(file)
  })
}
