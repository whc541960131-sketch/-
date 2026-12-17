// 前后端工作流图（Flow）格式定义（单一来源）。
// 后端 canvas_api.flow_to_workflow 以 data.node_type / data.params 为准，
// 节点 data 形如 { label, node_type, params }，顶层 type 取 node_type 值；
// 边为 { id, source, target, label, sourceHandle, targetHandle }。
// 前端 vue-flow 画布（CanvasFlow）在 graph-io.ts 中负责与此格式的互转。

export interface FlowNode {
  id: string
  type: string
  position: { x: number; y: number }
  data: {
    label: string
    node_type: string
    params: Record<string, any>
  }
}

export interface FlowEdge {
  id: string
  source: string
  target: string
  label?: string
  sourceHandle?: string | null
  targetHandle?: string | null
}

export interface Flow {
  nodes: FlowNode[]
  edges: FlowEdge[]
}
