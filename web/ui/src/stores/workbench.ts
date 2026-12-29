/* 片场工作台 Store（编排层）：组合 draft/models/videoJobs/imageGen 各 feature 模块，
 * 对外保持 useWorkbenchStore() 的原字段与动作不变；所有网络调用走 /api/v1 + SSE。 */
import { defineStore } from 'pinia'
import { ref, computed, watch } from 'vue'
import {
  api, assetPrefill, shotPrefill, assetBind, shotBind,
  getStory, saveStory, importImage,
  getBatch as fetchBatch, startBatch as apiStartBatch, cancelBatch as apiCancelBatch,
  submitVideoJob,
} from '@/api'
import { fmtDur, fmtBytes, LS } from '@/util'
import { toast } from '@/toast'
import { useAppStore } from '@/stores/app'
import { useStoryStore } from '@/stores/story'
import { eventBus } from '@/stores/events'
import {
  FPS, FRAME_STEP, FRAME_BASE, DUR_SECONDS, snapUpFrames, snapFrames, DURS, SIZES, IMG_SIZES, REF_LIMITS,
  DEFAULT_PROJECT_ASPECT, defaultVideoSize, videoSizeTiers,
  activeStatus, statusText, isIdeogram, blobToDataUrl,
} from '@/features/gen/types'
import type { RefItem, Job, BatchItem, BatchState, ImageJob, ImageItem, PrefillCtx } from '@/features/gen/types'
import { useDraft } from '@/features/gen/useDraft'
import { useModels } from '@/features/gen/useModels'
import { useVideoJobs } from '@/features/gen/useVideoJobs'
import { useImageGen } from '@/features/gen/useImageGen'

export { FPS, FRAME_STEP, FRAME_BASE, DUR_SECONDS, snapUpFrames, snapFrames, DURS, SIZES, IMG_SIZES, REF_LIMITS }
export type { RefItem, Job, BatchItem, BatchState, ImageJob, ImageItem, PrefillCtx }

export const useWorkbenchStore = defineStore('workbench', () => {
  const app = useAppStore()
  const story = useStoryStore()

  const busy = ref(false)
  const imgBusy = ref(false)
  const prefillCtx = ref<PrefillCtx | null>(null)
  const PREFILL_LS = 'prefillCtx'
  /** 视频（镜头上下文）和图片（资产上下文）各自保存，切换模式不会互相带走 */
  const ctxByMode: { video: PrefillCtx | null; image: PrefillCtx | null } = { video: null, image: null }
  function normalizePrefillCtx(raw: any): PrefillCtx | null {
    if (!raw || typeof raw !== 'object') return null
    const bound = Array.isArray(raw.bound) ? raw.bound.map(String).slice(-30) : []
    if (raw.type === 'shot' && raw.shot) {
      return { type: 'shot', shot: String(raw.shot).toUpperCase(), project: String(raw.project || ''), bound }
    }
    if (raw.type === 'asset' && raw.code) {
      return { type: 'asset', code: String(raw.code).toUpperCase(), name: String(raw.name || ''), project: String(raw.project || ''), bound }
    }
    return null
  }
  function loadPrefillStore() {
    ctxByMode.video = null
    ctxByMode.image = null
    const raw: any = LS.get(PREFILL_LS, null)
    if (!raw || typeof raw !== 'object') return
    if (raw.type === 'shot' || raw.type === 'asset') {
      // 旧版单上下文格式：按类型迁移到对应模式槽
      const ctx = normalizePrefillCtx(raw)
      if (ctx) (ctx.type === 'shot' ? (ctxByMode.video = ctx) : (ctxByMode.image = ctx))
      return
    }
    ctxByMode.video = normalizePrefillCtx(raw.video)
    ctxByMode.image = normalizePrefillCtx(raw.image)
  }
  function storePrefillStore() {
    LS.set(PREFILL_LS, { video: ctxByMode.video, image: ctxByMode.image })
  }

  /* ---------- 各 feature 模块 ---------- */
  const draft = useDraft()
  const { form, mode, imgParams, customSizes, out, firstFrameIid, tailSelected, refs } = draft

  /* ---------- 视频分辨率默认档：跟随项目画幅的中档（H3 原生 768p） ---------- */
  const activeAspect = computed(() => {
    const p = story.project && story.project.id === app.activeId ? story.project.aspect : ''
    return String(p || app.activeProject?.aspect || '')
  })
  /** 启动/刷新：保留用户手选（仍匹配当前画幅的合法档位/自定义/自适应），否则按画幅落回中档；旧版残留的默认值也会被校正 */
  function syncVideoSizeOnBoot() {
    const asp = activeAspect.value || DEFAULT_PROJECT_ASPECT
    const cur = String(form.size || '')
    const keepManual = draft.videoSizeManual.value &&
      (videoSizeTiers(asp).includes(cur) || customSizes.value.video.includes(cur) || cur === '0.92mp')
    if (!keepManual) draft.applyDefaultVideoSize(asp)
  }
  watch(() => app.booted, b => { if (b) syncVideoSizeOnBoot() }, { immediate: true })
  // 新建 / 切换项目：一律默认该项目画幅的中档
  watch(() => app.activeId, (pid, prev) => {
    if (!pid || !app.booted || pid === prev) return
    draft.applyDefaultVideoSize(activeAspect.value || DEFAULT_PROJECT_ASPECT)
  })
  // 同一项目里改画幅：跟着切到新画幅的中档
  watch(activeAspect, (asp, prev) => {
    if (!asp || asp === prev || !app.booted) return
    draft.applyDefaultVideoSize(asp)
  })
  /** 用户在下拉里选分辨率：选中当前画幅中档 = 恢复跟随项目默认，选高/低档或自定义 = 手选保留 */
  function setVideoSize(size: string, manual?: boolean) {
    const asp = activeAspect.value || DEFAULT_PROJECT_ASPECT
    draft.setVideoSize(size, manual === undefined ? size !== defaultVideoSize(asp) : manual)
  }
  function removeCustomSize(m: 'video' | 'image', size: string) {
    draft.removeCustomSize(m, size, defaultVideoSize(activeAspect.value || DEFAULT_PROJECT_ASPECT))
  }

  const modelsMod = useModels({ mode, form, busy, imgBusy, onSetMode: activateMode })
  const { servedCheckpoint, servedMode, switchTarget, setMode, refreshModels } = modelsMod

  /** 同步切换工作区：提示词 / 参考素材 / 首尾帧 / 绑定上下文全部按模式分开保存与恢复 */
  function activateMode(target: 'video' | 'image') {
    const next: 'video' | 'image' = target === 'image' ? 'image' : 'video'
    if (next === mode.value) return
    ctxByMode[mode.value] = normalizePrefillCtx(prefillCtx.value)
    draft.switchMode(next)
    prefillCtx.value = ctxByMode[next] ? normalizePrefillCtx(ctxByMode[next]) : null
    shotBaseline.value = null
    if (prefillCtx.value && prefillCtx.value.type === 'shot') restoreShotBaseline()
    storePrefillStore()
  }

  const video = useVideoJobs({ out })
  // 从后台标签切回来时：如果本地还有“生成中”任务，立即按服务端对齐一次状态，避免终态漏推送导致按钮一直禁用
  if (typeof document !== 'undefined') {
    document.addEventListener('visibilitychange', () => {
      if (document.visibilityState !== 'visible') return
      if (video.jobs.value.some(j => activeStatus(j.status))) {
        video.loadServerJobs().catch(() => {})
        app.refreshServer().catch(() => {})
      }
    })
  }
  const image = useImageGen({
    busy, imgBusy, switchTarget, servedMode, servedCheckpoint, form, imgParams, refs, prefillCtx,
    draft: {
      saveDraftNow: draft.saveDraftNow,
      cancelDraftTimer: draft.cancelDraftTimer,
      buildImageRefs: draft.buildImageRefs,
    },
  })

  function needPid(): string {
    const pid = app.activeId
    if (!pid) throw new Error('还没有激活的项目')
    return pid
  }

  function persistPrefillCtx(v: PrefillCtx | null) {
    ctxByMode[mode.value] = normalizePrefillCtx(v)
    storePrefillStore()
  }
  watch(prefillCtx, v => persistPrefillCtx(v), { deep: true })
  watch(() => app.activeId, pid => {
    if (!pid) return
    let changed = false
    for (const m of ['video', 'image'] as const) {
      const c = ctxByMode[m]
      if (c && c.project && c.project !== pid) { ctxByMode[m] = null; changed = true }
    }
    const c = prefillCtx.value
    if (c && c.project && c.project !== pid) {
      prefillCtx.value = null
      shotBaseline.value = null
      ctxByMode[mode.value] = null
      changed = true
    }
    if (changed) storePrefillStore()
  })
  function contextForMode(m: 'video' | 'image'): PrefillCtx | null {
    return m === mode.value ? prefillCtx.value : (ctxByMode[m] || null)
  }

  function refAssetCode(r: RefItem): string {
    if (r.asset) return String(r.asset).trim().toUpperCase()
    if (r.iid || r.custom) return ''
    for (const txt of [r.role, r.name]) {
      const m = /^([A-Za-z]{1,4}\d{2,}|TAIL[_-]?SH\d+)\b/.exec(String(txt || '').trim())
      if (m) return m[1].toUpperCase().replace(/-/g, '_')
    }
    return ''
  }

  function customRefName(r: RefItem): string {
    const raw = String(r.role || '').trim() || String(r.name || '').replace(/\.[^.]+$/, '').trim() || '参考图'
    return raw.slice(0, 40)
  }

  /* ---------- 当前镜头的“未写回修改”基线：用于切换镜头前提示写回 ---------- */
  const shotBaseline = ref<{ key: string; fp: string } | null>(null)
  const SHOT_BASE_PREFIX = 'shotBaseline.'
  function shotBaseKey(pid: string, sid: string) { return SHOT_BASE_PREFIX + pid + '.' + sid }
  function shotStateFingerprint(): string {
    // 只统计会写回分镜的内容（提示词 / 图片参考槽 / 沿用上一帧），视频音频参考和参数不影响分镜
    return JSON.stringify({
      prompt: form.prompt || '',
      refs: refs.value.filter(r => r.kind === 'image').map(r => {
        const code = refAssetCode(r)
        return {
          asset: code,
          iid: code ? '' : (r.iid || ''),
          custom: code ? false : !!r.custom,
          name: r.name || '',
          role: code ? '' : (r.role || ''),
          bytes: r.bytes || 0,
        }
      }),
      tail: !!tailSelected.value,
      ff: firstFrameIid.value || '',
    })
  }
  function markShotBaseline() {
    const ctx = prefillCtx.value
    if (!ctx || ctx.type !== 'shot') { shotBaseline.value = null; return }
    const pid = ctx.project || app.activeId || ''
    const sid = String(ctx.shot || '').toUpperCase()
    const key = pid + '|' + sid
    const fp = shotStateFingerprint()
    shotBaseline.value = { key, fp }
    LS.set(shotBaseKey(pid, sid), fp)
  }
  function restoreShotBaseline() {
    const ctx = prefillCtx.value
    if (!ctx || ctx.type !== 'shot') { shotBaseline.value = null; return }
    const pid = ctx.project || app.activeId || ''
    const sid = String(ctx.shot || '').toUpperCase()
    const fp = LS.get<string>(shotBaseKey(pid, sid), '')
    if (fp) shotBaseline.value = { key: pid + '|' + sid, fp }
    else markShotBaseline()
  }
  const shotDirty = computed(() => {
    const ctx = prefillCtx.value
    if (!ctx || ctx.type !== 'shot') return false
    const pid = ctx.project || app.activeId || ''
    const sid = String(ctx.shot || '').toUpperCase()
    if (!shotBaseline.value || shotBaseline.value.key !== pid + '|' + sid) return false
    return shotBaseline.value.fp !== shotStateFingerprint()
  })

  /** 把片场里的自定义参考图（本地文件 / 图片库未绑资产图）存入图片库，得到可写回分镜 refs 的 iid */
  async function prepareImageRefsForShot(): Promise<Array<{ code: string; ref: RefItem }>> {
    const mapped = refs.value.filter(r => r.kind === 'image').map(r => ({ code: refAssetCode(r), ref: r }))
    for (const x of mapped) {
      if (x.code || x.ref.iid) continue
      if (x.ref.missing) throw new Error('参考图文件丢失：' + (x.ref.name || '未命名'))
      const img = await draft.imageToPngData(x.ref)
      const resp: any = await importImage({
        data: img.data, w: img.w || x.ref.w || 0, h: img.h || x.ref.h || 0,
        name: customRefName(x.ref),
      })
      const iid = String(resp?.image?.id || resp?.id || '')
      if (!iid) throw new Error('保存参考图失败：服务端没有返回图片编号')
      x.ref.iid = iid
      x.ref.custom = true
      draft.scheduleDraftSave()
    }
    return mapped
  }

  /** 从提示词里的 (S#) + <d>…</d> 解析台词，写回分镜时保持 dialogue 与编辑后的正文一致 */
  function extractDialogueFromPrompt(prompt: string): { speaker: string; text: string }[] | null {
    const txt = prompt || ''
    const tags = Array.from(txt.matchAll(/<d>([\s\S]*?)<\/d>/g))
    if (!tags.length) return []
    const out: { speaker: string; text: string }[] = []
    for (const m of tags) {
      const at = m.index || 0
      const nl = txt.lastIndexOf('\n', at)
      const line = txt.slice(nl + 1, at)
      const sm = Array.from(line.matchAll(/[（(](S\d+)[）)]/g)).pop()
      const text = String(m[1] || '').replace(/^\[[^\]]+\]\s*/, '').trim()
      if (sm && text) out.push({ speaker: sm[1].toUpperCase(), text })
    }
    return out.length ? out : null
  }

  function isTailRef(r: any): boolean {
    return !!(r && (r.type === 'prev_tail' || String(r.asset || '').toUpperCase().startsWith('TAIL_')))
  }

  function findShotContext(project: any, sid: string) {
    const up = String(sid || '').toUpperCase()
    for (const sc of project?.scenes || []) {
      const shots: any[] = Array.isArray(sc?.shots) ? sc.shots : []
      for (let i = 0; i < shots.length; i++) {
        if (String(shots[i]?.id || '').toUpperCase() !== up) continue
        const shot = shots[i]
        const tail = (shot.refs || []).find(isTailRef)
        let prevId = tail
          ? String(tail.from_shot || String(tail.asset || '').toUpperCase().replace(/^TAIL[_-]?/, '')).toUpperCase()
          : ''
        if (!prevId && i > 0) prevId = String(shots[i - 1]?.id || '').toUpperCase()
        return { shot, scene: sc, index: i, prevId, project, shots }
      }
    }
    return null
  }

  function findShotIn(project: any, sid: string) {
    return findShotContext(project, sid)?.shot || null
  }

  /** 定位提示词 detailed_description 里的【开头状态】片段（到第一个时间点/物理反馈/结束状态/换行） */
  function firstFrameOpening(prompt: string): { start: number; end: number; text: string } | null {
    const p = String(prompt || '')
    const di = p.indexOf('detailed_description:')
    if (di < 0) return null
    const si = p.indexOf('【开头状态】', di)
    if (si < 0) return null
    const start = si + '【开头状态】'.length
    const tail = p.slice(start)
    let endLen = tail.length
    const re = /\d+(?:\.\d+)?s/g
    let m: RegExpExecArray | null
    while ((m = re.exec(tail))) {
      const prev = m.index > 0 ? tail[m.index - 1] : ''
      if (!/[0-9.]/.test(prev)) { endLen = m.index; break }
    }
    for (const stop of ['【物理反馈】', '【结束状态】', '\n']) {
      const j = tail.indexOf(stop)
      if (j >= 0 && j < endLen) endLen = j
    }
    return { start: si, end: start + endLen, text: p.slice(si, start + endLen) }
  }

  /** 去掉硬首帧适配：删除【首帧约束】，并把压缩后的【开头状态】还原为不带首帧时的完整开场 */
  function unadaptPrompt(prompt: string, basePrompt: string): string {
    let p = String(prompt || '')
    p = p.replace(/【首帧约束】[^【\n]*?(?=【|\n)\s*/g, '')
    const cur = firstFrameOpening(p)
    const base = firstFrameOpening(basePrompt)
    if (cur && base && cur.text && base.text) p = p.slice(0, cur.start) + base.text + p.slice(cur.end)
    return p
  }

  function buildStoryRefs(proj: any, shot: any, mapped: Array<{ code: string; ref: RefItem }>, includeTail: boolean, tailFrom?: string) {
    const oldRefs: any[] = Array.isArray(shot.refs) ? shot.refs : []
    const names = new Map<string, string>()
    for (const g of ['characters', 'props', 'scenes']) {
      for (const a of (proj?.assets || {})[g] || []) {
        if (a && a.code) names.set(String(a.code).toUpperCase(), String(a.name || ''))
      }
    }
    for (const r of oldRefs) {
      if (r && r.asset && r.name) names.set(String(r.asset).toUpperCase(), String(r.name))
    }
    const nextRefs: any[] = []
    const seenKeys = new Set<string>()
    for (const x of mapped) {
      const ref = x.ref
      const code = String(x.code || '').trim().toUpperCase()
      const iid = String(ref.iid || '').trim()
      if (!code && !iid) continue
      const key = code ? ('asset:' + code) : ('iid:' + iid)
      if (seenKeys.has(key)) continue
      seenKeys.add(key)
      if (code) {
        nextRefs.push({
          slot: nextRefs.length + 1, asset: code,
          name: names.get(code) || ref.role || ref.name || code, reuse: true,
        })
      } else {
        const oldCustom = oldRefs.find(r => r && String(r.iid || '') === iid)
        nextRefs.push({
          slot: nextRefs.length + 1, type: 'custom', iid,
          name: customRefName(ref), reuse: false,
          ...(oldCustom && oldCustom.name && !String(ref.role || '').trim() ? { name: String(oldCustom.name) } : {}),
        })
      }
    }
    if (includeTail) {
      const oldTail = oldRefs.find(isTailRef)
      const from = String((oldTail && oldTail.from_shot) || tailFrom || '').toUpperCase()
      if (from) {
        const t: any = oldTail ? { ...oldTail } : { type: 'prev_tail', asset: 'TAIL_' + from, from_shot: from, name: '上一镜结束帧（' + from + '）', reuse: false }
        t.slot = nextRefs.length + 1
        t.type = t.type || 'prev_tail'
        t.asset = t.asset || ('TAIL_' + from)
        t.from_shot = t.from_shot || from
        if (!t.name) t.name = '上一镜结束帧（' + from + '）'
        nextRefs.push(t)
      }
    }
    return nextRefs
  }

  /** 读出最新分镜、改单镜、带 revision 重试保存 */
  async function updateStoryShot(pid: string, sid: string, fn: (info: NonNullable<ReturnType<typeof findShotContext>>) => void) {
    let lastErr: any = null
    for (let attempt = 0; attempt < 4; attempt++) {
      try {
        const d: any = await getStory(pid)
        const info = findShotContext(d.project || {}, sid)
        if (!info) throw new Error('分镜里找不到镜头 ' + sid)
        fn(info)
        const rev = d.revision != null ? d.revision : info.project.revision
        await saveStory(pid, { scenes: info.project.scenes, base_revision: rev })
        return info
      } catch (e: any) {
        lastErr = e
        if (e && (e.status === 409 || e.code === 'revision_conflict')) continue
        throw e
      }
    }
    throw lastErr || new Error('保存分镜失败')
  }

  /** 把片场当前提示词 / 参考图 / 台词写回绑定的分镜，再用服务端预填重算外观段并返回实际发送的 prompt。
   *  分镜里保存“未适配硬首帧”的规范稿，实际发送用服务端预填后的适配稿；只同步结构数据，不新增内容规则校验。 */
  async function syncShotToStoryboard(): Promise<{ prompt: string; refsSynced: boolean; tailMissing: boolean }> {
    const ctx = prefillCtx.value
    if (!ctx || ctx.type !== 'shot') return { prompt: (form.prompt || '').trim(), refsSynced: false, tailMissing: false }
    const pid = ctx.project || needPid()
    const sid = String(ctx.shot || '').toUpperCase()
    const rawPrompt = (form.prompt || '').trim()
    if (!rawPrompt) throw new Error('提示词为空')
    const mapped = await prepareImageRefsForShot()
    const refsSynced = mapped.every(x => !!x.code || !!x.ref.iid)

    let canonicalPrompt = rawPrompt
    await updateStoryShot(pid, sid, info => {
      const baseCanonical = String(info.shot.prompt || '')
      canonicalPrompt = firstFrameIid.value ? unadaptPrompt(rawPrompt, baseCanonical) : rawPrompt
      info.shot.prompt = canonicalPrompt
      const dialogue = extractDialogueFromPrompt(canonicalPrompt)
      if (dialogue !== null) info.shot.dialogue = dialogue
      if (refsSynced) {
        const nextRefs = buildStoryRefs(info.project, info.shot, mapped, tailSelected.value, info.prevId)
        if (!nextRefs.length) throw new Error('至少保留 1 张参考图再写回分镜')
        info.shot.refs = nextRefs
      }
    })

    const pre: any = await shotPrefill(pid, sid)
    let finalPrompt = String(pre?.prompt || canonicalPrompt)
    let canonicalComposed = firstFrameIid.value ? unadaptPrompt(finalPrompt, canonicalPrompt) : finalPrompt

    if (firstFrameIid.value && !String(pre?.first_frame_iid || '')) {
      // 尾帧暂时不可用：保留“沿用上一帧”勾选和 prev_tail 槽位，只清掉硬首帧，生成前会提示缺上一镜成片
      firstFrameIid.value = ''
      await updateStoryShot(pid, sid, info => { info.shot.prompt = canonicalPrompt })
      const pre2: any = await shotPrefill(pid, sid)
      finalPrompt = String(pre2?.prompt || canonicalPrompt)
      canonicalComposed = finalPrompt
    }

    if (canonicalComposed && canonicalComposed !== canonicalPrompt) {
      try { await updateStoryShot(pid, sid, info => { info.shot.prompt = canonicalComposed }) } catch {}
    }
    form.prompt = finalPrompt
    try { await story.load() } catch {}
    if (refsSynced) markShotBaseline()
    return { prompt: finalPrompt, refsSynced, tailMissing: !!tailSelected.value && !firstFrameIid.value }
  }

  const tailBusy = ref(false)
  const tailSourceShot = computed(() => {
    const c = prefillCtx.value
    if (!c || c.type !== 'shot') return ''
    return findShotContext(story.project, c.shot)?.prevId || ''
  })
  const tailSourceReady = computed(() => {
    const sid = tailSourceShot.value
    if (!sid) return false
    if (firstFrameIid.value) return true
    const media = ((story.project as any)?.shot_media || {})[sid] || {}
    return !!(media.picked || (Array.isArray(media.videos) && media.videos.length))
  })

  /** 勾选/取消「沿用上一帧」：同步切 refs 里的 prev_tail、硬首帧图片与提示词（规范稿/适配稿） */
  async function togglePrevTail(enable: boolean): Promise<void> {
    if (tailBusy.value || busy.value || imgBusy.value) return
    const ctx = prefillCtx.value
    if (!ctx || ctx.type !== 'shot') return
    if (enable === tailSelected.value) return
    if (!(form.prompt || '').trim()) { toast('提示词为空，无法更新', 'err'); return }
    tailBusy.value = true
    try {
      const pid = ctx.project || needPid()
      const sid = String(ctx.shot || '').toUpperCase()
      if (!enable) {
        let canonical = ''
        const mappedNow = await prepareImageRefsForShot()
        const allMappedNow = mappedNow.every(x => !!x.code || !!x.ref.iid)
        await updateStoryShot(pid, sid, info => {
          const baseCanonical = String(info.shot.prompt || '')
          canonical = unadaptPrompt((form.prompt || '').trim(), baseCanonical)
          info.shot.prompt = canonical
          const dlg = extractDialogueFromPrompt(canonical)
          if (dlg !== null) info.shot.dialogue = dlg
          info.shot.refs = allMappedNow
            ? buildStoryRefs(info.project, info.shot, mappedNow, false)
            : (info.shot.refs || []).filter((r: any) => !isTailRef(r)).map((r: any, i: number) => ({ ...r, slot: i + 1 }))
        })
        const pre: any = await shotPrefill(pid, sid)
        const finalPrompt = String(pre?.prompt || canonical)
        await updateStoryShot(pid, sid, info => { info.shot.prompt = finalPrompt })
        firstFrameIid.value = ''
        tailSelected.value = false
        form.prompt = finalPrompt
        await draft.saveDraftNow()
        try { await story.load() } catch {}
        markShotBaseline()
        toast('已取消沿用上一帧，提示词与参考槽已同步更新', 'ok')
        return
      }

      // enable：先读当前镜头信息，加回 prev_tail 但先不更新 form.prompt；预填出尾帧后再落规范稿
      let prevId = '', baseCanonical = '', oldPrompt = '', oldDialogue: any = null
      let oldRefs: any[] = []
      const mapped = await prepareImageRefsForShot()
      await updateStoryShot(pid, sid, info => {
        prevId = info.prevId
        if (!prevId) throw new Error('这是本场第一镜，没有上一镜可承接')
        oldRefs = JSON.parse(JSON.stringify(info.shot.refs || []))
        oldPrompt = String(info.shot.prompt || '')
        oldDialogue = info.shot.dialogue == null ? null : JSON.parse(JSON.stringify(info.shot.dialogue))
        baseCanonical = (form.prompt || '').trim()
        info.shot.prompt = baseCanonical
        const dlg = extractDialogueFromPrompt(baseCanonical)
        if (dlg !== null) info.shot.dialogue = dlg
        const allMapped = mapped.every(x => !!x.code || !!x.ref.iid)
        if (allMapped) {
          info.shot.refs = buildStoryRefs(info.project, info.shot, mapped, true, prevId)
        } else {
          const nr = oldRefs.filter((r: any) => !isTailRef(r)).map((r: any, i: number) => ({ ...r, slot: i + 1 }))
          nr.push({ slot: nr.length + 1, type: 'prev_tail', asset: 'TAIL_' + prevId, from_shot: prevId, name: '上一镜结束帧（' + prevId + '）', reuse: false })
          info.shot.refs = nr
        }
      })

      let pre: any = null
      try {
        pre = await shotPrefill(pid, sid)
      } catch (e) {
        await updateStoryShot(pid, sid, info => { info.shot.refs = oldRefs; info.shot.prompt = oldPrompt; info.shot.dialogue = oldDialogue })
        throw e
      }
      const ff = String(pre?.first_frame_iid || '')
      const adapted = String(pre?.prompt || baseCanonical)
      const canonicalComposed = ff ? unadaptPrompt(adapted, baseCanonical) : adapted
      await updateStoryShot(pid, sid, info => { info.shot.prompt = canonicalComposed })
      tailSelected.value = true
      firstFrameIid.value = ff
      form.prompt = adapted
      await draft.saveDraftNow()
      try { await story.load() } catch {}
      markShotBaseline()
      if (ff) toast(`已启用沿用上一帧（${prevId} 尾帧作硬首帧），提示词与参考槽已同步更新`, 'ok')
      else toast(`已勾选沿用上一帧：${prevId} 还没有可用成片尾帧，生成前需先出 ${prevId} 成片`, 'ok')
    } catch (e: any) {
      toast('切换沿用上一帧失败：' + (e?.message || e), 'err')
    } finally {
      tailBusy.value = false
    }
  }

  /* ---------- 分镜卡片上的「沿用上一帧」开关（不依赖片场当前草稿，直接改分镜数据） ---------- */
  const tailShotBusy = ref<Record<string, boolean>>({})
  function setTailShotBusy(sid: string, on: boolean) {
    const m = { ...tailShotBusy.value }
    if (on) m[sid] = true
    else delete m[sid]
    tailShotBusy.value = m
  }
  function sameWorkbenchShot(sid: string): boolean {
    const c = prefillCtx.value
    return !!(c && c.type === 'shot' && (!c.project || c.project === app.activeId) && String(c.shot || '').toUpperCase() === sid)
  }

  /** 在分镜页直接勾选/取消某镜的「沿用上一帧」：更新 refs 里的 prev_tail、规范稿提示词；若片场当前正绑着同一镜，也同步其硬首帧与提示词。 */
  async function toggleShotPrevTail(sidRaw: string, enable: boolean): Promise<boolean> {
    const sid = String(sidRaw || '').trim().toUpperCase()
    if (!sid) return false
    if (tailShotBusy.value[sid]) return false
    let pid = ''
    try { pid = needPid() } catch (e: any) { toast(e?.message || '还没有激活的项目', 'err'); return false }
    setTailShotBusy(sid, true)
    try {
      const cur: any = await getStory(pid)
      const info0 = findShotContext(cur.project || {}, sid)
      if (!info0) throw new Error('分镜里找不到镜头 ' + sid)
      const hasTail = (info0.shot.refs || []).some(isTailRef)
      if (enable === hasTail) return true

      // 片场当前正绑着同一镜：直接走片场开关逻辑，保留片场草稿里的提示词/参考图修改并同步回分镜
      if (sameWorkbenchShot(sid) && enable !== tailSelected.value) {
        await togglePrevTail(enable)
        await story.load()
        const after = findShotContext(story.project as any, sid)
        return !!(after && (after.shot.refs || []).some(isTailRef)) === enable
      }

      let oldRefs: any[] = [], oldPrompt = '', oldDialogue: any = null
      const readOld = (info: NonNullable<ReturnType<typeof findShotContext>>) => {
        oldRefs = JSON.parse(JSON.stringify(info.shot.refs || []))
        oldPrompt = String(info.shot.prompt || '')
        oldDialogue = info.shot.dialogue == null ? null : JSON.parse(JSON.stringify(info.shot.dialogue))
      }
      const restoreOld = async () => {
        await updateStoryShot(pid, sid, info => {
          info.shot.refs = JSON.parse(JSON.stringify(oldRefs))
          info.shot.prompt = oldPrompt
          info.shot.dialogue = oldDialogue == null ? null : JSON.parse(JSON.stringify(oldDialogue))
        }).catch(() => {})
      }
      const syncSameShot = async (ff: string, promptText: string, selected = true) => {
        if (!sameWorkbenchShot(sid)) return
        tailSelected.value = selected
        firstFrameIid.value = ff
        form.prompt = promptText
        await draft.saveDraftNow()
      }

      if (!enable) {
        let canonical = ''
        await updateStoryShot(pid, sid, info => {
          readOld(info)
          canonical = unadaptPrompt(oldPrompt, oldPrompt)
          info.shot.prompt = canonical
          const dlg = extractDialogueFromPrompt(canonical)
          if (dlg !== null) info.shot.dialogue = dlg
          info.shot.refs = (info.shot.refs || []).filter((r: any) => !isTailRef(r)).map((r: any, i: number) => ({ ...r, slot: i + 1 }))
        })
        let pre: any = null
        try {
          pre = await shotPrefill(pid, sid)
        } catch (e) {
          await restoreOld()
          throw e
        }
        const finalPrompt = String(pre?.prompt || canonical)
        await updateStoryShot(pid, sid, info => { info.shot.prompt = finalPrompt })
        await syncSameShot('', finalPrompt, false)
        await story.load()
        toast(`${sid} 已取消沿用上一帧，提示词与参考槽已同步更新`, 'ok')
        return true
      }

      const prevId = info0.prevId
      if (!prevId) throw new Error('这是本场第一镜，没有上一镜可承接')

      await updateStoryShot(pid, sid, info => {
        readOld(info)
        if (!String(info.shot.prompt || '').trim()) throw new Error('提示词为空，无法更新')
        const nr = (info.shot.refs || []).filter((r: any) => !isTailRef(r)).map((r: any, i: number) => ({ ...r, slot: i + 1 }))
        nr.push({ slot: nr.length + 1, type: 'prev_tail', asset: 'TAIL_' + prevId, from_shot: prevId, name: '上一镜结束帧（' + prevId + '）', reuse: false })
        info.shot.refs = nr
      })
      let pre: any = null
      try {
        pre = await shotPrefill(pid, sid)
      } catch (e) {
        await restoreOld()
        throw e
      }
      const ff = String(pre?.first_frame_iid || '')
      const adapted = String(pre?.prompt || oldPrompt)
      const canonicalComposed = ff ? unadaptPrompt(adapted, oldPrompt) : adapted
      await updateStoryShot(pid, sid, info => { info.shot.prompt = canonicalComposed })
      await syncSameShot(ff, adapted, true)
      await story.load()
      if (ff) toast(`${sid} 已启用沿用上一帧（${prevId} 尾帧作硬首帧），提示词与参考槽已同步更新`, 'ok')
      else toast(`${sid} 已勾选沿用上一帧：${prevId} 还没有可用成片尾帧，生成前需先出 ${prevId} 成片`, 'ok')
      return true
    } catch (e: any) {
      try { await story.load() } catch {}
      toast('切换沿用上一帧失败：' + (e?.message || e), 'err')
      return false
    } finally {
      setTailShotBusy(sid, false)
    }
  }

  /** 没有持久化的绑定上下文时（例如旧页面刷新），用草稿提示词精确匹配唯一分镜，恢复写回绑定 */
  async function recoverShotContext(): Promise<boolean> {
    if (mode.value !== 'video') return false
    if (prefillCtx.value) return true
    const pid = app.activeId
    const prompt = (form.prompt || '').trim()
    if (!pid || !prompt) return false
    try {
      const d: any = await getStory(pid)
      const hits: string[] = []
      for (const sc of (d.project || {}).scenes || []) {
        for (const s of sc?.shots || []) {
          if (String(s?.prompt || '').trim() === prompt) hits.push(String(s.id || '').toUpperCase())
        }
      }
      if (hits.length === 1 && hits[0]) {
        prefillCtx.value = { type: 'shot', shot: hits[0], project: pid, bound: [] }
        return true
      }
    } catch {}
    return false
  }

  /* ---------- 视频生成（工作台 / 分镜单镜共用） ---------- */
  async function generateVideo() {
    if (busy.value || imgBusy.value) return
    if (app.server.phase !== 'ready') { toast('服务还没就绪，先启动 tela serve', 'err'); return }
    if (servedMode() === 'image' || isIdeogram(servedCheckpoint())) {
      switchTarget.value = 'video'
      return
    }
    if (!(form.prompt || '').trim()) { toast('先写提示词', 'err'); return }
    draft.cancelDraftTimer()
    await draft.saveDraftNow()
    busy.value = true
    try {
      const ctx = prefillCtx.value && prefillCtx.value.type === 'shot' ? prefillCtx.value : null
      let promptToSend = (form.prompt || '').trim()
      if (ctx) {
        const synced = await syncShotToStoryboard()
        promptToSend = synced.prompt
        if (synced.tailMissing) throw new Error(`参考图不全：缺上一镜尾帧 ${tailSourceShot.value || '上一镜'}（先生成并绑定上一镜成片，或取消「沿用上一帧」）`)
        if (!synced.refsSynced) toast('提示词已同步回 ' + ctx.shot + '；有参考图未能写入分镜参考槽', 'err')
        await draft.saveDraftNow()
      }
      const list = await draft.buildRefs()
      const payload = draft.buildPayload(list)
      payload.prompt = promptToSend
      if (firstFrameIid.value) {
        try {
          const ff = await blobToDataUrl(await image.imageItemToFile({ id: firstFrameIid.value, mtime: Date.now() }))
          if (ff) payload.first_frame = ff
        } catch (e: any) {
          throw new Error('读取首帧承接图片失败：' + (e?.message || e))
        }
      }
      const owner = ctx ? { type: 'shot', shot: ctx.shot, project: ctx.project || needPid() } : undefined
      if (owner) payload.owner = owner
      // 统一 Job：提交给 Studio 调度器（video.generate），任务 id 由服务端生成，进度走 video-jobs SSE 投影
      const resp: any = await submitVideoJob(payload)
      const job: any = resp.job || {}
      if (!job.id) throw new Error('服务端没有返回任务号')
      const entry: Job = {
        ...job,
        seed: job.seed ?? form.seed,
        owner: job.owner || owner,
        first_frame: job.first_frame ?? !!payload.first_frame,
      }
      video.registerJob(entry)
      toast(ctx ? `已同步回 ${ctx.shot} 并提交 ${job.id}` : '已提交 ' + job.id, 'ok')
    } catch (e: any) {
      toast('提交失败：' + e.message, 'err')
    } finally {
      busy.value = false
    }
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
    if (image.imageJobs.value.some(j => j.status === 'running')) throw new Error('有图片正在生成，等它跑完再出视频（GPU 共用显存，一次只跑一个）')
    if (video.jobs.value.some(j => activeStatus(j.status))) {
      // 本地可能有 SSE 漏掉终态的旧状态：先按服务端（已向 Tela 对齐）刷新一次再判断
      await video.loadServerJobs().catch(() => {})
    }
    if (video.jobs.value.some(j => activeStatus(j.status))) throw new Error('当前有视频任务在跑，等它结束再提交')
    if (app.server.health && (app.server.health.jobs_in_progress > 0)) {
      // 健康快照可能是任务开始前的旧值：提交前刷新一次，避免任务结束后仍被旧状态拦住
      await app.refreshServer().catch(() => {})
      if (app.server.health && (app.server.health.jobs_in_progress > 0)) throw new Error('当前有视频任务在跑，等它结束再提交')
    }
    if (busy.value) throw new Error('正在提交，请稍候')
    busy.value = true
    try {
      const list: any[] = []
      for (const iid of (opts.refIids || []).slice(0, REF_LIMITS.image)) {
        const f = await image.imageItemToFile({ id: iid, mtime: 0 })
        const data = await draft.imageToData({ file: f } as RefItem)
        list.push({ data, size: 'match' })
      }
      const fr = Number(opts.frames) || 73
      const payload: any = { prompt, refs: list, frames: fr, preview: true }
      if (opts.size) payload.size = opts.size
      if (opts.firstFrameIid) {
        const ff = await image.imageItemToFile({ id: opts.firstFrameIid, mtime: 0 })
        const data = await blobToDataUrl(ff)
        if (data) payload.first_frame = data
      }
      if (opts.model) payload.model = opts.model
      const sd = (opts.seed === '' || opts.seed === null || opts.seed === undefined || Number.isNaN(+opts.seed)) ? null : +opts.seed
      if (sd !== null) payload.seed = sd
      const extra = (opts.extra || '').split('\n').map(s => s.trim()).filter(Boolean)
      if (extra.length) payload.options = extra
      if (opts.owner) payload.owner = opts.owner
      const resp: any = await submitVideoJob(payload)
      const job: any = resp.job || {}
      if (!job.id) throw new Error('服务端没有返回任务号')
      const entry: Job = {
        ...job,
        seed: job.seed ?? (sd === null ? -1 : sd),
        owner: job.owner || opts.owner,
        first_frame: job.first_frame ?? !!payload.first_frame,
      }
      video.registerJob(entry)
      return entry
    } finally {
      busy.value = false
    }
  }

  /* ---------- 参考素材：从图片库加入 / 替换 ---------- */
  async function addImageAsRef(it: ImageItem) {
    if (!it) return
    if (refs.value.length >= REF_LIMITS.total) { toast('参考合计最多 ' + REF_LIMITS.total + ' 个', 'err'); return }
    if (draft.refCounts.value.image >= REF_LIMITS.image) { toast('图片最多 ' + REF_LIMITS.image + ' 张', 'err'); return }
    let f: File
    try { f = await image.imageItemToFile(it) } catch (e: any) { toast('加入参考失败：' + e.message, 'err'); return }
    let assetCode = '', assetName = ''
    try {
      const assets: any = story.project?.assets || {}
      for (const g of ['characters', 'props', 'scenes']) {
        for (const a of assets[g] || []) {
          if (a && a.picked && String(a.picked) === String(it.id)) {
            assetCode = String(a.code || '').toUpperCase()
            assetName = String(a.name || '')
            break
          }
        }
        if (assetCode) break
      }
    } catch {}
    const nm = assetCode ? (assetCode + ' ' + assetName).trim() : ''
    const r = draft.makeRef('image', f, f.name, {
      w: it.w || 0, h: it.h || 0,
      asset: assetCode || undefined,
      iid: assetCode ? undefined : String(it.id || ''),
      custom: assetCode ? false : true,
      role: nm,
    })
    refs.value.push(r)
    draft.appendTokens([r])
    draft.uploadDraftFile(r)
    draft.scheduleDraftSave()
    image.previewImage.value = null
    toast('已加入参考素材 ' + draft.labels.value[refs.value.indexOf(r)].tag, 'ok')
  }

  async function replaceRefWithImage(refId: string, it: ImageItem) {
    const r = refs.value.find(x => x.id === refId)
    if (!r || !it) return
    try {
      const f = await image.imageItemToFile(it)
      await draft.replaceRefFile(refId, f)
      if (it.w && it.h) r.w = it.w
      r.h = it.h || r.h
      draft.scheduleDraftSave()
      image.previewImage.value = null
    } catch (e: any) { toast('替换失败：' + e.message, 'err') }
  }

  /* ---------- 预填 + 回绑（统一走服务端 prefill 接口） ---------- */
  async function applyPrefill(pf: string, code: string, sid: string) {
    draft.invalidateDraftLoad()
    const pid = needPid()
    if (pf === 'asset') {
      const c = (code || '').trim().toUpperCase()
      if (!c) throw new Error('缺少资产编号')
      const d: any = await assetPrefill(pid, c)
      setMode('image')
      prefillCtx.value = { type: 'asset', code: c, name: d.name || '', project: pid, bound: d.picked ? [String(d.picked)] : [] }
      firstFrameIid.value = ''
      tailSelected.value = false
      draft.clearRefs()
      if (d.size) imgParams.size = d.size
      form.prompt = d.styled_prompt || d.prompt || ''
      image.loadImages()
      draft.saveDraftNow()
      toast(`已按资产 ${c}「${d.name || ''}」预填出图设置` + (d.style_label ? `（风格：${d.style_label}）` : '') + (d.images && d.images.length ? `（已有 ${d.images.length} 张绑图）` : ''), 'ok')
    } else if (pf === 'shot') {
      const id = (sid || '').trim().toUpperCase()
      if (!id) throw new Error('缺少镜头编号')
      // 先看视频工作区里已经保留的镜头上下文（可能当前停在图片模式），同一镜头不拿分镜旧内容覆盖
      const cur = contextForMode('video')
      const videoPrompt = draft.peekModePrompt('video').trim()
      if (cur && cur.type === 'shot' && cur.shot === id && (!cur.project || cur.project === pid) && videoPrompt) {
        setMode('video')
        toast(`已保留片场里的 ${id} 草稿；要重新从分镜加载，先点「取消绑定」再进入`, 'ok')
        return
      }
      const d: any = await shotPrefill(pid, id)
      setMode('video')
      prefillCtx.value = { type: 'shot', shot: id, project: pid, bound: [] }
      draft.clearRefs()
      const ffIid = String(d.first_frame_iid || '')
      const hasTailRef = (d.refs || []).some((r: any) => r && r.type === 'prev_tail')
      const tailFrom = hasTailRef ? String(((d.refs || []).find((r: any) => r && r.type === 'prev_tail') || {}).from_shot || '上一镜') : ''
      tailSelected.value = hasTailRef
      firstFrameIid.value = ffIid
      let added = 0
      for (const r of d.refs || []) {
        if (!r.iid) continue
        if (ffIid && r.type === 'prev_tail') continue
        if (added >= REF_LIMITS.image) break
        try {
          const f = await image.imageItemToFile({ id: r.iid, mtime: 0 })
          const isTail = r.type === 'prev_tail'
          const isCustom = r.type === 'custom' || (!r.asset && !!r.iid)
          const nm = (isTail
            ? (r.name || ('上一镜结束帧 ' + (r.from_shot || '')))
            : (isCustom
              ? String(r.name || '参考图')
              : ((r.asset || '') + ' ' + (r.name || '')))).trim()
          const ref = draft.makeRef('image', f, nm + '.png', {
            role: nm,
            asset: isTail || isCustom ? undefined : String(r.asset || '').toUpperCase(),
            iid: isCustom ? String(r.iid || '') : undefined,
            custom: isCustom,
          })
          refs.value.push(ref)
          draft.uploadDraftFile(ref)
          added++
        } catch (e: any) { toast('参考图拉取失败 ' + (r.asset || r.name || '参考图') + '：' + e.message, 'err') }
      }
      if (d.size) draft.setVideoSize(String(d.size), false)
      if (d.frames) form.frames = d.frames
      form.prompt = d.prompt || ''
      draft.saveDraftNow()
      if (d.missing && d.missing.length) {
        const missingAssets = d.missing.filter((x: any) => !String(x || '').startsWith('上一镜尾帧'))
        if (missingAssets.length) toast('这些参考还没有可用图片：' + missingAssets.join('、') + '（资产请先去资产库绑图，自定义参考图请重新选择文件）', 'err')
      }
      if (hasTailRef && !ffIid) toast(`已勾选沿用上一帧，但 ${tailFrom} 还没有可用成片尾帧`, 'ok')
      toast(`已按镜头 ${id} 预填：${added} 张参考` + (ffIid ? ' + 尾帧作硬首帧' : (hasTailRef ? ` + 沿用上一帧（缺 ${tailFrom} 尾帧）` : '')) + ` · ${((d.frames || form.frames) / 24).toFixed(1)}s · ${d.size || form.size} · 六段式 prompt 已填`, 'ok')
      markShotBaseline()
    }
  }

  function clearPrefill() { prefillCtx.value = null; shotBaseline.value = null; firstFrameIid.value = ''; tailSelected.value = false; draft.saveDraftNow() }
  /** 资产上下文下，自动/手动把图片绑到资产后同步已绑列表并持久化（刷新不丢「已绑」标记） */
  function rememberAssetBound(iid: string) {
    const ctx = prefillCtx.value
    if (!ctx || ctx.type !== 'asset' || !iid) return
    if (!ctx.bound.includes(iid)) {
      ctx.bound = [...ctx.bound, iid].slice(-30)
      persistPrefillCtx(ctx)
    }
  }
  function clearFirstFrame() {
    if (prefillCtx.value && prefillCtx.value.type === 'shot' && (firstFrameIid.value || tailSelected.value)) {
      void togglePrevTail(false)
      return
    }
    firstFrameIid.value = ''
    tailSelected.value = false
    draft.saveDraftNow()
  }

  /** 绑定主图 / 成片进行中（图片预览、视频预览、片场列表共用，防止连点重复提交） */
  const bindBusy = ref(false)

  async function bindImageToAsset(it: ImageItem) {
    const ctx = prefillCtx.value
    if (!ctx || ctx.type !== 'asset') return
    if (bindBusy.value) return
    if (ctx.bound.includes(it.id)) { toast('这张图已绑定到 ' + ctx.code, 'err'); return }
    bindBusy.value = true
    try {
      const d: any = await assetBind(needPid(), ctx.code, { iid: it.id, make_picked: true })
      rememberAssetBound(it.id)
      toast(`已绑为 ${ctx.code} 主参考图` + (d.status_changed ? '，资产状态改为「沿用现图」' : ''), 'ok')
      story.load()
    } catch (e: any) { toast('绑定失败：' + e.message, 'err') }
    finally { bindBusy.value = false }
  }

  async function bindVideoToShot(vid: string) {
    const ctx = prefillCtx.value
    if (!ctx || ctx.type !== 'shot') return
    if (bindBusy.value) return
    if (ctx.bound.includes(vid)) { toast('这条视频已绑定到 ' + ctx.shot, 'err'); return }
    bindBusy.value = true
    try {
      await shotBind(needPid(), ctx.shot, { vid, make_picked: true })
      ctx.bound.push(vid)
      toast('已设为 ' + ctx.shot + ' 成片', 'ok')
      story.load()
    } catch (e: any) { toast('绑定失败：' + e.message, 'err') }
    finally { bindBusy.value = false }
  }

  /* ---------- 一键批量（服务端串行队列，进度由 SSE batch.updated 推送） ---------- */
  const batch = ref<BatchState | null>(null)

  async function loadBatch(): Promise<BatchState | null> {
    try {
      const d: any = await fetchBatch()
      batch.value = (d && d.batch) ? d.batch : null
    } catch {}
    return batch.value
  }

  async function startBatch(kind: 'asset_image' | 'shot_video', project?: string, scene?: string): Promise<BatchState> {
    const pid = project || needPid()
    const body: any = { kind }
    if (kind === 'shot_video' && scene) body.scene = scene
    const d: any = await apiStartBatch(pid, body)
    const next = (d && d.batch) ? d.batch : null
    batch.value = next
    if (!next) throw new Error('服务端没有返回批量任务状态（batch 为空）')
    if (kind === 'shot_video') video.loadServerJobs()
    return next as BatchState
  }

  async function cancelBatch(): Promise<BatchState | null> {
    try {
      const d: any = await apiCancelBatch()
      if (d && d.batch) batch.value = d.batch
    } catch {}
    return batch.value
  }

  /* ---------- 全局 SSE 事件订阅（唯一长连接，替代轮询） ---------- */
  eventBus.on('image.updated', payload => {
    const job = payload && payload.job ? payload.job : payload
    if (job && job.id) image.onImageUpdated(job).catch(() => {})
  })
  eventBus.on('batch.updated', payload => {
    if (payload && payload.batch) batch.value = payload.batch
  })
  eventBus.on('media.created', payload => {
    if (payload && payload.kind === 'video') video.refreshArchive()
  })

  /* ---------- 启动 ---------- */
  async function boot() {
    eventBus.start()
    await draft.loadDraft()
    // 刷新/重开页面后恢复片场绑定的镜头/资产上下文（视频与图片各自独立）
    loadPrefillStore()
    const bootPid = app.activeId
    let ctxCleaned = false
    for (const m of ['video', 'image'] as const) {
      const c = ctxByMode[m]
      if (c && c.project && bootPid && c.project !== bootPid) { ctxByMode[m] = null; ctxCleaned = true }
    }
    if (ctxCleaned) storePrefillStore()
    prefillCtx.value = ctxByMode[mode.value] || null
    // 旧版本刷新后没有 prefillCtx：草稿提示词与某个分镜完全一致时自动恢复绑定（正在走 ?prefill= 路由时不抢跑）
    if (!prefillCtx.value && mode.value === 'video' && !/[?&]prefill=/.test(window.location.hash || '')) {
      try { await recoverShotContext() } catch {}
    }
    if (prefillCtx.value && prefillCtx.value.type === 'shot') restoreShotBaseline()
    else shotBaseline.value = null
    await video.loadServerJobs()
    video.refreshArchive()
    image.loadImages()
    image.loadImageJobs()
    video.jobs.value.filter(j => activeStatus(j.status)).forEach(j => video.track(j.id))
    // 历史归档任务不在刷新后自动回填；只有本次页面会话内跟踪完成的任务才由 refreshArchive 自动绑定
    const live = video.jobs.value.find(j => activeStatus(j.status))
    if (live) video.liveId.value = live.id
    // 服务就绪后加载模型列表（响应式，不再 4s 定时轮询；immediate 兼容 boot 时已就绪的情况）
    watch(() => app.server.phase, (ph) => {
      if (ph === 'ready' && !modelsMod.models.value.length) refreshModels()
    }, { immediate: true })
  }

  return {
    // state
    form, mode, imgParams, customSizes, out,
    refs, labels: draft.labels, refCounts: draft.refCounts, draftSaving: draft.draftSaving, draftSavedAt: draft.draftSavedAt,
    busy, imgBusy, switching: modelsMod.switching, switchTarget, switchPhase: modelsMod.switchPhase,
    models: modelsMod.models, videoModels: modelsMod.videoModels, upscalers: modelsMod.upscalers,
    jobs: video.jobs, liveId: video.liveId, liveJob: video.liveJob, archiveList: video.archiveList, archive: video.archive, archiveDir: video.archiveDir,
    livePreviewUrl: video.livePreviewUrl,
    previewJob: video.previewJob, previewUrl: video.previewUrl, previewLoading: video.previewLoading, previewError: video.previewError,
    previewImage: image.previewImage,
    images: image.images, imagesDir: image.imagesDir, prefillCtx, shotDirty, firstFrameIid, tailSelected,
    tailBusy, tailSourceShot, tailSourceReady, tailShotBusy,
    // actions
    addFiles: draft.addFiles, removeRef: draft.removeRef, clearRefs: draft.clearRefs, moveRef: draft.moveRef, replaceRefFile: draft.replaceRefFile,
    scheduleDraftSave: draft.scheduleDraftSave, saveDraftNow: draft.saveDraftNow, loadDraft: draft.loadDraft,
    buildPayload: draft.buildPayload, buildRefs: draft.buildRefs,
    refreshModels, setMode, requestMode: modelsMod.requestMode, confirmSwitchModel: modelsMod.confirmSwitchModel,
    track: video.track, persistJobs: video.persistJobs, loadServerJobs: video.loadServerJobs, refreshArchive: video.refreshArchive,
    jobCoverSrc: video.jobCoverSrc, archiveJob: video.archiveJob, fetchContent: video.fetchContent, ensurePoster: video.ensurePoster,
    archiveVideoUrl: video.archiveVideoUrl, archivePosterUrl: video.archivePosterUrl,
    generateVideo, openPreview: video.openPreview, closePreview: video.closePreview, makeName: video.makeName, downloadJob: video.downloadJob,
    loadImages: image.loadImages, imageUrl: image.imageUrl, imageThumb: image.imageThumb, currentImageModelName: image.currentImageModelName,
    generateImage: image.generateImage, generateVideoFor, imageItemToFile: image.imageItemToFile,
    addImageAsRef, replaceRefWithImage,
    imageJobs: image.imageJobs, imageProvider: image.imageProvider, startImageJob: image.startImageJob, loadImageJobs: image.loadImageJobs,
    assetImageJob: image.assetImageJob, activeShotJob: video.activeShotJob, settleImageJobs: image.settleImageJobs, tryAutoBindShot: video.tryAutoBindShot,
    deleteImage: image.deleteImage, downloadImage: image.downloadImage,
    applyPrefill, clearPrefill, clearFirstFrame, bindImageToAsset, bindVideoToShot, bindBusy, syncShotToStoryboard, recoverShotContext, togglePrevTail, toggleShotPrevTail,
    addCustomSize: draft.addCustomSize, removeCustomSize, setVideoSize, boot,
    batch, loadBatch, startBatch, cancelBatch,
    // helpers
    isIdeogram, servedCheckpoint, servedMode, activeStatus, statusText, fmtDur, fmtBytes,
  }
})