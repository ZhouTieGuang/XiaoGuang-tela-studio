<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { getStory } from '@/api'
import { useAppStore } from '@/stores/app'
import { useStoryStore } from '@/stores/story'
import { useWorkbenchStore } from '@/stores/workbench'
import Modal from './Modal.vue'
import Icon from './Icon.vue'

const props = defineProps<{ shot: string; exclude?: string[]; busy?: boolean }>()
const emit = defineEmits<{ (e: 'close'): void; (e: 'pick', vid: string): void }>()
const app = useAppStore()
const story = useStoryStore()
const wb = useWorkbenchStore()
const otherStories = ref<Record<string, any>>({})
const q = ref('')
const refreshing = ref(false)

async function refresh() {
  if (refreshing.value) return
  refreshing.value = true
  try { await wb.refreshArchive() } finally { refreshing.value = false }
}

function pick(vid: string) {
  if (props.busy) return
  emit('pick', vid)
}

onMounted(async () => {
  refresh()
  // 旧归档没有 owner 时，用提示词匹配所有项目的分镜来识别来源（各项目 story 只读、失败不影响弹窗）
  for (const p of app.projects || []) {
    if (!p?.id || p.id === app.activeId) continue
    try {
      const d: any = await getStory(p.id)
      if (d?.project) otherStories.value = { ...otherStories.value, [p.id]: d.project }
    } catch {}
  }
})

const projectNames = computed(() => {
  const m: Record<string, string> = {}
  for (const p of app.projects || []) m[p.id] = p.name || p.title || p.id
  if (app.activeId && !m[app.activeId] && app.activeProject) m[app.activeId] = app.activeProject.name || app.activeProject.title || app.activeId
  return m
})

const activeShotIds = computed(() => {
  const s = new Set<string>()
  const scenes = (story.project as any)?.scenes || []
  for (const sc of scenes) for (const sh of (sc.shots || [])) if (sh?.id) s.add(String(sh.id).toUpperCase())
  return s
})

const jobOwner = computed(() => {
  const m: Record<string, any> = {}
  for (const j of wb.jobs || []) {
    const o = (j as any)?.owner
    if (o && o.type === 'shot' && o.shot) m[j.id] = { ...o, createdAt: (j as any).createdAt }
  }
  return m
})

/* ---------- 旧归档无 owner 时，用提示词与当前项目分镜匹配来识别来源 ---------- */
const textNorm = (t: any) => String(t || '').toLowerCase().replace(/[\s，。、；：:,.!?！？“”"'（）()\[\]<>《》【】\-—→]+/g, '')
function bigrams(s: string): { map: Map<string, number>; total: number } {
  const map = new Map<string, number>()
  let total = 0
  const n = s.length
  if (n < 2) {
    if (n === 1) { map.set(s, 1); total = 1 }
    return { map, total }
  }
  for (let i = 0; i < n - 1; i++) {
    const g = s.slice(i, i + 2)
    map.set(g, (map.get(g) || 0) + 1)
    total++
  }
  return { map, total }
}
function dice(a: { map: Map<string, number>; total: number }, b: { map: Map<string, number>; total: number }): number {
  if (!a.total || !b.total) return 0
  let inter = 0
  const [small, big] = a.map.size <= b.map.size ? [a.map, b.map] : [b.map, a.map]
  for (const [g, ca] of small) {
    const cb = big.get(g)
    if (cb) inter += Math.min(ca, cb)
  }
  return (2 * inter) / (a.total + b.total)
}
const summaryOfText = (t: string) => (t.match(/summary:\s*(?:\n\s*\[reference generation\])?\s*([^\n]+)/) || [])[1] || ''
const bodyOfText = (t: string) => (t.match(/detailed_description:\s*([\s\S]*?)(?:\noverall_soundscape:|$)/) || [])[1] || t
function promptScore(a: { full: ReturnType<typeof bigrams>; body: ReturnType<typeof bigrams>; sum: ReturnType<typeof bigrams> },
                     b: { full: ReturnType<typeof bigrams>; body: ReturnType<typeof bigrams>; sum: ReturnType<typeof bigrams> }): number {
  const sf = dice(a.full, b.full)
  const sb = dice(a.body, b.body)
  const ss = dice(a.sum, b.sum)
  return (sb > 0.4 || sf > 0.6) ? Math.max(sf, sb * 0.95, ss * 0.8) : Math.max(sf, ss * 0.8) * 0.6
}

const shotIndex = computed(() => {
  const out: Array<{ pid: string; shot: string; full: ReturnType<typeof bigrams>; body: ReturnType<typeof bigrams>; sum: ReturnType<typeof bigrams> }> = []
  const seen = new Set<string>()
  const addProject = (pid: string, proj: any) => {
    if (!pid || !proj || seen.has(pid)) return
    seen.add(pid)
    for (const sc of (proj.scenes || [])) {
      for (const sh of (sc.shots || [])) {
        const sid = String(sh?.id || '').trim().toUpperCase()
        const p = String(sh?.prompt || '').trim()
        if (!sid || !p) continue
        out.push({ pid, shot: sid, full: bigrams(textNorm(p)), body: bigrams(textNorm(bodyOfText(p))), sum: bigrams(textNorm(summaryOfText(p))) })
      }
    }
  }
  addProject(app.activeId, story.project)
  for (const p of app.projects || []) if (p?.id) addProject(p.id, otherStories.value[p.id])
  return out
})

function promptGramsOf(promptText: string) {
  return { full: bigrams(textNorm(promptText)), body: bigrams(textNorm(bodyOfText(promptText))), sum: bigrams(textNorm(summaryOfText(promptText))) }
}

function scoreByProject(grams: ReturnType<typeof promptGramsOf>, index: typeof shotIndex.value) {
  const byPid = new Map<string, number>()
  for (const s of index) {
    const score = promptScore(grams, s)
    if (score > (byPid.get(s.pid) || 0)) byPid.set(s.pid, score)
  }
  return Array.from(byPid.entries()).sort((a, b) => b[1] - a[1])
}

function inferOwner(promptText: string, index: typeof shotIndex.value): { pid: string; shot: string; score: number } | null {
  if (!promptText || !index.length) return null
  const grams = promptGramsOf(promptText)
  let best = { pid: '', shot: '', score: 0 }
  let second = 0
  for (const s of index) {
    const score = promptScore(grams, s)
    if (score > best.score) { second = best.score; best = { pid: s.pid, shot: s.shot, score } }
    else if (score > second) second = score
  }
  if (!best.shot || best.score < 0.65 || best.score - second < 0.03) return null
  return best
}

function inferProject(promptText: string, index: typeof shotIndex.value): string {
  if (!promptText || !index.length) return ''
  const ranked = scoreByProject(promptGramsOf(promptText), index)
  if (!ranked.length || ranked[0][1] < 0.30) return ''
  if (ranked.length > 1 && ranked[0][1] - ranked[1][1] < 0.05) return ''
  return ranked[0][0]
}

const orderedArchive = computed(() => {
  const targetShot = String(props.shot || '').trim().toUpperCase()
  const activeId = app.activeId
  const curProject = app.activeProject
  const curCreated = Number((curProject as any)?.created_at || 0)
  const index = shotIndex.value

  const head: any[] = []
  const rest: any[] = []
  for (const x of wb.archiveList || []) {
    const metaOwner = (x?.meta && x.meta.owner) || {}
    const fromJob = jobOwner.value[x?.id] || {}
    const o: any = (metaOwner.shot || metaOwner.project) ? { ...fromJob, ...metaOwner } : { ...fromJob }
    let shot = o && o.type === 'shot' ? String(o.shot || '').trim().toUpperCase() : ''
    let pid = o && o.project ? String(o.project) : ''
    if (shot && !pid) {
      // 旧任务 owner 没记 project：若当前项目确有该镜且任务创建晚于项目创建时间，则归到当前项目
      const created = Number(x?.meta?.created_at || fromJob.createdAt || 0)
      if (curProject && activeShotIds.value.has(shot) && (!created || created >= curCreated)) pid = curProject.id
    }
    const promptText = String(x?.meta?.prompt_zh || x?.meta?.prompt || '').trim()
    if (!shot) {
      // 从分镜生成但旧归档没记 owner 的视频：按提示词匹配项目分镜（阈值 0.65 且明显领先第二名，避免误判自由生成）
      const inf = inferOwner(promptText, index)
      if (inf) { shot = inf.shot; pid = inf.pid }
    } else if (!pid) {
      const inf = inferOwner(promptText, index)
      if (inf && inf.shot === shot) pid = inf.pid
      else pid = inferProject(promptText, index)
    }
    const pname = pid ? (projectNames.value[pid] || '') : ''
    const label = shot ? (pname ? `${pname}-${shot}` : shot) : '自由生成'
    const sameShot = !!shot && shot === targetShot && !!pid && pid === activeId
    const item = { ...x, _ownerLabel: label, _sameShot: sameShot }
    if (sameShot) head.push(item)
    else rest.push(item)
  }
  // 由本镜生成的排最前，其余保持原有排序（归档时间倒序）
  return [...head, ...rest]
})

const filteredArchive = computed(() => {
  const kw = q.value.trim().toLowerCase()
  if (!kw) return orderedArchive.value
  const terms = kw.split(/\s+/).filter(Boolean)
  return orderedArchive.value.filter((x: any) => {
    const hay = [x._ownerLabel, x.id, x.meta?.prompt_zh || '', x.meta?.prompt || ''].join('\n').toLowerCase()
    return terms.every(t => hay.includes(t))
  })
})
</script>

<template>
  <Modal :title="'选片 · 设为 ' + props.shot + ' 成片'" wide @close="emit('close')">
    <template #head>
      <button class="btn sm" :disabled="refreshing" @click="refresh">
        <span v-if="refreshing" class="spin"></span><Icon v-else name="refresh" :size="13" />{{ refreshing ? '刷新中…' : '刷新' }}
      </button>
    </template>
    <div v-if="!wb.archiveList.length" class="empty">
      归档里还没有视频。先去「片场」页生成视频，完成后会自动归档到这里。
    </div>
    <template v-else>
      <div class="picker-toolbar">
        <div class="picker-search-wrap">
          <Icon name="search" :size="14" />
          <input v-model="q" class="inp picker-search" placeholder="搜索 项目-镜号 / 提示词 / 成片 ID" aria-label="搜索归档视频" autofocus />
          <button v-if="q" class="picker-search-clear" title="清空搜索" aria-label="清空搜索" @click="q = ''"><Icon name="x" :size="12" /></button>
        </div>
        <span class="picker-count">显示 {{ filteredArchive.length }} / {{ orderedArchive.length }} 条</span>
      </div>
      <div v-if="!filteredArchive.length" class="empty picker-empty">
        没有找到包含“{{ q.trim() }}”的视频
        <button class="btn sm" @click="q = ''">清空搜索</button>
      </div>
      <div v-else class="archive-grid" :class="{ 'is-busy': props.busy }" :aria-busy="props.busy ? 'true' : 'false'">
        <div v-for="x in filteredArchive" :key="x.id" class="arc-item" :class="{ 'from-this-shot': x._sameShot }" @click="pick(x.id)">
          <div class="pic" :class="{ 'no-poster': !x.poster }">
            <span class="arc-play">▶</span>
            <img v-if="x.poster" :src="wb.archivePosterUrl(x.id, { w: 360, t: x.mtime || 0 })" loading="lazy" decoding="async" alt=""
                 @error="(e: any) => { e.target.style.visibility = 'hidden'; e.target.parentElement.classList.add('no-poster') }" />
          </div>
          <div class="cap">
            <span class="t" :title="x._ownerLabel">{{ x._ownerLabel }}</span>
          </div>
        </div>
      </div>
      <div v-if="props.busy" class="hint" style="margin-top:10px;display:flex;align-items:center;gap:6px"><span class="spin"></span>正在设为成片…</div>
    </template>
  </Modal>
</template>