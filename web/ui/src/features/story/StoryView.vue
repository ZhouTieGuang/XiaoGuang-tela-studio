<script setup lang="ts">
import { computed, nextTick, onUnmounted, ref } from 'vue'
import { useStoryStore } from '@/stores/story'
import { useAppStore } from '@/stores/app'
import { streamOutline } from '@/api'
import { clock } from '@/util'
import { toast } from '@/toast'
import Icon from '@/components/Icon.vue'
import PageHeader from '@/components/PageHeader.vue'
import HelpTip from '@/components/HelpTip.vue'

const story = useStoryStore()
const app = useAppStore()

const running = ref<'' | 'outline'>('')
const raw = ref('')
const thinking = ref(false)

const scenes = computed(() => story.project?.scenes || [])

/* ---------- 分场大纲：阅读 / 编辑 ---------- */
type OutlineBlock = {
  kind: 'title' | 'scene' | 'text'
  text?: string
  code?: string
  title?: string
  body?: string
}
const outlineEditing = ref(false)
const outlineEl = ref<HTMLTextAreaElement | null>(null)
const outlineEditH = ref(320)
let outlineRaf = 0
const outlineBlocks = computed<OutlineBlock[]>(() => {
  const out: OutlineBlock[] = []
  for (const raw of (outlineModel.value || '').split(/\r?\n/)) {
    const line = raw.trim()
    if (!line) continue
    if (/^《.+》$/.test(line)) { out.push({ kind: 'title', text: line }); continue }
    const m = line.match(/^(S\d{1,2})\s*[｜|]\s*(.+?)\s*[｜|]\s*(.+)$/)
    if (m) out.push({ kind: 'scene', code: m[1].toUpperCase(), title: m[2].trim(), body: m[3].trim() })
    else out.push({ kind: 'text', text: line })
  }
  return out
})
function resizeOutlineArea() {
  const el = outlineEl.value
  if (!el) return
  el.style.height = 'auto'
  outlineEditH.value = Math.min(900, Math.max(280, el.scrollHeight + 2))
}
function scheduleOutlineArea() {
  cancelAnimationFrame(outlineRaf)
  outlineRaf = requestAnimationFrame(resizeOutlineArea)
}
function setOutlineEdit(v: boolean) {
  outlineEditing.value = v
  if (v) nextTick(() => resizeOutlineArea())
}
onUnmounted(() => cancelAnimationFrame(outlineRaf))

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
  { id: '3:4', label: '3:4 竖屏' },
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
    const fin = await streamOutline(app.activeId, { theme, style: styleId.value }, {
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
  outlineEditing.value = false
  toast(`已重新解析：${n} 场（同编号场次已写好的剧本 / 分镜会保留）`, 'ok')
}
</script>

<template>
  <div class="page">
    <PageHeader title="故事" :step="1" sub="先写主题生成分场大纲，再逐场写剧本；大纲支持阅读与编辑两种视图。">
      <template #meta>
        <span class="save-badge" :class="{ saving: story.saving }">
          {{ story.saving ? '保存中…' : '已保存 ' + clock(story.savedAt) }}
        </span>
      </template>
    </PageHeader>

    <details class="project-settings">
      <summary>
        <span class="card-title"><Icon name="palette" :size="15" /> 项目设置</span>
        <span class="tag acc">{{ curStyle?.family_label || '画面风格' }}</span>
        <span class="tag">{{ ASPECT_OPTIONS.find(a => a.id === aspectId)?.label || aspectId }}</span>
        <span class="grow"></span>
        <span class="muted small">画面风格与画幅</span>
        <Icon class="chev" name="chevron-down" :size="14" />
      </summary>
      <div class="ps-body">
        <div class="field" style="margin:0">
          <div class="lbl param-label">画面风格 <HelpTip text="切换后对后续生成的分镜、资产提示词生效；资产生图时会自动把风格锚句加在提示词前面。已生成内容不会自动重写。" /></div>
          <select class="inp" v-model="styleId">
            <optgroup v-for="g in styleGroups" :key="g.key" :label="g.label">
              <option v-for="s in g.items" :key="s.id" :value="s.id">{{ s.label }}（{{ s.id }}）</option>
            </optgroup>
          </select>
        </div>
        <div class="field" style="margin:0">
          <div class="lbl param-label">画幅比例 <HelpTip text="影响分镜构图、空镜生图与视频输出尺寸。" /></div>
          <select class="inp" v-model="aspectId">
            <option v-for="a in ASPECT_OPTIONS" :key="a.id" :value="a.id">{{ a.label }}</option>
          </select>
        </div>
        <div class="ps-anchor">
          <div class="lbl">风格锚句</div>
          <div class="hint" style="margin:0">{{ curStyle ? curStyle.anchor : '风格库加载中…' }}</div>
        </div>
      </div>
    </details>

    <div class="story-layout">
      <aside class="story-aside">
        <div class="card">
          <div class="card-head"><span class="card-title">主题 / 原著要求</span></div>
          <textarea class="inp story-theme" rows="5" v-model="themeModel"
                    placeholder="例如：赤壁之战，约 10 场，突出周瑜诸葛亮火攻、曹操连环船、借东风与华容道。"></textarea>
          <div class="row" style="margin-top:10px">
            <button class="btn primary" :disabled="!!running" @click="genOutline">
              <span v-if="running === 'outline'" class="spin"></span><Icon v-else name="sparkles" :size="15" />
              {{ running === 'outline' ? '正在生成大纲…' : '生成分场大纲' }}
            </button>
          </div>
          <div class="hint" style="margin:8px 0 0">输出《片名》+ S01｜场名｜梗概，自动分场并保存</div>
        </div>
      </aside>

      <section class="card outline-card story-reading">
        <div class="card-head">
          <span class="card-title">分场大纲</span>
          <span class="pill">{{ scenes.length }} 场</span>
          <span class="grow"></span>
          <div class="story-mode" role="group" aria-label="分场大纲视图">
            <button type="button" :class="{ on: !outlineEditing }" :aria-pressed="!outlineEditing"
                    @click="setOutlineEdit(false)">阅读</button>
            <button type="button" :class="{ on: outlineEditing }" :aria-pressed="outlineEditing"
                    @click="setOutlineEdit(true)">编辑</button>
          </div>
          <button v-if="outlineEditing" class="btn sm primary" :disabled="!!running || !outlineModel.trim()" @click="applyOutline">
            应用修改并重新解析
          </button>
        </div>

        <div v-if="!outlineEditing" class="outline-read">
          <template v-if="outlineBlocks.length">
            <template v-for="(b, i) in outlineBlocks" :key="i">
              <h2 v-if="b.kind === 'title'" class="outline-title">{{ b.text }}</h2>
              <div v-else-if="b.kind === 'scene'" class="outline-scene">
                <div class="outline-scene-head">
                  <span class="outline-code">{{ b.code }}</span>
                  <span class="outline-scene-title">{{ b.title }}</span>
                </div>
                <p class="outline-gist">{{ b.body }}</p>
              </div>
              <p v-else class="outline-para">{{ b.text }}</p>
            </template>
          </template>
          <div v-else class="empty">
            还没有分场大纲。写好主题后点「生成分场大纲」，或切到「编辑」直接粘贴大纲。
          </div>
        </div>
        <div v-else class="outline-edit">
          <textarea ref="outlineEl" class="inp outline-area" v-model="outlineModel"
                    :style="{ height: outlineEditH + 'px' }" @input="scheduleOutlineArea"
                    placeholder="生成大纲后显示在这里；可直接修改场次，再点「应用修改并重新解析」"></textarea>
          <div class="hint" style="margin:6px 0 0">每行格式：S01｜场名｜梗概；第一行可用《片名》作为标题。</div>
        </div>

        <div v-if="running === 'outline'" style="margin-top:10px">
          <div class="lbl">{{ thinking && !raw ? 'LLM 思考中…' : 'LLM 实时输出' }}</div>
          <pre class="rawbox">{{ raw || '…' }}</pre>
        </div>

        <div class="outline-foot">
          <span class="hint" style="margin:0">下一步：逐场生成剧本 → 生成分镜并提取资产 → 资产绑图 / 生图 → 回分镜出成片</span>
          <span class="grow"></span>
          <button class="btn" :disabled="!!running || !scenes.length" @click="$router.push('/script')">
            去「剧本」页
            <Icon name="chevron-right" :size="14" />
          </button>
        </div>
      </section>
    </div>
  </div>
</template>