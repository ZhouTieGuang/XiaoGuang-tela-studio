<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, reactive, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useAppStore } from '@/stores/app'
import { useStoryStore, type Scene, type Shot } from '@/stores/story'
import { useWorkbenchStore, DUR_SECONDS, DURS, SIZES, IMG_SIZES, FPS, REF_LIMITS } from '@/stores/workbench'
import { fmtBytes, fmtDur, promptBrief } from '@/util'
import { toast } from '@/toast'
import Icon from '@/components/Icon.vue'
import Modal from '@/components/Modal.vue'
import PageHeader from '@/components/PageHeader.vue'
import StatusBadge from '@/components/StatusBadge.vue'
import { translatePreview } from '@/api'

const app = useAppStore()
const story = useStoryStore()
const wb = useWorkbenchStore()
const route = useRoute()
const router = useRouter()
const firstFrameUrl = computed(() => {
  if (!wb.firstFrameIid) return ''
  const it = wb.images.find(x => x.id === wb.firstFrameIid)
  return wb.imageThumb(it || { id: wb.firstFrameIid }, 360)
})
/** 参考素材缩略图：本地 blob 直接显示；草稿恢复的远端文件走服务端 w=320 缩略图（提交时仍用原图） */
function refThumb(r: any) {
  if (!r || r.kind !== 'image') return ''
  const u = String(r.url || '')
  if (u.startsWith('blob:') || u.startsWith('data:')) return u
  return u + (u.includes('?') ? '&' : '?') + 'w=320&v=' + (r.bytes || 0)
}
const SAMPLER_OPTIONS = ['euler', 'lcm', 'piflow', 'res_multistep', 'res_2s', 'er_sde', 'euler_ancestral', 'dpmpp_2m', 'dpmpp_2m_sde', 'dpmpp_3m_sde']

/* ---------- 预填（从资产页 / 分镜页跳过来） ---------- */
onMounted(async () => {
  if (!story.project || story.project.id !== app.activeId) {
    try { await story.load() } catch {}
  }
  const q = route.query
  const pf = String(q.prefill || '')
  if (pf === 'asset' || pf === 'shot') {
    try {
      await wb.applyPrefill(pf, String(q.code || ''), String(q.id || ''))
    } catch (e: any) {
      toast('预填失败：' + e.message, 'err')
    }
    router.replace({ path: '/gen' })
  }
  if (wb.mode === 'image') wb.loadImages()
})

/* ---------- 计时（任务台剩余时间） ---------- */
const nowTick = ref(Date.now())
let clockTimer = 0
onMounted(() => { clockTimer = window.setInterval(() => { nowTick.value = Date.now() }, 1000) })
onUnmounted(() => clearInterval(clockTimer))

/* ---------- 提示词 ---------- */
const promptLen = computed(() => (wb.form.prompt || '').trim().length)
function onPromptInput() { wb.scheduleDraftSave() }

/* 英文发送稿只读预览：项目里始终中文编辑，提交模型前由后端强制翻译并校验结构 */
const enPreview = reactive({
  open: false, loading: false, error: '', text: '', kind: '' as 'video' | 'image' | '',
  cached: 0, translated: 0, sourcePrompt: '',
})
async function openEnPreview() {
  const prompt = (wb.form.prompt || '').trim()
  if (!prompt) { toast('提示词为空', 'err'); return }
  const kind: 'video' | 'image' = wb.mode === 'image' ? 'image' : 'video'
  let owner: any = { type: 'gen' }
  if (kind === 'image' && assetCtx.value) {
    owner = { type: 'asset', code: assetCtx.value.code, project: assetCtx.value.project || app.activeId || '' }
  } else if (kind === 'video' && shotCtx.value) {
    owner = { type: 'shot', shot: shotCtx.value.shot, project: shotCtx.value.project || app.activeId || '' }
  } else if (app.activeId) {
    owner = { type: 'gen', project: app.activeId }
  }
  enPreview.open = true
  enPreview.loading = true
  enPreview.error = ''
  enPreview.text = ''
  enPreview.kind = kind
  enPreview.sourcePrompt = prompt
  try {
    const r: any = await translatePreview({
      kind, prompt, owner,
      has_first_frame: kind === 'video' && !!wb.firstFrameIid,
    })
    if (enPreview.sourcePrompt !== prompt || enPreview.kind !== kind) return // 请求返回时提示词已改，丢弃旧结果
    enPreview.text = String(r?.prompt_en || '')
    enPreview.cached = Number(r?.cached || 0)
    enPreview.translated = Number(r?.translated || 0)
  } catch (e: any) {
    if (enPreview.sourcePrompt === prompt) enPreview.error = e?.message || '翻译失败'
  } finally {
    if (enPreview.sourcePrompt === prompt) enPreview.loading = false
  }
}
const promptChangedSincePreview = computed(() =>
  !!enPreview.text && enPreview.kind === (wb.mode === 'image' ? 'image' : 'video')
  && enPreview.sourcePrompt !== (wb.form.prompt || '').trim())
async function copyEnPreview() {
  try {
    await navigator.clipboard.writeText(enPreview.text || '')
    toast('已复制英文发送稿', 'ok')
  } catch { toast('复制失败，请手动选中复制', 'err') }
}

/* ---------- 提示词框高度：宽屏下与左列（参考素材 + 生成参数）对齐 ---------- */
const sideEl = ref<HTMLElement | null>(null)
const composeEl = ref<HTMLElement | null>(null)
const promptEl = ref<HTMLTextAreaElement | null>(null)
const promptMinH = ref(0)
let promptRO: ResizeObserver | null = null
let promptRaf = 0
const RECENT_IMAGE_LIMIT = 12
const recentImages = computed(() => [...wb.images]
  .sort((a, b) => Number(b.createdAt || b.mtime || 0) - Number(a.createdAt || a.mtime || 0))
  .slice(0, RECENT_IMAGE_LIMIT))
const imagesRefreshing = ref(false)
async function refreshImages() {
  if (imagesRefreshing.value) return
  imagesRefreshing.value = true
  try { await wb.loadImages() } finally { imagesRefreshing.value = false }
}
function syncPromptHeight() {
  if (!sideEl.value || !composeEl.value || !promptEl.value) return
  if (window.innerWidth <= 1024) {
    promptMinH.value = 0
    return
  }
  const sideH = sideEl.value.offsetHeight
  const overhead = composeEl.value.offsetHeight - promptEl.value.offsetHeight
  const target = Math.max(320, Math.min(1200, Math.round(sideH - overhead)))
  if (Math.abs(target - promptMinH.value) >= 2) promptMinH.value = target
}
function schedulePromptHeight() {
  cancelAnimationFrame(promptRaf)
  promptRaf = requestAnimationFrame(syncPromptHeight)
}
onMounted(() => {
  nextTick(schedulePromptHeight)
  if (typeof ResizeObserver !== 'undefined') {
    promptRO = new ResizeObserver(schedulePromptHeight)
    if (sideEl.value) promptRO.observe(sideEl.value)
    if (composeEl.value) promptRO.observe(composeEl.value)
  }
  window.addEventListener('resize', schedulePromptHeight)
})
onUnmounted(() => {
  cancelAnimationFrame(promptRaf)
  window.removeEventListener('resize', schedulePromptHeight)
  promptRO?.disconnect()
  promptRO = null
})
watch(() => wb.mode, (m) => {
  if (m === 'image') wb.loadImages()
  nextTick(schedulePromptHeight)
})
watch(() => [wb.refs.length, wb.firstFrameIid], () => nextTick(schedulePromptHeight))

/* ---------- 参考素材 ---------- */
const fileInput = ref<HTMLInputElement | null>(null)
const replaceInput = ref<HTMLInputElement | null>(null)
const replaceId = ref('')
const dropHot = ref(false)

function pickFiles() { fileInput.value?.click() }
function onFileChange(e: Event) {
  const inp = e.target as HTMLInputElement
  if (inp.files && inp.files.length) wb.addFiles(inp.files)
  inp.value = ''
}
function onDrop(e: DragEvent) {
  dropHot.value = false
  const files = e.dataTransfer && e.dataTransfer.files
  if (files && files.length) wb.addFiles(files)
}
function askReplace(id: string) { replaceId.value = id; replaceInput.value?.click() }
function onReplaceChange(e: Event) {
  const inp = e.target as HTMLInputElement
  const f = inp.files && inp.files[0]
  if (f && replaceId.value) wb.replaceRefFile(replaceId.value, f)
  inp.value = ''
  replaceId.value = ''
}
function clearRefs() {
  if (!wb.refs.length) return
  wb.clearRefs()
  toast('已清空参考素材（提示词里的 <Picture N> 需要自己手动删）')
}

/* ---------- 参数 ---------- */
const durOptions = computed(() => {
  const arr = DUR_SECONDS.map((sec, i) => ({ frames: DURS[i], label: `${sec} 秒 · ${DURS[i]} 帧` }))
  if (!arr.some(o => o.frames === Number(wb.form.frames))) {
    arr.push({ frames: Number(wb.form.frames), label: `${(Number(wb.form.frames) / FPS).toFixed(1)} 秒 · ${wb.form.frames} 帧（当前）` })
  }
  return arr
})
const videoSizeGroups = computed(() => {
  const groups: { label: string; items: { k: string; label: string }[] }[] = []
  for (const s of SIZES) {
    let g = groups.find(x => x.label === s.group)
    if (!g) { g = { label: s.group, items: [] }; groups.push(g) }
    g.items.push({ k: s.k, label: s.label })
  }
  const known = new Set(SIZES.map(s => s.k))
  const extra: { k: string; label: string }[] = []
  for (const k of wb.customSizes.video) if (!known.has(k)) extra.push({ k, label: k.replace('x', '×') + ' · 自定义' })
  if (wb.form.size && !known.has(wb.form.size) && !extra.some(x => x.k === wb.form.size)) {
    extra.push({ k: wb.form.size, label: String(wb.form.size).replace('x', '×') + ' · 当前' })
  }
  if (extra.length) groups.push({ label: '自定义分辨率', items: extra })
  return groups
})
const imageSizeOptions = computed(() => {
  const arr = IMG_SIZES.map(s => ({ k: s.k, label: s.label }))
  for (const k of wb.customSizes.image) if (!arr.some(x => x.k === k)) arr.push({ k, label: k.replace('x', '×') + ' · 自定义' })
  if (wb.imgParams.size && !arr.some(x => x.k === wb.imgParams.size)) arr.push({ k: wb.imgParams.size, label: String(wb.imgParams.size).replace('x', '×') + ' · 自定义' })
  return arr
})
const isCustomVideo = computed(() => wb.customSizes.video.includes(wb.form.size))
const isCustomImage = computed(() => wb.customSizes.image.includes(wb.imgParams.size))

const customModal = reactive({
  open: false, mode: 'video' as 'video' | 'image', w: 1344, h: 768, save: true,
})
function openCustomSize(m: 'video' | 'image') {
  const cur = m === 'video' ? wb.form.size : wb.imgParams.size
  const mm = /^(\d+)x(\d+)$/.exec(String(cur))
  customModal.mode = m
  customModal.w = mm ? +mm[1] : (m === 'video' ? 1344 : 1024)
  customModal.h = mm ? +mm[2] : (m === 'video' ? 768 : 1024)
  customModal.save = true
  customModal.open = true
}
function confirmCustomSize() {
  const w = Math.round(+customModal.w), h = Math.round(+customModal.h)
  if (!w || !h || w < 64 || h < 64) { toast('宽高至少 64', 'err'); return }
  if (w % 32 || h % 32) { toast('宽高必须是 32 的倍数（如 1024×576、768×1344）', 'err'); return }
  if (w > 4096 || h > 4096) { toast('宽高不要超过 4096', 'err'); return }
  if (customModal.mode === 'image' && isComfy.value && (w > 2048 || h > 2048)) { toast('ComfyUI · z-image 单边最大 2048（建议 1024 左右）', 'err'); return }
  const k = `${w}x${h}`
  if (customModal.save) wb.addCustomSize(customModal.mode, k)
  if (customModal.mode === 'video') wb.setVideoSize(k, true)
  else wb.imgParams.size = k
  customModal.open = false
  toast('已使用分辨率 ' + k.replace('x', '×') + (customModal.save ? '，并保存到常用' : ''), 'ok')
}
function onVideoSizeChange(e: Event) {
  const el = e.target as HTMLSelectElement
  const v = el.value
  if (v === '__custom__') { el.value = wb.form.size; openCustomSize('video'); return }
  wb.setVideoSize(v)
}
function onImageSizeChange(e: Event) {
  const el = e.target as HTMLSelectElement
  const v = el.value
  if (v === '__custom__') { el.value = wb.imgParams.size; openCustomSize('image'); return }
  wb.imgParams.size = v
}
function randSeed() {
  const s = Math.floor(Math.random() * 1000000)
  if (wb.mode === 'image') wb.imgParams.seed = s
  else wb.form.seed = s
}

/* ---------- 生成状态 ---------- */
const isComfy = computed(() => wb.imageProvider() === 'comfyui')
const genImgJob = computed(() => wb.imageJobs.find(j => (j.owner || {}).type === 'gen' && j.status === 'running') || null)
const canGen = computed(() => {
  if (wb.switching) return false
  const img = wb.mode === 'image'
  if (img && isComfy.value) return !wb.imgBusy && !wb.busy && !(app.server.health && app.server.health.jobs_in_progress > 0)
  if (app.server.phase !== 'ready') return false
  if (img) return !wb.imgBusy && !wb.busy && !(app.server.health && app.server.health.jobs_in_progress > 0)
  return !wb.busy && !wb.imgBusy
})
const genLabel = computed(() => {
  if (wb.switching) return '正在切换模型…'
  const img = wb.mode === 'image'
  const busy = img ? wb.imgBusy : wb.busy
  if (busy) return img ? '生成图片中…' : '提交中…'
  if (img && isComfy.value) {
    if (app.server.health && app.server.health.jobs_in_progress > 0) return '视频任务进行中…'
    return '生成图片（ComfyUI · z-image）'
  }
  if (app.server.phase !== 'ready') return '服务未就绪（先启动 tela serve）'
  if (img && app.server.health && app.server.health.jobs_in_progress > 0) return '视频任务进行中…'
  return img ? '生成图片' : '生成'
})
function onGenerate() {
  if (wb.mode === 'image') wb.generateImage()
  else wb.generateVideo()
}
const syncingShot = ref(false)
async function syncShotNow() {
  if (!shotCtx.value || syncingShot.value || wb.busy || wb.imgBusy) return
  syncingShot.value = true
  try {
    const r = await wb.syncShotToStoryboard()
    await wb.saveDraftNow()
    if (r.refsSynced) toast(`已写回 ${shotCtx.value.shot}：提示词与参考图已更新到分镜`, 'ok')
    else toast(`已写回 ${shotCtx.value.shot} 提示词；有参考图未写入分镜参考槽`, 'err')
  } catch (e: any) {
    toast('写回分镜失败：' + e.message, 'err')
  } finally {
    syncingShot.value = false
  }
}

const servedLine = computed(() => {
  const ck = wb.servedCheckpoint()
  if (!ck) return '未加载模型'
  const m = wb.servedMode()
  return ck.replace(/\.safetensors$/, '') + '（' + (m === 'image' ? '图片模型' : '视频模型') + '）'
})
const srvDot = computed(() => {
  const p = app.server.phase
  if (p === 'ready') return app.server.health && app.server.health.jobs_in_progress ? 'busy' : 'on'
  if (p === 'starting') return 'busy'
  return 'off'
})

/* ---------- 任务 / 图片 / 归档 ---------- */
const shotCtx = computed(() => {
  const c = wb.prefillCtx
  return c && c.type === 'shot' && wb.mode === 'video' ? c : null
})
const assetCtx = computed(() => {
  const c = wb.prefillCtx
  return c && c.type === 'asset' && wb.mode === 'image' ? c : null
})
const assetInfo = computed(() => assetCtx.value ? story.findAsset(assetCtx.value.code) : null)
const assetPicked = computed(() => String(assetInfo.value?.picked || ''))
const assetMainInRefs = computed(() => {
  const iid = assetPicked.value
  const code = assetCtx.value?.code || ''
  if (!iid) return false
  return wb.refs.some(r => r.kind === 'image' && (String(r.iid || '') === iid || (!!code && String(r.asset || '').toUpperCase() === code.toUpperCase())))
})
function addAssetMainAsRef() {
  const iid = assetPicked.value
  if (!iid) return
  if (assetMainInRefs.value) { toast('当前主参考图已在参考素材里', 'ok'); return }
  wb.addImageAsRef({ id: iid, mtime: 0 })
}

/* ---------- 片场镜头上下文切换栏（场次 / 镜头 / 上一镜 / 下一镜） ---------- */
const scenes = computed<Scene[]>(() => story.project?.scenes || [])
const pickSceneId = ref('')
const pickShotId = ref('')
const switchingShot = ref(false)
const switchConfirm = reactive({ open: false, to: '' })
const ctxShotInfo = computed(() => {
  const sid = shotCtx.value?.shot ? String(shotCtx.value.shot).toUpperCase() : ''
  if (!sid) return null
  for (const sc of scenes.value) {
    const shots = sc.shots || []
    const index = shots.findIndex(s => String(s.id || '').toUpperCase() === sid)
    if (index >= 0) return { scene: sc, shot: shots[index], index, shots }
  }
  return null
})
const pickShots = computed<Shot[]>(() => scenes.value.find(s => s.id === pickSceneId.value)?.shots || [])
const pickShotPlaceholder = computed(() => {
  if (!pickSceneId.value) return scenes.value.length ? '先选场次' : '暂无镜头'
  if (!pickShots.value.length) return '本场暂无镜头'
  return '选择镜头'
})
function shotDone(s: Shot): boolean {
  const media: any = (story.project?.shot_media || {})[s.id] || {}
  return !!(media.picked || (Array.isArray(media.videos) && media.videos.length))
}
function sceneOptionLabel(sc: Scene): string {
  const n = (sc.shots || []).length
  return `${sc.id}${sc.title ? ' · ' + sc.title : ''}（${n} 镜）`
}
function shotOptionLabel(s: Shot): string {
  return `${s.id}${s.title ? ' · ' + s.title : ''} · ${shotDone(s) ? '已成片' : '未成片'}`
}
function syncPickerToContext() {
  const info = ctxShotInfo.value
  if (info) {
    pickSceneId.value = info.scene.id
    pickShotId.value = String(info.shot.id || '').toUpperCase()
  } else {
    pickSceneId.value = ''
    pickShotId.value = ''
  }
}
watch(
  () => [shotCtx.value?.project || '', shotCtx.value?.shot || '', story.project?.id || ''],
  () => syncPickerToContext(),
  { immediate: true },
)
const prevShotId = computed(() => {
  const info = ctxShotInfo.value
  if (!info || info.index <= 0) return ''
  return String(info.shots[info.index - 1]?.id || '').toUpperCase()
})
const nextShotId = computed(() => {
  const info = ctxShotInfo.value
  if (!info || info.index >= info.shots.length - 1) return ''
  return String(info.shots[info.index + 1]?.id || '').toUpperCase()
})
const switchTargetLabel = computed(() => {
  const sid = String(switchConfirm.to || '').toUpperCase()
  if (!sid) return sid
  for (const sc of scenes.value) {
    for (const sh of sc.shots || []) {
      if (String(sh.id || '').toUpperCase() === sid) return `${sc.id} / ${sh.id}${sh.title ? ' · ' + sh.title : ''}`
    }
  }
  return sid
})
function canSwitchShot(): boolean {
  return !(wb.busy || wb.imgBusy || wb.switching || wb.tailBusy || syncingShot.value || switchingShot.value)
}
function onPickSceneChange() {
  if (pickSceneId.value === ctxShotInfo.value?.scene.id) {
    pickShotId.value = shotCtx.value?.shot ? String(shotCtx.value.shot).toUpperCase() : ''
  } else {
    pickShotId.value = ''
  }
}
function onPickShotChange() {
  const target = String(pickShotId.value || '').toUpperCase()
  if (!target) return
  if (target === String(shotCtx.value?.shot || '').toUpperCase()) {
    syncPickerToContext()
    return
  }
  void requestSwitchShot(target)
}
function cancelSwitch() {
  switchConfirm.open = false
  switchConfirm.to = ''
  syncPickerToContext()
}
async function requestSwitchShot(target: string) {
  const sid = String(target || '').toUpperCase()
  if (!sid) return
  if (sid === String(shotCtx.value?.shot || '').toUpperCase()) {
    syncPickerToContext()
    return
  }
  if (!canSwitchShot()) {
    toast('当前正在提交或同步，稍后再切换镜头', 'err')
    syncPickerToContext()
    return
  }
  if (wb.shotDirty && shotCtx.value) {
    switchConfirm.open = true
    switchConfirm.to = sid
    return
  }
  await doSwitchShot(sid, 'discard')
}
async function confirmSwitch(mode: 'write' | 'discard') {
  const target = switchConfirm.to
  if (!target) return
  switchConfirm.open = false
  switchConfirm.to = ''
  await doSwitchShot(target, mode)
}
async function doSwitchShot(target: string, mode: 'write' | 'discard') {
  if (switchingShot.value || !canSwitchShot()) return
  switchingShot.value = true
  try {
    if (mode === 'write' && shotCtx.value) {
      const cur = shotCtx.value.shot
      syncingShot.value = true
      try {
        const r = await wb.syncShotToStoryboard()
        if (!r.refsSynced) throw new Error('有参考图未写入分镜参考槽')
        await wb.saveDraftNow()
        toast(`已写回 ${cur}：提示词与参考图已更新到分镜`, 'ok')
      } catch (e: any) {
        toast('写回分镜失败：' + (e?.message || e), 'err')
        syncPickerToContext()
        return
      } finally {
        syncingShot.value = false
      }
    }
    await wb.applyPrefill('shot', '', target)
  } catch (e: any) {
    toast('切换镜头失败：' + (e?.message || e), 'err')
  } finally {
    switchingShot.value = false
    syncPickerToContext()
  }
}
const tailChecked = computed(() => !!wb.tailSelected)
const tailDisabled = computed(() => {
  if (!shotCtx.value || wb.mode !== 'video') return true
  if (wb.tailBusy || wb.busy || wb.imgBusy) return true
  if (tailChecked.value) return false
  return !wb.tailSourceShot
})
const tailHint = computed(() => {
  if (wb.tailBusy) return '正在同步提示词和参考槽…'
  if (tailChecked.value) {
    return wb.tailSourceReady
      ? `${wb.tailSourceShot || '上一镜'} 尾帧作为第 0 帧硬首帧`
      : `已勾选，但 ${wb.tailSourceShot || '上一镜'} 还没有可用成片尾帧`
  }
  if (!wb.tailSourceShot) return '本场第一镜，没有上一镜可承接'
  if (!wb.tailSourceReady) return `上一镜 ${wb.tailSourceShot} 还没有成片尾帧`
  return `未沿用；勾选后使用 ${wb.tailSourceShot} 尾帧`
})
async function onTailToggle(e: Event) {
  const input = e.target as HTMLInputElement
  const want = input.checked
  await wb.togglePrevTail(want)
  await nextTick()
  input.checked = !!wb.tailSelected
  nextTick(schedulePromptHeight)
}
const liveEta = computed(() => {
  const j = wb.liveJob
  if (!j || !wb.activeStatus(j.status)) return 0
  const el = nowTick.value / 1000 - (j.createdAt || nowTick.value / 1000)
  const p = j.progress || 0
  if (p < 8 || el < 4) return 0
  return el / p * (100 - p)
})
const liveElapsed = computed(() => {
  const j = wb.liveJob
  if (!j) return 0
  if (!wb.activeStatus(j.status)) return Math.max(0, Math.round(Number(j.elapsed) || 0))
  return Math.max(0, nowTick.value / 1000 - (j.createdAt || nowTick.value / 1000))
})
function stageOf(j: any) {
  if (j.status === 'queued') return '排队中 · 等待 GPU'
  if (j.status === 'failed') return '失败'
  if (j.status === 'cancelled') return '已取消'
  if (j.status === 'completed') return '完成'
  const p = j.progress || 0
  if (p <= 2) return '准备任务'
  if (p < 18) return '编码参考 / 文本'
  if (p < 92) return '扩散采样'
  if (p < 100) return '解码 / 编码视频'
  return '收尾'
}
const recentJobs = computed(() =>
  wb.jobs.filter(j => !(j.id === wb.liveId && wb.activeStatus(j.status))).slice(0, 8))
const jobPortrait = reactive<Record<string, boolean>>({})
function isPortraitJob(j: any) {
  const m = /(\d+)\s*[x×]\s*(\d+)/i.exec(String(j?.size || ''))
  if (m) return Number(m[2]) > Number(m[1])
  return !!jobPortrait[String(j?.id || '')]
}
function onJobCoverLoad(j: any, e: Event) {
  const img = e.target as HTMLImageElement
  const id = String(j?.id || '')
  if (!id || !img?.naturalWidth || !img?.naturalHeight) return
  const portrait = img.naturalHeight > img.naturalWidth
  if (jobPortrait[id] !== portrait) jobPortrait[id] = portrait
}
</script>

<template>
  <div class="page gen-page">
    <PageHeader title="片场" sub="自由生图 / 生视频工作台：左侧参考素材与参数，中间提示词，右侧任务与结果。">
      <template #meta>
        <StatusBadge :tone="wb.mode === 'video' ? 'info' : 'purple'" :label="wb.mode === 'video' ? '视频生成' : '图片生成'" />
      </template>
      <template #actions>
        <button class="btn" @click="router.push(wb.mode === 'image' ? '/gen/images' : '/gen/archive')">
          <Icon :name="wb.mode === 'image' ? 'image' : 'film'" :size="14" />{{ wb.mode === 'image' ? '归档图片' : '归档成片' }}
          <span class="pill">{{ wb.mode === 'image' ? wb.images.length : wb.archiveList.length }}</span>
        </button>
      </template>
    </PageHeader>
    <div v-if="assetCtx && wb.mode === 'image'" class="shot-switch-bar asset-context-bar" aria-label="资产上下文">
      <span class="sw-label">资产</span>
      <span class="asset-ctx-name"><b>{{ assetCtx.code }}</b> {{ assetInfo?.name || assetCtx.name || '未命名' }}</span>
      <StatusBadge v-if="assetPicked" tone="ok" label="主图已绑定" />
      <StatusBadge v-else tone="warn" label="未设主图" />
      <span class="sw-chip" title="提交生成后自动设为该资产的主参考图">生成后自动设为主图</span>
      <span class="grow"></span>
      <button v-if="assetPicked" class="btn xs" :disabled="!canGen" title="把当前主参考图加入本次生成的参考素材" @click="addAssetMainAsRef">
        <Icon name="image" :size="12" />{{ assetMainInRefs ? '主图已作参考' : '主图作参考' }}
      </button>
      <button class="btn xs ghost" @click="router.push({ path: '/assets', query: { asset: assetCtx.code } })">
        <Icon name="chevron-left" :size="12" />回资产
      </button>
      <button class="btn xs ghost" @click="wb.clearPrefill()">取消绑定</button>
    </div>
    <div v-else-if="wb.mode === 'video'" class="shot-switch-bar" aria-label="镜头上下文切换">
      <div class="sw-field">
        <span class="sw-label">场次</span>
        <select :value="pickSceneId" :disabled="!scenes.length || switchingShot" aria-label="选择场次" @change="pickSceneId = ($event.target as HTMLSelectElement).value; onPickSceneChange()">
          <option value="" disabled>{{ scenes.length ? '选择场次' : '暂无场次' }}</option>
          <option v-for="sc in scenes" :key="sc.id" :value="sc.id">{{ sceneOptionLabel(sc) }}</option>
        </select>
      </div>
      <div class="sw-field">
        <span class="sw-label">镜头</span>
        <select :value="pickShotId" :disabled="!pickSceneId || !pickShots.length || switchingShot" aria-label="选择镜头" @change="pickShotId = ($event.target as HTMLSelectElement).value; onPickShotChange()">
          <option value="" disabled>{{ pickShotPlaceholder }}</option>
          <option v-for="sh in pickShots" :key="sh.id" :value="sh.id">{{ shotOptionLabel(sh) }}</option>
        </select>
      </div>
      <div class="sw-arrows">
        <button class="btn xs" :disabled="!prevShotId || !canSwitchShot()" :title="prevShotId ? `上一镜 ${prevShotId}` : '已是本场第一镜'" @click="requestSwitchShot(prevShotId)">‹ 上一镜</button>
        <button class="btn xs" :disabled="!nextShotId || !canSwitchShot()" :title="nextShotId ? `下一镜 ${nextShotId}` : '已是本场最后一镜'" @click="requestSwitchShot(nextShotId)">下一镜 ›</button>
      </div>
      <span v-if="wb.shotDirty" class="sw-chip dirty" title="当前镜头有改动尚未写回分镜，切换前会提示">未写回修改</span>
      <span v-if="shotCtx && wb.firstFrameIid" class="sw-chip">首帧承接</span>
      <span v-if="shotCtx && pickShotId !== shotCtx.shot" class="sw-chip" title="当前已加载的镜头，选择镜头后才会切换">当前 {{ shotCtx.shot }}</span>
      <span v-if="switchingShot" class="small muted">切换中…</span>
      <span class="grow"></span>
      <button v-if="shotCtx" class="btn xs ghost" :disabled="switchingShot" @click="wb.clearPrefill()">取消绑定</button>
    </div>

    <div class="gen-workspace">
      <!-- ================= 中列：模式 + Prompt + 生成 ================= -->
      <div class="gen-main">
        <div class="card gen-compose" ref="composeEl">
          <div class="modeswitch">
            <button :class="{ on: wb.mode === 'video' }" :disabled="wb.busy || wb.imgBusy || wb.switching"
                    @click="wb.requestMode('video')">
              <Icon name="video" :size="15" />视频生成
            </button>
            <button :class="{ on: wb.mode === 'image' }" :disabled="wb.busy || wb.imgBusy || wb.switching"
                    @click="wb.requestMode('image')">
              <Icon name="image" :size="15" />图片生成
            </button>
          </div>

          <div class="prompt-wrap">
            <div class="prompt-head">
              <div class="prompt-head-info">
                <span class="card-title" role="heading" aria-level="2">{{ wb.mode === 'image' ? '图片提示词' : '视频提示词' }}</span>
                <span class="small muted">{{ promptLen }} 字 · 草稿{{ wb.draftSaving ? '保存中…' : (wb.draftSavedAt ? '已保存' : '未保存') }}</span>
              </div>
              <button class="btn primary gen-btn" :disabled="!canGen" @click="onGenerate">
                <span v-if="wb.busy || wb.imgBusy || wb.switching" class="spin"></span>
                <Icon v-else :name="wb.mode === 'image' ? 'image' : 'sparkles'" :size="15" />
                {{ genLabel }}
              </button>
            </div>
            <textarea class="inp prompt" ref="promptEl" v-model="wb.form.prompt" @input="onPromptInput"
                      :style="promptMinH ? { minHeight: promptMinH + 'px' } : undefined"
                      :placeholder="wb.mode === 'image'
                        ? (isComfy
                          ? '静帧提示词：描述人物 / 场景 / 光影 / 构图。当前引擎 ComfyUI · z-image 为纯文生图（不支持参考图，<Picture N> 不会被送进模型）'
                          : '静帧提示词：中文描述人物 / 场景 / 光影 / 构图；用 <Picture 1> 引用参考图（提交前自动译为英文，Ideogram 按自然英文句子生成）')
                        : '官方六段式提示词：镜头与景别 / 动作时间线 / 参考素材说明（<Picture N>）/ 台词 (S1) <d>[Chinese] …</d> / 物理反馈 / 结束状态'"></textarea>
            <div class="prompt-foot">
              <span class="muted">{{ shotCtx
                ? `已绑定 ${shotCtx.shot}：点「生成」会先写回分镜，提交前自动译为英文发送稿；提示词和参考图自动存服务端`
                : assetCtx
                  ? `已绑定资产 ${assetCtx.code}${assetCtx.name ? ' ' + assetCtx.name : ''} · 生成后自动设为主图${wb.refs.length ? '' : '；可点上方「主图作参考」加入参考'}`
                  : '中文编辑，提交前自动译为英文发送稿；提示词与参考素材按图片/视频模式分别保存，重启不丢' }}</span>
              <span class="row" style="gap:6px;flex-wrap:nowrap">
                <span v-if="promptChangedSincePreview" class="hint" style="margin:0;color:var(--warn,#e0a000)" title="中文稿已修改，提交模型前会按新内容重新翻译">已修改 · 待重译</span>
                <button class="btn xs" :disabled="!promptLen" title="按实际发送格式翻译为英文（不改项目中文稿）" @click="openEnPreview">
                  <Icon name="eye" :size="13" />英文发送稿
                </button>
                <button v-if="shotCtx" class="btn xs" :disabled="syncingShot || wb.busy || wb.imgBusy" @click="syncShotNow">
                  {{ syncingShot ? '写回中…' : '写回 ' + shotCtx.shot }}
                </button>
              </span>
            </div>
          </div>

          <div class="served-line">
            <i class="dot" :class="srvDot"></i>
            <span class="truncate" style="max-width:100%" :title="servedLine">当前已加载：{{ servedLine }}</span>
            <span class="grow"></span>
            <span v-if="wb.mode === 'image' && isComfy" class="small">ComfyUI · z-image（文生图，不走 tela serve；可在 设置 里切换）</span>
            <span v-else-if="wb.mode === 'image' && wb.servedMode() === 'image'" class="small">Ideogram 4.6 · 自然语言描述，不支持 &lt;Picture N&gt;</span>
          </div>
        </div>
      </div>

      <!-- ================= 左列：参考素材 + 参数 ================= -->
      <div class="gen-side" ref="sideEl">
        <div class="card">
          <div class="card-head">
            <span class="card-title" role="heading" aria-level="2">参考素材</span>
            <span class="pill" :class="wb.refs.length >= REF_LIMITS.total ? 'warn' : ''">{{ wb.refs.length }} / {{ REF_LIMITS.total }}</span>
            <span class="grow"></span>
            <button class="btn sm icon" title="添加文件" aria-label="添加文件" @click="pickFiles"><Icon name="plus" :size="14" /></button>
            <button class="btn sm ghost icon" title="清空参考素材" aria-label="清空参考素材" :disabled="!wb.refs.length" @click="clearRefs"><Icon name="trash" :size="14" /></button>
          </div>
          <div class="small muted" style="margin-bottom:8px">{{ wb.mode === 'image'
            ? `图 ${wb.refCounts.image}/${REF_LIMITS.image}`
            : `图 ${wb.refCounts.image}/${REF_LIMITS.image} · 视 ${wb.refCounts.video}/${REF_LIMITS.video} · 音 ${wb.refCounts.audio}/${REF_LIMITS.audio}` }}</div>
          <label v-if="shotCtx && wb.mode === 'video'" class="tail-toggle" :class="{ disabled: tailDisabled }" :title="tailHint">
            <input type="checkbox" :checked="tailChecked" :disabled="tailDisabled" @change="onTailToggle" />
            <span class="tail-label">沿用上一帧</span>
            <span class="small muted tail-hint">{{ tailHint }}</span>
          </label>
          <div v-if="wb.mode === 'image' && isComfy" class="hint" style="margin:0 0 8px;color:var(--warn)">
            ⚠ 当前引擎 ComfyUI · z-image 是纯文生图：这里的参考图不会送进模型（视频模式 / Tela · Ideogram 模式才用参考图）
          </div>

          <div class="ref-grid" :class="{ 'drop-hot': dropHot }"
               @dragover.prevent="dropHot = true" @dragleave="dropHot = false" @drop.prevent="onDrop">
            <div v-for="(r, i) in wb.refs" :key="r.id" class="ref-card" :class="{ missing: r.missing }">
              <div class="ref-thumb" :title="r.missing ? '文件丢失，点击重新选择' : '点击替换文件'" @click="askReplace(r.id)">
                <img v-if="r.kind === 'image' && !r.missing" :src="refThumb(r)" loading="lazy" decoding="async" alt="" />
                <span v-else class="kind">{{ r.missing ? '⚠' : (r.kind === 'video' ? '🎬' : (r.kind === 'audio' ? '🎵' : '🖼')) }}</span>
                <span class="ref-tag">{{ wb.labels[i]?.tag }}</span>
                <div class="ref-tools">
                  <button title="前移" :disabled="i === 0" @click.stop="wb.moveRef(r.id, -1)">↑</button>
                  <button title="后移" :disabled="i === wb.refs.length - 1" @click.stop="wb.moveRef(r.id, 1)">↓</button>
                  <button title="移除" @click.stop="wb.removeRef(r.id)">×</button>
                </div>
              </div>
              <div class="ref-foot">
                <input class="inp" v-model="r.role" placeholder="说明，如 赵云 / 背景" @input="wb.scheduleDraftSave()" />
                <div class="ref-meta" :title="r.name">{{ r.name || r.kind }}<template v-if="r.w"> · {{ r.w }}×{{ r.h }}</template> · {{ fmtBytes(r.bytes) }}</div>
              </div>
            </div>
            <div v-if="wb.firstFrameIid && wb.mode === 'video'" class="ref-card first-frame-card" title="上一镜尾帧，提交时作为 first_frame 硬首帧发送，不占普通参考槽">
              <div class="ref-thumb">
                <img :src="firstFrameUrl" alt="" />
                <span class="ref-tag">硬首帧</span>
                <div class="ref-tools">
                  <button title="取消沿用上一帧" :disabled="wb.tailBusy" @click.stop="wb.togglePrevTail(false)">×</button>
                </div>
              </div>
              <div class="ref-foot">
                <div class="ref-meta">上一镜尾帧 · 首帧承接（不占参考槽）</div>
              </div>
            </div>
            <div v-else-if="wb.tailSelected && wb.mode === 'video'" class="ref-card first-frame-card missing" title="已勾选沿用上一帧，但上一镜还没有可用成片尾帧">
              <div class="ref-thumb">
                <span class="kind">⚠</span>
                <span class="ref-tag">硬首帧</span>
                <div class="ref-tools">
                  <button title="取消沿用上一帧" :disabled="wb.tailBusy" @click.stop="wb.togglePrevTail(false)">×</button>
                </div>
              </div>
              <div class="ref-foot">
                <div class="ref-meta">缺 {{ wb.tailSourceShot || '上一镜' }} 成片尾帧</div>
              </div>
            </div>
            <button class="add-tile" @click="pickFiles" @dragover.prevent @drop.prevent="onDrop">
              <Icon name="plus" :size="22" />
              <span>添加参考</span>
              <span class="small" style="opacity:.75">拖进来也可以</span>
            </button>
          </div>
          <input ref="fileInput" type="file" multiple :accept="wb.mode === 'image' ? 'image/*' : 'image/*,video/*,audio/*'" style="display:none" @change="onFileChange" />
          <input ref="replaceInput" type="file" :accept="wb.mode === 'image' ? 'image/*' : 'image/*,video/*,audio/*'" style="display:none" @change="onReplaceChange" />
        </div>

        <!-- 参数：按模式分开 -->
        <div class="card">
          <div class="card-head">
            <span class="card-title" role="heading" aria-level="2">{{ wb.mode === 'image' ? '图片生成参数' : '视频生成参数' }}</span>
            <span class="grow"></span>
            <span class="small muted">{{ wb.mode === 'image' ? '只作用于图片生成' : '只作用于视频生成' }}</span>
          </div>

          <!-- 视频参数 -->
          <template v-if="wb.mode === 'video'">
            <div class="param-grid">
              <div class="field">
                <label class="lbl">时长</label>
                <select class="inp" :value="Number(wb.form.frames)" @change="wb.form.frames = Number(($event.target as HTMLSelectElement).value)">
                  <option v-for="o in durOptions" :key="o.frames" :value="o.frames">{{ o.label }}</option>
                </select>
              </div>
              <div class="field">
                <label class="lbl">分辨率</label>
                <div class="row" style="gap:6px;flex-wrap:nowrap">
                  <select class="inp" style="min-width:0" :value="wb.form.size" @change="onVideoSizeChange">
                    <optgroup v-for="g in videoSizeGroups" :key="g.label" :label="g.label">
                      <option v-for="o in g.items" :key="o.k" :value="o.k">{{ o.label }}</option>
                    </optgroup>
                    <option value="__custom__">＋ 自定义分辨率…</option>
                  </select>
                  <button v-if="isCustomVideo" class="btn sm ghost" title="删除这个自定义分辨率" @click="wb.removeCustomSize('video', wb.form.size)"><Icon name="trash" :size="13" /></button>
                </div>
              </div>
              <div class="field">
                <label class="lbl">模型</label>
                <select class="inp" v-model="wb.form.model">
                  <option value="">（服务端当前模型）</option>
                  <option v-for="m in wb.videoModels" :key="m.id" :value="m.id">{{ String(m.id).replace('.safetensors', '') }} · {{ m.format }}</option>
                </select>
              </div>
              <div class="field">
                <label class="lbl">种子（-1 随机）</label>
                <div class="row" style="gap:6px;flex-wrap:nowrap">
                  <input class="inp" type="number" v-model="wb.form.seed" />
                  <button class="btn sm" title="随机种子" @click="randSeed">🎲</button>
                </div>
              </div>
            </div>
            <details class="adv">
              <summary>高级参数（音频 / guidance / slg / denoise / CRF / 超分 / 反向提示词 / options / 面部修复等）</summary>
              <div class="param-grid" style="margin-top:6px">
                <div class="field"><label class="lbl">steps</label><input class="inp" v-model="wb.form.steps" placeholder="默认" /></div>
                <div class="field"><label class="lbl">sampler</label>
                  <select class="inp" v-model="wb.form.sampler">
                    <option value="">默认</option>
                    <option v-for="s in SAMPLER_OPTIONS" :key="s" :value="s">{{ s }}</option>
                    <option v-if="wb.form.sampler && !SAMPLER_OPTIONS.includes(wb.form.sampler)" :value="wb.form.sampler">{{ wb.form.sampler }}</option>
                  </select>
                </div>
                <div class="field"><label class="lbl">cfg</label><input class="inp" v-model="wb.form.cfg" placeholder="默认" /></div>
                <div class="field"><label class="lbl">shift</label><input class="inp" v-model="wb.form.shift" placeholder="12/3" /></div>
                <div class="field"><label class="lbl">音频 audio</label>
                  <select class="inp" v-model="wb.form.audio">
                    <option value="">默认</option>
                    <option value="generate">generate · 生成</option>
                    <option value="forced">forced · 沿用参考</option>
                    <option value="none">none · 静音</option>
                  </select>
                </div>
                <div class="field"><label class="lbl">guidance</label><input class="inp" v-model="wb.form.guidance" placeholder="off / linear / apg:2.5" /></div>
                <div class="field"><label class="lbl">slg</label><input class="inp" v-model="wb.form.slg" placeholder="off / 8-20:scale=0.6" /></div>
                <div class="field"><label class="lbl">denoise</label><input class="inp" type="number" step="0.05" min="0" max="1" v-model="wb.form.denoise" placeholder="1" /></div>
                <div class="field"><label class="lbl">CRF（0–51）</label><input class="inp" type="number" min="0" max="51" v-model="wb.form.crf" /></div>
                <div class="field"><label class="lbl">pix-fmt</label>
                  <select class="inp" v-model="wb.form.pixfmt">
                    <option value="">默认</option>
                    <option value="yuv420p">yuv420p</option>
                    <option value="yuv444p">yuv444p</option>
                  </select>
                </div>
                <div class="field"><label class="lbl">超分 upscaler</label>
                  <select class="inp" v-model="wb.form.upscaler">
                    <option value="">关闭</option>
                    <option v-for="u in wb.upscalers" :key="u.id" :value="u.id">{{ String(u.id).replace('.safetensors', '') }}</option>
                  </select>
                </div>
                <div class="field"><label class="lbl">RefMod</label><input class="inp" v-model="wb.form.refmod" placeholder="name:1.0" /></div>
                <div class="field full"><label class="lbl">反向提示词 prompt-neg</label><input class="inp" v-model="wb.form.neg" placeholder="不希望出现的内容" /></div>
                <div class="field full"><label class="lbl">Dial 风格向量</label><input class="inp" v-model="wb.form.dial" placeholder="name:0.8 / name:0.8:hold" /></div>
                <div class="field full"><label class="lbl">附加 options（每行 key=value）</label><textarea class="inp" rows="3" v-model="wb.form.extra" placeholder="ref-tokens=full&#10;window-blend=warmup:4:5"></textarea></div>
                <div class="field full row" style="gap:16px">
                  <label class="row" style="cursor:pointer;gap:6px"><input type="checkbox" v-model="wb.form.facefix" /> facefix 面部修复</label>
                  <label class="row" style="cursor:pointer;gap:6px"><input type="checkbox" v-model="wb.form.remake" /> remake 重制模式</label>
                </div>
              </div>
              <div class="hint">lora / quant / preset / vram-budget 由 serve 启动参数决定，在「设置」的「tela serve」分区里配置。</div>
            </details>
          </template>

          <!-- 图片参数 -->
          <template v-else>
            <div class="param-grid">
              <div class="field">
                <label class="lbl">分辨率</label>
                <div class="row" style="gap:6px;flex-wrap:nowrap">
                  <select class="inp" style="min-width:0" :value="wb.imgParams.size" @change="onImageSizeChange">
                    <option v-for="o in imageSizeOptions" :key="o.k" :value="o.k">{{ o.label }}</option>
                    <option value="__custom__">＋ 自定义分辨率…</option>
                  </select>
                  <button v-if="isCustomImage" class="btn sm ghost" title="删除这个自定义分辨率" @click="wb.removeCustomSize('image', wb.imgParams.size)"><Icon name="trash" :size="13" /></button>
                </div>
              </div>
              <div class="field">
                <label class="lbl">种子（-1 随机）</label>
                <div class="row" style="gap:6px;flex-wrap:nowrap">
                  <input class="inp" type="number" v-model="wb.imgParams.seed" />
                  <button class="btn sm" title="随机种子" @click="randSeed">🎲</button>
                </div>
              </div>
              <div class="field">
                <label class="lbl">steps（{{ isComfy ? 'z-image 默认 8' : 'Ideogram 默认 12' }}）</label>
                <input class="inp" v-model="wb.imgParams.steps" placeholder="默认" />
              </div>
              <div class="field">
                <label class="lbl">附加 options（每行一个）</label>
                <input class="inp" v-model="wb.imgParams.extra" :disabled="isComfy" :placeholder="isComfy ? 'ComfyUI 通道不支持（参数在 设置 → 生图引擎 里改）' : '例如 snapback=off / vae=xxx'" />
              </div>
            </div>
            <div class="hint" v-if="isComfy">
              ComfyUI · z-image：纯文生图，采样参数（steps / cfg / sampler / shift / 模型文件）在「设置 → 生图引擎」里改；分辨率单边最大 2048。
            </div>
            <div class="hint" v-else>图片模式只取图片参考（视频 / 音频参考自动忽略）。自定义分辨率宽高须为 32 的倍数，可勾选保存为常用。</div>
          </template>
        </div>
      </div>

      <!-- ================= 右列：结果 ================= -->
      <div class="gen-result">
        <template v-if="wb.mode === 'video'">
          <!-- 当前任务 -->
          <div v-if="wb.liveJob" class="live-card" :class="{ active: wb.activeStatus(wb.liveJob.status) }">
            <div class="live-row">
              <span class="live-pct">{{ Math.round(wb.liveJob.status === 'completed' ? 100 : (wb.liveJob.progress || 0)) }}%</span>
              <span class="live-stage">{{ stageOf(wb.liveJob) }}</span>
              <span class="mono small muted">{{ wb.liveJob.id.slice(-10) }}</span>
            </div>
            <div class="bar" :class="{ err: wb.liveJob.status === 'failed' || wb.liveJob.missing }">
              <i :style="{ width: (wb.liveJob.status === 'completed' ? 100 : (wb.liveJob.progress || 0)) + '%' }"></i>
            </div>
            <div v-if="wb.livePreviewUrl(wb.liveJob.id)" class="live-preview-box">
              <span class="live-preview-tag">实时预览 · 低清</span>
              <img :src="wb.livePreviewUrl(wb.liveJob.id)" alt="实时预览" />
            </div>
            <div class="live-info">
              <span v-if="wb.liveJob.size">{{ wb.liveJob.size }}</span>
              <span v-if="wb.liveJob.frames">{{ wb.liveJob.frames }}f</span>
              <span>{{ wb.activeStatus(wb.liveJob.status) ? '已用' : '耗时' }} {{ liveElapsed ? fmtDur(liveElapsed) : (wb.activeStatus(wb.liveJob.status) ? '0s' : '—') }}</span>
              <span v-if="liveEta">剩余约 {{ fmtDur(liveEta) }}</span>
            </div>
            <div v-if="wb.liveJob.error" class="live-err">{{ wb.liveJob.error }}</div>
            <div class="row" style="margin-top:8px">
              <button v-if="wb.liveJob.status === 'completed'" class="btn sm primary" @click="wb.openPreview(wb.liveJob)">
                <Icon name="play" :size="13" />查看成片
              </button>
              <button v-if="shotCtx && (wb.liveJob.archived || wb.archive[wb.liveJob.id])" class="btn sm ok"
                      :disabled="shotCtx.bound.includes(wb.liveJob.id) || wb.bindBusy" @click="wb.bindVideoToShot(wb.liveJob.id)">
                <span v-if="wb.bindBusy" class="spin"></span>
                {{ wb.bindBusy ? '绑定中…' : (shotCtx.bound.includes(wb.liveJob.id) ? '已设为 ' + shotCtx.shot + ' 成片' : '↩ 设为 ' + shotCtx.shot + ' 成片') }}
              </button>
              <button v-if="wb.activeStatus(wb.liveJob.status)" class="btn sm ghost" @click="wb.liveId = ''">隐藏</button>
            </div>
          </div>

          <!-- 最近任务 -->
          <div class="card">
            <div class="card-head">
              <span class="card-title" role="heading" aria-level="2">最近任务</span>
              <span class="pill">{{ wb.jobs.length }}</span>
              <span class="grow"></span>
              <span class="hint" style="margin:0">完成后自动归档到本机</span>
            </div>
            <div v-if="!recentJobs.length" class="empty">还没有任务。写好提示词，点「生成」。</div>
            <div v-for="j in recentJobs" :key="j.id" class="job-item" @click="wb.openPreview(j)">
              <div class="jp" :class="{ portrait: isPortraitJob(j) }">
                <img v-if="wb.livePreviewUrl(j.id) || wb.jobCoverSrc(j)" :src="wb.livePreviewUrl(j.id) || wb.jobCoverSrc(j)" alt="" @load="onJobCoverLoad(j, $event)" @error="(e: any) => e.target.remove()" />
                <span v-else>▶</span>
              </div>
              <div class="jb">
                <div class="t1">
                  <span class="pill" :class="j.status === 'completed' ? 'ok' : (j.status === 'failed' ? 'err' : (wb.activeStatus(j.status) ? 'info' : ''))">{{ wb.statusText(j.status) }}</span>
                  <span class="mono small muted">{{ j.id.slice(-8) }}</span>
                  <span v-if="j.archived" class="small" style="color:var(--ok)">已归档</span>
                  <span v-else-if="j.missing" class="small" style="color:var(--err)">服务端已过期</span>
                  <span class="grow"></span>
                  <button v-if="shotCtx && (j.archived || wb.archive[j.id])" class="btn xs ok"
                          :disabled="shotCtx.bound.includes(j.id) || wb.bindBusy" @click.stop="wb.bindVideoToShot(j.id)">
                    <span v-if="wb.bindBusy" class="spin"></span>{{ wb.bindBusy ? '绑定中…' : (shotCtx.bound.includes(j.id) ? '已绑' : '↩ 设 ' + shotCtx.shot + ' 成片') }}
                  </button>
                  <button class="btn xs" @click.stop="wb.openPreview(j)">预览</button>
                </div>
                <div class="t2 clamp2">{{ j.error || promptBrief(j.prompt) }}</div>
                <div class="t3">
                  <span v-if="j.size">{{ j.size }}</span><span>{{ j.frames || '?' }}f</span><span>seed {{ j.seed ?? '-1' }}</span>
                  <span v-if="j.elapsed != null" :title="wb.activeStatus(j.status) ? '已用时间' : '视频生成总耗时'">{{ wb.activeStatus(j.status) ? '已用' : '耗时' }} {{ Math.round(Number(j.elapsed)) }}s</span>
                </div>
                <div v-if="wb.activeStatus(j.status)" class="bar" style="margin-top:3px"><i :style="{ width: Math.max(3, j.progress || 0) + '%' }"></i></div>
              </div>
            </div>
          </div>

          <!-- 归档成片已移至独立页面 /gen/archive -->
        </template>

        <!-- 图片模式 -->
        <template v-else>
          <div v-if="genImgJob" class="live-card active">
            <div class="live-row">
              <span class="live-pct">{{ Math.round(genImgJob.progress || 0) }}%</span>
              <span class="live-stage">{{ genImgJob.stage || '生图中' }}</span>
              <span class="mono small muted">{{ genImgJob.provider === 'comfyui' ? 'ComfyUI · z-image' : 'Tela · Ideogram' }}</span>
            </div>
            <div class="bar"><i :style="{ width: Math.max(2, genImgJob.progress || 0) + '%' }"></i></div>
            <div class="live-info">
              <span v-if="genImgJob.size">{{ genImgJob.size }}</span>
              <span v-if="genImgJob.elapsed != null">{{ genImgJob.status === 'running' ? '已用' : '耗时' }} {{ genImgJob.elapsed }}s</span>
              <span class="small muted">后台生成中：刷新 / 关掉页面也会继续，完成后自动进图片库</span>
            </div>
          </div>
          <div class="card">
            <div class="card-head">
              <span class="card-title" role="heading" aria-level="2">最近图片</span>
              <span class="pill">{{ wb.images.length }}</span>
              <span class="grow"></span>
              <button class="btn sm" :disabled="imagesRefreshing" @click="refreshImages">
                <span v-if="imagesRefreshing" class="spin"></span><Icon v-else name="refresh" :size="13" />{{ imagesRefreshing ? '刷新中…' : '刷新' }}
              </button>
            </div>
            <div v-if="!wb.images.length" class="empty">还没有图片。写好提示词，点「生成图片」。生成后点图片可预览 / 加参考 / 绑资产。</div>
            <template v-else>
              <div class="small muted" style="margin-bottom:8px">最近 {{ recentImages.length }} 张 · 共 {{ wb.images.length }} 张</div>
              <div class="img-grid">
                <div v-for="it in recentImages" :key="it.id" class="img-item" :title="(it as any).prompt_zh || it.prompt || ''" @click="wb.previewImage = it">
                  <div class="pic"><img :src="wb.imageThumb(it, 360)" loading="lazy" decoding="async" alt="" /></div>
                  <div class="cap">{{ ((it as any).prompt_zh || it.prompt || it.id || '').slice(0, 28) }}</div>
                  <div class="tools">
                    <button v-if="assetCtx && wb.mode === 'image'" class="bind" :disabled="assetCtx.bound.includes(it.id) || wb.bindBusy" @click.stop="wb.bindImageToAsset(it)">
                      {{ wb.bindBusy ? '绑定中…' : (assetCtx.bound.includes(it.id) ? '已绑' : '↩ 绑 ' + assetCtx.code) }}
                    </button>
                    <button @click.stop="wb.addImageAsRef(it)">＋参考</button>
                  </div>
                </div>
              </div>
              <div class="row" style="margin-top:10px;justify-content:center">
                <button class="btn sm" @click="router.push('/gen/images')">
                  查看全部 {{ wb.images.length }} 张<Icon name="chevron-right" :size="13" />
                </button>
              </div>
            </template>
            <div v-if="wb.imagesDir" class="hint">图片目录：{{ wb.imagesDir }}</div>
          </div>
        </template>
      </div>
    </div>

    <!-- 英文发送稿预览 -->
    <Modal v-if="enPreview.open" :title="enPreview.kind === 'image' ? '图片英文发送稿（Ideogram 4.6）' : '视频英文发送稿（MiniMax-H3）'" wide @close="enPreview.open = false">
      <div class="hint" style="margin:0 0 8px">
        项目里保留中文稿；下面这份英文稿才是实际提交给模型的内容<template v-if="enPreview.kind === 'video'">（硬首帧不占 &lt;Picture K&gt; 槽位，台词 &lt;d&gt; 保持原语言）</template><template v-else>（自然英文句子，画幅由尺寸参数控制）</template>。
      </div>
      <div v-if="enPreview.loading" class="empty">正在翻译英文发送稿…（未改动的段落会直接命中缓存）</div>
      <div v-else-if="enPreview.error" class="empty" style="color:var(--err)">{{ enPreview.error }}</div>
      <template v-else>
        <div class="row" style="margin-bottom:8px;gap:8px">
          <span class="hint" style="margin:0">缓存命中 {{ enPreview.cached }} 段 · 新翻译 {{ enPreview.translated }} 段</span>
          <span class="grow"></span>
          <button class="btn xs" @click="copyEnPreview"><Icon name="copy" :size="13" />复制英文</button>
        </div>
        <pre class="en-preview-text">{{ enPreview.text }}</pre>
      </template>
      <template #foot>
        <button class="btn" @click="enPreview.open = false">关闭</button>
      </template>
    </Modal>

    <!-- 切换镜头前：未写回修改确认 -->
    <Modal v-if="switchConfirm.open" :title="`切换镜头 · ${switchConfirm.to}`" sm @close="cancelSwitch">
      <div class="hint" style="margin:0 0 8px">
        当前镜头 <b>{{ shotCtx?.shot || '' }}</b> 有还没写回分镜的修改，准备切换到 <b>{{ switchTargetLabel }}</b>。
      </div>
      <div class="hint" style="margin:0">
        选择「写回并切换」会先把当前提示词和参考图保存到 {{ shotCtx?.shot || '当前镜头' }}，再加载目标镜头；如果写回失败，会停留在当前镜头不切换。
      </div>
      <template #foot>
        <button class="btn" :disabled="switchingShot" @click="cancelSwitch">取消</button>
        <button class="btn" :disabled="switchingShot" @click="confirmSwitch('discard')">不写回切换</button>
        <button class="btn primary" :disabled="switchingShot" @click="confirmSwitch('write')">写回并切换</button>
      </template>
    </Modal>

    <!-- 自定义分辨率 -->
    <Modal v-if="customModal.open" :title="(customModal.mode === 'video' ? '视频' : '图片') + '自定义分辨率'" sm @close="customModal.open = false">
      <div class="row" style="gap:8px;flex-wrap:nowrap">
        <div class="field grow" style="margin:0">
          <label class="lbl">宽（32 的倍数）</label>
          <input class="inp" type="number" step="32" v-model.number="customModal.w" />
        </div>
        <span style="padding-top:18px;color:var(--dim)">×</span>
        <div class="field grow" style="margin:0">
          <label class="lbl">高（32 的倍数）</label>
          <input class="inp" type="number" step="32" v-model.number="customModal.h" />
        </div>
      </div>
      <div class="hint" style="margin-top:8px">
        常用参考：1344×768（16:9 原生）、768×1344（9:16 原生）、1024×768（4:3）、768×1024（3:4）、768×768（1:1）。
        {{ customModal.mode === 'video' ? '视频宽高最好取 32 的倍数并接近 0.5–1.5MP。' : '' }}
      </div>
      <label class="row" style="margin-top:10px;cursor:pointer;font-size:12.5px">
        <input type="checkbox" v-model="customModal.save" /> 保存到常用分辨率（下次直接在列表里选）
      </label>
      <template #foot>
        <button class="btn" @click="customModal.open = false">取消</button>
        <button class="btn primary" @click="confirmCustomSize">使用</button>
      </template>
    </Modal>
  </div>
</template>

<style scoped>
.en-preview-text {
  margin: 0;
  max-height: min(62vh, 640px);
  overflow: auto;
  white-space: pre-wrap;
  word-break: break-word;
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  font-size: 12.5px;
  line-height: 1.6;
  padding: 12px;
  border: 1px solid var(--line);
  border-radius: var(--radius, 12px);
  background: var(--bg2, rgba(127, 127, 127, 0.06));
  user-select: text;
}
</style>