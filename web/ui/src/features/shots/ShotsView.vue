<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useStoryStore, type Scene, type Shot } from '@/stores/story'
import { useAppStore } from '@/stores/app'
import { startSceneStoryboardTask, storyExportUrl } from '@/api'
import { findActiveLlmTask, followLlmTask, type LlmTaskInfo, type FollowOutcome } from '@/llmTask'
import LlmStreamPanel from '@/components/LlmStreamPanel.vue'
import { toast } from '@/toast'
import Icon from '@/components/Icon.vue'
import PageHeader from '@/components/PageHeader.vue'
import StatusBadge from '@/components/StatusBadge.vue'
import ViewModeToggle from '@/components/ViewModeToggle.vue'

const story = useStoryStore()
const app = useAppStore()
const route = useRoute()
const router = useRouter()

const currentIdx = ref(0)
const editing = ref(false)
const focusShotId = ref('')
const running = ref<'' | 'one' | 'all'>('')
const runningScene = ref('')
const raw = ref('')
const reasoning = ref('')
const note = ref('')
const reconnecting = ref(false)
const allProgress = ref({ done: 0, total: 0 })
const exporting = ref(false)
let followCtl: AbortController | null = null
let followSeq = 0
let runToken = 0
let disposed = false

function stopFollow() {
  try { followCtl?.abort() } catch {}
  followCtl = null
}
function resetStream() {
  raw.value = ''
  reasoning.value = ''
  note.value = ''
  reconnecting.value = false
}
function applySnapshot(t: LlmTaskInfo) {
  raw.value = t.text || ''
  reasoning.value = t.reasoning || ''
  note.value = t.note && t.note !== 'reasoning' ? t.note : ''
}

const scenes = computed<Scene[]>(() => story.project?.scenes || [])
const shotCount = (sc: Scene) => (sc.shots || []).length
const hasScript = (sc: Scene) => !!(sc.script || '').trim()
const curIdx = computed(() => {
  const n = scenes.value.length
  if (!n) return 0
  return Math.min(Math.max(0, currentIdx.value), n - 1)
})
const cur = computed<Scene | null>(() => scenes.value[curIdx.value] || null)
const generatedScenes = computed(() => scenes.value.filter(sc => shotCount(sc) > 0).length)
const allShotCount = computed(() => story.allShots.length)
const assetTotal = computed(() => story.assetCount)
const assetBoundCount = computed(() => {
  const a = story.project?.assets
  if (!a) return 0
  let n = 0
  for (const g of ['characters', 'props', 'scenes'] as const) {
    for (const it of (a[g] || [])) if ((it as any).picked) n++
  }
  return n
})

/** 只补还没生成分镜的场次；已有分镜的场次一律跳过，要重做请点该场自己的按钮 */
const pendingScenes = computed(() => scenes.value.filter(sc => hasScript(sc) && !shotCount(sc)))
const pendingSceneCount = computed(() => pendingScenes.value.length)

watch(() => scenes.value.length, (n) => {
  if (!n) currentIdx.value = 0
  else if (currentIdx.value >= n) currentIdx.value = n - 1
})

function selectScene(i: number) {
  currentIdx.value = i
  focusShotId.value = ''
}

function touchCurrent() {
  story.touchScene(curIdx.value)
}

function addDialogue(s: Shot) {
  if (!Array.isArray(s.dialogue)) s.dialogue = []
  s.dialogue.push({ speaker: story.project?.speakers?.[0]?.id || 'S1', text: '' })
  touchCurrent()
}
function removeDialogue(s: Shot, i: number) {
  if (!Array.isArray(s.dialogue)) return
  s.dialogue.splice(i, 1)
  touchCurrent()
}

function refLabel(r: any) {
  const slot = r?.slot ?? '?'
  const isTail = r?.type === 'prev_tail' || /^TAIL[_-]?SH\d+$/i.test(String(r?.asset || ''))
  if (isTail) {
    let from = String(r?.from_shot || '').replace(/\s+/g, '').toUpperCase()
    if (!from) {
      const m = /^TAIL[_-]?(SH\d+)$/i.exec(String(r?.asset || ''))
      if (m) from = m[1].toUpperCase()
    }
    return `P${slot} 上一镜尾帧${from ? '←' + from : ''}`
  }
  const code = String(r?.asset || '').trim()
  const a = story.findAsset(code)
  const name = (a && a.name) || r?.name || ''
  const text = [code, name].filter(Boolean).join(' ')
  return text ? `P${slot} ${text}` : `P${slot} 参考图`
}
function shotRefsText(s: Shot) {
  return (Array.isArray(s.refs) ? s.refs : []).map(refLabel).join(' / ')
}

/** 台词分段展示用：每个秒数时间点（0.5s / 1.0s / 2.5s…）另起一行，只影响阅读态，不改原始 prompt */
function splitTimeline(text: string): string[] {
  return String(text || '')
    .replace(/\r\n/g, '\n')
    .replace(/([。；，、！？!?;,])\s*(?=\d+(?:\.\d+)?s(?![A-Za-z0-9]))/g, '$1\n')
    .replace(/[ \t\u3000]+(?=\d+(?:\.\d+)?s(?![A-Za-z0-9]))/g, '\n')
    .split('\n')
    .map(x => x.trim())
    .filter(Boolean)
}
function toReadLines(text: string) {
  return splitTimeline(text).map(raw => {
    const m = /^(\d+(?:\.\d+)?s)(?![A-Za-z0-9])\s*(.*)$/.exec(raw)
    return m ? { time: m[1], text: m[2], raw } : { time: '', text: raw, raw }
  })
}

function shotReadParts(s: Shot) {
  const rawText = String(s.prompt || '').replace(/\r\n/g, '\n').trim()
  const sec: Record<string, string> = {}
  const SECTION_KEYS = new Set([
    'subject_definitions', 'summary', 'retention_analysis',
    'detailed_description', 'overall_soundscape', 'non_diegetic_music',
  ])
  let curKey = '_preamble'
  for (const line of rawText.split('\n')) {
    const m = /^([a-z][a-z0-9_]*):\s*(.*)$/.exec(line.trim())
    if (m && SECTION_KEYS.has(m[1])) { curKey = m[1]; sec[curKey] = m[2] || ''; continue }
    sec[curKey] = sec[curKey] ? sec[curKey] + '\n' + line : line
  }
  const clean = (v?: string) => String(v || '').trim()
  const summary = clean(sec.summary).replace(/^(\[[^\]]+\]\s*)+/, '')
  const detail = clean(sec.detailed_description)
  const detailLines = toReadLines(detail)
  const sound = [clean(sec.overall_soundscape), clean(sec.non_diegetic_music)]
    .filter(x => x && x.toUpperCase() !== 'N/A').join('；')
  const rawParas = toReadLines(rawText)
  return {
    rawText, summary, detailLines, sound, rawParas,
    hasStructured: !!(summary || detailLines.length || sound),
  }
}

async function followStoryboard(tid: string, sceneId: string, opts: { silent?: boolean } = {}): Promise<FollowOutcome> {
  stopFollow()
  const seq = ++followSeq
  const ctl = new AbortController()
  followCtl = ctl
  reconnecting.value = false
  try {
    const out = await followLlmTask(tid, {
      onSnapshot: t => applySnapshot(t),
      onReasoning: d => { reconnecting.value = false; reasoning.value += d },
      onDelta: d => { reconnecting.value = false; note.value = ''; raw.value += d },
      onNote: (n, ev) => {
        if (n === 'reasoning') note.value = ''
        else if (n === 'truncated') note.value = '输出被截断，正在压缩要求后重试…'
        else if (n === 'retry') note.value = '第 2 次尝试：' + (ev.retry_error || '上次输出不合法')
        else note.value = n
      },
      onReconnect: n => { reconnecting.value = n > 0 },
    }, { signal: ctl.signal })
    if (seq !== followSeq || out.status === 'aborted') return out
    if (out.status === 'error') {
      toast(`场次 ${sceneId} 分镜生成失败：${out.error || '生成失败'}`, 'err')
      return out
    }
    if (out.status === 'cancelled') {
      toast(`场次 ${sceneId} 分镜生成已取消`, 'ok')
      return out
    }
    const fin = out.result
    if (!fin || fin.error) throw new Error((fin && fin.error) || '没有返回结果')
    story.applySceneShots(sceneId, fin.shots || [], fin.validation || {}, fin.revision, fin.updated_at)
    await story.load()
    if (!opts.silent) toast(`场次 ${sceneId} 分镜已生成：${(fin.shots || []).length} 镜` + (fin.mock ? '（Mock）' : ''), 'ok')
    return out
  } catch (e: any) {
    if (seq === followSeq) toast(`场次 ${sceneId} 分镜生成失败：${e?.message || e}`, 'err')
    return { status: 'error', error: String(e?.message || e) }
  } finally {
    if (seq === followSeq) {
      reconnecting.value = false
      followCtl = null
    }
  }
}

async function restoreActive() {
  const pid = app.activeId
  if (!pid || running.value) return
  let t: LlmTaskInfo | null = null
  try { t = await findActiveLlmTask(pid, 'storyboard') } catch {}
  if (!t || pid !== app.activeId || running.value) return
  const sid = String(t.scene_id || '').toUpperCase()
  if (!sid) return
  const token = ++runToken
  const idx = scenes.value.findIndex(sc => sc.id.toUpperCase() === sid)
  if (idx >= 0) currentIdx.value = idx
  running.value = 'one'
  runningScene.value = sid
  resetStream()
  applySnapshot(t)
  try {
    await followStoryboard(t.id, sid, { silent: true })
  } finally {
    if (token === runToken) {
      running.value = ''
      runningScene.value = ''
      note.value = ''
      reconnecting.value = false
    }
  }
}

function focusShotFromQuery() {
  const q = String(route.query.shot || '').trim().toUpperCase()
  if (!q) return
  for (let i = 0; i < scenes.value.length; i++) {
    const sc = scenes.value[i]
    if ((sc.shots || []).some(s => String(s.id || '').toUpperCase() === q)) {
      currentIdx.value = i
      editing.value = true
      focusShotId.value = q
      nextTick(() => {
        document.getElementById('shot-' + q)?.scrollIntoView({ block: 'center', behavior: 'smooth' })
      })
      return
    }
  }
}

async function runStoryboard(sceneId: string, opts: { silent?: boolean } = {}): Promise<boolean> {
  const sc = scenes.value.find(s => s.id === sceneId)
  if (!sc) return false
  if (!hasScript(sc)) { toast(`场次 ${sceneId} 还没有剧本，先去「剧本」页生成剧本`, 'err'); return false }
  const idx = scenes.value.findIndex(s => s.id === sceneId)
  if (idx >= 0) currentIdx.value = idx
  runningScene.value = sceneId
  resetStream()
  try {
    const r: any = await startSceneStoryboardTask(app.activeId, sceneId, { scene_id: sceneId })
    const t: LlmTaskInfo | undefined = r?.task
    if (!t || !t.id) throw new Error('后端没有返回任务编号')
    applySnapshot(t)
    const out = await followStoryboard(t.id, sceneId, opts)
    return out.status === 'done'
  } catch (e: any) {
    toast(`场次 ${sceneId} 分镜生成失败：${e?.message || e}`, 'err')
    return false
  }
}

async function genScene(sceneId: string) {
  if (running.value) return
  await story.flushNow()
  const token = ++runToken
  running.value = 'one'
  try { await runStoryboard(sceneId) }
  finally {
    if (token === runToken) {
      running.value = ''
      runningScene.value = ''
      note.value = ''
      reconnecting.value = false
    }
  }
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
  const token = ++runToken
  running.value = 'all'
  allProgress.value = { done: 0, total: todo.length }
  let ok = 0, fail = 0
  try {
    for (const sid of todo) {
      if (token !== runToken || disposed) return
      const good = await runStoryboard(sid, { silent: true })
      if (token !== runToken || disposed) return
      allProgress.value.done++
      if (good) ok++; else fail++
    }
    if (token !== runToken || disposed) return
    const skipParts: string[] = []
    if (alreadyDone) skipParts.push(`跳过已有分镜 ${alreadyDone} 场`)
    if (noScript) skipParts.push(`缺剧本 ${noScript} 场`)
    const skipText = skipParts.length ? `（${skipParts.join('，')}）` : ''
    toast(`逐场分镜完成：新生成 ${ok} 场` + (fail ? `，失败 ${fail} 场` : '') + skipText, fail ? 'err' : 'ok')
  } finally {
    if (token === runToken) {
      running.value = ''
      runningScene.value = ''
      note.value = ''
      reconnecting.value = false
    }
  }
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

async function exportMd(type: 'storyboard' | 'assets', scene?: string) {
  if (exporting.value) return
  exporting.value = true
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
  finally { exporting.value = false }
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
  focusShotFromQuery()
  restoreActive()
})
onUnmounted(() => {
  disposed = true
  runToken++
  followSeq++
  stopFollow()
  document.removeEventListener('click', onDocClick)
})
watch(() => route.query.shot, () => focusShotFromQuery())
watch(() => app.activeId, (pid) => {
  runToken++
  followSeq++
  stopFollow()
  running.value = ''
  runningScene.value = ''
  currentIdx.value = 0
  focusShotId.value = ''
  editing.value = false
  resetStream()
  if (pid) nextTick(() => restoreActive())
})
</script>

<template>
  <div class="page storyboard-page">
    <PageHeader title="分镜" :step="3" :total="6"
                sub="按场生成并校改分镜文字，自动提取人物 / 道具 / 场景资产；分镜支持阅读与编辑两种视图。">
      <template #meta>
        <span class="status-badge" :class="scenes.length && generatedScenes === scenes.length ? 'ok' : ''">已生成 {{ generatedScenes }} / {{ scenes.length }} 场</span>
        <span v-if="allShotCount" class="pill">共 {{ allShotCount }} 镜</span>
        <span class="save-badge" :class="{ saving: story.saving }">{{ story.saving ? '保存中…' : '已保存' }}</span>
      </template>
      <template #actions>
        <details class="menu-dd">
          <summary class="btn" :aria-disabled="exporting ? 'true' : 'false'"><span v-if="exporting" class="spin"></span><Icon v-else name="download" :size="14" />{{ exporting ? '导出中…' : '导出' }}</summary>
          <div class="menu-pop">
            <button class="menu-item" :disabled="exporting" @click="exportMd('storyboard'); closeMenu($event)">导出全部分镜 .md</button>
            <button v-if="cur" class="menu-item" :disabled="exporting" @click="exportMd('storyboard', cur.id); closeMenu($event)">导出本场（{{ cur.id }}）.md</button>
            <button class="menu-item" :disabled="exporting" @click="exportMd('assets'); closeMenu($event)">导出资产库 .md</button>
          </div>
        </details>
        <button class="btn primary" :disabled="!!running || !pendingSceneCount" @click="genAll"
                :title="pendingSceneCount ? '只生成还没有分镜的场次，已有分镜的场次自动跳过；要重做某场请点该场自己的按钮' : '所有有剧本的场次都已生成分镜'">
          <span v-if="running === 'all'" class="spin"></span><Icon v-else name="sparkles" :size="14" />
          {{ running === 'all' ? `逐场生成中（${allProgress.done}/${allProgress.total}）` : running === 'one' ? '分镜生成中…' : `逐场生成分镜（${pendingSceneCount} 场）` }}
        </button>
      </template>
    </PageHeader>

    <div v-if="!scenes.length" class="card">
      <div class="empty">还没有场次。先去「故事」页生成分场大纲，再到「剧本」页写剧本，然后回来生成分镜。</div>
    </div>

    <div v-else-if="cur" class="script-layout storyboard-layout">
      <aside class="card scene-list" aria-label="场次列表">
        <div class="card-head" style="margin-bottom:8px">
          <span class="card-title" role="heading" aria-level="2">场次</span>
          <span class="muted small">{{ scenes.length }} 场</span>
        </div>
        <button v-for="(sc, i) in scenes" :key="sc.id + '-' + i" class="scene-item"
                :class="{ on: i === curIdx, streaming: runningScene === sc.id }" @click="selectScene(i)">
          <span class="scene-no">{{ sc.id }}</span>
          <span class="scene-item-main">
            <b class="truncate">{{ sc.title || '未命名场次' }}</b>
            <span class="small muted">{{ shotCount(sc) ? `${shotCount(sc)} 镜 · ${validInfo(sc).seconds || 0}s` : (hasScript(sc) ? '未生成' : '缺剧本') }}</span>
          </span>
          <span v-if="runningScene === sc.id" class="spin"></span>
          <i v-else class="scene-dot" :class="{ ok: shotCount(sc) }" :title="shotCount(sc) ? '已生成分镜' : '未生成'"></i>
        </button>
      </aside>

      <section class="card scene-editor storyboard-editor">
        <div class="scene-head">
          <span class="scene-id">{{ cur.id }}</span>
          <h2 class="scene-title-read" :title="cur.title || ''">{{ cur.title || '未命名场次' }}</h2>
          <StatusBadge :tone="shotCount(cur) ? 'ok' : 'muted'" :label="shotCount(cur) ? `已生成 ${shotCount(cur)} 镜` : (hasScript(cur) ? '未生成' : '缺剧本')" :dot="false" />
          <span class="grow"></span>
          <ViewModeToggle v-model:editing="editing" aria-label="分镜视图" />
          <button class="btn sm" :disabled="!!running || !hasScript(cur)" @click="genScene(cur.id)"
                  :title="!hasScript(cur) ? '本场还没有剧本，先去「剧本」页写剧本' : (shotCount(cur) ? '按本场剧本和上一场结尾重新生成分镜' : '按本场剧本生成结构化分镜并提取资产')">
            <span v-if="runningScene === cur.id" class="spin"></span><Icon v-else name="sparkles" :size="13" />
            {{ runningScene === cur.id ? '生成中…' : (shotCount(cur) ? '重新生成本场分镜' : '生成本场分镜') }}
          </button>
        </div>

        <template v-if="runningScene === cur.id">
          <LlmStreamPanel :reasoning="reasoning" :text="raw" :note="note" :thinking="!raw"
                          :reconnecting="reconnecting" :running="true" />
        </template>

        <div v-else-if="!shotCount(cur)" class="empty storyboard-empty">
          <template v-if="hasScript(cur)">本场还没有分镜。点右上角「生成本场分镜」；本场会从全局镜号继续接续，并复用已有资产编号。</template>
          <template v-else>本场还没有剧本。先去「剧本」页生成剧本，再回来生成分镜。</template>
        </div>

        <template v-else>
          <div v-if="validInfo(cur).has" class="scene-valid-line">
            <span class="muted small">共 {{ validInfo(cur).frames }} 帧 · {{ validInfo(cur).seconds }} 秒</span>
            <span v-if="validInfo(cur).addedAssets.length" class="small muted">新增资产 {{ validInfo(cur).addedAssets.join('、') }}</span>
            <span v-if="validInfo(cur).addedSpeakers.length" class="small muted">新增说话人 {{ validInfo(cur).addedSpeakers.join('、') }}</span>
            <StatusBadge v-if="validInfo(cur).has" :dot="false"
                         :tone="validInfo(cur).ok ? 'ok' : 'warn'"
                         :label="validInfo(cur).ok ? '校验通过' : `校验 ${issueCount(cur)} 个问题`" />
            <details v-if="issueCount(cur)" class="validation-details">
              <summary class="small">查看 {{ issueCount(cur) }} 个校验问题</summary>
              <ul>
                <li v-for="g in validInfo(cur).glob" :key="g">{{ g }}</li>
                <template v-for="(arr, sid) in validInfo(cur).per" :key="sid">
                  <li v-for="(it, ix) in arr" :key="sid + ix">{{ it }}</li>
                </template>
              </ul>
            </details>
          </div>

          <div v-if="editing" class="storyboard-edit">
            <div v-for="s in cur.shots || []" :key="s.id" :id="'shot-' + s.id" class="shot-edit-block"
                 :class="{ focus: focusShotId === s.id }">
              <div class="shot-edit-head">
                <span class="shot-id">{{ s.id }}</span>
                <input class="inp shot-edit-title" v-model="s.title" placeholder="镜头标题" aria-label="镜头标题" @input="touchCurrent" />
                <span v-if="s.frames" class="tag">{{ s.frames }} 帧 · {{ (Number(s.frames) / 24).toFixed(1) }}s</span>
              </div>
              <div v-if="(s.refs || []).length" class="shot-edit-refs">参考资产：{{ shotRefsText(s) }}</div>
              <div class="field" style="margin: 6px 0 0">
                <label class="lbl">镜头提示词（六段式中文草稿）</label>
                <textarea class="inp shot-edit-prompt" rows="11" v-model="s.prompt"
                          placeholder="填写镜头提示词，支持直接修改六段式中文草稿"
                          @input="touchCurrent"></textarea>
              </div>
              <div class="field" style="margin: 8px 0 0">
                <div class="row" style="justify-content:space-between; gap:8px">
                  <label class="lbl" style="margin:0">台词</label>
                  <button class="btn xs" type="button" @click="addDialogue(s)"><Icon name="plus" :size="12" />添加台词</button>
                </div>
                <div v-if="(s.dialogue || []).length" class="dialogue-edit-list">
                  <div v-for="(d, di) in (s.dialogue || [])" :key="di" class="dialogue-edit-row">
                    <input class="inp dialogue-speaker" v-model="d.speaker" placeholder="S1" aria-label="说话人编号" @input="touchCurrent" />
                    <input class="inp" v-model="d.text" placeholder="台词内容" aria-label="台词内容" @input="touchCurrent" />
                    <button class="btn sm ghost icon" type="button" title="删除这句台词" aria-label="删除这句台词" @click="removeDialogue(s, di)">
                      <Icon name="trash" :size="13" />
                    </button>
                  </div>
                </div>
                <div v-else class="hint" style="margin:4px 0 0">本镜没有台词；需要时点「添加台词」。</div>
              </div>
            </div>
          </div>

          <div v-else class="storyboard-read">
            <article v-for="s in cur.shots || []" :key="s.id" :id="'shot-' + s.id" class="shot-script-block"
                     :class="{ focus: focusShotId === s.id }">
              <div class="shot-script-head">
                <span class="shot-script-id">{{ s.id }}</span>
                <h3 class="shot-script-title">{{ s.title || '未命名镜头' }}</h3>
                <span v-if="s.frames" class="tag">{{ s.frames }} 帧 · {{ (Number(s.frames) / 24).toFixed(1) }}s</span>
                <span class="grow"></span>
                <button v-if="focusShotId === s.id" class="btn xs" type="button" @click="editing = true">
                  <Icon name="edit" :size="12" />编辑本镜
                </button>
              </div>
              <div v-if="(s.refs || []).length" class="shot-script-refs">参考资产：{{ shotRefsText(s) }}</div>

              <template v-if="shotReadParts(s).hasStructured">
                <p v-if="shotReadParts(s).summary" class="shot-script-summary">{{ shotReadParts(s).summary }}</p>
                <div v-if="(s.dialogue || []).length" class="shot-script-dialogues">
                  <div v-for="(d, di) in s.dialogue" :key="di" class="shot-script-line">
                    <span class="shot-script-speaker">（{{ d.speaker }}）</span>
                    <span>{{ d.text }}</span>
                  </div>
                </div>
                <p v-for="(ln, li) in shotReadParts(s).detailLines" :key="li" class="shot-script-detail" :class="{ beat: ln.time }">
                  <template v-if="ln.time"><span class="shot-script-time">{{ ln.time }}</span><span class="shot-script-beat-text">{{ ln.text }}</span></template>
                  <template v-else>{{ ln.raw }}</template>
                </p>
                <p v-if="shotReadParts(s).sound" class="shot-script-sound"><span class="k">声音</span>{{ shotReadParts(s).sound }}</p>
              </template>
              <template v-else-if="shotReadParts(s).rawParas.length">
                <p v-for="(ln, li) in shotReadParts(s).rawParas" :key="li" class="shot-script-detail" :class="{ beat: ln.time }">
                  <template v-if="ln.time"><span class="shot-script-time">{{ ln.time }}</span><span class="shot-script-beat-text">{{ ln.text }}</span></template>
                  <template v-else>{{ ln.raw }}</template>
                </p>
              </template>
              <p v-else class="muted small">本镜还没有提示词，切到「编辑」写一条。</p>

              <details v-if="s.prompt" class="shot-details shot-script-full">
                <summary>完整六段式提示词</summary>
                <pre class="shot-prompt-pre">{{ s.prompt }}</pre>
              </details>
            </article>
          </div>
        </template>

        <div class="outline-foot storyboard-foot">
          <span class="hint" style="margin:0">下一步：去「资产」页准备主图 → 去「出片」页生成视频</span>
          <span class="grow"></span>
          <span class="small muted">已绑主图 {{ assetBoundCount }} / {{ assetTotal }}</span>
          <button class="btn" :disabled="!shotCount(cur)" @click="router.push('/assets')">
            去「资产」页
            <Icon name="chevron-right" :size="14" />
          </button>
        </div>
      </section>
    </div>
  </div>
</template>
