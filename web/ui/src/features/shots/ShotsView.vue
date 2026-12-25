<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useStoryStore, type Scene, type Shot } from '@/stores/story'
import { useWorkbenchStore } from '@/stores/workbench'
import { useAppStore } from '@/stores/app'
import { shotBind, shotPrefill, streamSceneStoryboard, storyExportUrl } from '@/api'
import { copyText } from '@/util'
import { toast } from '@/toast'
import Icon from '@/components/Icon.vue'
import ArchivePickerModal from '@/components/ArchivePickerModal.vue'
import PageHeader from '@/components/PageHeader.vue'
import StatusBadge from '@/components/StatusBadge.vue'

const story = useStoryStore()
const wb = useWorkbenchStore()
const app = useAppStore()
const route = useRoute()
const router = useRouter()

const selected = ref<string>('all')
const running = ref<'' | 'one' | 'all'>('')
const runningScene = ref('')
const raw = ref('')
const note = ref('')
const pickFor = ref<Shot | null>(null)
const submittingShot = ref('')
const focusShotId = ref('')

const scenes = computed<Scene[]>(() => story.project?.scenes || [])
const allShots = computed(() => story.allShots)
const visibleScenes = computed(() => (selected.value === 'all' ? scenes.value : scenes.value.filter(s => s.id === selected.value)))
const readyAllCount = computed(() => allShots.value.filter(s => !!(story.project?.shot_media || {})[s.id]?.picked).length)

function focusShotFromQuery() {
  const q = String(route.query.shot || '').trim()
  if (!q) return
  for (const sc of scenes.value) {
    if ((sc.shots || []).some(s => s.id === q)) {
      selected.value = sc.id
      focusShotId.value = q
      nextTick(() => {
        document.getElementById('shot-' + q)?.scrollIntoView({ block: 'center', behavior: 'smooth' })
      })
      return
    }
  }
}

function closeMenu(e: Event) {
  const d = (e.currentTarget as HTMLElement | null)?.closest('details')
  if (d) d.open = false
}
function onDocClick(e: MouseEvent) {
  document.querySelectorAll('details.menu-dd[open]').forEach(d => {
    if (!d.contains(e.target as Node)) d.removeAttribute('open')
  })
}

onMounted(async () => {
  document.addEventListener('click', onDocClick)
  await story.flushNow()
  await story.load()
  wb.refreshArchive()
  await wb.loadBatch()
  if (batchInfo.value && batchInfo.value.status === 'running') batchWasRunning = true
  focusShotFromQuery()
})
onUnmounted(() => document.removeEventListener('click', onDocClick))
watch(() => route.query.shot, () => focusShotFromQuery())

const shotCount = (sc: Scene) => (sc.shots || []).length
const hasScript = (sc: Scene) => !!(sc.script || '').trim()
/** 只补还没生成分镜的场次；已有分镜的场次一律跳过，要重做请点该场自己的按钮 */
const pendingScenes = computed(() => scenes.value.filter(sc => hasScript(sc) && !shotCount(sc)))
const pendingSceneCount = computed(() => pendingScenes.value.length)
const allProgress = ref({ done: 0, total: 0 })

function refInfo(r: any) {
  const proj = story.project
  const slot = r.slot ?? '?'
  const isTail = r.type === 'prev_tail' || /^TAIL[_-]?SH\d+$/i.test(String(r.asset || ''))
  if (isTail) {
    let from = String(r.from_shot || '').replace(/\s+/g, '').toUpperCase()
    if (!from) {
      const m = /^TAIL[_-]?(SH\d+)$/i.exec(String(r.asset || ''))
      from = m ? m[1].toUpperCase() : ''
    }
    const media = (proj?.shot_media || {})[from]
    const has = !!(media && (media.picked || (media.videos && media.videos.length)))
    return {
      cls: 'tail ' + (has ? 'ok' : 'warn'),
      text: `P${slot} 尾帧←${from || '上一镜'}`,
      suffix: has ? '✓' : '⚠ 缺上一镜成片',
      title: has ? '上一镜成片已绑定，会自动截取尾帧' : '需要先生成并绑定上一镜成片，才会出现尾帧参考',
    }
  }
  const a = story.findAsset(String(r.asset || ''))
  if (r.type === 'custom' || (!r.asset && r.iid)) {
    return {
      cls: 'ok',
      text: `P${slot} 参考 ${r.name || ''}`.trim(),
      suffix: '✓',
      title: '片场自定义参考图（已存入图片库，随分镜预填加载）',
    }
  }
  const has = !!(a && a.picked)
  return {
    cls: has ? 'ok' : 'warn',
    text: `P${slot} ${r.asset || ''} ${(a && a.name) || r.name || ''}`.trim(),
    suffix: has ? '✓' : '⚠ 未绑图',
    title: has ? '资产已有主参考图' : '资产还没有绑主参考图，去资产页绑图或点「生图」',
  }
}

const mediaOf = (s: Shot) => (story.project?.shot_media || {})[s.id] || { videos: [], picked: '' }
const mediaUrl = (vid: string) => wb.archiveVideoUrl(vid)
const posterUrl = (vid: string) => wb.archivePosterUrl(vid)

/* ---------- 每镜「沿用上一帧」开关 ---------- */
function isTailRef(r: any) {
  return !!(r && (r.type === 'prev_tail' || /^TAIL[_-]?SH\d+$/i.test(String(r.asset || ''))))
}
function tailInfo(s: Shot) {
  const refs: any[] = Array.isArray(s.refs) ? s.refs : []
  const tail = refs.find(isTailRef)
  let prevId = ''
  if (tail) {
    prevId = String(tail.from_shot || '').replace(/\s+/g, '').toUpperCase()
    if (!prevId) {
      const m = /^TAIL[_-]?(SH\d+)$/i.exec(String(tail.asset || ''))
      if (m) prevId = m[1].toUpperCase()
    }
  }
  if (!prevId) {
    const sc = scenes.value.find(x => (x.shots || []).some(y => y.id === s.id))
    const arr = sc?.shots || []
    const i = arr.findIndex(y => y.id === s.id)
    if (i > 0) prevId = String(arr[i - 1]?.id || '').toUpperCase()
  }
  const media = prevId ? ((story.project?.shot_media || {}) as any)[prevId] : null
  const prevReady = !!(media && (media.picked || (Array.isArray(media.videos) && media.videos.length)))
  return { hasTail: !!tail, prevId, prevReady }
}
function tailChecked(s: Shot) { return tailInfo(s).hasTail }
function tailDisabled(s: Shot) {
  if (wb.tailShotBusy[s.id] || isShotRunning(s) || batchRunning.value || !!submittingShot.value) return true
  const info = tailInfo(s)
  if (!info.prevId) return true
  return false
}
function tailHint(s: Shot) {
  const info = tailInfo(s)
  if (wb.tailShotBusy[s.id]) return '正在同步提示词和参考槽…'
  if (!info.prevId) return '本场第一镜，没有上一镜可承接'
  if (info.hasTail) return info.prevReady ? `${info.prevId} 尾帧作为第 0 帧硬首帧` : `已勾选，但 ${info.prevId} 还没有可用成片尾帧`
  if (!info.prevReady) return `上一镜 ${info.prevId} 还没有成片尾帧`
  return `勾选后使用 ${info.prevId} 尾帧作硬首帧`
}
function tailTitle(s: Shot) {
  return `沿用上一帧：把上一镜成片的最后一帧作为本镜硬首帧，同时同步提示词和参考槽。${tailHint(s)}`
}
async function onTailToggle(s: Shot, e: Event) {
  const input = e.target as HTMLInputElement
  if (wb.tailShotBusy[s.id]) { input.checked = tailChecked(s); return }
  const want = input.checked
  await wb.toggleShotPrevTail(s.id, want)
  await nextTick()
  const cur = allShots.value.find(x => x.id === s.id) || s
  input.checked = tailChecked(cur)
}

/* ---------- 一键生成视频（服务端串行批量队列；状态由 SSE batch.updated 推送到 wb.batch，无轮询） ---------- */
const batchBusy = ref(false)
let batchWasRunning = false
let batchToastShownFor = 0
let lastBatchDoneSig = ''
let lastDoneItems = new Set<string>()

function batchDoneSig(b: any): string {
  const items = (b?.items || []) as any[]
  return items.filter(x => x.status === 'done' || x.status === 'failed')
    .map(x => `${x.key}:${x.status}:${x.vid || x.job || x.error || ''}`).join('|')
}

const batchInfo = computed(() => (wb.batch && wb.batch.kind === 'shot_video') ? wb.batch : null)
const batchRunning = computed(() => !!batchInfo.value && batchInfo.value.status === 'running')
/** 一键生成视频按当前选中的场次范围统计：选 S01 只算 S01，选「全部」才统计全部场次 */
const scopedShots = computed<Shot[]>(() => {
  if (selected.value === 'all') return allShots.value
  const sc = scenes.value.find(s => s.id === selected.value)
  return sc ? (sc.shots || []) : []
})
const pendingShots = computed(() => scopedShots.value.filter(s => {
  const m: any = mediaOf(s)
  return !(m && m.picked) && !!(s.prompt || '').trim()
}))
const pendingCount = computed(() => pendingShots.value.length)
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
const batchSkippedItems = computed(() => (batchInfo.value?.items || []).filter(x => x.status === 'skipped'))

/** 批量运行中每完成/失败一镜：刷新项目与归档，分镜卡片马上出现新成片（不再等整批结束） */
async function onBatchProgress(b: any) {
  const sig = batchDoneSig(b)
  if (!sig || sig === lastBatchDoneSig) return
  lastBatchDoneSig = sig
  await story.load()
  await wb.refreshArchive()
  for (const it of (b.items || []) as any[]) {
    if (it.status !== 'done') continue
    const k = `${it.key}:${it.vid || it.job || ''}`
    if (!lastDoneItems.has(k)) {
      lastDoneItems.add(k)
      if (it.vid) toast(`${it.name || it.key} 成片已生成并回填`, 'ok')
    }
  }
}

async function finishBatch(b: any) {
  lastBatchDoneSig = ''
  await story.load()
  await wb.refreshArchive()
  if (Date.now() - batchToastShownFor > 1500) {
    batchToastShownFor = Date.now()
    if (b.status === 'cancelled') {
      toast(`已取消一键生成视频：已完成 ${b.doneCount} 镜` + (b.failedCount ? `，失败 ${b.failedCount} 镜` : ''), 'ok')
    } else if (b.status === 'failed') {
      toast(`一键生成视频中断：${b.error || '未知错误'}（成功 ${b.doneCount} / 失败 ${b.failedCount}）`, 'err')
    } else {
      toast(`一键生成视频完成：成功 ${b.doneCount} 镜` + (b.failedCount ? `，失败 ${b.failedCount} 镜` : '') +
        (b.skippedNote ? `（${b.skippedNote}）` : ''), b.failedCount ? 'err' : 'ok')
    }
  }
}

watch(() => wb.batch, (b) => {
  if (!b || b.kind !== 'shot_video') return
  if (b.status === 'running') {
    batchWasRunning = true
    onBatchProgress(b).catch(() => {})
    return
  }
  if (batchWasRunning) {
    batchWasRunning = false
    finishBatch(b).catch(() => {})
  }
})

async function genAllVideos() {
  if (batchRunning.value || batchBusy.value || running.value) return
  if (app.server.phase === 'ready' && (wb.servedMode() === 'image' || wb.isIdeogram(wb.servedCheckpoint()))) {
    wb.switchTarget = 'video'
    return
  }
  const scene = selected.value === 'all' ? undefined : selected.value
  const scopeText = scene || '全部场次'
  if (!pendingCount.value) {
    toast(scene ? `场次 ${scene} 没有需要生成视频的分镜：都已有成片或还没有分镜` : '没有需要生成视频的分镜：都已有成片或还没有分镜', 'ok')
    return
  }
  batchBusy.value = true
  try {
    await story.flushNow()
    const b = await wb.startBatch('shot_video', story.project?.id, scene)
    batchWasRunning = true
    lastBatchDoneSig = ''
    lastDoneItems.clear()
    toast(`已开始一键生成视频（${scopeText}）：${b.total} 镜排队生成` + (b.skippedNote ? `（${b.skippedNote}）` : '') +
      '，后台逐镜执行并自动回填成片，刷新页面不中断', 'ok')
  } catch (e: any) {
    if (/图片模型|切到视频模型|不是视频模型/.test(e.message || '')) { wb.switchTarget = 'video'; return }
    toast('一键生成视频启动失败：' + e.message, 'err')
  } finally {
    batchBusy.value = false
  }
}

async function cancelBatch() {
  if (!batchRunning.value) return
  await wb.cancelBatch()
  toast('已请求取消：当前这一镜生成完后停止排队', 'ok')
}

function setPicked(s: Shot, vid: string) {
  const proj = story.project
  if (!proj) return
  const item = proj.shot_media[s.id] || (proj.shot_media[s.id] = { videos: [], picked: '' })
  if (!item.videos) item.videos = []
  if (!item.videos.includes(vid)) item.videos.push(vid)
  item.picked = vid
  story.saveShotMedia()
  toast('已设为 ' + s.id + ' 成片', 'ok')
}
function unbindVideo(s: Shot, vid: string) {
  const item = story.project?.shot_media?.[s.id]
  if (!item) return
  item.videos = (item.videos || []).filter(x => x !== vid)
  if (item.picked === vid) item.picked = item.videos[item.videos.length - 1] || ''
  if (!item.videos.length && !item.picked) delete story.project!.shot_media[s.id]
  story.saveShotMedia()
  toast('已解除成片绑定', 'ok')
}

async function onPickFromArchive(vid: string) {
  const s = pickFor.value
  if (!s) return
  try {
    const d: any = await shotBind(app.activeId, s.id, { vid, make_picked: true, manual: true })
    const proj = story.project!
    if (!proj.shot_media[s.id]) proj.shot_media[s.id] = { videos: [], picked: '' }
    if (!proj.shot_media[s.id].videos) proj.shot_media[s.id].videos = []
    if (!proj.shot_media[s.id].videos.includes(vid)) proj.shot_media[s.id].videos.push(vid)
    proj.shot_media[s.id].picked = (d.media && d.media.picked) || vid
    story.savedAt = Math.floor(Date.now() / 1000)
    pickFor.value = null
    toast('已设为 ' + s.id + ' 成片', 'ok')
  } catch (e: any) { toast('绑定失败：' + e.message, 'err') }
}

async function runStoryboard(sceneId: string): Promise<boolean> {
  const sc = scenes.value.find(s => s.id === sceneId)
  if (!sc) return false
  if (!hasScript(sc)) { toast(`场次 ${sceneId} 还没有剧本，先去「剧本」页生成剧本`, 'err'); return false }
  runningScene.value = sceneId
  raw.value = ''
  note.value = ''
  try {
    const fin = await streamSceneStoryboard(app.activeId, sceneId, { scene_id: sceneId }, {
      delta: d => { raw.value += d },
      note: (n, ev) => {
        if (n === 'reasoning') note.value = '思考中…'
        else if (n === 'truncated') note.value = '输出被截断，正在压缩要求后重试…'
        else if (n === 'retry') note.value = '第 2 次尝试：' + (ev.retry_error || '上次输出不合法')
        else note.value = n
      },
    })
    if (!fin || fin.error) throw new Error((fin && fin.error) || '没有返回结果')
    story.applySceneShots(sceneId, fin.shots || [], fin.validation || {}, fin.revision, fin.updated_at)
    await story.load()
    toast(`场次 ${sceneId} 分镜已生成：${(fin.shots || []).length} 镜` + (fin.mock ? '（Mock）' : ''), 'ok')
    return true
  } catch (e: any) {
    toast(`场次 ${sceneId} 分镜生成失败：${e.message}`, 'err')
    return false
  }
}

async function genScene(sceneId: string) {
  if (running.value) return
  await story.flushNow()
  running.value = 'one'
  try { await runStoryboard(sceneId) }
  finally { running.value = ''; runningScene.value = ''; note.value = '' }
}

async function genAll() {
  if (running.value) return
  const withScript = scenes.value.filter(sc => hasScript(sc))
  if (!withScript.length) { toast('还没有任何场次写了剧本，先去「剧本」页生成剧本', 'err'); return }
  const alreadyDone = withScript.filter(sc => shotCount(sc) > 0).length
  const noScript = scenes.value.length - withScript.length
  const todo = withScript.filter(sc => shotCount(sc) === 0).map(sc => sc.id)
  if (!todo.length) {
    toast(`所有有剧本的场次都已生成分镜（${alreadyDone} 场），无需重复生成`, 'ok')
    return
  }
  await story.flushNow()
  running.value = 'all'
  allProgress.value = { done: 0, total: todo.length }
  let ok = 0, fail = 0
  for (const sid of todo) {
    const good = await runStoryboard(sid)
    allProgress.value.done++
    if (good) ok++; else fail++
  }
  running.value = ''
  runningScene.value = ''
  note.value = ''
  const skipParts: string[] = []
  if (alreadyDone) skipParts.push(`跳过已有分镜 ${alreadyDone} 场`)
  if (noScript) skipParts.push(`缺剧本 ${noScript} 场`)
  const skipText = skipParts.length ? `（${skipParts.join('，')}）` : ''
  toast(`逐场分镜完成：新生成 ${ok} 场` + (fail ? `，失败 ${fail} 场` : '') + skipText, fail ? 'err' : 'ok')
}

async function exportMd(type: 'storyboard' | 'assets', scene?: string) {
  try {
    const url = storyExportUrl(app.activeId, type, scene || '')
    const r = await fetch(url)
    if (!r.ok) {
      let msg = 'HTTP ' + r.status
      try { const j = await r.json(); msg = j.error || msg } catch {}
      toast('导出失败：' + msg, 'err')
      return
    }
    const blob = await r.blob()
    let fname = (type === 'assets' ? '资产库' : '分镜提示词') + '.md'
    const cd = r.headers.get('Content-Disposition') || ''
    const m = cd.match(/filename\*=UTF-8''([^;]+)/i)
    if (m) { try { fname = decodeURIComponent(m[1]) } catch {} }
    const a = document.createElement('a')
    a.href = URL.createObjectURL(blob)
    a.download = fname
    document.body.appendChild(a)
    a.click()
    window.setTimeout(() => { URL.revokeObjectURL(a.href); a.remove() }, 1500)
    toast('已导出：' + fname, 'ok')
  } catch (e: any) { toast('导出失败：' + e.message, 'err') }
}

function validInfo(sc: Scene) {
  const v: any = sc.validation || {}
  const iss: string[] = Array.isArray(v.issues) ? v.issues : []
  const per: Record<string, string[]> = {}
  const glob: string[] = []
  for (const it of iss) {
    const m = /^(SH\d+)\b/.exec(String(it))
    if (m) { (per[m[1]] ||= []).push(String(it)) } else glob.push(String(it))
  }
  const total = (sc.shots || []).reduce((a, s) => a + (Number(s.frames) || 0), 0)
  return {
    has: !!(v && Object.keys(v).length), ok: v.validator_ok !== false, per, glob,
    frames: v.total_frames ?? total, seconds: v.total_seconds ?? Math.round(total / 24 * 10) / 10,
    addedAssets: v.added_assets || [], addedSpeakers: v.added_speakers || [],
  }
}
function issueCount(sc: Scene) {
  const v = validInfo(sc)
  return v.glob.length + Object.values(v.per || {}).reduce((n, arr) => n + (arr ? arr.length : 0), 0)
}

function goGen(s: Shot) { router.push({ path: '/gen', query: { prefill: 'shot', id: s.id } }) }
function sceneReadyCount(sc: any) {
  const media = story.project?.shot_media || {}
  return (sc.shots || []).filter((s: any) => !!(media[s.id] && media[s.id].picked)).length
}
function goSceneCompose(id: string) { router.push({ path: '/compose', query: { scope: id } }) }

/** 这条分镜当前正在跑（或 10 分钟内刚失败）的视频任务：卡片顶部进度条/报错用 */
function shotJob(s: Shot) { return wb.activeShotJob(s.id) }
function isShotRunning(s: Shot) {
  const j = shotJob(s)
  return (!!j && wb.activeStatus(j.status)) || submittingShot.value === s.id
}

/**
 * 直接在分镜卡片上生视频（不弹窗）：
 * 取服务端预填的提示词/帧数/参考图 → 提交 tela 视频任务（带 owner，刷新页面不中断）→ 卡片顶部进度条 →
 * 完成归档后自动设为本镜成片。
 */
function vidElapsed(vid: string): number | null {
  if (!vid) return null
  const a = (wb.archive as any)?.[vid]
  if (a && a.elapsed != null) return Math.round(Number(a.elapsed))
  const j = (wb.jobs || []).find((x: any) => x && x.id === vid)
  if (j && j.elapsed != null) return Math.round(Number(j.elapsed))
  return null
}

async function genVideo(s: Shot) {
  if (batchRunning.value) { toast('一键生成视频正在排队执行，等它结束再单独操作', 'ok'); return }
  if (isShotRunning(s)) { toast(`${s.id} 正在生视频，等它完成`, 'ok'); return }
  if (app.server.phase !== 'ready') { toast('Tela 服务还没就绪：先启动 tela serve 再出视频', 'err'); return }
  if (wb.servedMode() === 'image' || wb.isIdeogram(wb.servedCheckpoint())) {
    wb.switchTarget = 'video'
    return
  }
  submittingShot.value = s.id
  try {
    const pre: any = await shotPrefill(app.activeId, s.id)
    const missing: string[] = Array.isArray(pre.missing) ? pre.missing : []
    if (missing.length) {
      toast(`${s.id} 参考图不全：缺 ${missing.join('、')}（先去资产页绑主图，或先出上一镜成片）`, 'err')
      return
    }
    const ffIid = String(pre.first_frame_iid || '')
    const refIids = (pre.refs || []).filter((r: any) => r && r.iid && !(ffIid && r.type === 'prev_tail'))
      .map((r: any) => String(r.iid)).slice(0, 9)
    await wb.generateVideoFor({
      prompt: pre.prompt || s.prompt || '',
      frames: pre.frames || s.frames || 107,
      size: pre.size || '',
      refIids,
      firstFrameIid: ffIid || undefined,
      owner: { type: 'shot', shot: s.id, project: app.activeId },
    })
    toast(`${s.id} 视频已提交` + (ffIid ? '（首帧承接上一镜尾帧）' : '') + '，卡片顶部看进度；完成后自动设为成片（刷新页面也会继续）', 'ok')
  } catch (e: any) {
    if (/图片模型|切到视频模型|不是视频模型/.test(e.message || '')) { wb.switchTarget = 'video'; return }
    toast(`${s.id} 生视频失败：` + e.message, 'err')
  } finally {
    submittingShot.value = ''
  }
}

async function cp(text?: string) {
  if (!text) return
  const ok = await copyText(text)
  toast(ok ? '已复制到剪贴板' : '复制失败：请手动选中复制', ok ? 'ok' : 'err')
}
</script>

<template>
  <div class="page shots-page">
    <PageHeader title="分镜" :step="4" sub="按场生成分镜与视频；卡片进度完成后自动回填成片。">
      <template #meta>
        <span class="status-badge" :class="readyAllCount && readyAllCount === allShots.length ? 'ok' : ''">成片 {{ readyAllCount }} / {{ allShots.length }}</span>
        <span class="save-badge" :class="{ saving: story.saving }">{{ story.saving ? '保存中…' : '已保存' }}</span>
      </template>
      <template #actions>
        <button class="btn primary" :disabled="batchRunning || batchBusy || !!running || !pendingCount" @click="genAllVideos"
                :title="selected === 'all' ? '只生成所有场次里还没有成片的分镜视频' : `只生成场次 ${selected} 里还没有成片的分镜视频`">
          <span v-if="batchRunning || batchBusy" class="spin"></span><Icon v-else name="sparkles" :size="14" />
          {{ batchRunning ? `一键生成视频 ${batchInfo!.doneCount}/${batchInfo!.total}` : (batchBusy ? '提交中…' : `一键生成视频（${selected === 'all' ? '全部' : selected} · ${pendingCount}）`) }}
        </button>
        <button class="btn" :disabled="!!running || batchRunning || !pendingSceneCount" @click="genAll"
                :title="pendingSceneCount ? '只生成还没有分镜的场次，已有分镜的场次自动跳过；要重做某场请点该场自己的按钮' : '所有有剧本的场次都已生成分镜'">
          <span v-if="running === 'all'" class="spin"></span><Icon v-else name="sparkles" :size="14" />
          {{ running === 'all' ? `逐场生成中（${allProgress.done}/${allProgress.total}）` : `逐场生成分镜（${pendingSceneCount} 场）` }}
        </button>
        <details class="menu-dd">
          <summary class="btn"><Icon name="download" :size="14" />导出</summary>
          <div class="menu-pop">
            <button class="menu-item" @click="exportMd('storyboard'); closeMenu($event)">导出全部分镜 .md</button>
            <button v-if="selected !== 'all'" class="menu-item" @click="exportMd('storyboard', selected); closeMenu($event)">导出本场（{{ selected }}）.md</button>
            <button class="menu-item" @click="exportMd('assets'); closeMenu($event)">导出资产库 .md</button>
          </div>
        </details>
      </template>
    </PageHeader>

    <div class="card shots-toolbar">
      <div class="row">
        <button class="chip" :class="{ on: selected === 'all' }" @click="selected = 'all'">全部 {{ allShots.length }} 镜</button>
        <button v-for="sc in scenes" :key="sc.id" class="chip" :class="{ on: selected === sc.id }" @click="selected = sc.id">
          {{ sc.id }} {{ sc.title }} · {{ shotCount(sc) ? shotCount(sc) + ' 镜' : '未生成' }}
        </button>
      </div>

      <div v-if="batchInfo" class="batch-line" :class="{ running: batchRunning }">
        <template v-if="batchRunning">
          <span class="spin"></span>
          <b>一键生成视频进行中</b>
          <span v-if="batchInfo.scene" class="pill">{{ batchInfo.scene }}</span>
          <span class="pill">{{ batchInfo.doneCount + batchInfo.failedCount }} / {{ batchInfo.total }}</span>
          <span v-if="batchRunningItem" class="small">当前 <b>{{ batchRunningItem.key }}</b><span v-if="batchRunningItem.name"> {{ batchRunningItem.name }}</span> · {{ batchRunningItem.stage || '准备中' }}<span v-if="(batchRunningItem.progress || 0) > 0"> {{ batchRunningItem.progress }}%</span></span>
          <span v-else-if="batchInfo.current" class="small">正在准备 {{ batchInfo.current }}…</span>
          <span class="faint small">{{ batchInfo.cancelRequested ? '取消中（等当前这一镜结束）…' : '服务端串行排队，逐镜生成并自动回填成片，刷新/关掉页面也会继续' }}</span>
          <span class="grow"></span>
          <span class="small muted mono">{{ batchPercent }}%</span>
          <button class="btn xs" :disabled="!!batchInfo.cancelRequested" @click="cancelBatch">{{ batchInfo.cancelRequested ? '取消中…' : '取消' }}</button>
        </template>
        <template v-else>
          <StatusBadge :tone="batchInfo.status === 'done' ? (batchInfo.failedCount ? 'warn' : 'ok') : (batchInfo.status === 'cancelled' ? 'muted' : 'err')"
                       :label="batchInfo.status === 'done' ? (batchInfo.failedCount ? '完成（有失败）' : '已完成') : (batchInfo.status === 'cancelled' ? '已取消' : '已中断')" />
          <span class="small">上次一键生成视频{{ batchInfo.scene ? `（${batchInfo.scene}）` : '' }}：成功 {{ batchInfo.doneCount }} 镜{{ batchInfo.failedCount ? `，失败 ${batchInfo.failedCount} 镜` : '' }}</span>
          <span v-if="batchInfo.skippedNote" class="faint small">{{ batchInfo.skippedNote }}</span>
          <span v-if="batchInfo.error" class="job-err" style="margin:0">{{ batchInfo.error }}</span>
        </template>
        <div v-if="batchRunning && batchInfo.total" class="bar batch-line-bar"><i :style="{ width: Math.max(2, batchPercent) + '%' }"></i></div>
        <details v-if="batchFailedItems.length" class="batch-fails">
          <summary class="small">查看 {{ batchFailedItems.length }} 个失败项</summary>
          <div v-for="it in batchFailedItems" :key="it.key" class="small"><b>{{ it.key }}</b> {{ it.name || '' }}：{{ it.error || '失败' }}</div>
        </details>
        <details v-if="!batchRunning && batchSkippedItems.length" class="batch-fails" style="color:var(--text-2)">
          <summary class="small">查看 {{ batchSkippedItems.length }} 个跳过项</summary>
          <div v-for="it in batchSkippedItems" :key="'sk-' + it.key" class="small"><b>{{ it.key }}</b> 跳过：{{ it.error || it.stage || '未执行' }}</div>
        </details>
      </div>
    </div>

    <div v-if="runningScene" class="card stream-card">
      <div class="card-head">
        <span class="spin busy"></span>
        <span class="card-title">正在生成 {{ runningScene }} 分镜</span>
        <span v-if="note" class="pill warn">{{ note }}</span>
      </div>
      <pre class="rawbox stream-raw">{{ raw || '等待 LLM 输出…' }}</pre>
    </div>

    <div v-if="!scenes.length" class="card">
      <div class="empty">还没有场次。先去「故事」页生成分场大纲，再到「剧本」页写剧本，然后回来生成分镜。</div>
    </div>

    <div v-for="sc in visibleScenes" :key="sc.id" class="card scene-block">
      <div class="card-head scene-block-head">
        <span class="tag acc">{{ sc.id }}</span>
        <span class="card-title">{{ sc.title }}</span>
        <span class="pill" :class="shotCount(sc) ? 'ok' : ''">{{ shotCount(sc) ? shotCount(sc) + ' 镜' : '未生成' }}</span>
        <span v-if="!hasScript(sc)" class="pill err">缺剧本</span>
        <StatusBadge v-if="shotCount(sc) && validInfo(sc).has" :dot="false"
                     :tone="validInfo(sc).ok ? 'ok' : 'warn'"
                     :label="validInfo(sc).ok ? '校验通过' : `校验 ${issueCount(sc)} 个问题`" />
        <span class="grow"></span>
        <button class="btn sm" :disabled="!sceneReadyCount(sc)" @click="goSceneCompose(sc.id)"
                :title="`去合成页只合成 ${sc.id} 这一场，查看成片效果`">
          <Icon name="film" :size="13" />本场成片（{{ sceneReadyCount(sc) }}/{{ shotCount(sc) }}）
        </button>
        <button class="btn sm" :disabled="!!running || batchRunning || !hasScript(sc)" @click="genScene(sc.id)">
          <span v-if="runningScene === sc.id" class="spin"></span><Icon v-else name="sparkles" :size="13" />
          {{ runningScene === sc.id ? '生成中…' : (shotCount(sc) ? '重新生成本场分镜' : '生成本场分镜') }}
        </button>
      </div>

      <div v-if="!shotCount(sc)" class="empty" style="padding:14px">
        {{ hasScript(sc) ? '本场还没有分镜。点右上角「生成本场分镜」；本场会从全局镜号继续接续，并复用已有资产编号。' : '本场还没有剧本。先去「剧本」页生成剧本。' }}
      </div>

      <div v-if="shotCount(sc) && validInfo(sc).has" class="scene-valid-line">
        <span class="muted small">共 {{ validInfo(sc).frames }} 帧 · {{ validInfo(sc).seconds }} 秒</span>
        <span v-if="validInfo(sc).addedAssets.length" class="tag purple">新增资产 {{ validInfo(sc).addedAssets.join('、') }}</span>
        <span v-if="validInfo(sc).addedSpeakers.length" class="tag purple">新增说话人 {{ validInfo(sc).addedSpeakers.join('、') }}</span>
        <details v-if="issueCount(sc)" class="validation-details">
          <summary class="small">查看 {{ issueCount(sc) }} 个校验问题</summary>
          <ul>
            <li v-for="g in validInfo(sc).glob" :key="g">{{ g }}</li>
            <template v-for="(arr, sid) in validInfo(sc).per" :key="sid">
              <li v-for="(it, ix) in arr" :key="sid + ix">{{ it }}</li>
            </template>
          </ul>
        </details>
      </div>

      <div v-if="shotCount(sc)" class="shots-grid">
        <div v-for="s in sc.shots || []" :key="s.id" :id="'shot-' + s.id" class="shot-card"
             :class="{ ready: !!mediaOf(s).picked, focus: focusShotId === s.id }">
          <div class="shot-head">
            <span class="shot-id">{{ s.id }}</span>
            <span class="shot-title truncate" :title="s.title">{{ s.title || '' }}</span>
            <span class="grow"></span>
            <StatusBadge v-if="isShotRunning(s)" tone="info" label="生成中" />
            <StatusBadge v-else-if="mediaOf(s).picked" tone="ok" label="已成片" />
            <StatusBadge v-else :tone="shotJob(s)?.status === 'failed' ? 'err' : 'muted'"
                         :label="shotJob(s)?.status === 'failed' ? '生成失败' : '未出片'" />
            <button class="btn sm" :disabled="isShotRunning(s) || !!submittingShot || wb.busy || batchRunning" @click="genVideo(s)">
              <span v-if="isShotRunning(s)" class="spin"></span><Icon v-else name="sparkles" :size="13" />
              {{ isShotRunning(s) ? '生成中…' : (mediaOf(s).picked ? '重新生成' : '生视频') }}
            </button>
            <details class="menu-dd" @click.stop>
              <summary class="btn sm ghost icon" title="更多操作" aria-label="更多操作"><Icon name="dots" :size="15" /></summary>
              <div class="menu-pop">
                <button class="menu-item" @click="pickFor = s; closeMenu($event)"><Icon name="film" :size="13" />选片 / 从归档换片</button>
                <button class="menu-item" @click="goGen(s); closeMenu($event)"><Icon name="edit" :size="13" />去片场细调</button>
                <button class="menu-item" :disabled="!s.prompt" @click="cp(s.prompt); closeMenu($event)"><Icon name="copy" :size="13" />复制六段式 Prompt</button>
              </div>
            </details>
          </div>

          <div v-if="s.frames || (mediaOf(s).picked && vidElapsed(mediaOf(s).picked) != null) || submittingShot === s.id" class="shot-meta-line">
            <span v-if="s.frames" class="tag">{{ s.frames }} 帧 · {{ (Number(s.frames) / 24).toFixed(1) }}s</span>
            <span v-if="mediaOf(s).picked && vidElapsed(mediaOf(s).picked) != null" class="tag" title="该成片视频生成总耗时">耗时 {{ vidElapsed(mediaOf(s).picked) }}s</span>
            <span v-if="submittingShot === s.id" class="small muted">正在提交…</span>
          </div>

          <label class="tail-toggle shot-tail-toggle" :class="{ disabled: tailDisabled(s) }" :title="tailTitle(s)">
            <input type="checkbox" :checked="tailChecked(s)" :disabled="tailDisabled(s)" @change="onTailToggle(s, $event)" />
            <span class="tail-label">沿用上一帧</span>
            <span class="small muted tail-hint">{{ tailHint(s) }}</span>
          </label>

          <div v-if="shotJob(s)" class="job-strip">
            <template v-if="wb.activeStatus(shotJob(s)!.status)">
              <div class="job-line">
                <span class="spin"></span>
                <span>生视频中 {{ Math.round(shotJob(s)!.progress || 0) }}%</span>
                <span>· {{ wb.statusText(shotJob(s)!.status) }}</span>
                <span class="grow"></span>
                <span class="mono truncate" style="max-width:160px">{{ shotJob(s)!.id }}</span>
              </div>
              <div class="bar"><i :style="{ width: Math.max(2, shotJob(s)!.progress || 0) + '%' }"></i></div>
              <div v-if="wb.livePreviewUrl(shotJob(s)!.id)" class="live-preview-box">
                <span class="live-preview-tag">实时预览</span>
                <img :src="wb.livePreviewUrl(shotJob(s)!.id)" alt="实时预览" />
              </div>
            </template>
            <div v-else class="job-err">生视频失败：{{ shotJob(s)!.error || '未知错误' }}</div>
          </div>

          <div v-if="!isShotRunning(s)" class="shot-media">
            <template v-if="mediaOf(s).picked">
              <video class="shot-video" :src="mediaUrl(mediaOf(s).picked)" :poster="posterUrl(mediaOf(s).picked)"
                     controls playsinline preload="metadata"></video>
              <div class="cand-row">
                <span class="small muted">成片候选：</span>
                <div v-for="vid in mediaOf(s).videos || []" :key="vid" class="cand" :class="{ on: vid === mediaOf(s).picked }"
                     :title="vid === mediaOf(s).picked ? '当前成片' : '点击设为成片'" @click="setPicked(s, vid)">
                  <img :src="posterUrl(vid)" alt="" loading="lazy" />
                  <button class="x" title="解绑" @click.stop="unbindVideo(s, vid)">×</button>
                </div>
                <button class="btn xs" @click="pickFor = s"><Icon name="film" :size="12" />从归档换片</button>
              </div>
            </template>
            <div v-else class="shot-empty-media">
              <Icon name="video" :size="26" />
              <span>还没有成片</span>
              <button class="btn xs" @click="pickFor = s"><Icon name="film" :size="12" />从归档选片</button>
            </div>
          </div>

          <div v-if="(s.dialogue || []).length" class="shot-dialogue">
            <div v-for="(d, di) in s.dialogue" :key="di"><span class="sp">（{{ d.speaker }}）</span>{{ d.text }}</div>
          </div>

          <div v-if="(s.refs || []).length" class="refs-row">
            <span v-for="(r, ri) in s.refs" :key="ri" class="ref-chip" :class="refInfo(r).cls" :title="refInfo(r).title">
              <span class="slot">P{{ r.slot ?? '?' }}</span>
              <span>{{ refInfo(r).text.replace('P' + (r.slot ?? '?') + ' ', '') }}</span>
              <span>{{ refInfo(r).suffix }}</span>
            </span>
          </div>

          <details v-if="s.start_state || s.end_state || s.prompt" class="shot-details">
            <summary>镜头详情（开场 / 收尾 / 六段式 Prompt）</summary>
            <div v-if="s.start_state" class="se-line"><span class="k">开场</span><span>{{ s.start_state }}</span></div>
            <div v-if="s.end_state" class="se-line"><span class="k">收尾</span><span>{{ s.end_state }}</span></div>
            <pre v-if="s.prompt" class="shot-prompt-pre">{{ s.prompt }}</pre>
          </details>
        </div>
      </div>
    </div>

    <ArchivePickerModal v-if="pickFor" :shot="pickFor.id" :exclude="mediaOf(pickFor).videos || []"
                        @close="pickFor = null" @pick="onPickFromArchive" />
  </div>
</template>