// 本机验证脚本：用 node:test + tsx 跑（绕过 vite-node 在 z: 盘 realpath 限制）。
// 断言逻辑与 graph-io.test.ts / converters.test.ts 一致。
// 运行: npx tsx src/__tests__/graph-io.node-test.ts
import { test } from 'node:test'
import assert from 'node:assert/strict'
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

test('atomic 节点 kind 塞进 params.atomic_action', () => {
  const flow = serializeGraph([makeNode('n1', 'click')], [])
  assert.equal(flow.nodes[0].type, 'click')
  assert.equal((flow.nodes[0].data as any).node_type, 'atomic')
  assert.equal((flow.nodes[0].data as any).params.atomic_action, 'click')
})

test('边被序列为后端 FlowEdge 形状（handle 归一为 null）', () => {
  const flow = serializeGraph([], [makeEdge('e1', 'n1', 'n2')])
  assert.equal(flow.edges[0].source, 'n1')
  assert.equal(flow.edges[0].target, 'n2')
  assert.equal(flow.edges[0].sourceHandle, null)
})

test('serialize → deserialize 往返一致', () => {
  const flow = serializeGraph(
    [makeNode('n1', 'click'), makeNode('n2', 'type_text')],
    [makeEdge('e1', 'n1', 'n2')]
  )
  const back = deserializeGraph(flow)
  assert.equal(back.nodes.length, 2)
  assert.equal((back.nodes[0].data as unknown as ShadowNodeData).kind, 'click')
  assert.equal((back.nodes[1].data as unknown as ShadowNodeData).kind, 'type_text')
  assert.deepEqual(back.nodes[0].position, { x: 100, y: 50 })
  assert.equal(back.edges[0].id, 'e1')
})

test('反序列化用 spec 默认值补齐缺失参数', () => {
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
  assert.ok(Object.keys(d.params).length > 0)
})

test('未知 kind 不抛错，fallback 到 kind 字符串', () => {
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
  assert.doesNotThrow(() => deserializeGraph(flow))
  const back = deserializeGraph(flow)
  assert.equal((back.nodes[0].data as unknown as ShadowNodeData).kind, 'no_such_kind')
})

test('Flow 契约结构正确', () => {
  const flow = serializeGraph([makeNode('n1', 'click')], [makeEdge('e1', 'n1', 'n2')])
  assert.ok(Array.isArray(flow.nodes))
  assert.ok(Array.isArray(flow.edges))
  assert.equal(flow.nodes[0].id, 'n1')
})
