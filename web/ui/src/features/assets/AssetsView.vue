<script setup lang="ts">
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useStoryStore, type Asset, type Speaker } from '@/stores/story'
import { useWorkbenchStore } from '@/stores/workbench'
import { useAppStore } from '@/stores/app'
import { assetBind, assetPrefill } from '@/api'
import { clock, copyText } from '@/util'
import { toast } from '@/toast'
import Icon from '@/components/Icon.vue'
import ImagePickerModal from '@/components/ImagePickerModal.vue'
import Modal from '@/components/Modal.vue'
import PageHeader from '@/components/PageHeader.vue'
import Drawer from '@/components/Drawer.vue'
import StatusBadge from '@/components/StatusBadge.vue'
import ViewModeToggle from '@/components/ViewModeToggle.vue'

const story = useStoryStore()
const wb = useWorkbenchStore()
const app = useAppStore()
const route = useRoute()
const router = useRouter()

const GROUPS = [
  { key: 'characters' as const, label: '人物资产', hint: 'C 编号' },
  { key: 'props' as const, label: '道具资产', hint: 'P 编号' },
  { key: 'scenes' as const, label: '场景资产', hint: 'SC 编号' },
]
const ST_OPTIONS = [
  { v: 'existing', label: '沿用现图' },
  { v: 'need_image', label: '需出图' },
  { v: 'optional', label: '可选' },
]
const ST_CN: Record<string, string> = { existing: '沿用现图', need_image: '需出图', optional: '可选' }
const toneOfStatus = (s: string): 'ok' | 'warn' | 'muted' => s === 'existing' ? 'ok' : s === 'need_image' ? 'warn' : 'muted'

const filter = ref<'all' | 'characters' | 'props' | 'scenes'>('all')
const search = ref('')
const stateFilter = ref<'all' | 'bound' | 'unbound' | 'need'>('all')
const pickFor = ref<Asset | null>(null)
const viewImg = ref<{ url: string; origUrl: string; title: string; sub: string } | null>(null)
const speakersDraft = ref('')
const submitting = ref<Record<string, boolean>>({})
const openingGen = reactive<Record<string, boolean>>({})
const detailCode = ref('')
/** 资产抽屉「提示词」阅读 / 编辑视图（默认阅读，和故事大纲/剧本一致） */
const promptEditing = ref(false)
watch(detailCode, () => { promptEditing.value = false })
function promptParas(text?: string) {
  return String(text || '').split(/\r?\n/).map(s => s.trim()).filter(Boolean)
}
const pickMode = ref(false)
const selected = ref<string[]>([])

const assets = computed(() => story.project?.assets || { characters: [], props: [], scenes: [] })
const total = computed(() => (assets.value.characters?.length || 0) + (assets.value.props?.length || 0) + (assets.value.scenes?.length || 0))
const readyAllCount = computed(() => story.allShots.filter(s => !!(story.project?.shot_media || {})[s.id]?.picked).length)
const boundCount = computed(() => {
  let n = 0
  for (const g of GROUPS) for (const a of (assets.value as any)[g.key] || []) if (a.picked) n++
  return n
})
const providerLabel = computed(() => wb.imageProvider() === 'tela' ? 'Tela · Ideogram' : 'ComfyUI · z-image')
const detailAsset = computed<Asset | null>(() => detailCode.value ? story.findAsset(detailCode.value) : null)

const visibleGroups = computed(() => {
  const q = search.value.trim().toLowerCase()
  return GROUPS.map(g => {
    const allList = (((assets.value as any)[g.key] || []) as Asset[])
    let list = allList
    if (q) {
      list = list.filter(a => [a.code, a.name, a.image_prompt, a.notes, a.appears]
        .some(x => String(x || '').toLowerCase().includes(q)))
    }
    if (stateFilter.value === 'bound') list = list.filter(a => !!a.picked)
    else if (stateFilter.value === 'unbound') list = list.filter(a => !a.picked)
    else if (stateFilter.value === 'need') list = list.filter(a => a.status === 'need_image')
    return { ...g, allCount: allList.length, items: list }
  }).filter(g => filter.value === 'all' || filter.value === g.key)
})
const visibleCount = computed(() => visibleGroups.value.reduce((n, g) => n + g.items.length, 0))
const hasExtraFilter = computed(() => !!search.value.trim() || stateFilter.value !== 'all')
function clearFilters() { search.value = ''; stateFilter.value = 'all'; filter.value = 'all' }

function inSelection(a: Asset) { return selected.value.includes(a.code) }
function toggleSelect(a: Asset) {
  const i = selected.value.indexOf(a.code)
  if (i >= 0) selected.value.splice(i, 1)
  else selected.value.push(a.code)
}
function togglePickMode() {
  pickMode.value = !pickMode.value
  if (!pickMode.value) selected.value = []
}
function bulkStatus(status: string) {
  const set = new Set(selected.value)
  let n = 0
  for (const g of GROUPS) {
    for (const a of (((assets.value as any)[g.key] || []) as Asset[])) {
      if (set.has(a.code) && a.status !== status) { a.status = status; n++ }
    }
  }
  if (!n) { toast('所选资产的状态没有变化', 'ok'); return }
  story.saveAssets()
  toast(`已把 ${n} 个资产设为「${ST_CN[status]}」`, 'ok')
}

/* ---------- 一键生图（服务端串行批量队列；状态由 SSE batch.updated 推送到 wb.batch） ---------- */
const batchBusy = ref(false)
let batchWasRunning = false
let batchToastShownFor = 0

const batchInfo = computed(() => (wb.batch && wb.batch.kind === 'asset_image') ? wb.batch : null)
const batchRunning = computed(() => !!batchInfo.value && batchInfo.value.status === 'running')
const pendingAssets = computed(() => {
  const out: Asset[] = []
  for (const g of GROUPS) {
    for (const a of (((assets.value as any)[g.key] || []) as Asset[])) {
      if (!a.picked && (a.image_prompt || '').trim()) out.push(a)
    }
  }
  return out
})
const pendingCount = computed(() => pendingAssets.value.length)
const batchRunningItem = computed(() => (batchInfo.value?.items || []).find(x => x.status === 'running') || null)
const batchPercent = computed(() => {
  const b = batchInfo.value
  if (!b || !b.total) return 0
  const base = b.processedCount ?? (b.doneCount + b.failedCount)
  const cur = batchRunningItem.value
  const partial = cur ? Math.max(0, Math.min(99, cur.progress || 0)) / 100 : 0
  return Math.min(100, Math.round(((base + partial) / b.total) * 100))
})
const batchFailedItems = computed(() => (batchInfo.value?.items || []).filter(x => x.status === 'failed'))

/** 批量结束后的收尾：重新拉项目（回填主图/状态）、刷图片库并提示（由 batch.updated 事件触发，无轮询） */
async function finishBatch(b: any) {
  await story.load()
  syncSpeakers()
  await wb.loadImages()
  if (Date.now() - batchToastShownFor > 1500) {
    batchToastShownFor = Date.now()
    if (b.status === 'cancelled') {
      toast(`已取消一键生图：已完成 ${b.doneCount} 个` + (b.failedCount ? `，失败 ${b.failedCount} 个` : ''), 'ok')
    } else if (b.status === 'failed') {
      toast(`一键生图中断：${b.error || '未知错误'}（成功 ${b.doneCount} / 失败 ${b.failedCount}）`, 'err')
    } else {
      toast(`一键生图完成：成功 ${b.doneCount} 个` + (b.failedCount ? `，失败 ${b.failedCount} 个` : '') +
        (b.skippedNote ? `（${b.skippedNote}）` : ''), b.failedCount ? 'err' : 'ok')
    }
  }
}

watch(() => wb.batch, (b) => {
  if (!b || b.kind !== 'asset_image') return
  if (b.status === 'running') { batchWasRunning = true; return }
  if (batchWasRunning) {
    batchWasRunning = false
    finishBatch(b).catch(() => {})
  }
})

async function genAllAssets() {
  if (batchRunning.value || batchBusy.value) return
  const provider = wb.imageProvider()
  if (provider === 'tela' && app.server.phase === 'ready' && wb.servedMode() !== 'image') {
    wb.switchTarget = 'image'
    return
  }
  if (!pendingCount.value) { toast('没有需要生图的资产：都已有主图或提示词为空', 'ok'); return }
  batchBusy.value = true
  try {
    await story.flushNow()
    const b = await wb.startBatch('asset_image', story.project?.id)
    batchWasRunning = true
    toast(`已开始一键生图：${b.total} 个资产排队生成` + (b.skippedNote ? `（${b.skippedNote}）` : '') +
      '，后台依次执行，刷新页面不中断', 'ok')
  } catch (e: any) {
    if (/图片模型|切到图片模型|不是图片模型/.test(e.message || '')) { wb.switchTarget = 'image'; return }
    toast('一键生图启动失败：' + e.message, 'err')
  } finally {
    batchBusy.value = false
  }
}

const cancelling = ref(false)
async function cancelBatch() {
  if (!batchRunning.value || cancelling.value) return
  cancelling.value = true
  try {
    await wb.cancelBatch()
    toast('已请求取消：当前这张生成完后停止排队', 'ok')
  } catch (e: any) { toast('取消失败：' + e.message, 'err') }
  finally { cancelling.value = false }
}

function syncSpeakers() {
  speakersDraft.value = (story.project?.speakers || []).map(s => `${s.id}=${s.name}`).join('、')
}
/** 消费掉 URL 上的 ?asset=，避免关闭详情或从片场返回/刷新后又被自动弹开 */
function consumeAssetQuery() {
  if (route.query.asset === undefined) return
  const q: any = { ...route.query }
  delete q.asset
  router.replace({ path: '/assets', query: q })
}
function closeDetail() {
  detailCode.value = ''
  consumeAssetQuery()
}
function openQueryAsset() {
  const code = String(route.query.asset || '').trim().toUpperCase()
  if (!code) return
  const a = story.findAsset(code)
  if (a) detailCode.value = a.code
  consumeAssetQuery()
}
const refreshing = ref(false)
async function refreshAll() {
  if (refreshing.value) return
  refreshing.value = true
  try {
    await story.flushNow()
    await story.load()
    syncSpeakers()
    openQueryAsset()
    await wb.loadImages()
    await wb.loadImageJobs()
    await wb.loadBatch()
    if (batchInfo.value && batchInfo.value.status === 'running') batchWasRunning = true
  } catch (e: any) {
    toast('刷新失败：' + e.message, 'err')
  } finally { refreshing.value = false }
}
onMounted(async () => {
  await refreshAll()
})
watch(() => route.query.asset, () => openQueryAsset())

/** 缩略图 URL（带图片 mtime 版本号便于浏览器长缓存；服务端按 w 生成 JPEG 缩略图，省流量） */
function imgUrl(iid: string, w = 360) {
  const it = wb.images.find(x => x.id === iid)
  return wb.imageThumb(it || { id: iid }, w)
}

function imageMetaText(iid: string): string {
  const it = wb.images.find(x => x.id === iid)
  const parts: string[] = []
  if (it?.w && it?.h) parts.push(`${it.w}×${it.h}`)
  else if (it?.size) parts.push(String(it.size).replace('x', '×'))
  const ts = Number((it as any)?.createdAt || 0)
  if (ts > 0) {
    const d = new Date(ts * 1000)
    const pad = (n: number) => String(n).padStart(2, '0')
    parts.push(`${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`)
  }
  if (!parts.length && iid) parts.push(iid.slice(-8))
  return parts.join(' · ') || '历史图片'
}

function viewImage(a: Asset, iid?: string) {
  const id = iid || a.picked || ''
  if (!id) { openPick(a); return }
  const isMain = a.picked === id
  const it = wb.images.find(x => x.id === id)
  viewImg.value = {
    url: imgUrl(id, 1280),
    origUrl: wb.imageUrl({ id, mtime: it?.mtime || 0 }),
    title: `${a.code} ${a.name || ''} · ${isMain ? '当前主图' : '历史图'}`,
    sub: imageMetaText(id) + ' · ' + id,
  }
}

function setStatus(a: Asset, v: string) {
  a.status = v
  story.saveAssets()
}

const picking = ref(false)
async function pick(iid: string) {
  const a = pickFor.value
  if (!a || picking.value) return
  picking.value = true
  try {
    const d: any = await assetBind(app.activeId, a.code, { iid, make_picked: true })
    const updated = d.asset || {}
    a.images = updated.images || a.images
    a.picked = updated.picked || iid
    if (updated.status) a.status = updated.status
    story.savedAt = Math.floor(Date.now() / 1000)
    pickFor.value = null
    toast(`已绑为 ${a.code} 主参考图` + (d.status_changed ? '，状态改为「沿用现图」' : ''), 'ok')
  } catch (e: any) { toast('绑定失败：' + e.message, 'err') }
  finally { picking.value = false }
}

function unbind(a: Asset, iid: string) {
  a.images = (a.images || []).filter(x => x !== iid)
  if (a.picked === iid) a.picked = a.images[a.images.length - 1] || ''
  story.saveAssets()
  toast('已解除绑定', 'ok')
}

function pickMain(a: Asset, iid: string) {
  if (a.picked === iid) return
  a.picked = iid
  story.saveAssets()
}

function openPick(a: Asset) { pickFor.value = a }
function openDetail(a: Asset) { detailCode.value = a.code }

/** 卡片上的生图任务（正在跑或 10 分钟内刚失败），用于进度条/报错 */
function jobFor(a: Asset) { return wb.assetImageJob(a.code) }
function isImgRunning(a: Asset) { return jobFor(a)?.status === 'running' || !!submitting.value[a.code] }

/**
 * 直接在卡片上生图（不弹窗）：提交服务端后台任务 → 卡片顶部进度条 → 完成后自动设为主图。
 * withRef=true 时带当前主图作为参考（仅 Tela · Ideogram 通道支持）。
 */
/** 带着该资产提示词 / 尺寸进入片场图片模式，便于继续微调参考图、参数后再出图 */
async function openInGen(a: Asset) {
  if (openingGen[a.code]) return
  openingGen[a.code] = true
  try {
    await story.flushNow()
    detailCode.value = ''
    await router.push({ path: '/gen', query: { prefill: 'asset', code: a.code } })
  } catch (e: any) {
    toast('打开片场失败：' + (e?.message || e), 'err')
  } finally {
    openingGen[a.code] = false
  }
}

async function genAsset(a: Asset, withRef = false) {
  if (batchRunning.value) { toast('一键生图正在排队执行，等它结束再单独操作', 'ok'); return }
  if (isImgRunning(a)) { toast(`${a.code} 正在生图，等它完成`, 'ok'); return }
  if (!(a.image_prompt || '').trim()) { toast(`${a.code} 的 image_prompt 是空的，先写提示词`, 'err'); return }
  const provider = wb.imageProvider()
  if (withRef && provider !== 'tela') {
    toast('ComfyUI · z-image 是文生图，不支持参考图；已按文生图提交（要图生图请到设置里切 Tela · Ideogram）', 'err')
  }
  submitting.value[a.code] = true
  try {
    // 从服务端取统一处理过的提示词（带风格锚句）和该资产默认尺寸
    const pre: any = await assetPrefill(app.activeId, a.code)
    if (provider === 'tela') {
      if (app.server.phase !== 'ready') { toast('Tela 服务还没就绪：先到设置/片场页启动 tela serve，或把生图引擎切到 ComfyUI', 'err'); return }
      if (wb.servedMode() !== 'image') { wb.switchTarget = 'image'; return }
    }
    await wb.startImageJob({
      prompt: pre.styled_prompt || pre.prompt || a.image_prompt,
      size: pre.size || (String(a.code || '').toUpperCase().startsWith('P') ? '896x1152' : '768x1344'),
      refIids: (withRef && provider === 'tela' && (a.picked || pre.picked)) ? [a.picked || pre.picked] : [],
      owner: { type: 'asset', code: a.code },
    })
    toast(`${a.code} 已提交生图（${providerLabel.value}）`, 'ok')
  } catch (e: any) {
    if (/图片模型|切到图片模型|不是图片模型/.test(e.message || '')) { wb.switchTarget = 'image'; return }
    toast(`${a.code} 生图失败：` + e.message, 'err')
  } finally {
    submitting.value[a.code] = false
  }
}

async function cp(text?: string) {
  if (!text) return
  const ok = await copyText(text)
  toast(ok ? '已复制到剪贴板' : '复制失败：请手动选中复制', ok ? 'ok' : 'err')
}

function parseSpeakers(text: string): Speaker[] {
  const out: Speaker[] = []
  const re = /(S\d{1,2})\s*[=＝:：]\s*([^、,，;；\n]+)/gi
  let m: RegExpExecArray | null
  while ((m = re.exec(text))) {
    const id = m[1].toUpperCase()
    if (!out.some(x => x.id === id)) out.push({ id, name: m[2].trim() })
  }
  return out
}
function saveSpeakers() {
  const arr = parseSpeakers(speakersDraft.value)
  const old = story.project?.speakers || []
  if (JSON.stringify(arr) === JSON.stringify(old.map(s => ({ id: s.id, name: s.name })))) return
  story.saveSpeakers(arr)
  toast('说话人已保存：' + (arr.map(s => s.id + '=' + s.name).join('、') || '（空）'), 'ok')
}
</script>

<template>
  <div class="page assets-page">
    <PageHeader title="资产" :step="4" :total="6" sub="分镜提取资产后，在这里准备主图与提示词；完成后去「出片」页生成视频。点击卡片查看详情。">
      <template #meta>
        <span class="status-badge" :class="boundCount && boundCount === total ? 'ok' : ''">已绑主图 {{ boundCount }} / {{ total }}</span>
        <span class="save-badge" :class="{ saving: story.saving }">{{ story.saving ? '保存中…' : '已保存 ' + clock(story.savedAt) }}</span>
      </template>
      <template #actions>
        <span class="tag" title="当前生图引擎">{{ providerLabel }}</span>
        <button class="btn icon" title="刷新资产与任务状态" aria-label="刷新资产与任务状态" :disabled="refreshing" @click="refreshAll">
          <span v-if="refreshing" class="spin"></span><Icon v-else name="refresh" :size="14" />
        </button>
        <button class="btn primary" :disabled="batchRunning || batchBusy || !pendingCount" @click="genAllAssets">
          <span v-if="batchRunning || batchBusy" class="spin"></span><Icon v-else name="sparkles" :size="14" />
          {{ batchRunning ? `一键生图中 ${batchInfo!.doneCount}/${batchInfo!.total}` : (batchBusy ? '提交中…' : `一键生图（${pendingCount}）`) }}
        </button>
        <button class="btn" @click="router.push('/produce')"><Icon name="video" :size="14" />去「出片」页</button>
      </template>
    </PageHeader>

    <div class="card asset-toolbar">
      <div class="row">
        <button class="chip" :class="{ on: filter === 'all' }" @click="filter = 'all'">全部 {{ total }}</button>
        <button v-for="g in GROUPS" :key="g.key" class="chip" :class="{ on: filter === g.key }" @click="filter = g.key">
          {{ g.label.replace('资产', '') }} {{ assets[g.key]?.length || 0 }}
        </button>
        <span class="grow"></span>
        <input class="inp asset-search" v-model="search" placeholder="搜索编号 / 名称 / 提示词" aria-label="搜索资产" />
        <select class="inp asset-filter" v-model="stateFilter" aria-label="按绑定状态筛选">
          <option value="all">全部状态</option>
          <option value="bound">已绑主图</option>
          <option value="unbound">未绑主图</option>
          <option value="need">需出图</option>
        </select>
        <button class="btn sm" :class="{ primary: pickMode }" @click="togglePickMode">{{ pickMode ? '退出选择' : '多选' }}</button>
      </div>

      <div v-if="pickMode" class="row batch-bar">
        <span class="small muted">已选 {{ selected.length }} 个</span>
        <button class="btn sm" :disabled="!selected.length" @click="bulkStatus('existing')">设为沿用现图</button>
        <button class="btn sm" :disabled="!selected.length" @click="bulkStatus('need_image')">设为需出图</button>
        <button class="btn sm" :disabled="!selected.length" @click="bulkStatus('optional')">设为可选</button>
        <button class="btn sm ghost" :disabled="!selected.length" @click="selected = []">清空</button>
        <span class="grow"></span>
        <span class="hint" style="margin:0">只改参考图策略，不会删除图片</span>
      </div>

      <div v-if="batchInfo" class="batch-line" :class="{ running: batchRunning }">
        <template v-if="batchRunning">
          <span class="spin"></span>
          <b>一键生图进行中</b>
          <span class="pill">{{ batchInfo.doneCount + batchInfo.failedCount }} / {{ batchInfo.total }}</span>
          <span v-if="batchRunningItem" class="small">正在生成 <b>{{ batchRunningItem.key }}</b><span v-if="batchRunningItem.name"> {{ batchRunningItem.name }}</span> · {{ batchRunningItem.progress || 0 }}%</span>
          <span v-else-if="batchInfo.current" class="small">正在准备 {{ batchInfo.current }}…</span>
          <span class="faint small">{{ batchInfo.cancelRequested ? '取消中（等当前这张结束）…' : '服务端串行排队，刷新/关掉页面也会继续' }}</span>
          <span class="grow"></span>
          <span class="small muted mono">{{ batchPercent }}%</span>
          <button class="btn xs" :disabled="!!batchInfo.cancelRequested || cancelling" @click="cancelBatch">
            <span v-if="cancelling" class="spin"></span>{{ (cancelling || batchInfo.cancelRequested) ? '取消中…' : '取消' }}
          </button>
        </template>
        <template v-else>
          <StatusBadge :tone="batchInfo.status === 'done' ? (batchInfo.failedCount ? 'warn' : 'ok') : (batchInfo.status === 'cancelled' ? 'muted' : 'err')"
                       :label="batchInfo.status === 'done' ? (batchInfo.failedCount ? '完成（有失败）' : '已完成') : (batchInfo.status === 'cancelled' ? '已取消' : '已中断')" />
          <span class="small">上次一键生图：成功 {{ batchInfo.doneCount }} 个{{ batchInfo.failedCount ? `，失败 ${batchInfo.failedCount} 个` : '' }}</span>
          <span v-if="batchInfo.skippedNote" class="faint small">{{ batchInfo.skippedNote }}</span>
          <span v-if="batchInfo.error" class="job-err" style="margin:0">{{ batchInfo.error }}</span>
        </template>
        <div v-if="batchRunning && batchInfo.total" class="bar batch-line-bar"><i :style="{ width: Math.max(2, batchPercent) + '%' }"></i></div>
        <details v-if="batchFailedItems.length" class="batch-fails">
          <summary class="small">查看 {{ batchFailedItems.length }} 个失败项</summary>
          <div v-for="it in batchFailedItems" :key="it.key" class="small"><b>{{ it.key }}</b> {{ it.name || '' }}：{{ it.error || '失败' }}</div>
        </details>
      </div>
    </div>

    <details class="project-settings speakers-fold">
      <summary>
        <span class="card-title" role="heading" aria-level="2">说话人</span>
        <span class="muted small truncate" style="max-width:60%">{{ speakersDraft || '未设置' }}</span>
        <span class="grow"></span>
        <Icon class="chev" name="chevron-down" :size="14" />
      </summary>
      <div class="ps-body speakers-body">
        <div class="row">
          <input class="inp" style="flex:1;min-width:200px" v-model="speakersDraft"
                 placeholder="S1=赵云、S2=曹操（用顿号分隔，格式 S编号=名字）" @blur="saveSpeakers" @keyup.enter="saveSpeakers" />
          <span class="hint" style="margin:0">分镜台词里的 (S1) 与后续配音对应这里</span>
        </div>
      </div>
    </details>

    <div v-if="!total" class="card">
      <div class="empty">
        还没有资产。先在「分镜」页生成某场分镜，系统会自动提取人物 C / 道具 P / 场景 SC 资产；<br />
        回到这里绑定主参考图或按提示词生图，再去「出片」页生成成片。
      </div>
    </div>

    <div v-else-if="!visibleCount" class="card">
      <div class="empty">
        没有符合条件的资产。
        <button class="btn sm" style="margin-left:8px" @click="clearFilters">清除筛选</button>
      </div>
    </div>

    <template v-for="g in visibleGroups" :key="g.key">
      <div v-if="g.items.length || filter === g.key" class="asset-group">
        <div class="asset-group-title">
          <span>{{ g.label }}</span>
          <span class="tag">{{ g.items.length }}<template v-if="g.items.length !== g.allCount"> / {{ g.allCount }}</template></span>
          <span class="faint small">{{ g.hint }}</span>
        </div>
        <div v-if="!g.items.length" class="empty" style="padding:12px">暂无{{ g.label.replace('资产', '') }}资产</div>
        <div v-else class="asset-grid">
          <div v-for="a in g.items" :key="a.code" class="asset-tile"
               :class="{ bound: !!a.picked, running: isImgRunning(a), selected: inSelection(a) }"
               role="button" tabindex="0" :aria-label="`查看 ${a.code} ${a.name || ''}`"
               @click="openDetail(a)" @keydown.enter="openDetail(a)">
            <div class="asset-tile-pic">
              <img v-if="a.picked" :src="imgUrl(a.picked, 360)" loading="lazy" decoding="async" alt="" />
              <div v-else class="asset-tile-empty"><Icon name="image" :size="22" /><span>未绑图</span></div>

              <div v-if="isImgRunning(a)" class="asset-tile-progress">
                <span class="spin"></span>
                <span>{{ jobFor(a)?.progress != null ? jobFor(a)!.progress + '%' : '生图中…' }}</span>
                <div class="bar"><i :style="{ width: Math.max(3, jobFor(a)?.progress || 0) + '%' }"></i></div>
              </div>
              <div v-else-if="jobFor(a)?.status === 'failed'" class="asset-tile-fail" :title="jobFor(a)?.error || ''">
                <Icon name="alert" :size="12" />生图失败
              </div>

              <button v-if="a.picked" class="btn ghost icon xs asset-zoom" title="查看大图" aria-label="查看大图"
                      @click.stop="viewImage(a, a.picked)"><Icon name="eye" :size="13" /></button>
              <label v-if="pickMode" class="asset-check" title="选择该资产" @click.stop>
                <input type="checkbox" :checked="inSelection(a)" @change="toggleSelect(a)" />
              </label>
              <span class="asset-tile-code">{{ a.code }}</span>
              <span v-if="a.picked" class="asset-tile-bound" title="主参考图已绑定"><Icon name="check" :size="12" /></span>
            </div>
            <div class="asset-tile-body">
              <div class="asset-tile-name truncate" :title="a.name">{{ a.name || '未命名' }}</div>
              <div class="asset-tile-meta">
                <StatusBadge :tone="toneOfStatus(a.status)" :label="ST_CN[a.status] || a.status" :dot="false" />
                <span class="small" :class="a.picked ? 'asset-bound-txt' : 'muted'">{{ a.picked ? '已绑主图' : '未绑图' }}</span>
              </div>
              <div class="asset-tile-actions" @click.stop>
                <button class="btn xs" :disabled="batchRunning || isImgRunning(a) || !a.image_prompt" @click="genAsset(a)">
                  <span v-if="isImgRunning(a)" class="spin"></span><Icon v-else name="sparkles" :size="12" />生图
                </button>
              </div>
            </div>
          </div>
        </div>
      </div>
    </template>

    <div v-if="total" class="outline-foot asset-next-foot">
      <span class="hint" style="margin:0">下一步：去「出片」页按分镜和资产主图生成视频</span>
      <span class="grow"></span>
      <span class="small muted">已有成片 {{ readyAllCount }} / {{ story.allShots.length }}</span>
      <button class="btn primary" @click="router.push('/produce')">去「出片」页 <Icon name="chevron-right" :size="14" /></button>
    </div>

    <Drawer v-if="detailAsset" :title="`${detailAsset.code} · ${detailAsset.name || '未命名资产'}`" :width="520" @close="closeDetail">
      <div class="asset-detail">
        <div class="asset-detail-top">
          <div class="asset-detail-pic" :class="{ bound: !!detailAsset.picked }"
               @click="detailAsset.picked ? viewImage(detailAsset, detailAsset.picked) : openPick(detailAsset)">
            <img v-if="detailAsset.picked" :src="imgUrl(detailAsset.picked, 720)" decoding="async" alt="" />
            <div v-else class="asset-tile-empty"><Icon name="image" :size="26" /><span>未绑主参考图<br />点击选图</span></div>
            <span v-if="detailAsset.picked" class="pic-zoom">看大图</span>
            <div v-if="isImgRunning(detailAsset)" class="asset-tile-progress">
              <span class="spin"></span>
              <span>{{ jobFor(detailAsset)?.progress != null ? jobFor(detailAsset)!.progress + '%' : '生图中…' }}</span>
              <div class="bar"><i :style="{ width: Math.max(3, jobFor(detailAsset)?.progress || 0) + '%' }"></i></div>
            </div>
          </div>
          <div class="asset-detail-info">
            <div class="field">
              <label class="lbl">名称</label>
              <input class="inp" v-model="detailAsset.name" placeholder="资产名称" @input="story.saveAssets()" />
            </div>
            <div class="field">
              <label class="lbl">参考图策略</label>
              <select class="inp" :value="detailAsset.status" @change="setStatus(detailAsset, ($event.target as HTMLSelectElement).value)">
                <option v-for="o in ST_OPTIONS" :key="o.v" :value="o.v">{{ o.label }}</option>
              </select>
            </div>
            <div class="row" style="gap:6px">
              <span class="status-badge" :class="detailAsset.picked ? 'ok' : ''"><i class="sb-dot"></i>{{ detailAsset.picked ? '主参考图已绑定' : '未绑主参考图' }}</span>
              <span v-if="detailAsset.appears" class="faint small truncate" style="max-width:180px" :title="detailAsset.appears">出现：{{ detailAsset.appears }}</span>
            </div>
            <div class="row" style="margin-top:10px;gap:6px;flex-wrap:wrap">
              <button class="btn sm" @click="openPick(detailAsset)"><Icon name="image" :size="13" />选图</button>
              <button class="btn sm primary" :disabled="batchRunning || isImgRunning(detailAsset) || !detailAsset.image_prompt" @click="genAsset(detailAsset)">
                <span v-if="isImgRunning(detailAsset)" class="spin"></span><Icon v-else name="sparkles" :size="13" />
                {{ isImgRunning(detailAsset) ? '生图中…' : '生图' }}
              </button>
              <button class="btn sm" :disabled="!detailAsset.picked || batchRunning || isImgRunning(detailAsset)" @click="genAsset(detailAsset, true)"
                      :title="wb.imageProvider() === 'tela' ? '带主图作参考再生成一张（自动设为主图）' : 'z-image 为文生图，不支持参考图'">
                <Icon name="refresh" :size="13" />拿主图再生成
              </button>
              <button class="btn sm" :disabled="openingGen[detailAsset.code]" title="去片场微调提示词 / 参考图 / 参数后再出图" @click="openInGen(detailAsset)">
                <span v-if="openingGen[detailAsset.code]" class="spin"></span><Icon v-else name="palette" :size="13" />片场出图
              </button>
            </div>
          </div>
        </div>

        <div v-if="jobFor(detailAsset)" class="job-strip" style="margin-top:12px">
          <template v-if="jobFor(detailAsset)!.status === 'running'">
            <div class="job-line">
              <span class="spin"></span>
              <span>生图中 {{ jobFor(detailAsset)!.progress }}%</span>
              <span v-if="jobFor(detailAsset)!.elapsed != null">· {{ jobFor(detailAsset)!.elapsed }}s</span>
              <span class="truncate">{{ jobFor(detailAsset)!.stage || '' }}</span>
            </div>
            <div class="bar"><i :style="{ width: Math.max(2, jobFor(detailAsset)!.progress || 0) + '%' }"></i></div>
          </template>
          <div v-else class="job-err">生图失败：{{ jobFor(detailAsset)!.error || '未知错误' }}</div>
        </div>

        <div class="field" style="margin-top:14px">
          <div class="row" style="justify-content:space-between">
            <label class="lbl" style="margin:0">生图提示词 image_prompt</label>
            <div class="row" style="gap:6px">
              <ViewModeToggle v-model:editing="promptEditing" aria-label="提示词视图" />
              <button class="btn xs ghost" :disabled="!detailAsset.image_prompt" @click="cp(detailAsset.image_prompt)"><Icon name="copy" :size="12" />复制</button>
            </div>
          </div>
          <template v-if="promptEditing">
            <textarea class="inp" rows="6" v-model="detailAsset.image_prompt"
                      placeholder="描述资产外观；风格锚句会自动加在最前面" @input="story.saveAssets()"></textarea>
            <div class="hint">点「生图」直接出图，完成后自动设为主图；风格锚句由项目设置自动拼接。</div>
          </template>
          <template v-else>
            <div v-if="promptParas(detailAsset.image_prompt).length" class="prompt-read">
              <p v-for="(p, i) in promptParas(detailAsset.image_prompt)" :key="i">{{ p }}</p>
            </div>
            <div v-else class="prompt-empty muted">还没有提示词。切到「编辑」填写，或点「片场出图」去片场微调。</div>
            <div class="hint">点「生图」直接出图，完成后自动设为主图；风格锚句由项目设置自动拼接。</div>
          </template>
        </div>
        <template v-if="promptEditing">
          <div class="field">
            <label class="lbl">负面提示词 negative（可空）</label>
            <textarea class="inp" rows="2" v-model="detailAsset.negative" @input="story.saveAssets()"></textarea>
          </div>
          <div class="field">
            <label class="lbl">备注 / 锁定要点 notes</label>
            <textarea class="inp" rows="2" v-model="detailAsset.notes" @input="story.saveAssets()"></textarea>
          </div>
        </template>
        <template v-else>
          <div v-if="(detailAsset.negative || '').trim()" class="field">
            <label class="lbl">负面提示词 negative</label>
            <p class="prompt-read">{{ detailAsset.negative }}</p>
          </div>
          <div v-if="(detailAsset.notes || '').trim()" class="field">
            <label class="lbl">备注 / 锁定要点 notes</label>
            <p class="prompt-read">{{ detailAsset.notes }}</p>
          </div>
          <div v-if="!(detailAsset.negative || '').trim() && !(detailAsset.notes || '').trim()" class="hint" style="margin-bottom:10px">
            负面提示词 / 备注还没有填写，切到「编辑」可补充。
          </div>
        </template>

        <div class="field">
          <label class="lbl">已绑定图片（{{ (detailAsset.images || []).length }}）</label>
          <div class="thumbs hist-thumbs">
            <div v-for="iid in detailAsset.images || []" :key="iid" class="thumb-card" :class="{ on: detailAsset.picked === iid }">
              <div class="thumb-sm" :class="{ on: detailAsset.picked === iid }" title="点击查看大图" @click="viewImage(detailAsset, iid)">
                <img :src="imgUrl(iid, 200)" alt="" loading="lazy" decoding="async" />
                <button class="x" title="解绑" @click.stop="unbind(detailAsset, iid)">×</button>
              </div>
              <button class="thumb-info" :class="{ on: detailAsset.picked === iid }"
                      :title="detailAsset.picked === iid ? '当前主参考图' : '选为这张主参考图'"
                      @click="pickMain(detailAsset, iid)">
                <span class="ti-main">{{ detailAsset.picked === iid ? '当前主图' : '选为这张' }}</span>
                <span class="ti-sub">{{ imageMetaText(iid) }}</span>
              </button>
            </div>
            <button class="thumb-add" title="从图库选图绑定" @click="openPick(detailAsset)"><Icon name="plus" :size="16" /></button>
          </div>
          <div v-if="!(detailAsset.images || []).length" class="hint">还没有绑定图片。点「选图」从图片库挑一张，或点「生图」直接出图并自动设为主图。</div>
        </div>
      </div>
    </Drawer>

    <ImagePickerModal v-if="pickFor" :code="pickFor.code" :name="pickFor.name" :picked="pickFor.picked" :busy="picking"
                      @close="pickFor = null" @pick="pick" @generate="genAsset(pickFor!, false); pickFor = null" />

    <Modal v-if="viewImg" :title="viewImg.title" wide @close="viewImg = null">
      <template #head>
        <a class="btn sm" :href="viewImg.origUrl" target="_blank" rel="noopener">新窗口打开原图</a>
      </template>
      <div class="asset-viewer">
        <img :src="viewImg.url" class="preview-img" decoding="async" alt="" />
        <div class="preview-meta" style="margin-top:10px;margin-bottom:0">
          <span>{{ viewImg.sub }}</span>
        </div>
      </div>
    </Modal>
  </div>
</template>