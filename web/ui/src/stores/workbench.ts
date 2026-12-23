import { defineStore } from 'pinia'
import { ref, reactive, computed, watch } from 'vue'
import { api, studio } from '@/api'
import { LS, uid, sleep, pad2, fmtBytes, fmtDur } from '@/util'
import { toast } from '@/toast'
import { useAppStore } from './app'
import { useStoryStore } from './story'

/* ---------- 常量（与旧工作台一致） ---------- */
export const FPS = 24
export const FRAME_STEP = 17
export const FRAME_BASE = 5
export const DUR_SECONDS = [1, 2, 3, 4, 5, 6, 7, 8, 9, 10]
export const snapUpFrames = (x: number) => x + (FRAME_BASE - (x % FRAME_STEP) + FRAME_STEP) % FRAME_STEP
export const snapFrames = (sec: number) => snapUpFrames(Math.max(1, Math.round(sec * FPS)))
export const DURS = DUR_SECONDS.map(snapFrames)

export const SIZES = [
  { k: '0.92mp', label: '自适应 0.92mp' },
  { k: '640x352', label: '640×352 · 快' },
  { k: '832x480', label: '832×480' },
  { k: '1024x576', label: '1024×576 · 推荐' },
  { k: '1280x704', label: '1280×704' },
  { k: '704x1280', label: '704×1280 · 竖屏' },
  { k: '960x960', label: '960×960 · 方屏' },
]
export const IMG_SIZES = [
  { k: '1024x1024', label: '1024×1024 · 方图 1:1' },
  { k: '768x1344', label: '768×1344 · 竖图 9:16' },
  { k: '1344x768', label: '1344×768 · 横图 16:9' },
  { k: '1024x576', label: '1024×576 · 横屏 16:9' },
  { k: '576x1024', label: '576×1024 · 竖屏 9:16' },
  { k: '1216x832', label: '1216×832 · 横图 3:2' },
  { k: '832x1216', label: '832×1216 · 竖图 2:3' },
]
export const REF_LIMITS = { image: 9, video: 3, audio: 3, total: 12 }

export interface RefItem {
  id: string
  draftId?: string
  kind: 'image' | 'video' | 'audio'
  file: File | Blob | null
  url: string
  name: string
  bytes: number
  w: number
  h: number
  role: string
  sizeMode: 'match' | 'mp' | 'max'
  sizeMp: number
  win: string
  promptOnly: boolean
  autoDesc?: string
  missing?: boolean
  draftUploaded?: boolean
  restored?: boolean
}

export interface Job {
  id: string
  createdAt: number
  prompt: string
  model?: string
  size?: string
  frames?: number
  seed?: any
  status: string
  progress: number
  error?: string | null
  poster?: string
  archived?: boolean
  missing?: boolean
  elapsed?: number
  first_frame?: boolean
  tela?: any
  fromArchive?: boolean
  /** 这条任务属于谁（如 {type:'shot', shot:'SH01'}）：刷新后自动回绑成片用 */
  owner?: { type: string; shot?: string; code?: string; [k: string]: any }
  /** 已自动回填成片 */
  bound?: boolean
}

/** 服务端一键批量任务（资产一键生图 / 分镜一键生视频）的状态 */
export interface BatchItem {
  key: string
  name?: string
  group?: string
  scene?: string
  status: 'pending' | 'running' | 'done' | 'failed' | 'skipped' | string
  progress?: number
  stage?: string
  error?: string
  prefillCtx?: any
  job?: string
  iid?: string
  vid?: string
  elapsed?: number
}
export interface BatchState {
  kind: 'asset_image' | 'shot_video' | string
  project?: string
  scene?: string
  status: 'running' | 'done' | 'failed' | 'cancelled' | string
  items: BatchItem[]
  total: number
  doneCount: number
  failedCount: number
  skippedCount: number
  processedCount?: number
  skippedPre?: number
  skippedNote?: string
  current?: string
  error?: string
  cancelRequested?: boolean
  startedAt?: number
  updatedAt?: number
  finishedAt?: number
}

export interface ImageJob {
  id: string
  kind: 'image'
  status: 'running' | 'done' | 'failed'
  progress: number
  stage?: string
  createdAt: number
  updatedAt?: number
  owner?: { type: string; code?: string; [k: string]: any }
  prompt?: string
  size?: string
  model?: string
  provider?: string
  elapsed?: number
  error?: string
  requested_refs?: number
  refs_used?: number
  result?: { iid: string; id?: string; w?: number; h?: number; size?: string; seed?: any; model?: string; elapsed?: number } | null
  bound?: any
}

export interface ImageItem {
  id: string
  createdAt?: number
  prompt?: string
  size?: string
  w?: number
  h?: number
  seed?: any
  model?: string
  steps?: any
  sampler?: string
  elapsed?: number
  refsCount?: number
  mtime?: number
  [k: string]: any
}

export type PrefillCtx =
  | { type: 'asset'; code: string; name: string; bound: string[] }
  | { type: 'shot'; shot: string; bound: string[] }

const defForm = () => ({
  model: '', size: '1024x576', frames: 73, seed: -1 as any,
  steps: '', sampler: '', cfg: '', shift: '', audio: '',
  guidance: '', slg: '', denoise: '', crf: 16, pixfmt: '', upscaler: '',
  refmod: '', neg: '', dial: '', extra: '', facefix: false, remake: false,
  prompt: '',
})

export const useWorkbenchStore = defineStore('workbench', () => {
  const app = useAppStore()
  const story = useStoryStore()

  /* ---------- 表单 / 参数 ---------- */
  const form = reactive(Object.assign(defForm(), LS.get('form', {}) || {}))
  const mode = ref<'video' | 'image'>(LS.get<string>('mode', 'video') === 'image' ? 'image' : 'video')
  const imgParams = reactive(Object.assign({ size: '1024x1024', seed: -1 as any, steps: '', extra: '' }, LS.get('imgParams', {}) || {}))
  const customSizes = ref<{ video: string[]; image: string[] }>(Object.assign({ video: [], image: [] }, LS.get('customSizes', {}) || {}))
  const out = ref(Object.assign({ tpl: 'tela_{date}_{time}_{seed}', autoSave: true }, LS.get('out', {}) || {}))
  /** prev_tail 首帧承接：尾帧在服务端预填里作为 first_frame_iid 返回，提交视频时作为 first_frame 传 data URI */
  const firstFrameIid = ref('')
  /** 草稿/预填写入代次：防止启动时的旧 loadDraft 响应覆盖刚应用的预填或刚保存的草稿 */
  let draftEpoch = 0

  watch(form, v => LS.set('form', v), { deep: true })
  watch(imgParams, v => LS.set('imgParams', v), { deep: true })
  watch(out, v => LS.set('out', v), { deep: true })

  /* ---------- 参考素材 ---------- */
  const refs = ref<RefItem[]>([])

  const labels = computed(() => {
    let p = 0, v = 0, a = 0
    return refs.value.map(r => {
      if (r.kind === 'image') return { tag: `<Picture ${++p}>`, n: p, kind: 'image' as const }
      if (r.kind === 'video') return { tag: `<Video ${++v}>`, n: v, kind: 'video' as const }
      return { tag: `<Audio ${++a}>`, n: a, kind: 'audio' as const }
    })
  })
  const refCounts = computed(() => {
    const c = { image: 0, video: 0, audio: 0 }
    for (const r of refs.value) c[r.kind]++
    return c
  })

  function refKind(f: File): RefItem['kind'] | null {
    if (f.type.startsWith('image')) return 'image'
    if (f.type.startsWith('video')) return 'video'
    if (f.type.startsWith('audio')) return 'audio'
    return null
  }

  function detectAutoDesc(tag: string, txt: string) {
    const line = (txt || '').split('\n').find(l => l.trim().startsWith(tag))
    return line ? line.trim() : ''
  }

  function makeRef(kind: RefItem['kind'], file: File | Blob, name: string, extra: Partial<RefItem> = {}): RefItem {
    return {
      id: uid(), kind, file, url: URL.createObjectURL(file), name, bytes: (file as any).size || 0,
      w: 0, h: 0, role: '', sizeMode: 'match', sizeMp: 0.92, win: '', promptOnly: false, ...extra,
    }
  }

  /** 新参考自动在提示词末尾补 <Picture N> / <Video N> */
  function appendTokens(newRefs: RefItem[]) {
    const L = labels.value
    let txt = form.prompt || ''
    let added = false
    for (const r of newRefs) {
      const i = refs.value.findIndex(x => x.id === r.id)
      if (i < 0) continue
      const tag = L[i].tag
      if (txt.includes(tag)) {
        if (!r.autoDesc) r.autoDesc = detectAutoDesc(tag, txt)
        continue
      }
      if (txt && !txt.endsWith('\n')) txt += '\n'
      txt += tag + '\n'
      r.autoDesc = tag
      added = true
    }
    if (!added) return
    form.prompt = txt
    scheduleDraftSave()
  }

  function addFiles(list: FileList | File[]) {
    const files = Array.from(list || [])
    const cnt = { ...refCounts.value }
    const skipped = { image: 0, video: 0, audio: 0, total: 0, bad: 0 }
    const added: RefItem[] = []
    for (const f of files) {
      const kind = refKind(f)
      if (!kind) { skipped.bad++; continue }
      if (refs.value.length >= REF_LIMITS.total) { skipped.total++; continue }
      if (cnt[kind] >= REF_LIMITS[kind]) { skipped[kind]++; continue }
      const r = makeRef(kind, f, f.name)
      refs.value.push(r)
      added.push(r)
      cnt[kind]++
      if (kind === 'image') {
        const img = new Image()
        img.onload = () => { r.w = img.naturalWidth; r.h = img.naturalHeight }
        img.src = r.url
      }
    }
    if (added.length) {
      appendTokens(added)
      added.forEach(r => uploadDraftFile(r))
      scheduleDraftSave()
    }
    if (skipped.bad) toast('跳过 ' + skipped.bad + ' 个不支持的文件', 'err')
    const over: string[] = []
    if (skipped.total) over.push('参考合计最多 ' + REF_LIMITS.total + ' 个')
    if (skipped.image) over.push('图片最多 ' + REF_LIMITS.image + ' 张')
    if (skipped.video) over.push('视频最多 ' + REF_LIMITS.video + ' 条')
    if (skipped.audio) over.push('音频最多 ' + REF_LIMITS.audio + ' 条')
    if (over.length) toast('没加进去 ' + (skipped.total + skipped.image + skipped.video + skipped.audio) + ' 个：' + over.join('，'), 'err')
  }

  function removeRef(id: string) {
    const i = refs.value.findIndex(r => r.id === id)
    if (i < 0) return
    const r = refs.value[i]
    if (r.url.startsWith('blob:')) URL.revokeObjectURL(r.url)
    refs.value.splice(i, 1)
    scheduleDraftSave()
  }

  function clearRefs() {
    for (const r of refs.value) if (r.url.startsWith('blob:')) URL.revokeObjectURL(r.url)
    refs.value = []
    scheduleDraftSave()
  }

  function moveRef(id: string, dir: -1 | 1) {
    const i = refs.value.findIndex(r => r.id === id)
    const j = i + dir
    if (i < 0 || j < 0 || j >= refs.value.length) return
    const t = refs.value[i]
    refs.value[i] = refs.value[j]
    refs.value[j] = t
    scheduleDraftSave()
  }

  async function replaceRefFile(refId: string, file: File) {
    const r = refs.value.find(x => x.id === refId)
    if (!r) return
    if (r.url.startsWith('blob:')) URL.revokeObjectURL(r.url)
    r.file = file
    r.url = URL.createObjectURL(file)
    r.name = file.name
    r.bytes = file.size
    r.missing = false
    if (r.kind === 'image') {
      const img = new Image()
      img.onload = () => { r.w = img.naturalWidth; r.h = img.naturalHeight }
      img.src = r.url
    }
    uploadDraftFile(r)
    scheduleDraftSave()
  }

  /* ---------- 草稿持久化（服务端 /__studio/draft，参考图文件也存服务端） ---------- */
  const draftSaving = ref(false)
  const draftSavedAt = ref(0)
  let draftTimer: number | null = null

  function draftRefMeta(r: RefItem) {
    return {
      id: r.id, kind: r.kind, name: r.name, bytes: r.bytes, w: r.w, h: r.h,
      role: r.role, sizeMode: r.sizeMode, sizeMp: r.sizeMp, win: r.win,
      promptOnly: r.promptOnly, autoDesc: r.autoDesc || '',
    }
  }

  async function uploadDraftFile(r: RefItem) {
    if (!r.file) return
    try {
      const res = await fetch('/__studio/draft/file/' + encodeURIComponent(r.id), {
        method: 'PUT',
        headers: { 'Content-Type': (r.file as File).type || 'application/octet-stream' },
        body: r.file,
      })
      if (res.ok) r.draftUploaded = true
    } catch {}
  }

  function scheduleDraftSave() {
    if (draftTimer) clearTimeout(draftTimer)
    draftTimer = window.setTimeout(() => { draftTimer = null; saveDraftNow() }, 800)
  }

  async function saveDraftNow() {
    draftEpoch++
    draftSaving.value = true
    try {
      await studio('/draft', { method: 'PUT', json: {
        prompt: form.prompt || '',
        refs: refs.value.map(draftRefMeta),
        first_frame_iid: firstFrameIid.value || '',
      } })
      draftSavedAt.value = Math.floor(Date.now() / 1000)
    } catch {} finally { draftSaving.value = false }
  }

  async function loadDraft() {
    const ep = draftEpoch
    try {
      const d = await studio('/draft')
      if (ep !== draftEpoch) return
      const draft = d.draft || {}
      firstFrameIid.value = String(draft.first_frame_iid || '')
      form.prompt = draft.prompt || ''
      refs.value = (draft.refs || []).filter((x: any) => x && x.id).map((x: any): RefItem => ({
        id: x.id, draftId: x.id, kind: x.kind || 'image', file: null,
        url: '/__studio/draft/file/' + encodeURIComponent(x.id), name: x.name || '', bytes: x.bytes || 0,
        w: x.w || 0, h: x.h || 0, role: x.role || '', sizeMode: x.sizeMode || 'match', sizeMp: x.sizeMp || 0.92,
        win: x.win || '', promptOnly: !!x.promptOnly, autoDesc: x.autoDesc || '',
        missing: x.hasFile === false, draftUploaded: x.hasFile !== false, restored: true,
      }))
      const L = labels.value
      refs.value.forEach((r, i) => {
        if (r.autoDesc && !(form.prompt || '').includes(r.autoDesc)) r.autoDesc = ''
        if (!r.autoDesc && L[i]) r.autoDesc = detectAutoDesc(L[i].tag, form.prompt || '')
      })
      if (draft.updated_at) draftSavedAt.value = +draft.updated_at || 0
    } catch {}
  }

  async function ensureRefBlob(r: RefItem): Promise<Blob> {
    if (r.file) return r.file
    const res = await fetch(r.url)
    if (!res.ok) {
      r.missing = true
      throw new Error('参考文件已丢失：' + (r.name || r.id) + '，请点击该参考卡片重新选择原文件')
    }
    const blob = await res.blob()
    r.file = blob
    if (!r.bytes) r.bytes = blob.size
    return blob
  }

  /* ---------- 提交 payload 构造 ---------- */
  function readAsDataUrl(file: Blob): Promise<string> {
    return new Promise((res, rej) => {
      const fr = new FileReader()
      fr.onload = () => res(fr.result as string)
      fr.onerror = () => rej(new Error('读取参考文件失败'))
      fr.readAsDataURL(file)
    })
  }
  function loadImageEl(src: string): Promise<HTMLImageElement> {
    return new Promise((res, rej) => { const i = new Image(); i.onload = () => res(i); i.onerror = () => rej(new Error('图片解码失败')); i.src = src })
  }
  async function imageToData(r: RefItem): Promise<string> {
    const raw = await readAsDataUrl(r.file as Blob)
    try {
      const img = await loadImageEl(raw)
      const edge = Math.max(img.naturalWidth, img.naturalHeight)
      if (edge <= 2048 && (r.file as Blob).size <= 4 * 1024 * 1024) return raw
      const k = Math.min(1, 2048 / edge)
      const w = Math.round(img.naturalWidth * k), h = Math.round(img.naturalHeight * k)
      const cv = document.createElement('canvas')
      cv.width = w; cv.height = h
      cv.getContext('2d')!.drawImage(img, 0, 0, w, h)
      return cv.toDataURL('image/jpeg', 0.92)
    } catch { return raw }
  }

  async function buildRefs() {
    const list: any[] = []
    for (const r of refs.value) {
      await ensureRefBlob(r)
      const o: any = { data: r.kind === 'image' ? await imageToData(r) : await readAsDataUrl(r.file as Blob) }
      if (r.kind === 'image') {
        o.size = r.sizeMode === 'max' ? 'max' : (r.sizeMode === 'mp' ? (r.sizeMp || 0.92) + 'mp' : 'match')
        if (r.win.trim()) o.window = r.win.trim()
        if (r.promptOnly) o.prompt_only = true
      } else if (r.kind === 'video') {
        if (r.win.trim()) o.window = r.win.trim()
        if (r.promptOnly) o.prompt_only = true
      }
      list.push(o)
    }
    return list
  }

  function buildPayload(list: any[]) {
    const f = form
    const p: any = { prompt: (f.prompt || '').trim(), refs: list }
    if (f.model) p.model = f.model
    if (f.size) p.size = f.size
    p.frames = +f.frames || 73
    // Tela 0.5.26+ 实时预览：扩散采样中返回低清 PNG，页面轮询时刷新
    p.preview = true
    if (f.seed !== '' && f.seed !== null && !Number.isNaN(+f.seed)) p.seed = +f.seed
    const num = (v: any) => (v === '' || v === null || v === undefined || Number.isNaN(+v)) ? null : +v
    if (num(f.steps) !== null) p.steps = +f.steps
    if (f.sampler) p.sampler = f.sampler
    if (num(f.cfg) !== null) p.cfg = +f.cfg
    if (f.shift) p.shift = f.shift
    if (f.audio) p.audio = f.audio
    if (f.guidance) p.guidance = f.guidance
    if (f.slg) p.slg = f.slg
    if (num(f.denoise) !== null) p.denoise = +f.denoise
    if (num(f.crf) !== null) p.crf = +f.crf
    if (f.pixfmt) p['pix-fmt'] = f.pixfmt
    if (f.upscaler) p.upscaler = f.upscaler
    if (f.refmod) p.refmod = f.refmod
    if (f.neg) p['prompt-neg'] = f.neg
    if (f.dial) p.dial = f.dial
    if (f.facefix) p.facefix = true
    if (f.remake) p.remake = true
    const extra = (f.extra || '').split('\n').map(s => s.trim()).filter(Boolean)
    if (extra.length) p.options = extra
    return p
  }

  /* ---------- 模型 / 服务状态辅助 ---------- */
  const busy = ref(false)
  const imgBusy = ref(false)
  const switching = ref(false)
  const switchTarget = ref<'video' | 'image' | ''>('')
  const switchPhase = ref('')

  function isIdeogram(name: any) { return /ideogram/i.test(String(name || '')) }
  function servedCheckpoint() { return (app.server.model && app.server.model.checkpoint) || '' }
  function servedMode(): 'video' | 'image' | '' {
    const ck = servedCheckpoint()
    if (!ck) return ''
    const m = app.server.model || {}
    if (m.mode === 'image' || m.mode === 'video') return m.mode
    return isIdeogram(ck) ? 'image' : 'video'
  }

  const models = ref<any[]>([])
  const videoModels = computed(() => models.value.filter(x => !x.upscaler))
  const upscalers = computed(() => models.value.filter(x => x.upscaler))

  async function refreshModels() {
    try {
      const m = await api('/v1/models')
      models.value = (m && m.data) || []
      if (!form.model && videoModels.value.length) form.model = videoModels.value[0].id
    } catch {}
  }

  function setMode(m: 'video' | 'image') {
    mode.value = m === 'image' ? 'image' : 'video'
    LS.set('mode', mode.value)
  }

  function requestMode(target: 'video' | 'image') {
    if (target === mode.value || switching.value || busy.value || imgBusy.value) return
    // 生图引擎是 ComfyUI 时不经过 tela serve：切到图片模式只切界面，不需要卸载/重载模型
    if (target === 'image' && imageProvider() === 'comfyui') { setMode(target); return }
    if (app.server.phase !== 'ready' || !servedCheckpoint()) { setMode(target); return }
    const curIsImage = servedMode() === 'image'
    if ((target === 'image') === curIsImage) { setMode(target); return }
    switchTarget.value = target
  }

  async function confirmSwitchModel(target: 'video' | 'image') {
    if (switching.value) return
    switching.value = true
    switchPhase.value = '正在卸载当前模型并加载' + (target === 'image' ? '图片模型' : '视频模型') + '…'
    try {
      const r = await studio('/switch-model', { method: 'POST', json: { mode: target } })
      if (!r || !r.ok) { switchPhase.value = (r && r.error) || '切换失败'; return }
      for (let i = 0; i < 450; i++) {
        await sleep(1200)
        await app.refreshServer()
        const st = app.server
        switchPhase.value = st.phase === 'ready' ? '新模型加载完成'
          : (st.health ? '正在加载权重…' : '正在启动 tela serve…')
        if (st.phase === 'ready') {
          setMode(target)
          switchTarget.value = ''
          switching.value = false
          toast('已加载 ' + String((st.model && st.model.checkpoint) || '').replace(/\.safetensors$/, ''), 'ok')
          return
        }
        if (st.phase === 'failed') { switchPhase.value = '加载失败：' + (st.error || '看服务日志'); return }
      }
      switchPhase.value = '等待模型加载超时，看看服务日志'
    } catch (e: any) {
      switchPhase.value = '切换失败：' + e.message
    } finally {
      switching.value = false
    }
  }

  /* ---------- 任务（视频） ---------- */
  const jobs = ref<Job[]>(LS.get('jobs', []) || [])
  const liveId = ref('')
  const previewJob = ref<Job | null>(null)
  const previewUrl = ref('')
  const previewLoading = ref(false)
  const previewError = ref('')
  const liveJob = computed(() => jobs.value.find(j => j.id === liveId.value) || null)
  const blobCache = new Map<string, string>()
  const timers: Record<string, number> = {}
  let jobsPushTimer: number | null = null

  /* ---------- 实时预览（Tela 0.5.26 /v1/videos/{id}/preview）：只放内存，不写入 localStorage ---------- */
  const livePreviews = reactive<Record<string, string>>({})
  const previewFetching = new Set<string>()
  const previewFetchedAt: Record<string, number> = {}

  function livePreviewUrl(id: string): string {
    return (id && livePreviews[id]) || ''
  }
  function clearLivePreview(id: string) {
    const old = livePreviews[id]
    if (old) {
      try { URL.revokeObjectURL(old) } catch {}
      delete livePreviews[id]
    }
    delete previewFetchedAt[id]
  }
  async function fetchLivePreview(id: string) {
    if (!id || previewFetching.has(id)) return
    const now = Date.now()
    if (now - (previewFetchedAt[id] || 0) < 1200) return
    previewFetching.add(id)
    previewFetchedAt[id] = now
    try {
      const r = await fetch('/v1/videos/' + encodeURIComponent(id) + '/preview?t=' + now, { cache: 'no-store' })
      if (!r.ok) return
      const ct = (r.headers.get('content-type') || '').toLowerCase()
      if (ct && !ct.startsWith('image/')) return
      const blob = await r.blob()
      if (!blob.size) return
      // 任务可能在请求途中结束，丢弃过期的预览
      if (previewFetchedAt[id] === undefined) return
      const url = URL.createObjectURL(blob)
      const old = livePreviews[id]
      livePreviews[id] = url
      if (old) { try { URL.revokeObjectURL(old) } catch {} }
    } catch {
      /* 预览失败不影响主任务；下次轮询再试 */
    } finally {
      previewFetching.delete(id)
    }
  }

  const activeStatus = (s: string) => s === 'queued' || s === 'in_progress'
  const statusText = (s: string) => (({ queued: '排队', in_progress: '生成中', completed: '完成', failed: '失败', cancelled: '取消' }) as any)[s] || s

  // 服务端已经存在的任务 id：浏览器只登记自己新建的任务，绝不再把本地整表 PUT 回服务端覆盖 owner/bound/progress
  const syncedJobIds = new Set<string>()
  let jobsPushInFlight = false

  function pushJobs(immediate = false) {
    const send = () => {
      if (jobsPushInFlight) return
      const pending = jobs.value.filter(j => j && j.id && !syncedJobIds.has(j.id)).slice(0, 80)
      if (!pending.length) return
      const list = pending.map(j => {
        const o: any = { ...j }
        if (o.archived || (typeof o.poster === 'string' && o.poster.length > 200000)) delete o.poster
        return o
      })
      jobsPushInFlight = true
      fetch('/__studio/jobs', { method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ jobs: list }) })
        .then(r => { if (r.ok) pending.forEach(j => syncedJobIds.add(j.id)) })
        .catch(() => {})
        .finally(() => {
          jobsPushInFlight = false
          if (jobs.value.some(j => j && j.id && !syncedJobIds.has(j.id))) schedulePushJobs(500)
        })
    }
    if (immediate) { if (jobsPushTimer) clearTimeout(jobsPushTimer); send() }
    else schedulePushJobs(500)
  }
  function schedulePushJobs(ms: number) {
    if (jobsPushTimer) clearTimeout(jobsPushTimer)
    jobsPushTimer = window.setTimeout(() => { jobsPushTimer = null; pushJobs(true) }, ms)
  }

  function persistJobs() {
    const list = jobs.value.slice(0, 300).map((j, i) => ({ ...j, poster: i < 80 ? (j.poster || '') : '' }))
    jobs.value = list
    LS.set('jobs', list)
    pushJobs(false)
  }

  async function loadServerJobs() {
    let remote: Job[] = []
    try {
      const r = await fetch('/__studio/jobs')
      if (r.ok) { const d = await r.json(); remote = Array.isArray(d.jobs) ? d.jobs : [] }
    } catch {}
    const map = new Map<string, Job>()
    remote.forEach(j => { if (j && j.id) { map.set(j.id, j); syncedJobIds.add(j.id) } })
    for (const j of jobs.value) {
      if (!j || !j.id) continue
      const old = map.get(j.id)
      if (!old) { map.set(j.id, j); continue }
      const merged: Job = { ...old, ...j }
      if (!j.prompt && old.prompt) merged.prompt = old.prompt
      if (!j.createdAt && old.createdAt) merged.createdAt = old.createdAt
      if (!j.size && old.size) merged.size = old.size
      if (!j.frames && old.frames) merged.frames = old.frames
      if (!j.owner && old.owner) merged.owner = old.owner
      if (old.first_frame) merged.first_frame = true
      // 任务状态以服务端为准；进度取较大值（避免回退），完成一律 100
      merged.status = old.status
      merged.progress = old.status === 'completed' ? 100 : Math.max(Number(old.progress) || 0, Number(j.progress) || 0)
      merged.error = old.error ?? null
      merged.archived = !!(j.archived || old.archived)
      merged.bound = !!(j.bound || old.bound)
      merged.missing = !!(j.missing || old.missing)
      if (old.elapsed != null) merged.elapsed = old.elapsed
      else if (j.elapsed != null) merged.elapsed = j.elapsed
      map.set(j.id, merged)
    }
    jobs.value = Array.from(map.values()).filter(j => j && j.id)
      .sort((a, b) => (b.createdAt || 0) - (a.createdAt || 0)).slice(0, 300)
    LS.set('jobs', jobs.value)
    // 服务端批量/刷新恢复的活跃视频任务：立刻开始轮询进度（卡片顶部进度条才会动）
    jobs.value.filter(j => activeStatus(j.status)).forEach(j => track(j.id))
  }

  function archiveVideoUrl(id: string) { return '/__studio/archive/' + encodeURIComponent(id) + '/video' }
  function archivePosterUrl(id: string) { return '/__studio/archive/' + encodeURIComponent(id) + '/poster' }

  const archiveList = ref<any[]>([])
  const archive = computed<Record<string, any>>(() => {
    const m: Record<string, any> = {}
    for (const x of archiveList.value) if (x && x.id) m[x.id] = x
    return m
  })
  const archiveDir = ref('')

  async function refreshArchive() {
    try {
      const r = await fetch('/__studio/archive')
      if (!r.ok) return
      const d = await r.json()
      archiveList.value = d.data || []
      archiveDir.value = d.dir || ''
      const map: Record<string, any> = {}
      archiveList.value.forEach(x => { map[x.id] = x })
      let changed = false
      jobs.value.forEach(j => {
        const ax = map[j.id]
        if (!ax) return
        if (!j.archived) { j.archived = true; changed = true }
        if (j.elapsed == null && ax.elapsed != null) { j.elapsed = Number(ax.elapsed); changed = true }
      })
      const have = new Set(jobs.value.map(j => j.id))
      for (const x of archiveList.value) {
        if (!x || !x.id || have.has(x.id)) continue
        const m = x.meta || {}
        const up = m.upstream || {}
        jobs.value.push({
          id: x.id,
          createdAt: m.created_at || up.created_at || x.mtime || 0,
          prompt: m.prompt || '',
          model: m.model || up.model || '',
          size: m.size || up.size || '',
          frames: m.frames || up.frames || undefined,
          seed: (m.seed !== undefined && m.seed !== null) ? m.seed : (up.seed ?? -1),
          status: 'completed', progress: 100, error: null, poster: '',
          elapsed: (x.elapsed != null ? Number(x.elapsed) : (m.elapsed != null ? Number(m.elapsed) : (up.elapsed_s != null ? Number(up.elapsed_s) : undefined))),
          archived: true, missing: false, fromArchive: true,
        })
        have.add(x.id)
        changed = true
      }
      if (changed) {
        jobs.value.sort((a, b) => (b.createdAt || 0) - (a.createdAt || 0))
        persistJobs()
      }
      // 归档完成后：带 owner 的镜头任务自动回填成片（刷新页面后也会在这里补绑）
      jobs.value.forEach(j => { if (j.owner && j.owner.type === 'shot' && !j.bound && j.archived) tryAutoBindShot(j) })
    } catch {}
  }

  /** 这条分镜当前正在跑（或 10 分钟内刚失败）的视频任务：卡片进度条/报错用 */
  function activeShotJob(shot: string): Job | null {
    const sid = (shot || '').toUpperCase()
    const list = jobs.value.filter(j => j.owner && j.owner.type === 'shot' && String(j.owner.shot || '').toUpperCase() === sid)
    return list.find(j => activeStatus(j.status)) ||
      list.find(j => j.status === 'failed' && (Date.now() / 1000 - (j.createdAt || 0)) < 600) || null
  }

  const bindTrying = new Set<string>()
  async function tryAutoBindShot(j: Job) {
    if (!j || !j.owner || j.owner.type !== 'shot' || !j.owner.shot || j.bound) return
    if (bindTrying.has(j.id)) return
    bindTrying.add(j.id)
    try {
      const shot = String(j.owner.shot).toUpperCase()
      await studio('/story/shot-media', { method: 'POST', json: { shot, vid: j.id, make_picked: true } })
      j.bound = true
      persistJobs()
      if (liveSessionJobs.has(j.id)) toast(`${shot} 视频已生成并自动设为成片`, 'ok')
      try { await story.flushNow(); await story.load() } catch {}
    } catch (e: any) {
      j.bound = false  // 服务端可能还没归档完，下次 refreshArchive 再试
    } finally {
      bindTrying.delete(j.id)
    }
  }

  function jobCoverSrc(j: Job) {
    const a = archive.value[j.id]
    // 已归档：直接用服务端封面端点（缺封面时端点会现场抽帧），不依赖可能尚未刷新的 a.poster
    if (a || j.archived) return archivePosterUrl(j.id) + '?t=' + (a?.mtime || j.createdAt || 0)
    return j.poster || ''
  }

  function archiveJob(j: Job) {
    if (!j || !j.id || j.archived) return
    fetch('/__studio/archive/' + encodeURIComponent(j.id), {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ prompt: j.prompt || '', size: j.size || '', frames: j.frames || null, seed: j.seed ?? null, model: j.model || '', created_at: j.createdAt || null, elapsed: j.elapsed ?? null, first_frame: !!j.first_frame }),
    }).catch(() => {})
    window.setTimeout(refreshArchive, 4000)
    window.setTimeout(refreshArchive, 12000)
  }

  async function fetchArchiveBlob(id: string) {
    const r = await fetch(archiveVideoUrl(id))
    if (!r.ok) return null
    return await r.blob()
  }

  async function fetchContent(job: Job): Promise<Blob> {
    if (job.archived || archive.value[job.id]) {
      const blob = await fetchArchiveBlob(job.id).catch(() => null)
      if (blob) return blob
    }
    const res = await fetch('/v1/videos/' + job.id + '/content')
    if (!res.ok) {
      let msg = 'HTTP ' + res.status
      try { const j = await res.json(); if (j.error) msg = (j.error.message || j.error) } catch {}
      if (res.status === 404 || /not found/i.test(String(msg))) {
        const archived = await fetchArchiveBlob(job.id).catch(() => null)
        if (archived) return archived
        job.missing = true
        persistJobs()
        const err: any = new Error('tela 已无此任务（服务重启或结果过期约 1 小时），且未归档到本机')
        err.code = 'gone'
        throw err
      }
      throw new Error(msg)
    }
    archiveJob(job)
    return await res.blob()
  }

  async function ensurePoster(job: Job) {
    if (job.poster) return
    try {
      const blob = await fetchContent(job)
      const url = URL.createObjectURL(blob)
      try {
        const v = document.createElement('video')
        v.muted = true; v.src = url; v.preload = 'auto'
        await new Promise((res, rej) => { v.onloadeddata = res; v.onerror = rej; window.setTimeout(rej, 4000) })
        try { v.currentTime = 0 } catch {}
        await sleep(120)
        const cv = document.createElement('canvas')
        cv.width = 240; cv.height = 135
        const ctx = cv.getContext('2d')!
        const r = Math.min(240 / v.videoWidth, 135 / v.videoHeight)
        const w = v.videoWidth * r, h = v.videoHeight * r
        ctx.fillStyle = '#000'; ctx.fillRect(0, 0, 240, 135)
        ctx.drawImage(v, (240 - w) / 2, (135 - h) / 2, w, h)
        job.poster = cv.toDataURL('image/jpeg', 0.62)
        persistJobs()
      } catch {} finally { URL.revokeObjectURL(url) }
    } catch {}
  }

  function track(id: string) {
    if (timers[id]) return
    liveSessionJobs.add(id)
    let failCount = 0
    const startedAt = Date.now()
    const failStop = (msg: string) => {
      const j = jobs.value.find(x => x.id === id)
      if (j) {
        j.status = 'failed'
        j.error = msg
        if (liveId.value === id) liveId.value = ''
        persistJobs()
      }
      stop()
      clearLivePreview(id)
    }
    const tick = async () => {
      const j = jobs.value.find(x => x.id === id)
      if (!j) { stop(); clearLivePreview(id); return }
      // 页面在后台时暂停轮询，回到前台后下一个 tick 自动恢复
      if (document.hidden) return
      if (activeStatus(j.status) && Date.now() - startedAt > 45 * 60 * 1000) {
        failStop('任务等待超时（超过 45 分钟没有结束），已停止跟踪')
        return
      }
      try {
        const d = await api('/v1/videos/' + id)
        failCount = 0
        j.status = d.status
        // 进度单调不回退（服务端偶发 60→59 时取本地已到达的最大值）；完成置 100
        j.progress = d.status === 'completed' ? 100 : Math.max(Number(j.progress) || 0, Number(d.progress) || 0)
        j.frames = d.frames || j.frames
        j.size = d.size || j.size
        j.error = d.error ? (d.error.message || JSON.stringify(d.error)) : null
        if (d.elapsed_s != null) j.elapsed = Number(d.elapsed_s)
        j.tela = d.tela || j.tela
        if (!activeStatus(d.status)) {
          stop()
          clearLivePreview(id)
          persistJobs()
          if (d.status === 'completed') {
            toast('生成完成 · ' + id.slice(-8), 'ok')
            archiveJob(j)
            ensurePoster(j).catch(() => {})
          } else if (d.status === 'failed') {
            if (liveId.value === id) liveId.value = ''
            toast('生成失败：' + (j.error || ''), 'err')
          }
        } else {
          if (d.preview_available) fetchLivePreview(id).catch(() => {})
          persistJobs()
        }
      } catch (e: any) {
        if (e && e.status === 404) {
          failCount = 0
          failStop('Tela 已无此任务（服务重启或结果过期），已停止跟踪')
          return
        }
        failCount += 1
        j.error = e.message
        if (failCount >= 3) {
          failStop('查询任务状态连续失败，已停止跟踪：' + (e.message || '连接异常'))
        }
      }
    }
    const stop = () => { clearInterval(timers[id]); delete timers[id] }
    timers[id] = window.setInterval(tick, 900)
    tick()
  }

  async function generateVideo() {
    if (busy.value || imgBusy.value) return
    if (app.server.phase !== 'ready') { toast('服务还没就绪，先启动 tela serve', 'err'); return }
    if (servedMode() === 'image' || isIdeogram(servedCheckpoint())) {
      switchTarget.value = 'video'
      return
    }
    if (!(form.prompt || '').trim()) { toast('先写提示词', 'err'); return }
    if (draftTimer) { clearTimeout(draftTimer); draftTimer = null }
    saveDraftNow()
    busy.value = true
    try {
      const list = await buildRefs()
      const payload = buildPayload(list)
      if (firstFrameIid.value) {
        try {
          const ff = await blobToDataUrl(await imageItemToFile({ id: firstFrameIid.value, mtime: Date.now() }))
          if (ff) payload.first_frame = ff
        } catch (e: any) {
          throw new Error('读取首帧承接图片失败：' + (e?.message || e))
        }
      }
      const job = await api('/v1/videos', { method: 'POST', json: payload })
      const entry: Job = {
        id: job.id, createdAt: job.created_at || Math.floor(Date.now() / 1000),
        prompt: (form.prompt || '').trim(), model: job.model, size: job.size, frames: job.frames,
        seed: form.seed, status: job.status || 'queued', progress: 0, error: null, poster: '',
        first_frame: !!payload.first_frame,
      }
      jobs.value.unshift(entry)
      persistJobs()
      liveId.value = entry.id
      track(job.id)
      toast('已提交 ' + job.id, 'ok')
    } catch (e: any) {
      toast('提交失败：' + e.message, 'err')
    } finally {
      busy.value = false
    }
  }

  function openPreview(job: Job) {
    previewJob.value = job
    previewError.value = ''
    previewUrl.value = ''
    previewLoading.value = true
    ;(async () => {
      try {
        const cached = blobCache.get(job.id)
        if (cached) { previewUrl.value = cached; previewLoading.value = false; return }
        const blob = await fetchContent(job)
        const url = URL.createObjectURL(blob)
        if (blobCache.size > 5) {
          const first = blobCache.keys().next().value as string
          const old = blobCache.get(first)
          if (old) URL.revokeObjectURL(old)
          blobCache.delete(first)
        }
        blobCache.set(job.id, url)
        previewUrl.value = url
      } catch (e: any) {
        previewError.value = e.message
        if (e.code !== 'gone') toast('取视频失败：' + e.message, 'err')
      } finally {
        previewLoading.value = false
      }
    })()
  }
  function closePreview() {
    previewJob.value = null
    previewUrl.value = ''
    previewError.value = ''
  }

  function makeName(job: Job) {
    const d = new Date((job.createdAt || Date.now() / 1000) * 1000)
    const map: Record<string, string> = {
      date: '' + d.getFullYear() + pad2(d.getMonth() + 1) + pad2(d.getDate()),
      time: pad2(d.getHours()) + pad2(d.getMinutes()) + pad2(d.getSeconds()),
      seed: String(job.seed ?? 'rand'), id: job.id,
      model: (job.model || 'tela').replace(/\.safetensors$/, '').replace(/[\\/:*?"<>|]/g, '-'),
    }
    return (out.value.tpl || 'tela_{date}_{time}').replace(/\{(\w+)\}/g, (m: string, k: string) => (k in map ? map[k] : m)) + '.mp4'
  }

  async function downloadJob(job: Job) {
    try {
      const blob = await fetchContent(job)
      const url = URL.createObjectURL(blob)
      const a = document.createElement('a')
      a.href = url; a.download = makeName(job)
      document.body.appendChild(a); a.click(); a.remove()
      window.setTimeout(() => URL.revokeObjectURL(url), 4000)
      toast('已交给浏览器下载', 'ok')
    } catch (e: any) { toast('下载失败：' + e.message, 'err') }
  }

  /* ---------- 图片生成 ---------- */
  const images = ref<ImageItem[]>([])
  const imagesDir = ref('')
  const previewImage = ref<ImageItem | null>(null)
  const imageJobs = ref<ImageJob[]>([])
  let imgJobsTimer: number | null = null
  const imgJobsSeen = new Set<string>()
  let imgJobsHydrated = false
  let imgPollBusy = false
  // 只有本次页面会话里真正轮询过的视频任务才弹「自动设为成片」提示；刷新/启动时补绑历史任务保持静默
  const liveSessionJobs = new Set<string>()

  function imageProvider(): 'comfyui' | 'tela' {
    return app.imageProvider === 'tela' ? 'tela' : 'comfyui'
  }

  function imageUrl(it: ImageItem) { return '/__studio/images/' + encodeURIComponent(it.id) + '/file?t=' + (it.mtime || 0) }
  async function loadImages() {
    try {
      const r = await fetch('/__studio/images')
      if (!r.ok) return
      const d = await r.json()
      images.value = Array.isArray(d.data) ? d.data : []
      imagesDir.value = d.dir || ''
    } catch {}
  }
  function currentImageModelName() {
    const sc = servedCheckpoint()
    if (sc && isIdeogram(sc)) return sc
    return form.model || ''
  }
  function buildImagePayload(list: any[], modelName: string) {
    const ip = imgParams
    const ideo = isIdeogram(modelName)
    const num = (v: any) => (v === '' || v === null || v === undefined || Number.isNaN(+v)) ? null : +v
    const p: any = { prompt: (form.prompt || '').trim(), refs: list }
    if (modelName) p.model = modelName
    p.size = ip.size || '1024x1024'
    const iseed = num(ip.seed)
    if (iseed !== null) p.seed = iseed
    const imgExtra = (ip.extra || '').split('\n').map(s => s.trim()).filter(Boolean)
    if (ideo) {
      p.steps = num(ip.steps) || 12
      p.sampler = 'euler'
      const extra = imgExtra.filter(x => /^(snapback|vae)\s*=/i.test(x))
      p.options = extra.slice()
      if (list.length >= 2 && !p.options.some((x: string) => /^snapback\s*=/i.test(x))) p.options.push('snapback=off')
    } else {
      if (num(ip.steps)) p.steps = num(ip.steps)
      if (imgExtra.length) p.options = imgExtra
    }
    p.response_format = 'url'
    p.output_format = 'png'
    return p
  }
  async function buildImageRefs(ideo: boolean) {
    const outArr: any[] = []
    for (const r of refs.value) {
      if (r.kind !== 'image') continue
      await ensureRefBlob(r)
      const data = await imageToData(r)
      if (ideo) { outArr.push(data); continue }
      const o: any = { data }
      o.size = r.sizeMode === 'max' ? 'max' : (r.sizeMode === 'mp' ? (r.sizeMp || 0.92) + 'mp' : 'match')
      if (r.promptOnly) o.prompt_only = true
      if (r.win.trim()) o.window = r.win.trim()
      outArr.push(o)
    }
    return outArr
  }
  function blobToDataUrl(blob: Blob): Promise<string> {
    return new Promise((res, rej) => { const fr = new FileReader(); fr.onload = () => res(fr.result as string); fr.onerror = rej; fr.readAsDataURL(blob) })
  }
  function newImageId() { return 'img_' + Date.now().toString(36) + '_' + Math.random().toString(36).slice(2, 6) }

  async function generateImage() {
    if (imgBusy.value || busy.value) return
    const provider = imageProvider()
    if (!(form.prompt || '').trim()) { toast('先写提示词', 'err'); return }
    if (app.server.health && app.server.health.jobs_in_progress > 0) { toast('视频任务正在生成，等它跑完再出图（GPU 一次只跑一个）', 'err'); return }
    if (provider === 'tela') {
      if (app.server.phase !== 'ready') { toast('服务还没就绪，先启动 tela serve', 'err'); return }
      if (servedMode() !== 'image') { switchTarget.value = 'image'; return }
    }
    if (draftTimer) { clearTimeout(draftTimer); draftTimer = null }
    saveDraftNow()
    let refsData: string[] = []
    try {
      if (provider === 'tela') {
        const list = await buildImageRefs(true)
        refsData = list.filter((x: any) => typeof x === 'string').slice(0, 4)
      } else if (refs.value.some(r => r.kind === 'image')) {
        toast('ComfyUI · z-image 是文生图，参考图不会送进模型（要图生图请到设置里切回 Tela · Ideogram）', 'err')
      }
    } catch (e: any) {
      toast('读取参考图失败：' + e.message, 'err'); return
    }
    imgBusy.value = true
    try {
      // 走服务端后台任务：刷新/关页面也会继续跑，完成后自动回填图片库并预览
      await startImageJob({
        prompt: form.prompt, size: imgParams.size, steps: imgParams.steps, seed: imgParams.seed,
        refsData, owner: { type: 'gen' },
      })
    } catch (e: any) {
      imgBusy.value = false
      toast('图片生成提交失败：' + e.message, 'err')
    }
  }

  /* ---------- 服务端后台生图任务（刷新/关页面不中断，完成后自动回绑资产） ---------- */
  async function startImageJob(opts: {
    prompt: string; size?: string; steps?: any; seed?: any
    refIids?: string[]; refsData?: string[]
    owner?: { type: string; code?: string; [k: string]: any }
  }): Promise<ImageJob> {
    const prompt = (opts.prompt || '').trim()
    if (!prompt) throw new Error('生图提示词为空')
    const body: any = { prompt, size: opts.size || '1024x1024', owner: opts.owner || { type: 'gen' } }
    const num = (v: any) => (v === '' || v === null || v === undefined || Number.isNaN(+v)) ? null : +v
    if (num(opts.steps) !== null) body.steps = +opts.steps
    const sd = num(opts.seed)
    if (sd !== null && sd >= 0) body.seed = sd
    if (opts.refIids && opts.refIids.length) body.ref_iids = opts.refIids.slice(0, 4)
    if (opts.refsData && opts.refsData.length) body.refs_data = opts.refsData.slice(0, 4)
    const d = await studio('/gen/image', { method: 'POST', json: body })
    const job = d.job as ImageJob
    if (job && job.id) {
      upsertImageJob(job)
      if ((job.owner || {}).type === 'gen') imgBusy.value = true
      startImageJobsPoll()
    }
    return job
  }

  /** 某资产当前正在跑（或 10 分钟内刚失败）的生图任务：卡片进度条 / 报错用 */
  function assetImageJob(code: string): ImageJob | null {
    const up = (code || '').toUpperCase()
    const list = imageJobs.value.filter(j => j.owner && j.owner.type === 'asset' && String(j.owner.code || '').toUpperCase() === up)
    const running = list.find(j => j.status === 'running')
    if (running) return running
    const failed = list.find(j => j.status === 'failed' && (Date.now() / 1000 - (j.updatedAt || j.createdAt || 0)) < 600)
    return failed || null
  }

  function upsertImageJob(j: ImageJob) {
    if (!j || !j.id) return
    const i = imageJobs.value.findIndex(x => x.id === j.id)
    if (i >= 0) imageJobs.value[i] = { ...imageJobs.value[i], ...j }
    else imageJobs.value.unshift(j)
    imageJobs.value.sort((a, b) => (b.createdAt || 0) - (a.createdAt || 0))
    if (imageJobs.value.length > 40) imageJobs.value = imageJobs.value.slice(0, 40)
  }

  function startImageJobsPoll() {
    if (imgJobsTimer) return
    imgJobsTimer = window.setInterval(() => { loadImageJobs() }, 1000)
  }
  function stopImageJobsPoll() {
    if (imgJobsTimer) { clearInterval(imgJobsTimer); imgJobsTimer = null }
  }

  async function loadImageJobs() {
    if (imgPollBusy) return
    imgPollBusy = true
    try {
      const r = await fetch('/__studio/gen/jobs')
      if (!r.ok) return
      const d = await r.json()
      const list: ImageJob[] = Array.isArray(d.jobs) ? d.jobs : []
      for (const j of list) {
        const prev = imageJobs.value.find(x => x.id === j.id)
        if (prev && prev.status !== 'running' && j.status === 'running') j.status = prev.status  // 防状态回退
        upsertImageJob(j)
      }
      // 首次加载服务端历史任务时只把它们标记为“已看过”，不重放历史成功/失败提示；
      // 之后页面保持打开期间新完成/新失败的任务才会弹 toast。
      if (!imgJobsHydrated) {
        imgJobsHydrated = true
        for (const j of imageJobs.value) {
          if (j.status === 'running') continue
          imgJobsSeen.add(j.id + ':' + j.status)
          if (j.status === 'failed') imgJobsSeen.add(j.id + ':fail')
        }
      }
      if (imageJobs.value.some(j => j.status === 'running')) startImageJobsPoll()
      else stopImageJobsPoll()
      await settleImageJobs()
    } catch {} finally {
      imgPollBusy = false
    }
  }

  /** 处理已完成/失败的生图任务：toast、刷新图片库、刷新故事（资产主图回填） */
  async function settleImageJobs() {
    let needImages = false, assetDone = false
    let newDoneGen: ImageJob | null = null
    for (const j of imageJobs.value) {
      if (j.status === 'running') continue
      const key = j.id + ':' + j.status
      if (imgJobsSeen.has(key)) continue
      imgJobsSeen.add(key)
      const owner = j.owner || { type: 'gen' }
      const result = j.result || ({} as any)
      const secs = (j.elapsed != null ? j.elapsed : result.elapsed)
      const secTxt = (secs !== '' && secs != null) ? ' · ' + secs + 's' : ''
      if (j.status === 'done') {
        needImages = true
        if (owner.type === 'asset') {
          assetDone = true
          const st = j.bound && j.bound.status_changed ? '，状态改为「沿用现图」' : ''
          toast(`${owner.code} 图片已生成并设为主图${st}${secTxt}`, 'ok')
        } else if (owner.type === 'gen') {
          imgBusy.value = false
          newDoneGen = j
          toast('图片已生成' + secTxt, 'ok')
        } else {
          toast('图片已生成' + secTxt, 'ok')
        }
      } else if (j.status === 'failed') {
        if (owner.type === 'gen') imgBusy.value = false
        const fkey = j.id + ':fail'
        if (!imgJobsSeen.has(fkey)) {
          imgJobsSeen.add(fkey)
          toast((owner.type === 'asset' && owner.code ? owner.code + ' ' : '') + '图片生成失败：' + (j.error || '未知错误'), 'err')
        }
      }
    }
    if (needImages) {
      await loadImages()
      if (newDoneGen) {
        const iid = (newDoneGen.result && newDoneGen.result.iid) || ''
        const it = images.value.find(x => x.id === iid)
        if (it) previewImage.value = it
      }
      if (assetDone) {
        try { await story.flushNow(); await story.load() } catch {}
      }
    }
    // 有工作台生图任务在跑时，按钮保持转圈
    if (imageJobs.value.some(j => j.status === 'running' && (j.owner || {}).type === 'gen')) imgBusy.value = true
  }

  async function generateVideoFor(opts: {
    prompt: string; frames?: number; size?: string; seed?: any; refIids?: string[]; extra?: string; model?: string
    firstFrameIid?: string
    owner?: { type: string; shot?: string; [k: string]: any }
  }): Promise<Job> {
    if (busy.value || imgBusy.value) throw new Error('已有生成任务在进行，等它结束再试')
    if (app.server.phase !== 'ready') throw new Error('tela serve 还没就绪，先到「片场」页启动服务')
    if (servedMode() === 'image' || isIdeogram(servedCheckpoint())) throw new Error('当前加载的是图片模型，请先切换到视频模型')
    const prompt = (opts.prompt || '').trim()
    if (!prompt) throw new Error('提示词为空')
    if (imageJobs.value.some(j => j.status === 'running')) throw new Error('有图片正在生成，等它跑完再出视频（GPU 共用显存，一次只跑一个）')
    if (app.server.health && (app.server.health.jobs_in_progress > 0)) throw new Error('当前有视频任务在跑，等它结束再提交')
    if (busy.value) throw new Error('正在提交，请稍候')
    busy.value = true
    try {
      const list: any[] = []
      for (const iid of (opts.refIids || []).slice(0, REF_LIMITS.image)) {
        const f = await imageItemToFile({ id: iid, mtime: 0 })
        const data = await imageToData({ file: f } as RefItem)
        list.push({ data, size: 'match' })
      }
      const fr = Number(opts.frames) || 73
      const payload: any = { prompt, refs: list, frames: fr, preview: true }
      if (opts.size) payload.size = opts.size
      if (opts.firstFrameIid) {
        const ff = await imageItemToFile({ id: opts.firstFrameIid, mtime: 0 })
        const data = await blobToDataUrl(ff)
        if (data) payload.first_frame = data
      }
      if (opts.model) payload.model = opts.model
      const sd = (opts.seed === '' || opts.seed === null || opts.seed === undefined || Number.isNaN(+opts.seed)) ? null : +opts.seed
      if (sd !== null) payload.seed = sd
      const extra = (opts.extra || '').split('\n').map(s => s.trim()).filter(Boolean)
      if (extra.length) payload.options = extra
      const job = await api('/v1/videos', { method: 'POST', json: payload })
      const entry: Job = {
        id: job.id, createdAt: job.created_at || Math.floor(Date.now() / 1000),
        prompt, model: job.model, size: job.size, frames: job.frames,
        seed: sd === null ? -1 : sd, status: job.status || 'queued', progress: 0, error: null, poster: '',
        owner: opts.owner, bound: false, first_frame: !!payload.first_frame,
      }
      jobs.value.unshift(entry)
      persistJobs()
      liveId.value = entry.id
      track(job.id)
      return entry
    } finally {
      busy.value = false
    }
  }

  async function imageItemToFile(it: { id: string; mtime?: number }): Promise<File> {
    const res = await fetch('/__studio/images/' + encodeURIComponent(it.id) + '/file?t=' + (it.mtime || 0))
    if (!res.ok) throw new Error('读取图片失败 HTTP ' + res.status)
    const blob = await res.blob()
    return new File([blob], (it.id || 'image') + '.png', { type: blob.type || 'image/png' })
  }

  async function addImageAsRef(it: ImageItem) {
    if (!it) return
    if (refs.value.length >= REF_LIMITS.total) { toast('参考合计最多 ' + REF_LIMITS.total + ' 个', 'err'); return }
    if (refCounts.value.image >= REF_LIMITS.image) { toast('图片最多 ' + REF_LIMITS.image + ' 张', 'err'); return }
    let f: File
    try { f = await imageItemToFile(it) } catch (e: any) { toast('加入参考失败：' + e.message, 'err'); return }
    const r = makeRef('image', f, f.name, { w: it.w || 0, h: it.h || 0 })
    refs.value.push(r)
    appendTokens([r])
    uploadDraftFile(r)
    scheduleDraftSave()
    previewImage.value = null
    setMode('video')
    toast('已加入参考素材 ' + labels.value[refs.value.indexOf(r)].tag, 'ok')
  }

  async function replaceRefWithImage(refId: string, it: ImageItem) {
    const r = refs.value.find(x => x.id === refId)
    if (!r || !it) return
    try {
      const f = await imageItemToFile(it)
      await replaceRefFile(refId, f)
      if (it.w && it.h) r.w = it.w
      r.h = it.h || r.h
      scheduleDraftSave()
      previewImage.value = null
    } catch (e: any) { toast('替换失败：' + e.message, 'err') }
  }

  async function deleteImage(it: ImageItem) {
    if (!it) return
    try {
      const res = await fetch('/__studio/images/' + encodeURIComponent(it.id), { method: 'DELETE' })
      if (!res.ok) throw new Error('HTTP ' + res.status)
      images.value = images.value.filter(x => x.id !== it.id)
      if (previewImage.value && previewImage.value.id === it.id) previewImage.value = null
      toast('已删除', 'ok')
    } catch (e: any) { toast('删除失败：' + e.message, 'err') }
  }

  function downloadImage(it: ImageItem) {
    const a = document.createElement('a')
    a.href = imageUrl(it)
    a.download = (it.id || 'image') + '.png'
    document.body.appendChild(a); a.click()
    window.setTimeout(() => a.remove(), 100)
  }

  /* ---------- 预填 + 回绑 ---------- */
  const prefillCtx = ref<PrefillCtx | null>(null)

  async function applyPrefill(pf: string, code: string, sid: string) {
    draftEpoch++
    if (pf === 'asset') {
      const c = (code || '').trim().toUpperCase()
      if (!c) throw new Error('缺少资产编号')
      const d = await studio('/story/prefill?type=asset&code=' + encodeURIComponent(c))
      if (!d.ok) throw new Error(d.error || '读取资产失败')
      prefillCtx.value = { type: 'asset', code: c, name: d.name || '', bound: [] }
      firstFrameIid.value = ''
      setMode('image')
      if (d.size) imgParams.size = d.size
      form.prompt = d.styled_prompt || d.prompt || ''
      loadImages()
      saveDraftNow()
      toast(`已按资产 ${c}「${d.name || ''}」预填出图设置` + (d.style_label ? `（风格：${d.style_label}）` : '') + (d.images && d.images.length ? `（已有 ${d.images.length} 张绑图）` : ''), 'ok')
    } else if (pf === 'shot') {
      const id = (sid || '').trim().toUpperCase()
      if (!id) throw new Error('缺少镜头编号')
      const d = await studio('/story/prefill?type=shot&id=' + encodeURIComponent(id))
      if (!d.ok) throw new Error(d.error || '读取镜头失败')
      prefillCtx.value = { type: 'shot', shot: id, bound: [] }
      setMode('video')
      clearRefs()
      const ffIid = String(d.first_frame_iid || '')
      firstFrameIid.value = ffIid
      let added = 0
      for (const r of d.refs || []) {
        if (!r.iid) continue
        if (ffIid && r.type === 'prev_tail') continue
        if (added >= REF_LIMITS.image) break
        try {
          const f = await imageItemToFile({ id: r.iid, mtime: 0 })
          const nm = (r.type === 'prev_tail'
            ? (r.name || ('上一镜结束帧 ' + (r.from_shot || '')))
            : ((r.asset || '') + ' ' + (r.name || ''))).trim()
          const ref = makeRef('image', f, nm + '.png', { role: nm })
          refs.value.push(ref)
          uploadDraftFile(ref)
          added++
        } catch (e: any) { toast('参考图拉取失败 ' + r.asset + '：' + e.message, 'err') }
      }
      if (d.size) form.size = d.size
      if (d.frames) form.frames = d.frames
      form.prompt = d.prompt || ''
      saveDraftNow()
      if (d.missing && d.missing.length) {
        toast('这些参考还没有可用图片：' + d.missing.join('、') + '（资产请先去资产库绑图；尾帧需先生成并绑定上一镜成片）', 'err')
      }
      toast(`已按镜头 ${id} 预填：${added} 张参考` + (ffIid ? ' + 尾帧作硬首帧' : '') + ` · ${((d.frames || form.frames) / 24).toFixed(1)}s · ${d.size || form.size} · 六段式 prompt 已填`, 'ok')
    }
  }

  function clearPrefill() { prefillCtx.value = null; firstFrameIid.value = ''; saveDraftNow() }

  function clearFirstFrame() { firstFrameIid.value = ''; saveDraftNow() }

  async function bindImageToAsset(it: ImageItem) {
    const ctx = prefillCtx.value
    if (!ctx || ctx.type !== 'asset') return
    if (ctx.bound.includes(it.id)) { toast('这张图已绑定到 ' + ctx.code, 'err'); return }
    try {
      const d = await studio('/story/asset-image', { method: 'POST', json: { code: ctx.code, iid: it.id, make_picked: true } })
      ctx.bound.push(it.id)
      toast(`已绑为 ${ctx.code} 主参考图` + (d.status_changed ? '，资产状态改为「沿用现图」' : ''), 'ok')
      story.load()
    } catch (e: any) { toast('绑定失败：' + e.message, 'err') }
  }

  async function bindVideoToShot(vid: string) {
    const ctx = prefillCtx.value
    if (!ctx || ctx.type !== 'shot') return
    if (ctx.bound.includes(vid)) { toast('这条视频已绑定到 ' + ctx.shot, 'err'); return }
    try {
      await studio('/story/shot-media', { method: 'POST', json: { shot: ctx.shot, vid, make_picked: true } })
      ctx.bound.push(vid)
      toast('已设为 ' + ctx.shot + ' 成片', 'ok')
      story.load()
    } catch (e: any) { toast('绑定失败：' + e.message, 'err') }
  }

  /* ---------- 自定义分辨率 ---------- */
  function addCustomSize(m: 'video' | 'image', size: string) {
    const arr = customSizes.value[m]
    if (!arr.includes(size)) arr.push(size)
    LS.set('customSizes', customSizes.value)
  }
  function removeCustomSize(m: 'video' | 'image', size: string) {
    customSizes.value[m] = customSizes.value[m].filter(s => s !== size)
    LS.set('customSizes', customSizes.value)
    if (m === 'video' && form.size === size) form.size = '1024x576'
    if (m === 'image' && imgParams.size === size) imgParams.size = '1024x1024'
  }

  /* ---------- 一键批量（资产一键生图 / 分镜一键生视频）：服务端串行队列，刷新页面不中断 ---------- */
  const batch = ref<BatchState | null>(null)

  async function loadBatch(): Promise<BatchState | null> {
    try {
      const r = await fetch('/__studio/batch')
      if (!r.ok) return batch.value
      const d = await r.json()
      batch.value = (d && d.batch) ? d.batch : null
    } catch {}
    return batch.value
  }

  async function startBatch(kind: 'asset_image' | 'shot_video', project?: string, scene?: string): Promise<BatchState> {
    const body: any = { kind }
    if (project) body.project = project
    if (kind === 'shot_video' && scene) body.scene = scene
    const d = await studio('/batch/start', { method: 'POST', json: body })
    const next = (d && d.batch) ? d.batch : null
    batch.value = next
    if (!next) throw new Error('服务端没有返回批量任务状态（batch 为空）')
    if (kind === 'shot_video') loadServerJobs()
    return next as BatchState
  }

  async function cancelBatch(): Promise<BatchState | null> {
    try {
      const d = await studio('/batch/cancel', { method: 'POST', json: {} })
      if (d && d.batch) batch.value = d.batch
    } catch {}
    return batch.value
  }

  /* ---------- 启动 ---------- */
  async function boot() {
    await loadDraft()
    await loadServerJobs()
    refreshArchive()
    loadImages()
    loadImageJobs()
    jobs.value.filter(j => activeStatus(j.status)).forEach(j => track(j.id))
    // 刷新/重开页面后：已完成但还没回填的镜头成片自动补绑
    jobs.value.forEach(j => { if (j.owner && j.owner.type === 'shot' && !j.bound && j.archived) tryAutoBindShot(j) })
    const live = jobs.value.find(j => activeStatus(j.status))
    if (live) liveId.value = live.id
    if (app.server.phase === 'ready') refreshModels()
    window.setInterval(() => {
      if (app.server.phase === 'ready' && !models.value.length) refreshModels()
    }, 4000)
  }

  return {
    // state
    form, mode, imgParams, customSizes, out,
    refs, labels, refCounts, draftSaving, draftSavedAt,
    busy, imgBusy, switching, switchTarget, switchPhase,
    models, videoModels, upscalers,
    jobs, liveId, liveJob, archiveList, archive, archiveDir, livePreviewUrl,
    previewJob, previewUrl, previewLoading, previewError, previewImage,
    images, imagesDir, prefillCtx, firstFrameIid,
    // actions
    addFiles, removeRef, clearRefs, moveRef, replaceRefFile, scheduleDraftSave, saveDraftNow, loadDraft,
    buildPayload, buildRefs, refreshModels, setMode, requestMode, confirmSwitchModel,
    track, persistJobs, loadServerJobs, refreshArchive, jobCoverSrc, archiveJob, fetchContent, ensurePoster,
    archiveVideoUrl, archivePosterUrl, generateVideo, openPreview, closePreview, makeName, downloadJob,
    loadImages, imageUrl, currentImageModelName, generateImage, generateVideoFor, imageItemToFile, addImageAsRef, replaceRefWithImage,
    imageJobs, imageProvider, startImageJob, loadImageJobs, assetImageJob, activeShotJob, settleImageJobs, tryAutoBindShot,
    deleteImage, downloadImage, applyPrefill, clearPrefill, clearFirstFrame, bindImageToAsset, bindVideoToShot,
    addCustomSize, removeCustomSize, boot,
    batch, loadBatch, startBatch, cancelBatch,
    // helpers
    isIdeogram, servedCheckpoint, servedMode, activeStatus, statusText, fmtDur, fmtBytes,
  }
})