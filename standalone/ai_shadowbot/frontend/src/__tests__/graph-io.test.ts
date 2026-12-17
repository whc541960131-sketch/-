import { describe, it, expect } from 'vitest'
import type { Node, Edge } from '@vue-flow/core'
import { serializeGraph, deserializeGraph } from '../graph-io'
import { makeNodeData, SHADOW_NODE_TYPE, type ShadowNodeData } from '../nodes/registry'

function makeNode(id: string, kind: string): Node {
  return {
    id,
    type: SHADOW_NODE_TYPE,
    position: { x: 100, y: 50 },
    data: makeNodeData(kind) as unknown as Record<string, unknown>
  }
}

function makeEdge(id: string, source: string, target: string): Edge {
  return { id, source, target, label: '', sourceHandle: undefined, targetHandle: undefined }
}

describe('graph-io: serializeGraph', () => {
  it('atomic 节点把 kind 塞进 params.atomic_action，type=kind', () => {
    const nodes = [makeNode('n1', 'click')]
    const flow = serializeGraph(nodes, [])
    expect(flow.nodes[0].type).toBe('click')
    expect(flow.nodes[0].data.node_type).toBe('atomic')
    expect((flow.nodes[0].data.params as any).atomic_action).toBe('click')
  })

  it('边被序列为后端 FlowEdge 形状（handle 归一为 null）', () => {
    const edges = [makeEdge('e1', 'n1', 'n2')]
    const flow = serializeGraph([], edges)
    expect(flow.edges[0]).toMatchObject({ id: 'e1', source: 'n1', target: 'n2' })
    expect(flow.edges[0].sourceHandle).toBeNull()
  })
})

describe('graph-io: 往返一致性', () => {
  it('serialize → deserialize 后 kind/label/position 保留', () => {
    const nodes = [makeNode('n1', 'click'), makeNode('n2', 'type_text')]
    const edges = [makeEdge('e1', 'n1', 'n2')]
    const flow = serializeGraph(nodes, edges)
    const back = deserializeGraph(flow)
    expect(back.nodes).toHaveLength(2)
    expect((back.nodes[0].data as unknown as ShadowNodeData).kind).toBe('click')
    expect((back.nodes[1].data as unknown as ShadowNodeData).kind).toBe('type_text')
    expect(back.nodes[0].position).toEqual({ x: 100, y: 50 })
    expect(back.edges[0].id).toBe('e1')
  })

  it('反序列化用 spec 默认值补齐缺失参数', () => {
    // 构造一个 params 缺字段的 flow，模拟旧数据
    const flow = {
      nodes: [
        {
          id: 'n1',
          type: 'mouse_click',
          position: { x: 0, y: 0 },
          data: { label: '点击', node_type: 'atomic', params: { atomic_action: 'mouse_click' } }
        }
      ],
      edges: []
    }
    const back = deserializeGraph(flow)
    const d = back.nodes[0].data as unknown as ShadowNodeData
    // makeNodeData('mouse_click') 的默认参数应被补齐
    expect(d.params).toBeDefined()
    expect(Object.keys(d.params).length).toBeGreaterThan(0)
  })
})

describe('graph-io: 未知 kind 处理', () => {
  it('deserializeGraph 对未知 kind 不抛错，fallback 到 kind 字符串', () => {
    const flow = {
      nodes: [
        {
          id: 'x',
          type: 'no_such_kind',
          position: { x: 0, y: 0 },
          data: { label: '?', node_type: 'atomic', params: {} }
        }
      ],
      edges: []
    }
    expect(() => deserializeGraph(flow)).not.toThrow()
    const back = deserializeGraph(flow)
    expect((back.nodes[0].data as unknown as ShadowNodeData).kind).toBe('no_such_kind')
  })
})
