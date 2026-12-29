<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { useWorkbenchStore } from '@/stores/workbench'
import type { ImageItem } from '@/features/gen/types'
import { fmtBytes } from '@/util'
import Icon from '@/components/Icon.vue'
import PageHeader from '@/components/PageHeader.vue'
import StatusBadge from '@/components/StatusBadge.vue'

const wb = useWorkbenchStore()
const router = useRouter()

const q = ref('')
const sizeFilter = ref('all')
const sort = ref<'new' | 'old' | 'elapsed'>('new')
const refreshing = ref(false)
const removingId = ref('')
const PAGE = 60
const shown = ref(PAGE)

async function reload() {
  if (refreshing.value) return
  refreshing.value = true
  try {
    await wb.loadImages()
  } finally {
    refreshing.value = false
  }
}

onMounted(() => { reload() })

function imgTime(x: ImageItem): number {
  return Number(x.createdAt || x.mtime || 0) || 0
}

function imgElapsed(x: ImageItem): number | null {
  const v: any = x.elapsed
  if (v === null || v === undefined || v === '' || Number.isNaN(+v)) return null
  return Math.round(+v)
}

function sizeKey(x: ImageItem): string {
  if (x.size) return String(x.size)
  if (x.w && x.h) return `${x.w}x${x.h}`
  return ''
}

function summaryOf(x: ImageItem): string {
  const p = String(x.prompt_zh || x.prompt || '').replace(/\s+/g, ' ').trim()
  if (!p) return String(x.id || '')
  return p.length > 160 ? p.slice(0, 160) + '…' : p
}

function fmtDate(ts: number): string {
  if (!ts) return ''
  const d = new Date(ts * 1000)
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`
}

const sizeOptions = computed(() => {
  const counts = new Map<string, number>()
  for (const x of wb.images) {
    const k = sizeKey(x)
    if (k) counts.set(k, (counts.get(k) || 0) + 1)
  }
  return [...counts.entries()]
    .sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]))
    .map(([k, n]) => ({ k, label: `${k.replace('x', '×')}（${n}）` }))
})

const list = computed(() => {
  const kw = q.value.trim().toLowerCase()
  const arr = wb.images.filter(x => {
    if (!x || !x.id) return false
    if (sizeFilter.value !== 'all' && sizeKey(x) !== sizeFilter.value) return false
    if (!kw) return true
    const hay = [x.id, x.prompt_zh || '', x.prompt || '', x.size || '', x.model || '', x.name || ''].join(' ').toLowerCase()
    return hay.includes(kw)
  })
  if (sort.value === 'elapsed') return [...arr].sort((a, b) => (imgElapsed(b) || 0) - (imgElapsed(a) || 0))
  if (sort.value === 'old') return [...arr].sort((a, b) => imgTime(a) - imgTime(b))
  return [...arr].sort((a, b) => imgTime(b) - imgTime(a))
})

const visible = computed(() => list.value.slice(0, shown.value))

watch([q, sizeFilter, sort], () => { shown.value = PAGE })

function resetFilter() {
  q.value = ''
  sizeFilter.value = 'all'
  sort.value = 'new'
}

function open(x: ImageItem) {
  wb.previewImage = x
}

function download(x: ImageItem) {
  wb.downloadImage(x)
}

async function remove(x: ImageItem) {
  if (removingId.value) return
  if (!window.confirm(`确定删除这张图片吗？\n${x.id}\n删除后不可恢复。`)) return
  removingId.value = x.id
  try { await wb.deleteImage(x) }
  finally { removingId.value = '' }
}
</script>

<template>
  <div class="page archive-page">
    <PageHeader title="归档图片" sub="片场生成并自动保存的全部图片，按生成时间从新到旧排列；可预览、下载和删除。">
      <template #meta>
        <StatusBadge tone="ok" :label="'共 ' + wb.images.length + ' 张'" />
      </template>
      <template #actions>
        <button class="btn" :disabled="refreshing" @click="reload">
          <span v-if="refreshing" class="spin"></span>
          <Icon v-else name="refresh" :size="14" />刷新
        </button>
        <button class="btn primary" @click="router.push('/gen')">
          <Icon name="sparkles" :size="14" />回片场生成
        </button>
      </template>
    </PageHeader>

    <div class="card archive-toolbar">
      <div class="row" style="gap:8px;flex-wrap:wrap">
        <input class="inp archive-search" v-model="q" placeholder="搜索提示词 / 图片 ID / 模型" aria-label="搜索归档图片" />
        <select class="inp archive-filter" v-model="sizeFilter" aria-label="按分辨率筛选">
          <option value="all">全部分辨率（{{ wb.images.length }}）</option>
          <option v-for="o in sizeOptions" :key="o.k" :value="o.k">{{ o.label }}</option>
        </select>
        <select class="inp archive-filter" v-model="sort" aria-label="排序方式">
          <option value="new">最新生成</option>
          <option value="old">最早生成</option>
          <option value="elapsed">耗时最长</option>
        </select>
        <span class="grow"></span>
        <span class="small muted">显示 {{ list.length }} / {{ wb.images.length }} 张</span>
      </div>
    </div>

    <div v-if="!wb.images.length" class="card">
      <div class="empty">归档里还没有图片。去「片场」切到图片生成，完成后会自动保存到这里。</div>
    </div>
    <div v-else-if="!list.length" class="card">
      <div class="empty">
        没有匹配的归档图片，换个关键词或筛选条件试试。
        <div style="margin-top:10px"><button class="btn sm" @click="resetFilter">清空筛选</button></div>
      </div>
    </div>
    <template v-else>
      <div class="archive-page-grid img-archive-grid">
        <article v-for="x in visible" :key="x.id" class="arc-card img-arc-card">
          <button type="button" class="arc-pic-btn img-arc-pic-btn" :aria-label="'预览归档图片：' + summaryOf(x)" @click="open(x)">
            <span class="pic">
              <img :src="wb.imageThumb(x, 360)" loading="lazy" decoding="async" alt="" @error="(e: any) => { e.target.style.visibility = 'hidden' }" />
            </span>
            <span v-if="x.w && x.h" class="arc-badge shot">{{ x.w }}×{{ x.h }}</span>
            <span v-if="imgElapsed(x) != null" class="arc-badge dur" title="图片生成耗时">{{ imgElapsed(x) }}s</span>
          </button>
          <div class="arc-body">
            <div class="arc-title clamp3" :title="summaryOf(x)">{{ summaryOf(x) }}</div>
            <div class="arc-meta">
              <span v-if="x.model">{{ String(x.model).replace('.safetensors', '') }}</span>
              <span v-if="fmtDate(imgTime(x))">{{ fmtDate(imgTime(x)) }}</span>
              <span v-if="x.bytes" :title="fmtBytes(x.bytes)">{{ fmtBytes(x.bytes) }}</span>
              <span class="mono">{{ String(x.id).slice(-8) }}</span>
            </div>
            <div class="arc-foot">
              <span class="grow"></span>
              <button class="btn xs" @click="open(x)"><Icon name="eye" :size="12" />预览</button>
              <button class="btn xs ghost icon" title="下载 PNG" aria-label="下载 PNG" @click="download(x)">
                <Icon name="download" :size="13" />
              </button>
              <button class="btn xs ghost icon danger-icon" title="删除图片" aria-label="删除图片" :disabled="!!removingId" @click="remove(x)">
                <span v-if="removingId === x.id" class="spin"></span><Icon v-else name="trash" :size="13" />
              </button>
            </div>
          </div>
        </article>
      </div>
      <div v-if="visible.length < list.length" class="row" style="margin-top:14px;justify-content:center">
        <button class="btn" @click="shown += PAGE">加载更多（还剩 {{ list.length - visible.length }} 张）</button>
      </div>
    </template>

    <div v-if="wb.imagesDir" class="hint" style="margin-top:12px">图片目录：{{ wb.imagesDir }}</div>
  </div>
</template>