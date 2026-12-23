<script setup lang="ts">
import { computed, ref } from 'vue'
import { useStoryStore } from '@/stores/story'
import { useAppStore } from '@/stores/app'
import { ssePost } from '@/api'
import { clock } from '@/util'
import { toast } from '@/toast'
import Icon from '@/components/Icon.vue'

const story = useStoryStore()
const app = useAppStore()

const running = ref<'' | 'outline'>('')
const raw = ref('')
const thinking = ref(false)

const scenes = computed(() => story.project?.scenes || [])

const themeModel = computed({
  get: () => story.project?.theme || '',
  set: (v: string) => story.setTheme(v),
})
const outlineModel = computed({
  get: () => story.project?.outline || '',
  set: (v: string) => story.setOutline(v),
})

/* ---------- 画面风格 ---------- */
const styleId = computed({
  get: () => story.project?.style || app.stylesDefault || 'real',
  set: (v: string) => { story.setStyle(v); app.refreshProjects() },
})
const curStyle = computed(() => app.styleOf(styleId.value))
const aspectId = computed({
  get: () => story.project?.aspect || '9:16',
  set: (v: string) => { story.setAspect(v); app.refreshProjects() },
})
const ASPECT_OPTIONS = [
  { id: '9:16', label: '9:16 竖屏' },
  { id: '16:9', label: '16:9 横屏' },
  { id: '4:3', label: '4:3 横屏' },
  { id: '1:1', label: '1:1 方形' },
]
const styleGroups = computed(() => {
  const map = app.styleGroups || {}
  const order = ['live_action', 'cg3d', 'chinese_ink', 'illustration', 'animation', 'stop_motion']
  const keys = [...order.filter(k => app.styles.some(s => s.group === k)), ...Array.from(new Set(app.styles.map(s => s.group))).filter(k => !order.includes(k))]
  return keys.map(k => ({ key: k, label: map[k] || k, items: app.styles.filter(s => s.group === k) }))
})

async function genOutline() {
  if (running.value) return
  const theme = (story.project?.theme || '').trim()
  if (!theme) { toast('先写主题 / 原著要求', 'err'); return }
  await story.flushNow()
  running.value = 'outline'
  raw.value = ''
  thinking.value = false
  try {
    const fin = await ssePost('/__studio/outline/stream', { theme, style: styleId.value }, {
      delta: d => { thinking.value = false; raw.value += d },
      note: n => { if (n === 'reasoning') thinking.value = true },
    })
    if (!fin || fin.error) throw new Error((fin && fin.error) || '没有返回结果')
    story.applyOutlineResult(fin)
    app.refreshProjects()
    toast(`大纲已生成：${(fin.scenes || []).length} 场` + (fin.mock ? '（Mock 模式）' : ''), 'ok')
  } catch (e: any) {
    toast('大纲生成失败：' + e.message, 'err')
  } finally {
    running.value = ''
    thinking.value = false
  }
}

function applyOutline() {
  if (!outlineModel.value.trim()) { toast('大纲是空的', 'err'); return }
  const n = story.applyOutlineText(outlineModel.value)
  if (!n) { toast('没有解析出场次：每行需要 S01｜场名｜梗概 格式', 'err'); return }
  toast(`已重新解析：${n} 场（同编号场次已写好的剧本 / 分镜会保留）`, 'ok')
}
</script>

<template>
  <div class="page">
    <div class="page-head">
      <h1 class="page-title">故事</h1>
      <span class="page-sub">第 1 步 · 主题 → 分场大纲（自动保存；逐场剧本在下一步「剧本」页）</span>
      <span class="grow"></span>
      <span class="save-badge" :class="{ saving: story.saving }">
        {{ story.saving ? '保存中…' : '自动保存 ' + clock(story.savedAt) }}
      </span>
    </div>

    <div class="card" style="margin-bottom:12px">
      <div class="card-head">
        <span class="card-title"><Icon name="palette" :size="15" /> 画面风格</span>
        <span class="pill">{{ curStyle?.family_label || '' }}</span>
        <span class="grow"></span>
        <select class="inp" style="width:240px" v-model="styleId">
          <optgroup v-for="g in styleGroups" :key="g.key" :label="g.label">
            <option v-for="s in g.items" :key="s.id" :value="s.id">{{ s.label }}（{{ s.id }}）</option>
          </optgroup>
        </select>
        <select class="inp" style="width:130px" v-model="aspectId" title="项目画幅比例（影响分镜构图、空镜生图与视频输出尺寸）">
          <option v-for="a in ASPECT_OPTIONS" :key="a.id" :value="a.id">{{ a.label }}</option>
        </select>
      </div>
      <div class="hint" style="margin:0">
        {{ curStyle ? `风格锚句：${curStyle.anchor}` : '风格库加载中…' }}
      </div>
      <div class="hint" style="margin:6px 0 0">
        切换后对后续生成的分镜、资产提示词生效；资产生图时会自动把风格锚句加在提示词前面（分镜/资产里的 image_prompt 不用写画风词）。已生成的内容不会自动重写。
      </div>
    </div>

    <div class="story-two">
      <div class="card">
        <div class="card-head"><span class="card-title">① 主题 / 原著要求</span></div>
        <textarea class="inp" rows="8" v-model="themeModel"
                  placeholder="例如：赤壁之战，约 10 场，突出周瑜诸葛亮火攻、曹操连环船、借东风与华容道。"></textarea>
        <div class="row" style="margin-top:10px">
          <button class="btn primary" :disabled="!!running" @click="genOutline">
            <span v-if="running === 'outline'" class="spin"></span><Icon v-else name="sparkles" :size="15" />
            {{ running === 'outline' ? '正在生成大纲…' : '生成分场大纲' }}
          </button>
          <span class="hint" style="margin:0">输出《片名》+ S01｜场名｜梗概，自动分场并保存</span>
        </div>
      </div>

      <div class="card">
        <div class="card-head">
          <span class="card-title">② 分场大纲</span>
          <span class="pill">{{ scenes.length }} 场</span>
          <span class="grow"></span>
          <button class="btn sm" :disabled="!!running || !outlineModel.trim()" @click="applyOutline">应用修改并重新解析</button>
        </div>
        <textarea class="inp" rows="8" v-model="outlineModel"
                  placeholder="生成大纲后显示在这里；可直接修改场次，再点「应用修改并重新解析」"></textarea>
        <div v-if="running === 'outline'" style="margin-top:8px">
          <div class="lbl">{{ thinking && !raw ? 'LLM 思考中…' : 'LLM 实时输出' }}</div>
          <pre class="rawbox">{{ raw || '…' }}</pre>
        </div>
        <div class="row" style="margin-top:10px">
          <button class="btn primary" :disabled="!!running || !scenes.length" @click="$router.push('/script')">
            去「剧本」页生成场次剧本
            <Icon name="chevron-right" :size="14" />
          </button>
          <span class="hint" style="margin:0">分镜按剧本生成，剧本写好了再进「资产」「分镜」</span>
        </div>
      </div>
    </div>
  </div>
</template>