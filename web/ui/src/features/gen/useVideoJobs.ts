/* 视频任务域：本地任务列表、服务端同步、SSE 进度跟踪、归档、实时预览 */
import { ref, reactive, computed } from 'vue'
import { api, apiUrl, listArchive, archiveStart, archiveVideoUrl, archivePosterUrl, shotBind, syncVideoJobs, listVideoJobs, videoJobStreamUrl } from '@/api'
import { LS, pad2, sleep } from '@/util'
import { toast } from '@/toast'
import { useAppStore } from '@/stores/app'
import { useStoryStore } from '@/stores/story'
import { activeStatus, type Job } from './types'

function elapsedValid(job: any, value: any): boolean {
  if (value === null || value === undefined || value === '') return false
  const n = Number(value)
  if (!Number.isFinite(n) || n < 0) return false
  return !(job?.status === 'completed' && n < 1)
}

export function useVideoJobs(ctx: {
  out: any
}) {
  const app = useAppStore()
  const story = useStoryStore()
  const { out } = ctx

  const jobs = ref<Job[]>(LS.get('jobs', []) || [])
  const liveId = ref('')
  const previewJob = ref<Job | null>(null)
  const previewUrl = ref('')
  const previewLoading = ref(false)
  const previewError = ref('')
  const liveJob = computed(() => jobs.value.find(j => j.id === liveId.value) || null)
  const blobCache = new Map<string, string>()
  const streams: Record<string, EventSource> = {}
  let jobsPushTimer: number | null = null
  // 只有本次页面会话里真正跟踪过的视频任务才弹「自动设为成片」提示；刷新/启动时补绑历史任务保持静默
  const liveSessionJobs = new Set<string>()

  /* ---------- 实时预览（只放内存，不写入 localStorage） ---------- */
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
      if (previewFetchedAt[id] === undefined) return
      const url = URL.createObjectURL(blob)
      const old = livePreviews[id]
      livePreviews[id] = url
      if (old) { try { URL.revokeObjectURL(old) } catch {} }
    } catch {
      /* 预览失败不影响主任务 */
    } finally {
      previewFetching.delete(id)
    }
  }

  // 服务端已经存在的任务 id：浏览器只登记自己新建的任务，不再把本地整表 PUT 回服务端覆盖 owner/bound/progress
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
      syncVideoJobs({ jobs: list })
        .then(() => pending.forEach(j => syncedJobIds.add(j.id)))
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
      const d: any = await listVideoJobs()
      remote = Array.isArray(d.jobs) ? d.jobs : []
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
      if (elapsedValid(merged, old.elapsed)) merged.elapsed = Number(old.elapsed)
      else if (elapsedValid(merged, j.elapsed)) merged.elapsed = Number(j.elapsed)
      else delete merged.elapsed
      map.set(j.id, merged)
    }
    jobs.value = Array.from(map.values()).filter(j => j && j.id)
      .sort((a, b) => (b.createdAt || 0) - (a.createdAt || 0)).slice(0, 300)
    LS.set('jobs', jobs.value)
    jobs.value.filter(j => activeStatus(j.status)).forEach(j => track(j.id))
  }

  const archiveList = ref<any[]>([])
  const archive = computed<Record<string, any>>(() => {
    const m: Record<string, any> = {}
    for (const x of archiveList.value) if (x && x.id) m[x.id] = x
    return m
  })
  const archiveDir = ref('')

  async function refreshArchive() {
    try {
      const d: any = await listArchive()
      archiveList.value = d.archive || d.data || []
      archiveDir.value = d.dir || ''
      const map: Record<string, any> = {}
      archiveList.value.forEach(x => { map[x.id] = x })
      let changed = false
      jobs.value.forEach(j => {
        const ax = map[j.id]
        if (!ax) return
        if (!j.archived) { j.archived = true; changed = true }
        if ((!elapsedValid(j, j.elapsed) || j.elapsed == null) && ax.elapsed != null && elapsedValid({ status: 'completed' }, ax.elapsed)) {
          j.elapsed = Number(ax.elapsed)
          changed = true
        }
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
      // 只为本次页面会话里跟踪过的任务自动回填成片；历史归档任务不再在刷新/重启后抢回绑定或覆盖 picked。
      jobs.value.forEach(j => {
        if (j.owner && j.owner.type === 'shot' && j.owner.project && !j.bound && j.archived && liveSessionJobs.has(j.id)) {
          tryAutoBindShot(j)
        }
      })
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
    if (!j || !j.owner || j.owner.type !== 'shot' || !j.owner.shot || !j.owner.project || j.bound) return
    if (!liveSessionJobs.has(j.id)) return
    if (bindTrying.has(j.id)) return
    bindTrying.add(j.id)
    try {
      const shot = String(j.owner.shot).toUpperCase()
      const pid = String(j.owner.project)
      if (!pid) throw new Error('no shot project')
      await shotBind(pid, shot, { vid: j.id, make_picked: true })
      j.bound = true
      persistJobs()
      if (liveSessionJobs.has(j.id)) toast(`${shot} 视频已生成并自动设为成片`, 'ok')
      try { await story.flushNow(); await story.load() } catch {}
    } catch (e: any) {
      j.bound = false  // 服务端可能还没归档完，下次 media.created 刷新归档时再试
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
    archiveStart(j.id, {
      prompt: j.prompt || '', size: j.size || '', frames: j.frames || null, seed: j.seed ?? null,
      model: j.model || '', created_at: j.createdAt || null, elapsed: j.elapsed ?? null, first_frame: !!j.first_frame,
    }).catch(() => {})
    // 归档完成由 SSE media.created 事件驱动 refreshArchive()，这里不再定时轮询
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

  /** SSE 跟踪一个视频任务（服务端内部查 Tela 并推送 video.updated / video.error），替代 900ms 轮询 */
  function track(id: string) {
    if (!id || streams[id]) return
    const job = jobs.value.find(x => x.id === id)
    if (!job) return
    liveSessionJobs.add(id)
    let es: EventSource
    try { es = new EventSource(videoJobStreamUrl(id)) } catch { return }
    streams[id] = es
    let closed = false
    let lastEventAt = Date.now()
    let watchdog = 0
    const stop = () => {
      if (closed) return
      closed = true
      if (watchdog) { window.clearInterval(watchdog); watchdog = 0 }
      try { es.close() } catch {}
      delete streams[id]
    }
    const failStop = (msg: string) => {
      const j = jobs.value.find(x => x.id === id)
      if (j) {
        if (j.elapsed == null) j.elapsed = Math.max(0, Math.round(Date.now() / 1000 - (j.createdAt || Date.now() / 1000)))
        j.status = 'failed'
        j.error = msg
        if (liveId.value === id) liveId.value = ''
        persistJobs()
      }
      stop()
      clearLivePreview(id)
      app.refreshServer().catch(() => {})
    }

    // 保底看门狗：SSE 长时间无新事件（后台标签节流 / 连接半死）时重连一次，服务器会立即补发当前终态
    watchdog = window.setInterval(() => {
      if (closed) return
      if (Date.now() - lastEventAt < 15000) return
      lastEventAt = Date.now()
      try { es.close() } catch {}
      delete streams[id]
      closed = true
      window.clearInterval(watchdog)
      watchdog = 0
      const j = jobs.value.find(x => x.id === id)
      if (j && activeStatus(j.status)) track(id)
      else clearLivePreview(id)
    }, 5000)

    es.addEventListener('video.updated', (ev: MessageEvent) => {
      if (closed) return
      lastEventAt = Date.now()
      let d: any = null
      try { d = JSON.parse(ev.data) } catch { return }
      const j = jobs.value.find(x => x.id === id)
      if (!j) { stop(); clearLivePreview(id); return }
      const wasActive = activeStatus(j.status)
      j.status = d.status
      // 进度单调不回退（服务端偶发 60→59 时取本地已到达的最大值）；完成置 100
      j.progress = d.status === 'completed' ? 100 : Math.max(Number(j.progress) || 0, Number(d.progress) || 0)
      j.frames = d.frames || j.frames
      j.size = d.size || j.size
      j.error = d.error ? (d.error.message || JSON.stringify(d.error)) : null
      if (d.elapsed_s != null) {
        const ev = Number(d.elapsed_s)
        if (Number.isFinite(ev) && !(d.status === 'completed' && ev < 1 && Number(j.elapsed) >= 1)) j.elapsed = ev
      } else if (!activeStatus(d.status) && wasActive && j.elapsed == null) {
        // 终态事件没带 elapsed_s 时冻结实际用时，避免界面继续按 createdAt 计时
        j.elapsed = Math.max(0, Math.round(Date.now() / 1000 - (j.createdAt || Date.now() / 1000)))
      }
      if (d.status === 'completed' && (!Number.isFinite(Number(j.elapsed)) || Number(j.elapsed) < 1)) {
        j.elapsed = Math.max(0, Math.round(Date.now() / 1000 - (j.createdAt || Date.now() / 1000)))
      }
      j.tela = d.tela || j.tela
      if (!activeStatus(d.status)) {
        stop()
        clearLivePreview(id)
        persistJobs()
        app.refreshServer().catch(() => {})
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
    })

    es.addEventListener('video.error', (ev: MessageEvent) => {
      lastEventAt = Date.now()
      let payload: any = {}
      try { payload = JSON.parse(ev.data) } catch {}
      if (payload && payload.retry) return  // 服务端暂时查询失败会自动重试，仍保持同一连接
      stop()
      if (payload && payload.status === 404) {
        failStop('Tela 已无此任务（服务重启或结果过期），已停止跟踪')
      } else {
        failStop(payload.message || '查询任务状态失败')
      }
    })

    es.onerror = () => {
      if (closed) return
      // EventSource 断线会自动带 Last-Event-ID 重连；只有浏览器判定 CLOSED 且任务仍在跑时才尝试重建一次
      if (es.readyState === EventSource.CLOSED) {
        delete streams[id]
        closed = true
        const j = jobs.value.find(x => x.id === id)
        if (j && activeStatus(j.status)) {
          window.setTimeout(() => { if (j && activeStatus(j.status)) track(id) }, 1500)
        }
      }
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

  /** 由一个已创建的任务对象开始跟踪并登记到列表（generateVideo / generateVideoFor 共用） */
  function registerJob(entry: Job) {
    jobs.value.unshift(entry)
    persistJobs()
    liveId.value = entry.id
    track(entry.id)
  }

  return {
    jobs, liveId, liveJob, archiveList, archive, archiveDir, livePreviewUrl,
    previewJob, previewUrl, previewLoading, previewError,
    activeShotJob, jobCoverSrc, archiveJob, fetchContent, ensurePoster,
    track, persistJobs, loadServerJobs, refreshArchive, tryAutoBindShot,
    archiveVideoUrl, archivePosterUrl, openPreview, closePreview, makeName, downloadJob,
    registerJob,
  }
}