<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useStoryStore } from '@/stores/story'
import { useAppStore } from '@/stores/app'
import { streamSceneScript } from '@/api'
import { clock } from '@/util'
import { toast } from '@/toast'
import Icon from '@/components/Icon.vue'
import Modal from '@/components/Modal.vue'
import PageHeader from '@/components/PageHeader.vue'
import StatusBadge from '@/components/StatusBadge.vue'

const story = useStoryStore()
const app = useAppStore()

const running = ref<'' | 'scene' | 'all'>('')
const thinking = ref(false)
const streamIndex = ref(-1)
const streamText = ref('')
const delIdx = ref(-1)
const currentIdx = ref(0)

const scenes = computed(() => story.project?.scenes || [])
const doneCount = computed(() => scenes.value.filter(s => (s.script || '').trim()).length)
const cur = computed(() => scenes.value[currentIdx.value] || null)
const hasScript = (sc: any) => !!(sc.script || '').trim()
const pendingCount = computed(() => scenes.value.filter(s => !hasScript(s)).length)

watch(() => scenes.value.length, (n) => {
  if (!n) currentIdx.value = 0
  else if (currentIdx.value > n - 1) currentIdx.value = n - 1
})

async function genScene(i: number) {
  if (running.value) return
  if (!scenes.value[i]) return
  await story.flushNow()
  currentIdx.value = i
  running.value = 'scene'
  streamIndex.value = i
  streamText.value = ''
  thinking.value = false
  try {
    const fin = await streamSceneScript(app.activeId, scenes.value[i]?.id || 'S' + String(i + 1).padStart(2, '0'), { index: i }, {
      delta: d => { thinking.value = false; streamText.value += d },
      note: n => { if (n === 'reasoning') thinking.value = true },
    })
    if (!fin || typeof fin.script !== 'string') throw new Error('没有返回剧本')
    story.applySceneScript(i, fin.script, fin.revision, fin.updated_at)
    toast(`场次 ${scenes.value[i]?.id || i + 1} 剧本已生成`, 'ok')
  } catch (e: any) {
    toast('剧本生成失败：' + e.message, 'err')
  } finally {
    running.value = ''
    streamIndex.value = -1
    thinking.value = false
  }
}

async function genAll() {
  if (running.value) return
  const todo = scenes.value.map((sc, i) => ({ sc, i })).filter(x => !(x.sc.script || '').trim())
  if (!todo.length) { toast('所有场次都已有剧本了', 'ok'); return }
  await story.flushNow()
  running.value = 'all'
  let ok = 0, fail = 0
  for (const { i } of todo) {
    currentIdx.value = i
    streamIndex.value = i
    streamText.value = ''
    thinking.value = false
    try {
      const fin = await streamSceneScript(app.activeId, scenes.value[i]?.id || 'S' + String(i + 1).padStart(2, '0'), { index: i }, {
        delta: d => { thinking.value = false; streamText.value += d },
        note: n => { if (n === 'reasoning') thinking.value = true },
      })
      if (!fin || typeof fin.script !== 'string') throw new Error('没有返回剧本')
      story.applySceneScript(i, fin.script, fin.revision, fin.updated_at)
      ok++
    } catch (e: any) {
      fail++
      toast(`场次 ${scenes.value[i]?.id || i + 1} 生成失败：${e.message}`, 'err')
    }
  }
  running.value = ''
  streamIndex.value = -1
  thinking.value = false
  toast(`逐场生成完成：成功 ${ok} 场` + (fail ? `，失败 ${fail} 场` : ''), fail ? 'err' : 'ok')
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
    <PageHeader title="剧本" :step="2" sub="按分场大纲逐场生成剧本，生成过程实时显示。">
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
          <span class="card-title">场次</span>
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
          <input class="inp scene-title-inp" v-model="cur.title" placeholder="场名"
                 @input="story.scheduleSave({ scenes })" />
          <StatusBadge :tone="hasScript(cur) ? 'ok' : 'muted'" :label="hasScript(cur) ? '已写剧本' : '未生成'" :dot="false" />
          <span class="grow"></span>
          <button class="btn sm" :disabled="!!running" @click="genScene(currentIdx)">
            <span v-if="streamIndex === currentIdx" class="spin"></span><Icon v-else name="sparkles" :size="13" />
            {{ streamIndex === currentIdx ? '生成中…' : (hasScript(cur) ? '重新生成本场' : '生成本场剧本') }}
          </button>
          <button class="btn sm ghost icon" :disabled="!!running || currentIdx === 0" title="上移" @click="move(currentIdx, -1)">
            <Icon name="arrow-up" :size="13" />
          </button>
          <button class="btn sm ghost icon" :disabled="!!running || currentIdx === scenes.length - 1" title="下移" @click="move(currentIdx, 1)">
            <Icon name="arrow-down" :size="13" />
          </button>
          <button class="btn sm ghost icon" :disabled="!!running" title="删除本场" style="color:var(--err)" @click="askDel(currentIdx)">
            <Icon name="trash" :size="13" />
          </button>
        </div>

        <div class="field">
          <label class="lbl">本场梗概（给编剧的参考）</label>
          <textarea class="inp" rows="2" v-model="cur.gist" placeholder="本场梗概"
                    @input="story.scheduleSave({ scenes })"></textarea>
        </div>

        <template v-if="streamIndex === currentIdx">
          <div class="lbl">{{ thinking && !streamText ? 'LLM 思考中…' : 'LLM 实时输出' }}</div>
          <div class="rawbox script-stream">{{ streamText }}<span v-if="thinking && !streamText" class="muted">思考中…</span></div>
        </template>
        <template v-else>
          <label class="lbl">场次剧本</label>
          <textarea class="inp script-area" rows="16" v-model="cur.script"
                    placeholder="还没有剧本。点上方「生成本场剧本」，或直接手写（自动保存）。"
                    @input="story.touchScene(currentIdx)"></textarea>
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