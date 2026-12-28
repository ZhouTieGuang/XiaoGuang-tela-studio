/* 草稿域：表单参数、参考素材、草稿持久化、视频/图片请求 payload 构造 */
import { ref, reactive, computed, watch } from 'vue'
import { draft as draftApi } from '@/api'
import { LS, uid } from '@/util'
import { toast } from '@/toast'
import {
  REF_LIMITS, defForm, readAsDataUrl, loadImageEl, isIdeogram, defaultVideoSize,
  type RefItem,
} from './types'

export function useDraft() {
  /* ---------- 表单 / 参数 ---------- */
  const form = reactive(Object.assign(defForm(), LS.get('form', {}) || {}))
  /** 视频分辨率是否是用户手动选的（false = 跟随项目画幅中档默认，刷新后仍按项目画幅校准） */
  const videoSizeManual = ref<boolean>(!!LS.get('videoSizeManual', false))
  const mode = ref<'video' | 'image'>(LS.get<string>('mode', 'video') === 'image' ? 'image' : 'video')
  const imgParams = reactive(Object.assign({ size: '1024x1024', seed: -1 as any, steps: '', extra: '' }, LS.get('imgParams', {}) || {}))
  const customSizes = ref<{ video: string[]; image: string[] }>(Object.assign({ video: [], image: [] }, LS.get('customSizes', {}) || {}))
  const out = ref(Object.assign({ tpl: 'tela_{date}_{time}_{seed}', autoSave: true }, LS.get('out', {}) || {}))
  /** prev_tail 首帧承接：尾帧在服务端预填里作为 first_frame_iid 返回，提交视频时作为 first_frame 传 data URI */
  const firstFrameIid = ref('')
  /** 是否勾选「沿用上一帧」：上一镜还没成片时也可先勾选，等尾帧就绪后再作为硬首帧发送 */
  const tailSelected = ref(false)
  /** 草稿/预填写入代次：防止启动时的旧 loadDraft 响应覆盖刚应用的预填或刚保存的草稿 */
  let draftEpoch = 0

  watch(form, v => LS.set('form', v), { deep: true })
  watch(imgParams, v => LS.set('imgParams', v), { deep: true })
  watch(out, v => LS.set('out', v), { deep: true })

  /* ---------- 参考素材 ---------- */
  const refs = ref<RefItem[]>([])

  type GenMode = 'video' | 'image'
  interface ModeSnapshot {
    prompt: string
    refs: RefItem[]
    firstFrameIid: string
    tailSelected: boolean
  }
  /** 视频 / 图片两种工作区各自的提示词与参考素材，切换模式时互不串用 */
  const modeSnaps: Record<GenMode, ModeSnapshot> = {
    video: { prompt: form.prompt || '', refs: [], firstFrameIid: '', tailSelected: false },
    image: { prompt: '', refs: [], firstFrameIid: '', tailSelected: false },
  }
  function captureActiveSnapshot() {
    const m = mode.value
    modeSnaps[m] = {
      prompt: form.prompt || '',
      refs: refs.value,
      firstFrameIid: m === 'video' ? (firstFrameIid.value || '') : '',
      tailSelected: m === 'video' ? !!tailSelected.value : false,
    }
  }
  /** 切换工作模式：先保存当前模式的提示词/参考素材，再恢复目标模式的，绝不把视频分镜参考带进图片模式 */
  function switchMode(target: GenMode) {
    const next: GenMode = target === 'image' ? 'image' : 'video'
    if (next === mode.value) return
    captureActiveSnapshot()
    mode.value = next
    LS.set('mode', next)
    const s = modeSnaps[next]
    form.prompt = s.prompt || ''
    refs.value = Array.isArray(s.refs) ? s.refs : []
    firstFrameIid.value = next === 'video' ? (s.firstFrameIid || '') : ''
    tailSelected.value = next === 'video' ? !!s.tailSelected : false
    scheduleDraftSave()
  }
  /** 查看某模式当前的提示词（不切换模式） */
  function peekModePrompt(m: GenMode): string {
    if (m === mode.value) return form.prompt || ''
    return modeSnaps[m]?.prompt || ''
  }

  function tagList(list: RefItem[]) {
    let p = 0, v = 0, a = 0
    return list.map(r => {
      if (r.kind === 'image') return `<Picture ${++p}>`
      if (r.kind === 'video') return `<Video ${++v}>`
      return `<Audio ${++a}>`
    })
  }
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
    const skipped = { image: 0, video: 0, audio: 0, total: 0, bad: 0, wrongMode: 0 }
    const added: RefItem[] = []
    for (const f of files) {
      const kind = refKind(f)
      if (!kind) { skipped.bad++; continue }
      // 图片模式只需要图片参考，避免把视频/音频素材混进来
      if (mode.value === 'image' && kind !== 'image') { skipped.wrongMode++; continue }
      if (refs.value.length >= REF_LIMITS.total) { skipped.total++; continue }
      if (cnt[kind] >= REF_LIMITS[kind]) { skipped[kind]++; continue }
      const r = makeRef(kind, f, f.name, kind === 'image' ? { custom: true } : {})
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
    if (skipped.wrongMode) toast('图片模式只支持图片参考，已跳过 ' + skipped.wrongMode + ' 个视频/音频文件', 'err')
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
    if (mode.value === 'image' && !file.type.startsWith('image')) {
      toast('图片模式只能替换为图片文件', 'err')
      return
    }
    if (r.url.startsWith('blob:')) URL.revokeObjectURL(r.url)
    r.file = file
    r.url = URL.createObjectURL(file)
    r.name = file.name
    r.bytes = file.size
    r.missing = false
    if (r.kind === 'image') {
      r.custom = true
      r.asset = undefined
      r.iid = undefined
      const img = new Image()
      img.onload = () => { r.w = img.naturalWidth; r.h = img.naturalHeight }
      img.src = r.url
    }
    uploadDraftFile(r)
    scheduleDraftSave()
  }

  /* ---------- 草稿持久化（/api/v1/draft，参考图文件也存服务端） ---------- */
  const draftSaving = ref(false)
  const draftSavedAt = ref(0)
  let draftTimer: number | null = null
  let draftSaveChain: Promise<void> = Promise.resolve()
  let draftSavePending = 0

  function draftRefMeta(r: RefItem) {
    return {
      id: r.id, kind: r.kind, name: r.name, bytes: r.bytes, w: r.w, h: r.h,
      role: r.role, asset: r.asset || '', iid: r.iid || '', custom: !!r.custom,
      sizeMode: r.sizeMode, sizeMp: r.sizeMp, win: r.win,
      promptOnly: r.promptOnly, autoDesc: r.autoDesc || '',
    }
  }

  async function uploadDraftFile(r: RefItem) {
    if (!r.file) return
    if (await draftApi.uploadFile(r.id, r.file)) r.draftUploaded = true
  }

  function scheduleDraftSave() {
    if (draftTimer) clearTimeout(draftTimer)
    draftTimer = window.setTimeout(() => { draftTimer = null; saveDraftNow() }, 800)
  }

  function cancelDraftTimer() {
    if (draftTimer) { clearTimeout(draftTimer); draftTimer = null }
  }

  /** 按调用顺序串行保存，避免旧请求晚返回把新草稿覆盖回旧内容；快照在调用时固定 */
  function serializeMode(m: GenMode) {
    if (m === mode.value) {
      return {
        prompt: form.prompt || '',
        refs: refs.value.map(draftRefMeta),
        first_frame_iid: m === 'video' ? (firstFrameIid.value || '') : '',
        tail_selected: m === 'video' ? !!tailSelected.value : false,
      }
    }
    const s = modeSnaps[m]
    return {
      prompt: s?.prompt || '',
      refs: (s?.refs || []).map(draftRefMeta),
      first_frame_iid: m === 'video' ? (s?.firstFrameIid || '') : '',
      tail_selected: m === 'video' ? !!s?.tailSelected : false,
    }
  }
  function saveDraftNow(): Promise<void> {
    draftEpoch++
    draftSavePending++
    draftSaving.value = true
    const videoSnap = serializeMode('video')
    const imageSnap = serializeMode('image')
    const activeSnap = mode.value === 'video' ? videoSnap : imageSnap
    const snapshot = {
      mode: mode.value,
      ...activeSnap,
      modes: { video: videoSnap, image: imageSnap },
    }
    const run = async () => {
      try {
        await draftApi.save(snapshot)
        draftSavedAt.value = Math.floor(Date.now() / 1000)
      } catch {} finally {
        draftSavePending = Math.max(0, draftSavePending - 1)
        if (!draftSavePending) draftSaving.value = false
      }
    }
    draftSaveChain = draftSaveChain.then(run, run)
    return draftSaveChain
  }

  async function loadDraft() {
    const ep = draftEpoch
    try {
      const d: any = await draftApi.get()
      if (ep !== draftEpoch) return
      const draft = d.draft || {}
      const hydrateRefs = (list: any[]): RefItem[] => (Array.isArray(list) ? list : [])
        .filter((x: any) => x && x.id)
        .map((x: any): RefItem => ({
          id: x.id, draftId: x.id, kind: x.kind || 'image', file: null,
          url: draftApi.fileUrl(x.id), name: x.name || '', bytes: x.bytes || 0,
          w: x.w || 0, h: x.h || 0, role: x.role || '', asset: x.asset || undefined,
          iid: x.iid || undefined, custom: !!x.custom,
          sizeMode: x.sizeMode || 'match', sizeMp: x.sizeMp || 0.92,
          win: x.win || '', promptOnly: !!x.promptOnly, autoDesc: x.autoDesc || '',
          missing: x.hasFile === false, draftUploaded: x.hasFile !== false, restored: true,
        }))
      const normalizeSnap = (m: GenMode, src: any): ModeSnapshot => {
        const snap: ModeSnapshot = {
          prompt: String(src?.prompt || ''),
          refs: hydrateRefs(src?.refs || []),
          firstFrameIid: m === 'video' ? String(src?.first_frame_iid || '') : '',
          tailSelected: m === 'video' ? !!(src?.tail_selected || src?.first_frame_iid) : false,
        }
        const tags = tagList(snap.refs)
        snap.refs.forEach((r, i) => {
          if (r.autoDesc && !snap.prompt.includes(r.autoDesc)) r.autoDesc = ''
          if (!r.autoDesc && tags[i]) r.autoDesc = detectAutoDesc(tags[i], snap.prompt)
        })
        return snap
      }
      const savedMode: GenMode | null = draft.mode === 'image' ? 'image' : (draft.mode === 'video' ? 'video' : null)
      const legacyOwner: GenMode = savedMode || mode.value
      const modes = (draft.modes && typeof draft.modes === 'object') ? draft.modes : null
      for (const m of ['video', 'image'] as GenMode[]) {
        let src: any = modes && modes[m] && typeof modes[m] === 'object' ? modes[m] : null
        if (!src && m === legacyOwner) {
          src = {
            prompt: draft.prompt || '',
            refs: draft.refs || [],
            first_frame_iid: draft.first_frame_iid || '',
            tail_selected: draft.tail_selected,
          }
        }
        modeSnaps[m] = normalizeSnap(m, src || {})
      }
      const cur = modeSnaps[mode.value]
      form.prompt = cur.prompt
      refs.value = cur.refs
      firstFrameIid.value = cur.firstFrameIid
      tailSelected.value = cur.tailSelected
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
  /** 将参考图统一转成可存入图片库的 PNG data URL（极大图缩到 2048 内，透明背景保留）。 */
  async function imageToPngData(r: RefItem): Promise<{ data: string; w: number; h: number }> {
    await ensureRefBlob(r)
    const blob = r.file as Blob
    const raw = await readAsDataUrl(blob)
    try {
      const img = await loadImageEl(raw)
      const w = img.naturalWidth, h = img.naturalHeight
      const edge = Math.max(w, h)
      if (w > 0 && h > 0 && blob.type === 'image/png' && edge <= 2048 && blob.size <= 8 * 1024 * 1024) {
        r.w = w; r.h = h
        return { data: raw, w, h }
      }
      const k = Math.min(1, 2048 / Math.max(edge, 1))
      const cw = Math.max(1, Math.round(w * k)), ch = Math.max(1, Math.round(h * k))
      const cv = document.createElement('canvas')
      cv.width = cw; cv.height = ch
      cv.getContext('2d')!.drawImage(img, 0, 0, cw, ch)
      r.w = cw; r.h = ch
      return { data: cv.toDataURL('image/png'), w: cw, h: ch }
    } catch {
      return { data: raw, w: r.w || 0, h: r.h || 0 }
    }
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
    // Tela 0.5.26+ 实时预览：扩散采样中返回低清 PNG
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

  /* ---------- 视频分辨率默认档（跟随项目画幅中档） ---------- */
  /** 设定视频分辨率：manual=true 保留用户手选；false 表示回到项目画幅默认中档 */
  function setVideoSize(size: string, manual = true) {
    form.size = size
    videoSizeManual.value = manual
    LS.set('videoSizeManual', manual)
  }
  /** 按画幅落到默认中档（H3 原生） */
  function applyDefaultVideoSize(aspect?: string) {
    setVideoSize(defaultVideoSize(aspect), false)
  }

  /* ---------- 自定义分辨率 ---------- */
  function addCustomSize(m: 'video' | 'image', size: string) {
    const arr = customSizes.value[m]
    if (!arr.includes(size)) arr.push(size)
    LS.set('customSizes', customSizes.value)
  }
  function removeCustomSize(m: 'video' | 'image', size: string, videoFallback = '') {
    customSizes.value[m] = customSizes.value[m].filter(s => s !== size)
    LS.set('customSizes', customSizes.value)
    if (m === 'video' && form.size === size) setVideoSize(videoFallback || defaultVideoSize(), false)
    if (m === 'image' && imgParams.size === size) imgParams.size = '1024x1024'
  }

  function invalidateDraftLoad() { draftEpoch++ }

  return {
    form, mode, imgParams, customSizes, out, firstFrameIid, tailSelected,
    switchMode, peekModePrompt,
    videoSizeManual, setVideoSize, applyDefaultVideoSize,
    refs, labels, refCounts, draftSaving, draftSavedAt,
    makeRef, appendTokens, uploadDraftFile,
    addFiles, removeRef, clearRefs, moveRef, replaceRefFile,
    scheduleDraftSave, cancelDraftTimer, saveDraftNow, loadDraft, invalidateDraftLoad,
    ensureRefBlob, imageToData, imageToPngData, buildRefs, buildPayload, buildImageRefs, buildImagePayload,
    addCustomSize, removeCustomSize, detectAutoDesc,
  }
}