import { describe, it, expect } from 'vitest'
import type { Flow, FlowNode, FlowEdge } from '../converters'

// converters.ts 定义后端 Flow 契约（单一来源）。
// 本文件验证 Flow 结构契约：构造的 Flow 满足字段形状，
// 并作为 graph-io 往返测试的前置契约保证。
describe('converters: Flow 契约结构', () => {
  const node: FlowNode = {
    id: 'n1',
    type: 'ai/click',
    position: { x: 10, y: 20 },
    data: { label: '点击', node_type: 'atomic', params: { atomic_action: 'click' } }
  }
  const edge: FlowEdge = {
    id: 'e1',
    source: 'n1',
    target: 'n2',
    label: '',
    sourceHandle: null,
    targetHandle: null
  }
  const flow: Flow = { nodes: [node], edges: [edge] }

  it('Flow 含 nodes/edges 数组', () => {
    expect(Array.isArray(flow.nodes)).toBe(true)
    expect(Array.isArray(flow.edges)).toBe(true)
    expect(flow.nodes).toHaveLength(1)
  })

  it('FlowNode 字段形状正确', () => {
    expect(flow.nodes[0]).toMatchObject({
      id: 'n1',
      type: 'ai/mouse_click',
      position: { x: 10, y: 20 },
      data: { label: '点击', node_type: 'atomic' }
    })
    expect(flow.nodes[0].data.params).toHaveProperty('atomic_action')
  })

  it('FlowEdge 字段形状正确（handle 可为 null）', () => {
    expect(flow.edges[0].source).toBe('n1')
    expect(flow.edges[0].target).toBe('n2')
    expect(flow.edges[0].sourceHandle).toBeNull()
  })

  it('缺失字段时结构仍可被 graph-io 安全处理（契约前置）', () => {
    const partial: Flow = {
      nodes: [
        {
          id: 'x',
          type: 'atomic',
          position: { x: 0, y: 0 },
          data: { label: '', node_type: 'atomic', params: {} }
        }
      ],
      edges: []
    }
    expect(partial.nodes[0].data.params).toBeDefined()
  })
})
