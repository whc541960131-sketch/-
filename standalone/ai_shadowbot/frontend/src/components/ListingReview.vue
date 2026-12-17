<template>
  <section class="review">
    <header><div><h3>上架审核</h3><p>{{ product.listing?.sku }} · {{ product.listing?.account }} · {{ product.listing?.condition }}</p></div><button @click="$emit('close')">返回相册</button></header>
    <div class="review-fields">
      <label>批次号<input v-model.number="draft.batch" type="number" min="1" step="1"></label>
      <label v-for="[key, label] in attributes" :key="key">{{ label }}<input v-model="draft[key]" maxlength="18"></label>
      <label class="wide">英文标题<textarea v-model="draft.title" rows="2" placeholder="品牌、系列、五金、包型、颜色、材质、AUTH"></textarea><small>{{ draft.title.length }} / 79 · 前 50 字符：{{ draft.title.slice(0, 50) }}</small></label>
      <button class="wide" @click="generateTitle">用已填属性生成标题</button>
      <label>人民币／美元汇率<input v-model.number="draft.exchange_rate" type="number" min="0" step="0.01"></label>
      <label>销售税率 %<input v-model.number="draft.tax_rate" type="number" min="0" step="0.01"></label>
      <label>平台费率 %<input v-model.number="draft.platform_fee" type="number" min="0" step="0.01"></label>
      <label v-if="!draft.batch || Number(draft.batch) >= 13">手动目标利润率 %<input v-model.number="draft.margin" type="number" min="0" max="99" step="0.01"></label>
      <label>美元售价<input v-model.number="draft.price_usd" type="number" min="1" step="1"></label>
      <label>上架状态<select v-model="draft.status"><option v-for="status in statuses" :key="status">{{ status }}</option></select></label>
      <label class="check"><input v-model="draft.defect" type="checkbox"> 商品有瑕疵</label>
    </div>
    <div v-if="report" class="costing">
      <span>总成本 ¥{{ report.pricing.cost ?? '—' }}（含物流 500、护理鉴定 200）</span>
      <span>规则 {{ report.pricing.rule || '未指定' }}</span>
      <span>建议售价 ${{ report.pricing.target ?? '—' }}</span>
      <span :class="{ warning: report.pricing.low_margin }">利润率 {{ report.pricing.actual == null ? '—' : report.pricing.actual + '%' }}</span>
      <button v-if="report.pricing.target" @click="draft.price_usd = report.pricing.target">采用建议价</button>
    </div>
    <details open>
      <summary>精选图片 · {{ draft.photo_order.length }} / 20</summary>
      <div class="picture-actions">
        <button @click="chooseAll">全选</button>
        <button @click="invertPhotos">反选</button>
        <button @click="excludeSensitiveNames">剔除文件名标明的发票／内码</button>
      </div>
      <div class="photo-review">
        <figure v-for="photo in sortedPhotos" :key="photo.label" :class="{ excluded: !draft.photo_order.includes(photo.label) }"
          draggable="true" @dragstart="dragged = photo.label" @dragover.prevent @drop.prevent="movePhoto(photo.label)">
          <img :src="photo.url" :alt="photo.label" loading="lazy">
          <label><input type="checkbox" :checked="draft.photo_order.includes(photo.label)" @change="toggle(photo.label)">{{ draft.photo_order[0] === photo.label ? '主图' : draft.photo_order.includes(photo.label) ? '#' + (draft.photo_order.indexOf(photo.label) + 1) : '不导出' }}</label>
          <button v-if="draft.photo_order.includes(photo.label) && draft.photo_order[0] !== photo.label" @click="makeCover(photo.label)">设为主图</button>
        </figure>
      </div>
      <label class="check"><input v-model="draft.photos_verified" type="checkbox"> 已核对首图、重复图，且发票／内码图均已排除</label>
    </details>
    <section class="preflight" aria-label="导出预检">
      <h4>导出预检</h4>
      <p v-if="!report">正在检查…</p>
      <template v-else>
        <p v-if="!report.errors.length">预检通过</p>
        <ul v-else class="error"><li v-for="error in report.errors" :key="error">{{ error }}</li></ul>
        <ul v-if="report.warnings.length" class="warning"><li v-for="warning in report.warnings" :key="warning">{{ warning }}</li></ul>
      </template>
    </section>
    <p v-if="message" role="status">{{ message }}</p>
    <footer><button :disabled="busy" @click="submit('save')">保存审核</button><button :disabled="busy || !report || !!report.errors.length" @click="submit('export')">下载本地审核稿与图片</button></footer>
  </section>
</template>

<script setup lang="ts">
import { computed, onUnmounted, reactive, ref, watch } from 'vue'

type Fields = Record<string, string | number | boolean | string[]>
interface Report {
  errors: string[]
  warnings: string[]
  pricing: { cost: string | null; rule: string; target: number | null; actual: number | null; low_margin: boolean }
}
const props = defineProps<{ brand: string; product: { id: string; images: Array<{ label: string; url: string }>; listing?: Fields } }>()
const emit = defineEmits<{ close: []; saved: [] }>()
const attributes = [['series','系列'],['style','包型'],['color','颜色'],['material','材质'],['hardware','五金']]
const statuses = ['草稿', '待导出', '已导出', '在线', '已下架', '被回收', 'AG 验证待处理']
const photos = props.product.images.filter(photo => /^(03-图文|04-细节图)\//.test(photo.label))
const initial = props.product.listing || {}
const draft = reactive({ title: '', status: '草稿', ...initial,
  photo_order: Array.isArray(initial.photo_order) ? [...initial.photo_order] : photos.filter(photo => photo.label.startsWith('03-图文/')).slice(0,20).map(photo => photo.label),
  photos_verified: initial.photos_verified === true,
} as Fields & { title: string; photo_order: string[]; photos_verified: boolean })
let revision = Number(initial.revision ?? 0)
const report = ref<Report | null>(null)
const message = ref('')
const busy = ref(false)
const dragged = ref('')
let timer: ReturnType<typeof setTimeout>
let generation = 0
const url = '/api/workbench/listing/' + encodeURIComponent(props.brand) + '/' + encodeURIComponent(props.product.id)
const sortedPhotos = computed(() => {
  const rank = new Map(draft.photo_order.map((name, index) => [name, index]))
  return [...photos].sort((a,b) => (rank.get(a.label) ?? 1000) - (rank.get(b.label) ?? 1000))
})
function chooseAll() {
  draft.photos_verified = false
  draft.photo_order = sortedPhotos.value.map(photo => photo.label)
}
function invertPhotos() {
  draft.photos_verified = false
  draft.photo_order = photos.filter(photo => !draft.photo_order.includes(photo.label)).map(photo => photo.label)
}
function excludeSensitiveNames() {
  draft.photos_verified = false
  draft.photo_order = draft.photo_order.filter(name => !/发票|内码|invoice|serial.?code/i.test(name))
}
function toggle(name: string) {
  draft.photos_verified = false
  draft.photo_order = draft.photo_order.includes(name) ? draft.photo_order.filter(value => value !== name) : [...draft.photo_order,name]
}
function makeCover(name: string) {
  draft.photos_verified = false
  draft.photo_order = [name,...draft.photo_order.filter(value => value !== name)]
}
function movePhoto(target: string) {
  const source = dragged.value
  if (!source || source === target || !draft.photo_order.includes(source) || !draft.photo_order.includes(target)) return
  const order = [...draft.photo_order]
  const position = order.indexOf(target)
  order.splice(order.indexOf(source),1)
  order.splice(position,0,source)
  draft.photo_order = order
  draft.photos_verified = false
}
function generateTitle() {
  draft.title = [props.brand === '爱马仕' ? 'Hermes' : props.brand,
    draft.series, draft.hardware, draft.style, draft.color, draft.material,'AUTH'].filter(Boolean).join(' ')
}
async function submit(mode: 'review' | 'save' | 'export') {
  const id = ++generation
  if (mode !== 'review') { busy.value = true; message.value = ''; clearTimeout(timer) }
  try {
    const response = await fetch(url,{method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({mode,fields:draft,revision})})
    if (!response.ok) {
      const value = await response.json().catch(() => ({}))
      throw new Error(Array.isArray(value.detail) ? value.detail.join('；') : value.detail || '审核服务暂不可用')
    }
    if (mode === 'export') {
      const href = URL.createObjectURL(await response.blob())
      const link = document.createElement('a')
      link.href = href; link.download = String(draft.sku || 'listing') + '-review.zip'; link.click()
      setTimeout(() => URL.revokeObjectURL(href), 1000)
      revision++; draft.status = '已导出'
      message.value = '已下载审核稿和图片'
      emit('saved')
      return
    }
    const result = await response.json()
    if (mode === 'review' && id !== generation) return
    report.value = result.report
    if (mode === 'save') {
      revision = result.listing.revision
      message.value = '已保存'
      emit('saved')
    } else if (message.value === '审核服务暂不可用') {
      message.value = ''
    }
  } catch (error) {
    if (mode !== 'review' || id === generation) message.value = error instanceof Error ? error.message : '审核服务暂不可用'
  } finally {
    if (mode !== 'review') busy.value = false
  }
}
watch(draft, () => {
  generation++
  report.value = null
  clearTimeout(timer)
  timer = setTimeout(() => void submit('review'), 280)
}, { immediate:true })
onUnmounted(() => clearTimeout(timer))
</script>

<style scoped>
.review { display:grid; gap:12px; width:min(790px,78vw); color:#e5e7eb }
.review header,.review footer,.costing { display:flex; align-items:center; justify-content:space-between; flex-wrap:wrap; gap:8px }
h3,h4,p { margin:0 }
.review header p, small { color:#b6c1d5; font-size:12px }
.review-fields { display:grid; grid-template-columns:repeat(auto-fit,minmax(128px,1fr)); gap:8px }
label { display:grid; gap:4px; font-size:12px }
input,select,textarea,button { font:inherit; color:#e5e7eb; background:#101827; border:1px solid #60a5fa55; border-radius:10px; padding:6px }
.wide { grid-column:1/-1 }
.check { display:flex; align-items:center; gap:5px }
.costing,.preflight { background:#17243a; border:1px solid #60a5fa35; padding:10px; border-radius:10px; font-size:12px }
.picture-actions { display:flex; flex-wrap:wrap; gap:6px; margin-top:8px }
.photo-review { display:grid; grid-template-columns:repeat(auto-fill,minmax(90px,1fr)); gap:8px; padding:8px 0 }
figure { margin:0; border:1px solid #60a5fa55; border-radius:8px; overflow:hidden; background:#17243a }
figure.excluded { opacity:.55 }
figure img { width:100%; aspect-ratio:1; object-fit:cover; display:block }
figure button { font-size:11px; padding:2px 4px; margin:3px }
.warning { color:#fbbf24 }
.error { color:#fca5a5 }
:focus-visible { outline:2px solid #38bdf8; outline-offset:2px }
</style>
