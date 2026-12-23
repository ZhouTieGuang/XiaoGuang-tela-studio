<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useStoryStore } from '@/stores/story'
import { useWorkbenchStore } from '@/stores/workbench'
import { studio } from '@/api'
import { toast } from '@/toast'
import Icon from '@/components/Icon.vue'

/* 合成页：按全部 / 单场把已选成片拼成成片（胶条时间线 + 成片预览 + 合成四步状态） */
const story = useStoryStore()
const wb = useWorkbenchStore()
const router = useRouter()
const route = useRoute()

const loading = ref(true)
const snap = ref<any>(null)
const snapErr = ref('')
const starting = ref(false)
const viewShot = ref('')
const scope = ref('all')

const shots = computed<any[]>(() => snap.value?.shots || [])
const missing = computed<string[]>(() => snap.value?.missing || [])
const total = computed(() => shots.value.length)
const readyCount = computed(() => total.value - missing.value.length)
const state = computed<any>(() => snap.value?.state || {})
const running = computed(() => state.value.status === 'running')
const hasVideo = computed(() => !!snap.value?.has_video)
const stale = computed(() => !!snap.value?.stale)
const scenes = computed<any[]>(() => snap.value?.scenes || [])
const currentScene = computed(() => scenes.value.find((s: any) => s.id === scope.value) || null)
const isScene = computed(() => scope.value !== 'all')
const scopeName = computed(() => {
  if (!isScene.value) return '全部场次'
  const sc = currentScene.value
  return sc ? `${sc.id} ${sc.title || ''}`.trim() : scope.value
})
const allTotal = computed(() => scenes.value.reduce((a, s) => a + Number(s.total || 0), 0))
const allReady = computed(() => scenes.value.reduce((a, s) => a + Number(s.ready || 0), 0))
const scopeWord = computed(() => (isScene.value ? '本场' : '全部'))

const clips = computed(() => shots.value.map((s: any) => {
  const dur = s.frames ? Math.min(10, Math.max(1, Number(s.frames) / 24)) : 4
  return { ...s, dur, width: Math.round(Math.min(230, Math.max(92, dur * 24))) }
}))
const totalDur = computed(() => clips.value.filter(c => c.ready).reduce((a, c) => a + c.dur, 0))
const previewShot = computed(() => shots.value.find((x: any) => x.shot === viewShot.value) || null)
function composeUrl(tail: string, bust = true) {
  const p = ['scope=' + encodeURIComponent(scope.value)]
  if (bust) p.push('t=' + (snap.value?.mtime || 0))
  return '/__studio/compose/' + tail + '?' + p.join('&')
}
const videoSrc = computed(() => composeUrl('video'))
const posterSrc = computed(() => composeUrl('poster'))

const btnLabel = computed(() => {
  if (running.value) return '合成中…'
  if (starting.value) return '提交中…'
  if (!readyCount.value) return '没有可合成的镜头'
  const r = isScene.value ? ` ${scopeName.value}` : ''
  if (!hasVideo.value) {
    return missing.value.length ? `合成${r || '已有'} ${readyCount.value} 镜（缺 ${missing.value.length} 镜）` : `开始合成${r}`
  }
  return missing.value.length ? `按当前选片重新合成${r}` : `重新合成${r}`
})

const steps = computed(() => {
  const st = state.value.status || 'idle'
  const s1 = !total.value ? { cls: 'todo', desc: '还没有分镜' }
    : (missing.value.length ? { cls: 'warn', desc: `${scopeWord.value}已选 ${readyCount.value}/${total.value} 镜，还有 ${missing.value.length} 镜未选` }
      : { cls: 'done', desc: `${scopeWord.value}全部 ${total.value} 镜已选定成片` })
  const s2 = st === 'running' ? { cls: 'on', desc: state.value.step || '正在拼接…' }
    : st === 'failed' ? { cls: 'err', desc: '失败：' + (state.value.error || '看服务日志') }
      : (st === 'done' && hasVideo.value ? { cls: 'done', desc: `${state.value.count || total.value} 镜 → ${Number(state.value.duration || 0).toFixed(1)} 秒` } : { cls: 'todo', desc: '等待开始' })
  const s3 = hasVideo.value ? { cls: 'done', desc: '取成片首帧做预览封面' } : { cls: 'todo', desc: '取成片首帧做预览封面' }
  const s4 = hasVideo.value && st === 'done' && !stale.value ? { cls: 'done', desc: '与当前选片一致，可下载 / 交付' }
    : stale.value ? { cls: 'warn', desc: '选片已更换，旧成片不再对应当前镜头' } : { cls: 'todo', desc: '选片一致即可交付' }
  return [
    { n: 1, label: '选定成片', ...s1 },
    { n: 2, label: '拼接转码', ...s2 },
    { n: 3, label: '生成封面', ...s3 },
    { n: 4, label: '成片就绪', ...s4 },
  ]
})

let timer = 0
function stopPoll() { if (timer) { clearInterval(timer); timer = 0 } }
function startPoll() {
  stopPoll()
  const pollingScope = scope.value
  timer = window.setInterval(async () => {
    if (document.hidden) return
    try {
      const d = await studio('/compose?scope=' + encodeURIComponent(pollingScope))
      if (scope.value !== pollingScope) { stopPoll(); return }
      snap.value = d
      if (d.state?.status !== 'running') {
        stopPoll()
        wb.refreshArchive()
        if (d.state?.status === 'done') toast((pollingScope === 'all' ? '全部成片' : pollingScope + ' 成片') + '合成完成 · ' + Number(d.state.duration || 0).toFixed(1) + 's', 'ok')
        else toast('合成失败：' + (d.state?.error || '看服务日志'), 'err')
      }
    } catch {}
  }, 1200)
}
onUnmounted(stopPoll)

async function load(targetScope = scope.value) {
  snapErr.value = ''
  loading.value = true
  try {
    await story.flushNow()
    const d = await studio('/compose?scope=' + encodeURIComponent(targetScope))
    snap.value = d
    scope.value = d.scope || targetScope
    if (d.state?.status === 'running') startPoll()
  } catch (e: any) {
    if (targetScope !== 'all') {
      // URL 带来的场次不存在时回退到全部
      scope.value = 'all'
      try {
        const d = await studio('/compose?scope=all')
        snap.value = d
        if (d.state?.status === 'running') startPoll()
      } catch (e2: any) { snapErr.value = e2.message }
    } else {
      snapErr.value = e.message
    }
  } finally { loading.value = false }
}

function selectScope(id: string) {
  if (id === scope.value) return
  if (running.value || starting.value) { toast('正在合成中，等结束再切换场次', 'err'); return }
  stopPoll()
  scope.value = id
  viewShot.value = ''
  snap.value = null
  router.replace({ query: { ...route.query, scope: id === 'all' ? undefined : id } })
  load(id)
}

onMounted(() => {
  const q = String(route.query.scope || 'all').trim()
  scope.value = (!q || q.toLowerCase() === 'all') ? 'all' : q.toUpperCase()
  load(scope.value)
  wb.refreshArchive()
})
watch(() => story.project?.id, () => {
  stopPoll()
  scope.value = 'all'
  snap.value = null
  viewShot.value = ''
  loading.value = true
  load('all')
})

async function startCompose() {
  if (running.value || starting.value) return
  starting.value = true
  try {
    await story.flushNow()
    const partial = missing.value.length > 0
    const d = await studio('/compose', { method: 'POST', json: { allow_partial: partial, scope: scope.value } })
    snap.value = d
    viewShot.value = ''
    startPoll()
    const tag = isScene.value ? ` ${scopeName.value}` : ''
    toast(partial ? `已开始合成${tag}已有的 ${readyCount.value} 镜（缺 ${missing.value.length} 镜）` : `已开始合成${tag}`, 'ok')
  } catch (e: any) {
    toast('无法合成：' + e.message, 'err')
  } finally { starting.value = false }
}

async function clearCompose() {
  try {
    stopPoll()
    snap.value = await studio('/compose?scope=' + encodeURIComponent(scope.value), { method: 'DELETE' })
    viewShot.value = ''
    toast('已清空' + (isScene.value ? ` ${scopeName.value} ` : '全部') + '合成结果', 'ok')
  } catch (e: any) { toast('清空失败：' + e.message, 'err') }
}

function download() {
  const base = story.project?.name || story.project?.title || 'Tela'
  const sceneTag = isScene.value
    ? '_' + [currentScene.value?.id || scope.value, currentScene.value?.title || ''].filter(Boolean).join('_')
    : ''
  const name = base + sceneTag + '_成片.mp4'
  const a = document.createElement('a')
  a.href = composeUrl('video')
  a.download = name
  document.body.appendChild(a)
  a.click()
  window.setTimeout(() => a.remove(), 100)
  toast('已交给浏览器下载：' + name, 'ok')
}

function fmtTime(ts: number) {
  if (!ts) return '—'
  const d = new Date(ts * 1000)
  const p = (n: number) => String(n).padStart(2, '0')
  return `${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`
}
</script>

<template>
  <div class="page">
    <div class="page-head">
      <h1 class="page-title">合成</h1>
      <span class="page-sub">第 4 步 · 可合成全部场次，也可只合成某一场查看效果（统一分辨率 · 24fps · 立体声）；选片变了会提示重新合成</span>
      <span class="grow"></span>
      <button class="btn sm" @click="load"><Icon name="refresh" :size="13" />刷新</button>
    </div>

    <div v-if="snapErr" class="card" style="border-color:var(--err);color:var(--err)">读取合成状态失败：{{ snapErr }}</div>

    <!-- 合成范围：全部 / 单场 -->
    <div class="card cmp-scope-bar">
      <div class="row cmp-scopes">
        <span class="small muted">合成范围</span>
        <button class="btn sm cmp-scope-btn" :class="{ primary: scope === 'all' }" :disabled="running || starting" @click="selectScope('all')">
          全部场次 <span class="cmp-scope-cnt">{{ allReady }}/{{ allTotal }}</span>
        </button>
        <button v-for="sc in scenes" :key="sc.id" class="btn sm cmp-scope-btn" :class="{ primary: scope === sc.id }"
                :disabled="running || starting" @click="selectScope(sc.id)">
          {{ sc.id }} {{ sc.title || '' }} <span class="cmp-scope-cnt">{{ sc.ready }}/{{ sc.total }}</span>
        </button>
      </div>
    </div>

    <!-- 概览 + 操作 -->
    <div class="card cmp-top">
      <div class="row">
        <span class="pill" :class="missing.length ? 'warn' : (total ? 'ok' : '')">{{ scopeName }} · 已选成片 {{ readyCount }} / {{ total }} 镜</span>
        <span class="pill">预计时长 {{ totalDur.toFixed(1) }}s</span>
        <span v-if="state.status === 'done' && hasVideo" class="pill ok">
          已合成 {{ Number(state.duration || 0).toFixed(1) }}s · {{ state.width }}×{{ state.height }}
        </span>
        <span v-if="state.partial" class="pill warn">部分合成 · 缺 {{ (state.skipped || []).length }} 镜</span>
        <span v-if="stale" class="pill warn">选片已更换 · 需重新合成</span>
        <span class="grow"></span>
        <button v-if="hasVideo" class="btn sm" @click="download"><Icon name="download" :size="13" />下载 MP4</button>
        <button v-if="hasVideo || state.status !== 'idle'" class="btn sm ghost" :disabled="running" @click="clearCompose">
          <Icon name="trash" :size="13" />清空
        </button>
        <button class="btn primary" :disabled="running || starting || !readyCount" @click="startCompose">
          <span v-if="running || starting" class="spin"></span><Icon v-else name="film" :size="14" />
          {{ btnLabel }}
        </button>
      </div>
      <div v-if="missing.length" class="hint" style="margin-top:6px">
        还有 {{ missing.length }} 个镜头没有选定成片：{{ missing.join('、') }}<template v-if="missing.length > 12"> …</template>。
        <template v-if="readyCount">可以先「合成已有的 {{ readyCount }} 镜」预览，之后全部选好再重新合成完整成片。</template>
      </div>
    </div>

    <!-- 左：成片预览 / 右：状态 -->
    <div class="cmp-main">
      <div class="card cmp-preview">
        <div class="card-head">
          <span class="card-title">{{ viewShot ? ('镜头 ' + viewShot + (previewShot?.title ? ' · ' + previewShot.title : '')) : (scopeName + ' 合成成片') }}</span>
          <span v-if="viewShot" class="pill info">正在查看单个镜头</span>
          <span class="grow"></span>
          <button v-if="viewShot" class="btn xs" @click="viewShot = ''"><Icon name="film" :size="12" />回到合成成片</button>
        </div>

        <template v-if="viewShot">
          <video v-if="previewShot && previewShot.vid" :key="previewShot.vid" :src="wb.archiveVideoUrl(previewShot.vid)"
                 :poster="wb.archivePosterUrl(previewShot.vid)" controls muted playsinline preload="metadata" class="preview-media"></video>
          <div v-else class="empty">
            这个镜头还没有选定成片。<br />
            <button class="btn sm" style="margin-top:8px" @click="router.push('/shots')"><Icon name="clapper" :size="13" />去分镜页生视频 / 选片</button>
          </div>
        </template>

        <template v-else>
          <div v-if="hasVideo" class="cmp-player">
            <video :key="videoSrc" :src="videoSrc" :poster="posterSrc" controls playsinline preload="metadata" class="preview-media"></video>
            <div v-if="stale" class="cmp-stale">
              <Icon name="alert" :size="14" />
              选片列表在合成后发生了变化，这条成片已不对应当前镜头，请点右上角「{{ btnLabel }}」。
            </div>
          </div>
          <div v-else-if="running" class="cmp-placeholder">
            <div class="cmp-ring">{{ state.progress || 0 }}<small>%</small></div>
            <div class="muted small">{{ state.step || '准备合成…' }}</div>
          </div>
          <div v-else class="empty">
            还没有合成成片。<br />
            {{ readyCount ? '点右上角「开始合成」把已选成片拼成一条完整视频。' : '先到「分镜」页给镜头生成视频并「设为成片」，再回来合成。' }}
          </div>
          <div v-if="running" class="cmp-progress">
            <div class="bar"><i :style="{ width: (state.progress || 0) + '%' }"></i></div>
            <div class="row small muted" style="margin-top:4px">
              <span>{{ state.step || '准备中…' }}</span><span class="grow"></span><span>{{ state.progress || 0 }}%</span>
            </div>
          </div>
        </template>
      </div>

      <div class="cmp-side">
        <div class="card">
          <div class="card-head"><span class="card-title">成片信息</span></div>
          <div class="cmp-kv"><span class="k">状态</span>
            <span class="v">
              <span class="pill" :class="state.status === 'done' ? 'ok' : (state.status === 'failed' ? 'err' : (state.status === 'running' ? 'info' : ''))">
                {{ state.status === 'done' ? '已完成' : state.status === 'failed' ? '失败' : state.status === 'running' ? '合成中' : '未合成' }}
              </span>
              <span v-if="state.partial" class="pill warn">部分</span>
              <span v-if="stale" class="pill warn">已过期</span>
            </span>
          </div>
          <div class="cmp-kv"><span class="k">成片</span><span class="v">{{ hasVideo ? (state.width + '×' + state.height + ' · ' + Number(state.duration || 0).toFixed(1) + 's') : '—' }}</span></div>
          <div class="cmp-kv"><span class="k">镜头数</span><span class="v">{{ state.count || 0 }} / {{ total }}</span></div>
          <div class="cmp-kv"><span class="k">合成时间</span><span class="v">{{ fmtTime(state.finished_at) }}</span></div>
          <div v-if="state.error" class="live-err">{{ state.error }}</div>
        </div>

        <div class="card">
          <div class="card-head"><span class="card-title">合成四步</span></div>
          <div class="cmp-steps-list">
            <div v-for="s in steps" :key="s.n" class="cmp-step" :class="s.cls">
              <span class="n">{{ s.cls === 'done' ? '✓' : s.n }}</span>
              <div class="txt"><b>{{ s.label }}</b><span>{{ s.desc }}</span></div>
            </div>
          </div>
        </div>
      </div>
    </div>

    <!-- 胶条 -->
    <div class="card cmp-film" style="margin-top:12px">
      <div class="card-head">
        <span class="card-title">分镜胶条</span>
        <span class="pill">{{ total }} 镜</span>
        <span class="small muted">宽度按时长比例排布 · 点某一格查看该镜头成片</span>
        <span class="grow"></span>
        <button class="btn sm" @click="router.push('/shots')"><Icon name="clapper" :size="13" />去分镜页</button>
      </div>
      <div v-if="loading && !snap" class="empty">正在读取项目分镜…</div>
      <div v-else-if="!clips.length" class="empty">这个范围还没有分镜。先去「故事」页写大纲 / 剧本，再到「分镜」页生成分镜。</div>
      <div v-else class="cmp-strip-wrap">
        <div class="cmp-strip">
          <div v-for="c in clips" :key="c.shot" class="cmp-clip" :class="{ pending: !c.ready, on: viewShot === c.shot }"
               :style="{ width: c.width + 'px' }" :title="c.shot + ' · ' + (c.title || '') + ' · ' + c.dur.toFixed(1) + 's' + (c.ready ? '' : '（未出片）')"
               @click="viewShot = c.shot">
            <div class="cmp-clip-pic">
              <img v-if="c.ready" :src="wb.archivePosterUrl(c.vid)" alt="" loading="lazy" @error="(e: any) => (e.target.style.display = 'none')" />
              <span v-else class="cmp-clip-pend">待生成</span>
              <span class="cmp-clip-no">{{ c.shot }}</span>
              <span class="cmp-clip-dur">{{ c.dur.toFixed(1) }}s</span>
            </div>
            <div class="cmp-clip-cap">
              <span class="truncate t">{{ c.title || c.scene || '镜头' }}</span>
              <span class="tag" :class="c.ready ? 'ok' : 'warn'">{{ c.ready ? '已选' : '未出片' }}</span>
            </div>
          </div>
        </div>
        <div class="cmp-ruler">
          <span v-for="c in clips" :key="c.shot" :style="{ width: c.width + 'px' }" class="cmp-tick">{{ c.shot.replace(/^SH/, '') }}</span>
        </div>
        <div class="cmp-rhythm" title="镜头节奏（按预计时长占比）">
          <i v-for="c in clips" :key="c.shot" :class="{ miss: !c.ready }" :style="{ flex: c.dur }"></i>
        </div>
      </div>
    </div>
  </div>
</template>