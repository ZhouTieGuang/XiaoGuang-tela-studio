<script setup lang="ts">
import { computed, ref } from 'vue'
import { useStoryStore } from '@/stores/story'
import { ssePost } from '@/api'
import { clock } from '@/util'
import { toast } from '@/toast'
import Icon from '@/components/Icon.vue'
import Modal from '@/components/Modal.vue'

const story = useStoryStore()

const running = ref<'' | 'scene' | 'all'>('')
const thinking = ref(false)
const streamIndex = ref(-1)
const streamText = ref('')
const delIdx = ref(-1)

const scenes = computed(() => story.project?.scenes || [])
const doneCount = computed(() => scenes.value.filter(s => (s.script || '').trim()).length)

async function genScene(i: number) {
  if (running.value) return
  await story.flushNow()
  running.value = 'scene'
  streamIndex.value = i
  streamText.value = ''
  thinking.value = false
  try {
    const fin = await ssePost('/__studio/scene/stream', { index: i }, {
      delta: d => { thinking.value = false; streamText.value += d },
      note: n => { if (n === 'reasoning') thinking.value = true },
    })
    if (!fin || typeof fin.script !== 'string') throw new Error('没有返回剧本')
    story.applySceneScript(i, fin.script)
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
    streamIndex.value = i
    streamText.value = ''
    thinking.value = false
    try {
      const fin = await ssePost('/__studio/scene/stream', { index: i }, {
        delta: d => { thinking.value = false; streamText.value += d },
        note: n => { if (n === 'reasoning') thinking.value = true },
      })
      if (!fin || typeof fin.script !== 'string') throw new Error('没有返回剧本')
      story.applySceneScript(i, fin.script)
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

function confirmDel() {
  if (delIdx.value >= 0) {
    story.deleteScene(delIdx.value)
    toast('已删除该场（后面的场次已重新编号）', 'ok')
  }
  delIdx.value = -1
}
</script>

<template>
  <div class="page">
    <div class="page-head">
      <h1 class="page-title">剧本</h1>
      <span class="page-sub">第 2 步 · 按分场大纲逐场生成场次剧本（自动保存；分镜按这里的剧本生成）</span>
      <span class="grow"></span>
      <span class="save-badge" :class="{ saving: story.saving }">
        {{ story.saving ? '保存中…' : '自动保存 ' + clock(story.savedAt) }}
      </span>
    </div>

    <div class="card">
      <div class="card-head">
        <span class="card-title">场次剧本</span>
        <span class="pill" :class="doneCount && doneCount === scenes.length ? 'ok' : ''">{{ doneCount }} / {{ scenes.length }} 场已写</span>
        <span class="hint" style="margin:0">逐场按「大纲 + 上一场结尾」衔接生成；生成过程实时显示</span>
        <span class="grow"></span>
        <button class="btn sm" :disabled="!!running || !scenes.length" @click="genAll">
          <span v-if="running === 'all'" class="spin"></span><Icon v-else name="sparkles" :size="14" />
          {{ running === 'all' ? `逐场生成中（${streamIndex + 1}/${scenes.length}）…` : '补全未生成的场次' }}
        </button>
      </div>

      <div v-if="!scenes.length" class="empty">
        还没有场次。先去「故事」页写主题并「生成分场大纲」（或手动按 <span class="mono">S01｜场名｜梗概</span> 写大纲），这里就会出现场次。
      </div>

      <div v-for="(sc, i) in scenes" :key="sc.id + '-' + i" class="scene-card" :class="{ streaming: streamIndex === i }">
        <div class="scene-head">
          <span class="scene-id">{{ sc.id }}</span>
          <input class="inp scene-title-inp" v-model="sc.title" placeholder="场名"
                 @input="story.scheduleSave({ scenes })" />
          <span class="pill" :class="(sc.script || '').trim() ? 'ok' : ''">{{ (sc.script || '').trim() ? '已写剧本' : '未生成' }}</span>
          <span class="grow"></span>
          <button class="btn sm primary" :disabled="!!running" @click="genScene(i)">
            <span v-if="streamIndex === i" class="spin"></span><Icon v-else name="sparkles" :size="13" />
            {{ streamIndex === i ? '生成中…' : ((sc.script || '').trim() ? '重新生成本场' : '生成本场剧本') }}
          </button>
          <button class="btn sm ghost icon" :disabled="!!running || i === 0" title="上移" @click="story.moveScene(i, -1)">
            <Icon name="arrow-up" :size="13" />
          </button>
          <button class="btn sm ghost icon" :disabled="!!running || i === scenes.length - 1" title="下移" @click="story.moveScene(i, 1)">
            <Icon name="arrow-down" :size="13" />
          </button>
          <button class="btn sm ghost icon" :disabled="!!running" title="删除本场" style="color:var(--err)" @click="delIdx = i">
            <Icon name="trash" :size="13" />
          </button>
        </div>

        <textarea class="inp" rows="2" v-model="sc.gist" placeholder="本场梗概（给编剧的参考）"
                  style="margin-bottom:8px;color:var(--text-2);font-size:12px"
                  @input="story.scheduleSave({ scenes })"></textarea>

        <template v-if="streamIndex === i">
          <div class="rawbox" style="min-height:160px;max-height:340px">{{ streamText }}<span v-if="thinking && !streamText" class="muted">思考中…</span></div>
        </template>
        <template v-else>
          <textarea class="inp" rows="10" v-model="sc.script"
                    placeholder="还没有剧本。点右上角「生成本场剧本」，或直接手写（自动保存）。"
                    @input="story.touchScene(i)"></textarea>
        </template>
        <div class="row small muted" style="margin-top:4px">
          <span>{{ (sc.script || '').length }} 字</span>
          <span v-if="(sc.shots || []).length">· 已有 {{ sc.shots!.length }} 个分镜</span>
        </div>
      </div>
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