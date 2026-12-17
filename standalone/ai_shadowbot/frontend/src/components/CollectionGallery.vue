<template>
  <section class="brand-section">
    <header class="brand-heading">
      <h2 class="brand-title">{{ props.brand }} <small>{{ products.length }} 件</small></h2>
      <slot />
    </header>
    <div class="gallery-disclosure">
      <button class="brand-toggle" :aria-expanded="expanded" @click="expanded = !expanded">
        <span class="brand-chevron" aria-hidden="true">{{ expanded ? '▾' : '▸' }}</span>
        {{ expanded ? '收起商品' : '展开商品' }}
      </button>
    </div>
    <div v-show="expanded" class="gallery">
    <div class="filters" aria-label="商品筛选">
      <input v-model.trim="query" placeholder="搜索商品、卖家或 SKU" aria-label="搜索商品">
      <input v-model.trim="modelQuery" class="model-filter" type="search"
        placeholder="包包型号，如 M57201" aria-label="搜索包包型号">
      <label class="date-filter">采集日期 <input v-model="collectedDate" type="date" aria-label="采集日期"></label>
      <button v-if="collectedDate" @click="collectedDate = ''">清除日期</button>
      <input v-model="minPrice" type="number" min="0" placeholder="最低采购价" aria-label="最低采购价">
      <input v-model="maxPrice" type="number" min="0" placeholder="最高采购价" aria-label="最高采购价">
      <select v-model="condition" aria-label="商品成色">
        <option value="">全部成色</option>
        <option v-for="value in conditions" :key="value" :value="value">{{ value }}</option>
      </select>
      <label v-if="props.originIds" class="photo-filter"><input v-model="originOnly" type="checkbox"> 仅看带产地标</label>
      <label class="photo-filter"><input v-model="underFour" type="checkbox"> 少于 4 张实拍图</label>
      <button @click="compact = !compact">{{ compact ? '舒适布局' : '紧凑布局' }}</button>
      <button v-if="!props.readOnly" @click="openTrash">回收站</button>
    </div>
    <dialog ref="trashDialog" aria-label="回收站">
      <div class="preview-header"><h3>{{ props.brand }} 回收站</h3><button @click="trashDialog?.close()">关闭</button></div>
      <p v-if="trashMessage" role="status">{{ trashMessage }}</p>
      <ul v-if="trashItems.length"><li v-for="item in trashItems" :key="item">{{ item }} <button @click="restore(item)">恢复</button></li></ul>
      <p v-else-if="!trashMessage">回收站为空</p>
    </dialog>
    <div v-if="!props.readOnly && (products.length || deleteMessage)" class="bulk">
      <button v-if="!selecting && products.length" @click="selecting = true">批量选择</button>
      <template v-else-if="selecting">
        <button :disabled="deleting" @click="toggleAll">{{ allFilteredSelected ? '取消全选' : '全选筛选结果' }}</button>
        <button :disabled="deleting || !untransmittedIds.length" @click="chosen = [...untransmittedIds]">全选未传输（{{ untransmittedIds.length }}）</button>
        <button :disabled="deleting || transmitting || !selectedForTransfer.length" @click="transmit(selectedForTransfer)">
          批量传输（{{ selectedForTransfer.length }}）
        </button>
        <button :disabled="deleting || !listingEnabled || !chosen.length" @click="markDefects()">标记瑕疵</button>
        <button class="danger" :disabled="deleting || transmitting || !listingEnabled || !chosen.length" @click="deleteSelected">移到回收站（{{ chosen.length }}）</button>
        <button :disabled="deleting" @click="cancelSelection">取消</button>
      </template>
      <span v-if="deleteMessage" role="status">{{ deleteMessage }}</span>
    </div>
    <Teleport v-if="transferTotal" to="#console-transfers">
      <section class="transfer-progress" :class="{ 'transfer-running': transmitting && !pauseRequested }" :aria-label="props.brand + ' LuxList 传输进度'">
        <div class="transfer-summary" role="status">
          <strong>{{ props.brand }} · LuxList {{ transferStatus }} {{ transferProcessed }} / {{ transferTotal }} 件</strong>
          <span>已入库 {{ transferSent }} 件<span v-if="transmitFailures.length"> · 失败 {{ transmitFailures.length }} 件</span></span>
        </div>
        <div class="transfer-meter">
          <progress :value="transferProcessed" :max="transferTotal" aria-label="已处理商品数量"></progress>
          <button v-if="transmitting" @click="toggleTransferPause">{{ pauseRequested ? '继续传输' : '暂停传输' }}</button>
          <button v-else-if="transmitFailures.length" @click="transmit(transmitFailures.map(failure => failure.product))">重试失败项</button>
        </div>
        <p v-if="currentTransfer" class="current-transfer" :title="currentTransfer">当前商品 · {{ currentTransfer }}</p>
        <details>
          <summary>传输日志</summary>
          <ol class="transfer-events">
            <li v-for="event in transferEvents" :key="event.id" :class="{ 'transfer-error': event.failed }">
              <time>{{ event.time }}</time><span>{{ event.message }}</span>
            </li>
          </ol>
        </details>
        <details v-if="!transmitting && transmitFailures.length">
          <summary>全部失败项（{{ transmitFailures.length }}）</summary>
          <ul class="transfer-events">
            <li v-for="failure in transmitFailures" :key="failure.product.id">{{ failure.product.title }} · {{ failure.message }}</li>
          </ul>
        </details>
      </section>
    </Teleport>
    <p v-if="error" role="status">{{ error }}</p>
    <p v-else-if="!products.length" role="status">{{ loading ? '正在读取商品…' : '还没有完成的商品采集。' }}</p>
    <p v-else-if="!filtered.length">没有符合筛选条件的商品。</p>
    <div v-if="filtered.length" class="product-scroll" tabindex="0" :aria-label="props.brand + '商品列表'">
    <div class="grid" :class="{ compact }">
      <article v-for="product in visibleProducts" :key="product.id" :class="{ checked: chosen.includes(product.id) }">
        <label v-if="selecting" class="choice"><input v-model="chosen" type="checkbox" :value="product.id" :disabled="deleting"> 选择</label>
        <button class="cover" :aria-label="'预览 ' + product.title" @click="preview(product)">
          <svg class="cover-placeholder" viewBox="0 0 64 64" fill="none" stroke="currentColor" stroke-width="3.5" aria-hidden="true">
            <path d="M11 22h42l-4 33a4 4 0 0 1-4 4H19a4 4 0 0 1-4-4l-4-33Z M22 22v-5a10 10 0 0 1 20 0v5 M23 34h18 M23 45h18"/>
          </svg>
          <img v-if="product.cover" :key="product.cover" :src="product.cover" alt="" loading="lazy" @error="hideBrokenCover">
          <span class="image-count">{{ product.images.length }}P</span>
        </button>
        <div class="card-body">
          <div class="meta"><span :title="product.store">{{ product.store || '店铺未记录' }}</span><strong>{{ displayPrice(product.price) }}</strong></div>
          <h3 :title="product.title">{{ product.title }}</h3>
          <div v-if="product.transmitted || product.listing || realPhotoCount(product) < 4" class="card-status">
            <span v-if="product.transmitted" class="badge success">已传输</span>
            <span v-if="product.listing?.status" class="badge" :class="{ success: product.listing.status === '已导出' || product.listing.status === '在线' }">{{ product.listing.status }}</span>
            <span v-if="realPhotoCount(product) < 4" class="badge danger-badge">图片不足</span>
            <span v-if="product.listing?.defect" class="badge danger-badge">有瑕疵</span>
          </div>
          <div class="card-actions">
            <button class="photos" @click="preview(product)">查看图片（{{ product.images.length }}）</button>
            <button v-if="product.listing" :disabled="deleting || !!product.listing.defect" @click="markDefects([product.id])">{{ product.listing.defect ? '已标记瑕疵' : '标记瑕疵' }}</button>
            <button v-if="!props.readOnly && !product.transmitted" :disabled="transmitting" @click="transmit([product])">传输到 LuxList</button>
            <button v-if="product.listing" class="review-button" @click="preview(product, true)">编辑／审核</button>
          </div>
        </div>
      </article>
    </div>
    <button v-if="visibleProducts.length < filtered.length" class="more" @click="pageSize += 48">加载更多（{{ filtered.length - visibleProducts.length }}）</button>
    </div>
    <dialog ref="dialog" @close="selected = null">
      <ListingReview v-if="selected?.listing && reviewing" :key="selected.id" :brand="props.brand" :product="selected"
        @close="reviewing = false" @saved="refresh(true)" />
      <template v-else>
      <div class="preview-header">
        <h3>{{ selected?.title }}</h3>
        <div class="preview-actions">
          <button v-if="selected?.listing" @click="reviewing = true">上架审核</button>
          <button v-if="selected?.listing" class="danger" :disabled="deleting" @click="deleteProducts([selected.id])">移到回收站</button>
          <button :disabled="deleting" @click="dialog?.close()">关闭</button>
        </div>
      </div>
      <p v-if="photoMessage && selected" role="status">{{ photoMessage }}</p>
      <p v-if="deleteMessage && selected" role="status">{{ deleteMessage }}</p>
      <template v-if="selected && index === null">
        <div class="preview-actions">
          <button v-if="!selectingPhotos" @click="selectingPhotos = true">批量删除照片</button>
          <template v-else>
            <button :disabled="removingPhoto" @click="chosenPhotos = chosenPhotos.length === selected.images.length ? [] : selected.images.map(photo => photo.url)">{{ chosenPhotos.length === selected.images.length ? '取消全选' : '全选照片' }}</button>
            <button class="danger" :disabled="removingPhoto || !chosenPhotos.length" @click="removePhotos(selected.images.filter(photo => chosenPhotos.includes(photo.url)))">删除选中（{{ chosenPhotos.length }}）</button>
            <button :disabled="removingPhoto" @click="selectingPhotos = false; chosenPhotos = []">取消</button>
          </template>
        </div>
        <div class="thumbnails" aria-label="商品图片">
          <div v-for="(photo, number) in selected.images" :key="photo.url" class="photo-tile">
            <label v-if="selectingPhotos"><input v-model="chosenPhotos" type="checkbox" :value="photo.url" :disabled="removingPhoto"> 选择</label>
            <button :aria-label="'查看 ' + photo.label" @click="index = number">
              <img :src="photo.url" alt="" loading="lazy">
              <span :title="photo.label">{{ photo.label }}</span>
            </button>
            <button class="photo-remove" :disabled="removingPhoto" @click="removePhotos([photo])">删除此图</button>
          </div>
        </div>
      </template>
      <template v-else-if="selected && index !== null">
        <button class="back" @click="index = null">← 返回缩略图</button>
        <img class="preview" :src="selected.images[index]?.url || selected.cover"
          :alt="selected.images[index]?.label || '商品信息截图'">
        <div class="pager">
          <button :disabled="index === 0" @click="index--">上一张</button>
          <span>{{ index + 1 }} / {{ selected.images.length }}</span>
          <button class="danger" :disabled="removingPhoto" @click="removePhotos([selected.images[index]])">删除此图</button>
          <button :disabled="index + 1 >= selected.images.length" @click="index++">下一张</button>
        </div>
      </template>
      </template>
    </dialog>
    </div>
  </section>
</template>

<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import ListingReview from './ListingReview.vue'

interface Product {
  id: string
  title: string
  store: string
  transmitted?: boolean
  price?: string
  cover: string
  listing?: Record<string, string | number | boolean | string[]>
  costing?: { cost: string | null; rule: string; target: number | null; low_margin: boolean }
  images: Array<{ url: string; label: string }>
}

const props = defineProps<{ brand: string; enabled: boolean; expandedByDefault?: boolean; live: boolean; readOnly?: boolean; originIds?: string[] }>()
const emit = defineEmits<{ count: [value: number]; 'product-ids': [value: string[]] }>()
const expanded = ref(!!props.expandedByDefault)
const products = ref<Product[]>([])
const selected = ref<Product | null>(null)
const removingPhoto = ref(false)
const selectingPhotos = ref(false)
const chosenPhotos = ref<string[]>([])
const photoMessage = ref('')
const dialog = ref<HTMLDialogElement | null>(null)
const index = ref<number | null>(null)
const transmitFailures = ref<{ product: Product; message: string }[]>([])
const transmitting = ref(false)
const transferTotal = ref(0)
const transferProcessed = ref(0)
const transferSent = ref(0)
const currentTransfer = ref('')
const transferEvents = ref<{ id: number; time: string; message: string; failed: boolean }[]>([])
let transferEventId = 0

function logTransfer(message: string, failed = false) {
  const time = new Date().toLocaleTimeString('zh-CN', { hour12: false })
  transferEvents.value = [{ id: ++transferEventId, time, message, failed }, ...transferEvents.value.slice(0, 59)]
}
const pauseRequested = ref(false)
const waitingForResume = ref(false)
let resumeTransfer: (() => void) | undefined
let galleryUnmounted = false
const transferStatus = computed(() => {
  if (!transmitting.value) return '传输结束'
  if (waitingForResume.value) return '已暂停'
  return pauseRequested.value ? '当前商品处理完成后暂停' : '正在传输'
})
const loading = ref(true)
const error = ref('')
const selecting = ref(false)
const chosen = ref<string[]>([])
const deleting = ref(false)
const deleteMessage = ref('')
const reviewing = ref(false)
const trashDialog = ref<HTMLDialogElement | null>(null)
const trashItems = ref<string[]>([])
const trashMessage = ref('')
const query = ref('')
const modelQuery = ref('')
const collectedDate = ref('')
const minPrice = ref('')
const maxPrice = ref('')
const condition = ref('')
const underFour = ref(false)
const originOnly = ref(false)
const originSet = computed(() => new Set(props.originIds))
const compact = ref(localStorage.getItem('collection.compact') === 'true')
const pageSize = ref(48)
const listingEnabled = computed(() => products.value.some(product => !!product.listing))
function realPhotoCount(product: Product) {
  return product.images.filter(image => /^(03-图文|04-细节图)\//.test(image.label)).length
}

function displayPrice(price?: string) {
  if (!price) return '价格未记录'
  const value = price.trim().replace(/^[¥￥]\s*|,/g, '')
  return /^\d+(?:\.\d+)?$/.test(value)
    ? '¥' + Number(value).toLocaleString('zh-CN', { maximumFractionDigits: 2 })
    : price
}

function hideBrokenCover(event: Event) {
  (event.currentTarget as HTMLImageElement).hidden = true
}

function productCondition(title: string) {
  const value = title.normalize('NFKC')
  const numeric = value.match(/(?<![\d.])((?:[1-9]\d)(?:\.\d+)?)\s*新/)
  if (numeric) return numeric[1] + '新'
  const fraction = value.match(/(?<![\d.])([1-9](?:\.\d+)?)\s*成\s*新/)
  if (fraction) return Math.round(Number(fraction[1]) * 100) / 10 + '新'
  return /全新|未使用/.test(value) ? '全新／未使用' : '未标注成色'
}
const conditions = computed(() => [...new Set(products.value.map(product => productCondition(product.title)))]
  .sort((a,b) => a.localeCompare(b,'zh-CN',{numeric:true})))

function normalizeModel(value: unknown) {
  return String(value ?? '').normalize('NFKC').toLowerCase().replace(/[^\p{L}\p{N}]/gu, '')
}
const normalizedModelQuery = computed(() => normalizeModel(modelQuery.value))
const filtered = computed(() => products.value.filter(product => {
  const listing = product.listing
  return (!query.value || [product.title,product.store,listing?.sku].some(value => String(value || '').toLowerCase().includes(query.value.toLowerCase())))
    && (!normalizedModelQuery.value || [product.title, listing?.series, listing?.style]
      .some(value => normalizeModel(value).includes(normalizedModelQuery.value)))
    && (!collectedDate.value || product.id.startsWith(collectedDate.value.replace(/-/g, '') + '-'))
    && (!minPrice.value || Number(product.price) >= Number(minPrice.value))
    && (!maxPrice.value || Number(product.price) <= Number(maxPrice.value))
    && (!condition.value || productCondition(product.title) === condition.value)
    && (!originOnly.value || originSet.value.has(product.id))
    && (!underFour.value || realPhotoCount(product) < 4)
}))
const untransmittedIds = computed(() => filtered.value.filter(product => !product.transmitted).map(product => product.id))
const selectedForTransfer = computed(() => {
  const selectedIds = new Set(chosen.value)
  return products.value.filter(product => selectedIds.has(product.id) && !product.transmitted)
})
const visibleProducts = computed(() => filtered.value.slice(0,pageSize.value))
const allFilteredSelected = computed(() => filtered.value.length > 0 && filtered.value.every(product => chosen.value.includes(product.id)))
watch([query,modelQuery,collectedDate,minPrice,maxPrice,condition,underFour,originOnly], () => { pageSize.value = 48; chosen.value = [] })
watch(compact, value => localStorage.setItem('collection.compact', String(value)))
let request = 0
let timer: ReturnType<typeof setInterval>
let refreshing = false
let lastPayload = ''

async function refresh(force = false) {
  if (!props.enabled || (refreshing && !force)) return
  if (force) lastPayload = ''
  refreshing = true
  const current = ++request
  try {
    const response = await fetch('/workbench?data=true&brand=' + encodeURIComponent(props.brand), { cache: 'no-store' })
    if (!response.ok) throw new Error('无法读取商品，正在重试')
    const payload = await response.text()
    if (current !== request) return
    if (payload !== lastPayload) {
      const result = JSON.parse(payload) as { products: Product[] }
      products.value = result.products
      if (props.readOnly) emit('product-ids', result.products.map(product => product.id))
      lastPayload = payload
    }
    error.value = ''
  } catch {
    if (current === request) error.value = '无法读取商品，正在重试'
  } finally {
    if (current === request) {
      refreshing = false
      loading.value = false
    }
  }
}

async function uploadProduct(product: Product) {
  const endpoint = '/api/workbench/transmit/' + encodeURIComponent(props.brand) + '/' + encodeURIComponent(product.id)
  const response = await fetch(endpoint, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: '{}',
  })
  if (response.status === 404 || response.status === 405) throw new Error('传输入口未加载，或商品已移除')
  const result = await response.json()
  if (!response.ok) throw new Error(typeof result.detail === 'string' ? result.detail : '传输失败，请稍后重试')
  const current = products.value.find(item => item.id === product.id)
  if (current) current.transmitted = true
  chosen.value = chosen.value.filter(id => id !== product.id)
}

function toggleTransferPause() {
  pauseRequested.value = !pauseRequested.value
  logTransfer(pauseRequested.value ? '已请求暂停' : '继续传输')
  if (!pauseRequested.value) resumeTransfer?.()
}

async function transmit(batch: Product[]) {
  if (!batch.length || transmitting.value) return
  transmitting.value = true
  transmitFailures.value = []
  transferTotal.value = batch.length
  transferProcessed.value = 0
  transferSent.value = 0
  transferEvents.value = []
  logTransfer(`开始传输 ${batch.length} 件商品`)
  try {
    for (const product of batch) {
      if (pauseRequested.value) {
        waitingForResume.value = true
        logTransfer('已暂停')
        await new Promise<void>(resolve => { resumeTransfer = resolve })
        resumeTransfer = undefined
        waitingForResume.value = false
      }
      if (galleryUnmounted) break
      currentTransfer.value = product.title
      try {
        await uploadProduct(product)
        transferSent.value += 1
        logTransfer(`已入库 · ${product.title}`)
      } catch (error) {
        const message = error instanceof Error ? error.message : '传输失败'
        transmitFailures.value.push({ product, message })
        logTransfer(`失败 · ${product.title} · ${message}`, true)
      }
      currentTransfer.value = ''
      transferProcessed.value += 1
    }
    logTransfer(`本批结束，已入库 ${transferSent.value} 件，失败 ${transmitFailures.value.length} 件`)
    if (!galleryUnmounted && transferSent.value) void refresh(true)
  } finally {
    pauseRequested.value = false
    transmitting.value = false
  }
}

async function removePhotos(photos: Product['images']) {
  const item = selected.value
  if (!photos.length || !item || removingPhoto.value || !window.confirm(`将选中的 ${photos.length} 张照片移到图片回收目录？`)) return
  removingPhoto.value = true
  photoMessage.value = ''
  const moved = new Set<string>()
  let lastError = ''
  try {
    const prefix = '/workbench/images/' + encodeURIComponent(props.brand) + '/'
    for (const photo of photos) {
      try {
        if (!photo.url.startsWith(prefix)) throw new Error('图片路径无效')
        const response = await fetch('/api/workbench/trash-photo/' + encodeURIComponent(props.brand), {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ relative: decodeURIComponent(photo.url.slice(prefix.length)) }),
        })
        const result = await response.json()
        if (!response.ok) throw new Error(result.detail || '图片删除失败')
        moved.add(photo.url)
      } catch (error) {
        lastError = error instanceof Error ? error.message : '图片删除失败'
      }
    }
    item.images = item.images.filter(image => !moved.has(image.url))
    chosenPhotos.value = chosenPhotos.value.filter(url => !moved.has(url))
    if (selected.value === item && index.value !== null) {
      index.value = item.images.length ? Math.min(index.value, item.images.length - 1) : null
    }
    const failed = photos.length - moved.size
    photoMessage.value = `已移到回收目录 ${moved.size} 张${failed ? `，失败 ${failed} 张（${lastError}）` : ''}`
    if (moved.size) void refresh(true)
  } finally {
    removingPhoto.value = false
  }
}

function preview(product: Product, edit = false) {
  reviewing.value = edit
  deleteMessage.value = ''
  photoMessage.value = ''
  selectingPhotos.value = false
  chosenPhotos.value = []
  selected.value = product
  index.value = null
  dialog.value?.showModal()
}

function cancelSelection() {
  selecting.value = false
  chosen.value = []
}

function toggleAll() {
  chosen.value = allFilteredSelected.value ? [] : filtered.value.map(product => product.id)
}

async function openTrash() {
  trashItems.value = []
  trashMessage.value = ''
  trashDialog.value?.showModal()
  try {
    const response = await fetch('/api/workbench/trash/' + encodeURIComponent(props.brand))
    if (!response.ok) throw new Error('回收站服务暂不可用')
    trashItems.value = (await response.json()).items
  } catch (error) { trashMessage.value = error instanceof Error ? error.message : '读取失败' }
}

async function restore(id: string) {
  try {
    const response = await fetch('/api/workbench/restore-product',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({brand:props.brand,id})})
    if (!response.ok) throw new Error('恢复失败，请检查是否已有同名商品')
    trashItems.value = trashItems.value.filter(item => item !== id)
    trashMessage.value = '已恢复商品'
    void refresh(true)
  } catch (error) { trashMessage.value = error instanceof Error ? error.message : '恢复失败' }
}

async function markDefects(ids = chosen.value, updateSelection = ids === chosen.value) {
  if (ids.length > 50) { deleteMessage.value = '请分批处理，每次最多 50 件'; return }
  deleting.value = true
  try {
    const result = await Promise.allSettled(ids.map(async id => {
      const product = products.value.find(item => item.id === id)
      if (!product?.listing) throw new Error(id)
      const response = await fetch('/api/workbench/listing/' + encodeURIComponent(props.brand) + '/' + encodeURIComponent(id), {
        method:'POST',headers:{'Content-Type':'application/json'},
        body:JSON.stringify({mode:'save',revision:product.listing.revision,fields:{...product.listing,defect:true}}),
      })
      if (!response.ok) throw new Error(id)
    }))
    const failed = ids.filter((_,index) => result[index].status === 'rejected')
    deleteMessage.value = `已标记 ${result.length - failed.length} 件，失败 ${failed.length} 件`
    if (updateSelection) chosen.value = failed
  } finally { deleting.value = false; void refresh(true) }
}

function deleteSelected() {
  return deleteProducts([...chosen.value])
}

async function deleteProducts(ids: string[]) {
  const targetBrand = props.brand
  if (ids.length > 50) { deleteMessage.value = '请分批处理，每次最多 50 件'; return }
  const names = ids.map(id => products.value.find(product => product.id === id)?.title || id)
  if (!listingEnabled.value || !ids.length || !window.confirm(`将 ${ids.length} 件商品及其 D 盘文件夹移到回收站？\n${names.join('\n')}`)) return
  deleting.value = true
  deleteMessage.value = ''
  try {
    const response = await fetch('/api/workbench/delete-products', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ brand: targetBrand, ids }),
    })
    const result = await response.json()
    if (!response.ok) throw new Error(typeof result.detail === 'string' ? result.detail : '删除失败')
    if (props.brand === targetBrand) {
      products.value = products.value.filter(product => !result.deleted.includes(product.id))
      if (selected.value && result.deleted.includes(selected.value.id)) dialog.value?.close()
      chosen.value = result.failed
      selecting.value = result.failed.length > 0
      deleteMessage.value = result.failed.length
        ? `已移到回收站 ${result.deleted.length} 件，${result.failed.length} 件删除失败`
        : `已移到回收站 ${result.deleted.length} 件`
    }
  } catch (error) {
    deleteMessage.value = error instanceof Error ? error.message : '删除失败'
  } finally {
    deleting.value = false
    void refresh(true)
  }
}

watch([() => products.value.length, loading], ([count, pending]) => { if (!pending) emit('count', count) })
function refreshVisible() {
  if (props.live && !document.hidden) void refresh()
}
watch(() => [props.live, props.enabled], refreshVisible)
onMounted(() => {
  refreshVisible()
  timer = setInterval(refreshVisible, 15000)
  document.addEventListener('visibilitychange', refreshVisible)
})
onUnmounted(() => {
  galleryUnmounted = true
  pauseRequested.value = false
  resumeTransfer?.()
  ++request
  clearInterval(timer)
  document.removeEventListener('visibilitychange', refreshVisible)
})
</script>

<style scoped>
.brand-section + .brand-section { border-top:1px solid #a4c5ff32 }
 .brand-heading { display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:12px; padding:12px 18px }
.brand-title { margin:0; font-size:18px }
.brand-title small { color:#a9bfdf; font-size:12px; margin-left:6px; font-weight:400 }
.brand-heading { border-bottom:1px solid #aecaff32; background:#182640 }
.brand-toggle { font-weight:600; color:#deebff }
.brand-toggle span { color:#b0c9eb; margin-left:6px; font-size:12px; font-weight:400 }
.filters { display:flex; flex-wrap:wrap; gap:8px; margin-bottom:10px }
.filters input:not([type="checkbox"]), .filters select { width:135px; border:1px solid #60a5fa60; border-radius:10px; padding:6px; background:#101827; color:#e5e7eb }
.filters input.model-filter { width:176px }
.date-filter,.photo-filter { display:flex; gap:6px; align-items:center; white-space:nowrap; font-size:12px; color:#c6d2e7 }
.photo-filter input { margin:0 }
.listing-meta { margin:5px 0; font-size:11px; color:#bac9df }
.price-warning { color:#fbbf24 }
.review-button { margin-left:5px }
.grid.compact { grid-template-columns:repeat(auto-fill,minmax(min(100%,145px),160px)) }
.more { margin:10px auto; display:block }
.gallery { padding: clamp(14px, 3vw, 26px) }
 .meta, .preview-header, .pager { display:flex; align-items:center; justify-content:space-between; gap:10px }
button { color:#e6f3ff; border:1px solid #92b6ed55; background:#1b3156; border-radius:7px; padding:6px 9px }
button:hover, button[aria-pressed="true"] { background:#315883; border-color:#a4d9ff }
button:disabled { opacity:.45 }
.bulk { display:flex; align-items:center; flex-wrap:wrap; gap:8px; margin-top:14px; font-size:12px }
.danger { background:#762741; border-color:#ff96b480 }
.choice { display:flex; gap:5px; align-items:center; font-size:12px; margin-bottom:8px }
article.checked { outline:2px solid #8dcbff }
.product-scroll {
  max-height:clamp(230px,44vh,480px);
  overflow-y:auto;
  overscroll-behavior-y:contain;
  scrollbar-gutter:stable;
  scrollbar-color:#6c85b0 #14223c;
  border-radius:8px;
  margin-top:12px;
  padding:3px 7px 6px 3px;
}
.product-scroll:focus-visible { outline:1px solid #8dcaff }
.grid { display:grid; grid-template-columns:repeat(auto-fill,minmax(min(100%,168px),190px)); align-items:start; gap:12px }
.meta { font-size:11px; color:#c4d3ec }
.meta span, article h3 { overflow:hidden; white-space:nowrap; text-overflow:ellipsis }
.meta strong { color:#ffda99; white-space:nowrap }
article h3 { font-size:13px; margin:7px 0 }
.photos { margin-top:7px; font-size:12px }
dialog { max-width:min(820px, calc(100% - 24px)); max-height:calc(100% - 24px); background:#111d37; color:#ecf4ff; border:1px solid #91b8f67d; border-radius:14px; padding:14px; box-shadow:0 16px 75px #000b }
dialog::backdrop { background:#030819c9; backdrop-filter:blur(6px) }
.thumbnails { width:min(680px, 80vw); display:grid; grid-template-columns:repeat(auto-fill,minmax(min(100%,92px),1fr)); gap:9px; margin-top:14px }
.thumbnails button { min-width:0; padding:4px; text-align:left }
.thumbnails img { display:block; width:100%; aspect-ratio:1; object-fit:cover; border-radius:4px; background:#091327 }
.thumbnails span { display:block; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; font-size:11px; padding:4px 2px 0 }
.back { margin-top:12px }
.preview-actions { display:flex; gap:7px; flex-shrink:0 }
.preview-header h3 { margin:0; font-size:14px }
.preview { display:block; max-height:68vh; max-width:100%; margin:12px auto; object-fit:contain }
.pager { justify-content:center }

.brand-heading { background: var(--card); border-color: var(--line) }
.gallery-disclosure { padding: 8px clamp(14px, 3vw, 26px); border-bottom: 1px solid var(--line) }
.gallery-disclosure .brand-toggle { display: inline-flex; align-items: center; gap: 6px; font-size: 12px }
.brand-toggle .brand-chevron { color: var(--accent); margin: 0 }
.brand-title small, .meta, .listing-meta { color: var(--muted) }
article:hover { border-color: #7aa8c775 }
article.checked { outline-color: var(--accent) }
.meta strong { color: var(--price); font-variant-numeric: tabular-nums }
button, .filters input:not([type="checkbox"]), .filters select { background: var(--card); border-color: var(--line); border-radius: 6px }
button:hover, button[aria-pressed="true"] { background: var(--raised); border-color: var(--accent) }
button.danger { background: #382024; border-color: #a74d56 }
.cover, .thumbnails img { background: var(--raised) }
 .grid { grid-template-columns: repeat(auto-fill, minmax(min(100%, 230px), 1fr)); gap: 14px }
.grid.compact { grid-template-columns: repeat(auto-fill, minmax(min(100%, 175px), 1fr)) }
article { position: relative; content-visibility: auto; contain-intrinsic-block-size: auto 290px; overflow: hidden; border: 1px solid #b4ccef22; border-radius: 8px; background: linear-gradient(155deg, #2d425e48, #273a5319) }
article .cover { position: relative; display: grid; place-items: center; width: 100%; padding: 0; overflow: hidden; aspect-ratio: 4 / 3; border: 0; border-radius: 0; background: #283e598a }
.cover-placeholder { position: absolute; width: 30%; max-width: 72px; color: #455b6a }
.cover img { position: absolute; inset: 0; width: 100%; height: 100%; object-fit: cover; object-position: center }
.cover img[hidden] { display: none }
.image-count { position: absolute; bottom: 9px; right: 9px; padding: 3px 6px; border-radius: 4px; color: #bac4cf; background: #11151beb; font: 11px Consolas, monospace }
.card-body { padding: 12px }
article h3 { margin: 8px 0; font-size: 13px }
.meta { font-size: 12px }
.meta strong { font: bold 14px Consolas, monospace }
.card-status, .card-actions { display: flex; flex-wrap: wrap; gap: 6px }
.badge { padding: 2px 7px; border: 1px solid #d9a84e55; border-radius: 4px; font-size: 11px; color: #d9a84e }
.badge.success { color: #65c9a9; border-color: #3bb98a55 }
.badge.danger-badge { color: #e78088; border-color: #d95d6655 }
.card-actions { margin-top: 9px }
.card-actions button { margin: 0; font-size: 12px }
.card-actions .photos { color: #a7cde6; background: #25313b; border-color: #7aa8c775 }
article .choice { position: absolute; top: 8px; left: 8px; z-index: 1; padding: 3px 6px; border-radius: 4px; background: #11151beb }

dialog { background: #19283e; border-color: var(--line); border-radius: 8px }
dialog::backdrop { background: #050709b8; backdrop-filter: none }
.product-scroll { scrollbar-color: #566775 var(--panel) }
.transfer-progress { display: grid; gap: 7px; padding: 10px 14px; border: 1px solid var(--line); border-radius: 8px; background: var(--card); font-size: 12px }
.transfer-summary { display: flex; flex-wrap: wrap; justify-content: space-between; gap: 5px 12px }
.transfer-meter { display: flex; align-items: center; gap: 10px }
.transfer-meter progress { flex: 1; min-width: 0; height: 8px; accent-color: var(--running) }
.transfer-meter button { white-space: nowrap }
.transfer-progress summary { cursor: pointer }
.current-transfer { margin: 0; color: var(--muted); overflow: hidden; text-overflow: ellipsis; white-space: nowrap }
.transfer-events { max-height: 132px; overflow-y: auto; padding: 0; margin: 7px 0 0; list-style: none }
.transfer-events li { display: flex; gap: 10px; padding: 4px 0; border-top: 1px solid var(--line) }
.transfer-events time { color: var(--muted); font-variant-numeric: tabular-nums; white-space: nowrap }
.transfer-events .transfer-error { color: #ff9b9b }

.grid article { transition: border-color .18s, box-shadow .18s }
.grid article:focus-within, .grid article:hover {
  border-color: #8de6ce82;
  box-shadow: inset 0 0 22px #5bceab18;
}
.card-actions button:not(:disabled):active { transform: scale(.96) }
.transfer-progress { background: linear-gradient(105deg,#163738ad,#172637ad); border-color: #77d6b75a }
.transfer-meter progress { appearance: none; border: 0; border-radius: 6px; overflow: hidden; background: #0b1923 }
.transfer-meter progress::-webkit-progress-bar { background: #0b1923 }
.transfer-meter progress::-webkit-progress-value { background: linear-gradient(90deg,#319c91,#9af4cf); transition: width .24s }
.transfer-running .transfer-meter progress::-webkit-progress-value {
  background: repeating-linear-gradient(120deg,#47bbad 0 12px,#8debd1 12px 24px);
  background-size: 350px 100%;
  animation: transfer-flow 4s linear infinite;
}
@keyframes transfer-flow { to { background-position: 350px 0 } }
@media (prefers-reduced-motion: reduce) {
  .grid article, .transfer-meter progress::-webkit-progress-value { transition: none }
  .transfer-running .transfer-meter progress::-webkit-progress-value { animation: none }
}
.photo-tile { display: grid; gap: 3px; min-width: 0 }
.photo-tile .photo-remove { text-align: center; font-size: 11px; color: #f4a2a2; background: #542c3855 }
</style>
