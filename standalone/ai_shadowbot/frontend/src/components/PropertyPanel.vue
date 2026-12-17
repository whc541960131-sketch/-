<script setup lang="ts">
// F0-MIG.3 — 属性面板：按节点 spec 的 widgets 自动生成参数表单
// 选中节点后由 CanvasFlow 传入其 data（ShadowNodeData）；改动通过 update 事件写回 data.params。
import { computed } from 'vue'
import { SPEC_BY_KIND, type ShadowNodeData } from '../nodes/registry'
import type { WidgetSpec } from '../nodes/specs'

const props = defineProps<{ data: ShadowNodeData | null }>()
const emit = defineEmits<{ (e: 'update', name: string, value: unknown): void }>()

const spec = computed<WidgetSpec[]>(() => {
  if (!props.data) return []
  const s = props.data.kind ? SPEC_BY_KIND[props.data.kind] : undefined
  return s ? s.widgets : []
})

const params = computed<Record<string, unknown>>(() => props.data?.params ?? {})

function onInput(name: string, w: WidgetSpec, e: Event): void {
  const t = e.target as HTMLInputElement
  if (w.type === 'number') emit('update', name, Number(t.value))
  else if (w.type === 'toggle') emit('update', name, t.checked)
  else emit('update', name, t.value)
}
</script>

<template>
  <div class="pp">
    <template v-if="data">
      <div class="pp-head">
        <span class="pp-kind">{{ data.label }}</span>
        <span class="pp-cat">{{ data.kind }}</span>
      </div>
      <div v-if="spec.length === 0" class="pp-empty">该节点无参数</div>
      <div v-for="w in spec" :key="w.name" class="pp-row">
        <label :for="`pp-${w.name}`">{{ w.name }}</label>
        <input
          v-if="w.type === 'number'"
          :id="`pp-${w.name}`"
          type="number"
          :value="(params[w.name] as number) ?? 0"
          @input="onInput(w.name, w, $event)"
        />
        <input
          v-else-if="w.type === 'text'"
          :id="`pp-${w.name}`"
          type="text"
          :value="(params[w.name] as string) ?? ''"
          @input="onInput(w.name, w, $event)"
        />
        <input
          v-else-if="w.type === 'toggle'"
          :id="`pp-${w.name}`"
          type="checkbox"
          :checked="!!params[w.name]"
          @change="onInput(w.name, w, $event)"
        />
        <select
          v-else-if="w.type === 'combo'"
          :id="`pp-${w.name}`"
          :value="(params[w.name] as string) ?? ''"
          @change="onInput(w.name, w, $event)"
        >
          <option v-for="o in w.options" :key="o" :value="o">{{ o }}</option>
        </select>
      </div>
    </template>
    <div v-else class="pp-empty">在画布中选择一个节点以编辑参数</div>
  </div>
</template>

<style scoped>
.pp {
  padding: 10px;
  font-size: 12px;
  height: 100%;
  overflow-y: auto;
}
.pp-head {
  display: flex;
  justify-content: space-between;
  align-items: baseline;
  border-bottom: 1px solid #eee;
  padding-bottom: 6px;
  margin-bottom: 8px;
}
.pp-kind {
  font-weight: 600;
  color: #333;
}
.pp-cat {
  font-family: ui-monospace, Menlo, Consolas, monospace;
  color: #999;
  font-size: 11px;
}
.pp-row {
  margin-bottom: 8px;
}
.pp-row label {
  display: block;
  color: #666;
  margin-bottom: 2px;
}
.pp-row input,
.pp-row select {
  width: 100%;
  box-sizing: border-box;
  padding: 4px 6px;
  border: 1px solid #ccc;
  border-radius: 4px;
}
.pp-empty {
  color: #999;
  font-size: 12px;
  padding: 8px 0;
}
</style>
