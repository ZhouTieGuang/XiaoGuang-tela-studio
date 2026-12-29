<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import { useStoryStore } from '@/stores/story'
import { useAppStore } from '@/stores/app'
import { startSceneScriptTask } from '@/api'
import { findActiveLlmTask, followLlmTask, type LlmTaskInfo, type FollowOutcome } from '@/llmTask'
import { clock } from '@/util'
import { toast } from '@/toast'
import Icon from '@/components/Icon.vue'
import Modal from '@/components/Modal.vue'
import PageHeader from '@/components/PageHeader.vue'
import StatusBadge from '@/components/StatusBadge.vue'
import ViewModeToggle from '@/components/ViewModeToggle.vue'
import LlmStreamPanel from '@/components/LlmStreamPanel.vue'

const story = useStoryStore()
const app = useAppStore()

const running = ref<'' | 'scene' | 'all'>('')
const thinking = ref(false)
const streamIndex = ref(-1)
const streamText = ref('')
const streamReasoning = ref('')
const note = ref('')
const reconnecting = ref(false)
const delIdx = ref(-1)
const currentIdx = ref(0)
let followCtl: AbortController | null = null
let followSeq = 0
let runToken = 0
let disposed = false

function stopFollow() {
  try { followCtl?.abort() } catch {}
  followCtl = null
}
function resetStream() {
  streamText.value = ''
  streamReasoning.value = ''
  note.value = ''
  thinking.value = true
  reconnecting.value = false
}
function applySnapshot(t: LlmTaskInfo) {
  streamText.value = t.text || ''
  streamReasoning.value = t.reasoning || ''
  note.value = t.note && t.note !== 'reasoning' ? t.note : ''
  thinking.value = t.status === 'running' && !streamText.value
}

async function followScript(tid: string, i: number, opts: { silent?: boolean } = {}): Promise<FollowOutcome> {
  stopFollow()
  const seq = ++followSeq
  const ctl = new AbortController()
  followCtl = ctl
  reconnecting.value = false
  try {
    const out = await followLlmTask(tid, {
      onSnapshot: t => applySnapshot(t),
      onReasoning: d => { reconnecting.value = false; reasoningAppend(d); thinking.value = true },
      onDelta: d => { reconnecting.value = false; thinking.value = false; note.value = ''; streamText.value += d },
      onNote: n => { note.value = n === 'reasoning' ? '' : n },
      onReconnect: n => { reconnecting.value = n > 0 },
    }, { signal: ctl.signal })
    if (seq !== followSeq || out.status === 'aborted') return out
    if (out.status === 'error') {
      toast(`场次 ${scenes.value[i]?.id || i + 1} 剧本生成失败：${out.error || '生成失败'}`, 'err')
      return out
    }
    if (out.status === 'cancelled') {
      toast(`场次 ${scenes.value[i]?.id || i + 1} 剧本生成已取消`, 'ok')
      return out
    }
    const fin = out.result
    if (!fin || typeof fin.script !== 'string') throw new Error('没有返回剧本')
    const idx = typeof fin.index === 'number' && fin.index >= 0 ? fin.index : i
    story.applySceneScript(idx, fin.script, fin.revision, fin.updated_at)
    if (!opts.silent) toast(`场次 ${scenes.value[idx]?.id || idx + 1} 剧本已生成`, 'ok')
    return out
  } catch (e: any) {
    if (seq === followSeq) toast(`场次 ${scenes.value[i]?.id || i + 1} 剧本生成失败：${e?.message || e}`, 'err')
    return { status: 'error', error: String(e?.message || e) }
  } finally {
    if (seq === followSeq) {
      thinking.value = false
      reconnecting.value = false
      followCtl = null
    }
  }
}
function reasoningAppend(d: string) {
  streamReasoning.value += d
}

function clearRunState() {
  running.value = ''
  streamIndex.value = -1
  thinking.value = false
  reconnecting.value = false
  note.value = ''
}

async function restoreActive() {
  const pid = app.activeId
  if (!pid || running.value) return
  let t: LlmTaskInfo | null = null
  try { t = await findActiveLlmTask(pid, 'script') } catch {}
  if (!t || pid !== app.activeId || running.value) return
  let idx = typeof t.index === 'number' ? t.index
    : (typeof t.scene_index === 'number' ? t.scene_index : -1)
  if (idx < 0 || idx >= scenes.value.length) {
    idx = scenes.value.findIndex(sc => String(sc.id || '').toUpperCase() === String(t!.scene_id || '').toUpperCase())
  }
  if (idx < 0) return
  const token = ++runToken
  running.value = 'scene'
  streamIndex.value = idx
  currentIdx.value = idx
  resetStream()
  applySnapshot(t)
  thinking.value = t.status === 'running'
  await followScript(t.id, idx, { silent: true })
  if (token === runToken) clearRunState()
}

onMounted(() => { restoreActive() })
watch(() => app.activeId, (pid) => {
  runToken++
  followSeq++
  stopFollow()
  clearRunState()
  if (pid) nextTick(() => restoreActive())
})
onUnmounted(() => {
  disposed = true
  runToken++
  followSeq++
  stopFollow()
})

const scenes = computed(() => story.project?.scenes || [])
const doneCount = computed(() => scenes.value.filter(s => (s.script || '').trim()).length)
const cur = computed(() => scenes.value[currentIdx.value] || null)
const hasScript = (sc: any) => !!(sc.script || '').trim()
const pendingCount = computed(() => scenes.value.filter(s => !hasScript(s)).length)

/* ---------- 阅读 / 编辑（和故事分场大纲一致的视图切换） ---------- */
const editing = ref(false)
type ScriptBlock =
  | { kind: 'action'; text: string }
  | { kind: 'dialogue'; speaker: string; cue: string; text: string }
/** 阅读模式按行解析：以「角色（动作）：台词」开头的行渲染成台词块，其余为动作/旁白段落 */
const scriptBlocks = computed<ScriptBlock[]>(() => {
  const out: ScriptBlock[] = []
  for (const rawLine of (cur.value?.script || '').split(/\r?\n/)) {
    const line = rawLine.trim()
    if (!line) continue
    const m = line.match(/^([\u4e00-\u9fa5A-Za-z0-9·]{1,4})(（[^）]{1,24}）)?\s*[：:]\s*(.+)$/)
    if (m) out.push({ kind: 'dialogue', speaker: m[1], cue: m[2] || '', text: m[3].trim() })
    else out.push({ kind: 'action', text: line })
  }
  return out
})

watch(() => scenes.value.length, (n) => {
  if (!n) currentIdx.value = 0
  else if (currentIdx.value > n - 1) currentIdx.value = n - 1
})

async function genScene(i: number) {
  if (running.value) return
  if (!scenes.value[i]) return
  await story.flushNow()
  const token = ++runToken
  currentIdx.value = i
  running.value = 'scene'
  streamIndex.value = i
  resetStream()
  const sid = scenes.value[i]?.id || 'S' + String(i + 1).padStart(2, '0')
  try {
    const r: any = await startSceneScriptTask(app.activeId, sid, { index: i })
    const t: LlmTaskInfo | undefined = r?.task
    if (!t || !t.id) throw new Error('后端没有返回任务编号')
    applySnapshot(t)
    await followScript(t.id, i)
  } catch (e: any) {
    if (token === runToken) toast('剧本生成失败：' + (e?.message || e), 'err')
  } finally {
    if (token === runToken) clearRunState()
  }
}

async function genAll() {
  if (running.value) return
  const todo = scenes.value.map((sc, i) => ({ sc, i })).filter(x => !(x.sc.script || '').trim())
  if (!todo.length) { toast('所有场次都已有剧本了', 'ok'); return }
  await story.flushNow()
  const token = ++runToken
  running.value = 'all'
  let ok = 0, fail = 0
  try {
    for (const { i } of todo) {
      if (token !== runToken || disposed) return
      currentIdx.value = i
      streamIndex.value = i
      resetStream()
      const sid = scenes.value[i]?.id || 'S' + String(i + 1).padStart(2, '0')
      try {
        const r: any = await startSceneScriptTask(app.activeId, sid, { index: i })
        const t: LlmTaskInfo | undefined = r?.task
        if (!t || !t.id) throw new Error('后端没有返回任务编号')
        applySnapshot(t)
        const out = await followScript(t.id, i, { silent: true })
        if (token !== runToken || disposed || out.status === 'aborted') return
        if (out.status === 'done') ok++
        else fail++
      } catch (e: any) {
        if (token !== runToken || disposed) return
        fail++
        toast(`场次 ${scenes.value[i]?.id || i + 1} 生成失败：${e?.message || e}`, 'err')
      }
    }
    if (token !== runToken || disposed) return
    toast(`逐场生成完成：成功 ${ok} 场` + (fail ? `，失败 ${fail} 场` : ''), fail ? 'err' : 'ok')
  } finally {
    if (token === runToken) clearRunState()
  }
}

function move(i: number, dir: -1 | 1) {
  story.moveScene(i, dir)
  if (currentIdx.value === i) currentIdx.value = i + dir
  else if (currentIdx.value === i + dir) currentIdx.value = i
}

function askDel(i: number) {
  if (running.value) return
  delIdx.value = i
}

function confirmDel() {
  const i = delIdx.value
  if (i >= 0) {
    story.deleteScene(i)
    if (currentIdx.value > i) currentIdx.value--
    else if (currentIdx.value >= scenes.value.length) currentIdx.value = Math.max(0, scenes.value.length - 1)
    toast('已删除该场（后面的场次已重新编号）', 'ok')
  }
  delIdx.value = -1
}
</script>

<template>
  <div class="page">
    <PageHeader title="剧本" :step="2" sub="按分场大纲逐场生成剧本，生成过程实时显示；剧本支持阅读与编辑两种视图。">
      <template #meta>
        <span class="status-badge" :class="doneCount && doneCount === scenes.length ? 'ok' : ''">{{ doneCount }} / {{ scenes.length }} 场已写</span>
        <span class="save-badge" :class="{ saving: story.saving }">
          {{ story.saving ? '保存中…' : '已保存 ' + clock(story.savedAt) }}
        </span>
      </template>
      <template #actions>
        <button class="btn primary" :disabled="!!running || !pendingCount" @click="genAll">
          <span v-if="running === 'all'" class="spin"></span><Icon v-else name="sparkles" :size="15" />
          {{ running === 'all' ? `逐场生成中（${streamIndex + 1}/${scenes.length}）…` : `补全未生成的场次${pendingCount ? '（' + pendingCount + '）' : ''}` }}
        </button>
      </template>
    </PageHeader>

    <div v-if="!scenes.length" class="card">
      <div class="empty">
        还没有场次。先去「故事」页写主题并「生成分场大纲」（或手动按 <span class="mono">S01｜场名｜梗概</span> 写大纲），这里就会出现场次。
      </div>
    </div>

    <div v-else class="script-layout">
      <aside class="card scene-list" aria-label="场次列表">
        <div class="card-head" style="margin-bottom:8px">
          <span class="card-title" role="heading" aria-level="2">场次</span>
          <span class="muted small">{{ scenes.length }} 场</span>
        </div>
        <button v-for="(sc, i) in scenes" :key="sc.id + '-' + i" class="scene-item"
                :class="{ on: i === currentIdx, streaming: streamIndex === i }" @click="currentIdx = i">
          <span class="scene-no">{{ sc.id }}</span>
          <span class="scene-item-main">
            <b class="truncate">{{ sc.title || '未命名场次' }}</b>
            <span class="small muted">{{ hasScript(sc) ? `${(sc.script || '').length} 字` : '未生成' }}<template v-if="(sc.shots || []).length"> · {{ sc.shots!.length }} 镜</template></span>
          </span>
          <span v-if="streamIndex === i" class="spin"></span>
          <i v-else class="scene-dot" :class="{ ok: hasScript(sc) }" :title="hasScript(sc) ? '已写剧本' : '未生成'"></i>
        </button>
      </aside>

      <section v-if="cur" class="card scene-editor">
        <div class="scene-head">
          <span class="scene-id">{{ cur.id }}</span>
          <h2 v-if="!editing" class="scene-title-read" :title="cur.title || ''">{{ cur.title || '未命名场次' }}</h2>
          <input v-else class="inp scene-title-inp" v-model="cur.title" placeholder="场名"
                 @input="story.scheduleSave({ scenes })" />
          <StatusBadge :tone="hasScript(cur) ? 'ok' : 'muted'" :label="hasScript(cur) ? '已写剧本' : '未生成'" :dot="false" />
          <span class="grow"></span>
          <ViewModeToggle v-model:editing="editing" aria-label="场次剧本视图" />
          <button class="btn sm" :disabled="!!running" @click="genScene(currentIdx)">
            <span v-if="streamIndex === currentIdx" class="spin"></span><Icon v-else name="sparkles" :size="13" />
            {{ streamIndex === currentIdx ? '生成中…' : (hasScript(cur) ? '重新生成本场' : '生成本场剧本') }}
          </button>
          <button class="btn sm ghost icon" :disabled="!!running || currentIdx === 0" title="上移" aria-label="上移本场" @click="move(currentIdx, -1)">
            <Icon name="arrow-up" :size="13" />
          </button>
          <button class="btn sm ghost icon" :disabled="!!running || currentIdx === scenes.length - 1" title="下移" aria-label="下移本场" @click="move(currentIdx, 1)">
            <Icon name="arrow-down" :size="13" />
          </button>
          <button class="btn sm ghost icon" :disabled="!!running" title="删除本场" aria-label="删除本场" style="color:var(--err)" @click="askDel(currentIdx)">
            <Icon name="trash" :size="13" />
          </button>
        </div>

        <div v-if="editing" class="field">
          <label class="lbl">本场梗概（给编剧的参考）</label>
          <textarea class="inp" rows="2" v-model="cur.gist" placeholder="本场梗概"
                    @input="story.scheduleSave({ scenes })"></textarea>
        </div>

        <template v-if="streamIndex === currentIdx">
          <LlmStreamPanel :reasoning="streamReasoning" :text="streamText" :note="note" :thinking="thinking"
                          :reconnecting="reconnecting" :running="true" />
        </template>
        <template v-else-if="editing">
          <label class="lbl">场次剧本</label>
          <textarea class="inp script-area" rows="16" v-model="cur.script"
                    placeholder="还没有剧本。点上方「生成本场剧本」，或直接手写（自动保存）。"
                    @input="story.touchScene(currentIdx)"></textarea>
        </template>
        <template v-else>
          <div v-if="(cur.gist || '').trim()" class="script-gist">
            <span class="script-gist-k">本场梗概</span>
            <p>{{ cur.gist }}</p>
          </div>
          <div v-if="scriptBlocks.length" class="script-read">
            <template v-for="(b, i) in scriptBlocks" :key="i">
              <div v-if="b.kind === 'dialogue'" class="script-line">
                <span class="script-speaker">{{ b.speaker }}<span v-if="b.cue" class="script-cue">{{ b.cue }}</span></span>
                <p class="script-say">{{ b.text }}</p>
              </div>
              <p v-else class="script-para">{{ b.text }}</p>
            </template>
          </div>
          <div v-else class="empty">本场还没有剧本。点右上角「生成本场剧本」，或切到「编辑」直接手写。</div>
        </template>
        <div class="row small muted" style="margin-top:6px">
          <span>{{ (cur.script || '').length }} 字</span>
          <span v-if="(cur.shots || []).length">· 已有 {{ cur.shots!.length }} 个分镜</span>
          <span class="grow"></span>
          <span>逐场按「大纲 + 上一场结尾」衔接生成</span>
        </div>
      </section>
    </div>

    <Modal v-if="delIdx >= 0" title="删除场次" sm @close="delIdx = -1">
      <p style="margin:0">确定删除 <b>{{ scenes[delIdx]?.id }} {{ scenes[delIdx]?.title }}</b>？该场剧本和分镜会一起删掉，后面的场次重新编号。</p>
      <template #foot>
        <button class="btn" @click="delIdx = -1">取消</button>
        <button class="btn danger" @click="confirmDel">确认删除</button>
      </template>
    </Modal>
  </div>
</template>