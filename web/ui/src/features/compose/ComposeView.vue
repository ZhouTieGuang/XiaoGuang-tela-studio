<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useStoryStore } from '@/stores/story'
import { useWorkbenchStore } from '@/stores/workbench'
import { eventBus } from '@/stores/events'
import { getCompose, startCompose as apiStartCompose, clearCompose as apiClearCompose, composeVideoUrl, composePosterUrl, composeSrtUrl } from '@/api'
import { toast } from '@/toast'
import Icon from '@/components/Icon.vue'
import PageHeader from '@/components/PageHeader.vue'
import StatusBadge from '@/components/StatusBadge.vue'
import VideoCoverPlayer from '@/components/VideoCoverPlayer.vue'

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
const subtitleOn = ref(true)

const shots = computed<any[]>(() => snap.value?.shots || [])
const missing = computed<string[]>(() => snap.value?.missing || [])
const total = computed(() => shots.value.length)
const readyCount = computed(() => total.value - missing.value.length)
const state = computed<any>(() => snap.value?.state || {})
const running = computed(() => state.value.status === 'running')
const hasVideo = computed(() => !!snap.value?.has_video)
const hasSrt = computed(() => !!snap.value?.has_srt)
const stale = computed(() => !!snap.value?.stale)
const subMeta = computed<any>(() => state.value?.subtitles || {})
const subCount = computed(() => Number(subMeta.value.count || 0))
const subChanged = computed(() => hasVideo.value && state.value.status === 'done' && !stale.value
  && typeof subMeta.value.enabled === 'boolean' && subMeta.value.enabled !== subtitleOn.value)
const subSummary = computed(() => {
  const m = subMeta.value
  if (!m || m.enabled === false) return '未启用'
  if (m.legacy && state.value.status === 'done' && !subCount.value) return '当前成片未含字幕'
  if (state.value.status === 'running' && !m.count) return '生成中…'
  const parts = [`${subCount.value} 条`]
  if (Number(m.asr_shots || 0) > 0) parts.push(`语音对齐 ${m.asr_shots} 镜`)
  if (Number(m.fallback_lines || 0) > 0) parts.push(`提示词兜底 ${m.fallback_lines} 句`)
  if (Number(m.cached_shots || 0) > 0) parts.push(`缓存命中 ${m.cached_shots} 镜`)
  return parts.join(' · ')
})
const subWarn = computed(() => {
  const arr = subMeta.value?.warnings
  return Array.isArray(arr) && arr.length ? String(arr[0]) : ''
})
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
const statusLabel = computed(() => state.value.status === 'done' ? '已完成' : state.value.status === 'failed' ? '失败' : state.value.status === 'running' ? '合成中' : '未合成')
const statusTone = computed<'ok' | 'err' | 'info' | 'muted'>(() => state.value.status === 'done' ? 'ok' : state.value.status === 'failed' ? 'err' : state.value.status === 'running' ? 'info' : 'muted')

const clips = computed(() => shots.value.map((s: any) => {
  const dur = s.frames ? Math.min(10, Math.max(1, Number(s.frames) / 24)) : 4
  return { ...s, dur, width: Math.round(Math.min(230, Math.max(92, dur * 24))) }
}))
const totalDur = computed(() => clips.value.filter(c => c.ready).reduce((a, c) => a + c.dur, 0))
const previewShot = computed(() => shots.value.find((x: any) => x.shot === viewShot.value) || null)
function composeUrl(tail: string, bust = true) {
  const pid = story.project?.id || ''
  if (!pid) return ''
  if (tail === 'video') return composeVideoUrl(pid, scope.value) + (bust ? '&t=' + (snap.value?.mtime || 0) : '')
  return composePosterUrl(pid, scope.value, bust ? (snap.value?.mtime || 0) : 0)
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
      : { cls: 'done', desc: isScene.value ? `本场全部 ${total.value} 镜已选定成片` : `全部 ${total.value} 镜已选定成片` })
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

/* 合成进度由 SSE compose.updated 驱动（无定时轮询）；终态时重新拉一次完整快照刷新成片/封面地址 */
let unsubCompose: (() => void) | null = null
let finishingCompose = false
async function onComposeEvent(p: any) {
  const pid = story.project?.id || ''
  if (!pid || !snap.value || !p || p.project_id !== pid || p.scope !== scope.value) return
  const prevStatus = state.value.status
  snap.value = {
    ...snap.value,
    state: {
      ...state.value,
      ...(p.status !== undefined ? { status: p.status } : {}),
      ...(p.progress !== undefined ? { progress: p.progress } : {}),
      ...(p.step !== undefined ? { step: p.step } : {}),
      ...(p.error !== undefined ? { error: p.error } : {}),
      ...(p.duration !== undefined ? { duration: p.duration } : {}),
      ...(p.count !== undefined ? { count: p.count } : {}),
    },
  }
  if (p.status !== 'running' && p.status !== 'idle') {
    if (prevStatus === 'running' && !finishingCompose) {
      finishingCompose = true
      try {
        const d: any = await getCompose(pid, scope.value)
        if (scope.value !== (d.scope || scope.value)) return
        snap.value = d
        wb.refreshArchive()
        if (d.state?.status === 'done') toast((scope.value === 'all' ? '全部成片' : scope.value + ' 成片') + ' 合成完成 · ' + Number(d.state.duration || 0).toFixed(1) + 's', 'ok')
        else toast('合成失败：' + (d.state?.error || '看服务日志'), 'err')
      } catch {} finally { finishingCompose = false }
    }
  }
}
onMounted(() => {
  const q = String(route.query.scope || 'all').trim()
  scope.value = (!q || q.toLowerCase() === 'all') ? 'all' : q.toUpperCase()
  load(scope.value)
  wb.refreshArchive()
  unsubCompose = eventBus.on('compose.updated', onComposeEvent)
})
onUnmounted(() => { if (unsubCompose) { unsubCompose(); unsubCompose = null } })

async function load(targetScope = scope.value) {
  snapErr.value = ''
  loading.value = true
  try {
    await story.flushNow()
    const pid = story.project?.id || ''
    if (!pid) throw new Error('还没有激活的项目')
    const d: any = await getCompose(pid, targetScope)
    snap.value = d
    scope.value = d.scope || targetScope
    if (d.state?.subtitles && typeof d.state.subtitles.enabled === 'boolean') {
      subtitleOn.value = !!d.state.subtitles.enabled
    } else {
      subtitleOn.value = true
    }
  } catch (e: any) {
    if (targetScope !== 'all') {
      // URL 带来的场次不存在时回退到全部
      scope.value = 'all'
      try {
        const pid = story.project?.id || ''
        const d: any = await getCompose(pid, 'all')
        snap.value = d
      } catch (e2: any) { snapErr.value = e2.message }
    } else {
      snapErr.value = e.message
    }
  } finally { loading.value = false }
}

function selectScope(id: string) {
  if (id === scope.value) return
  if (running.value || starting.value) { toast('正在合成中，等结束再切换场次', 'err'); return }
  scope.value = id
  viewShot.value = ''
  snap.value = null
  router.replace({ query: { ...route.query, scope: id === 'all' ? undefined : id } })
  load(id)
}
function onScopeChange(e: Event) {
  const v = (e.target as HTMLSelectElement).value
  selectScope(v)
}
function goShot(sid: string) {
  router.push({ path: '/produce', query: { shot: sid } })
}

watch(() => story.project?.id, () => {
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
    const pid = story.project?.id || ''
    if (!pid) throw new Error('还没有激活的项目')
    const partial = missing.value.length > 0
    const d: any = await apiStartCompose(pid, scope.value, { allow_partial: partial, subtitles: subtitleOn.value })
    snap.value = d
    viewShot.value = ''
    const tag = isScene.value ? ` ${scopeName.value}` : ''
    toast(partial ? `已开始合成${tag}已有的 ${readyCount.value} 镜（缺 ${missing.value.length} 镜）` : `已开始合成${tag}`, 'ok')
  } catch (e: any) {
    toast('无法合成：' + e.message, 'err')
  } finally { starting.value = false }
}

const clearing = ref(false)
async function clearCompose() {
  if (clearing.value || running.value) return
  clearing.value = true
  try {
    const pid = story.project?.id || ''
    if (!pid) throw new Error('还没有激活的项目')
    snap.value = await apiClearCompose(pid, scope.value)
    viewShot.value = ''
    toast('已清空' + (isScene.value ? ` ${scopeName.value} ` : '全部') + '合成结果', 'ok')
  } catch (e: any) { toast('清空失败：' + e.message, 'err') }
  finally { clearing.value = false }
}

function composeDownloadBase() {
  const base = story.project?.name || story.project?.title || 'Tela'
  const sceneTag = isScene.value
    ? '_' + [currentScene.value?.id || scope.value, currentScene.value?.title || ''].filter(Boolean).join('_')
    : ''
  return base + sceneTag
}

function download() {
  const name = composeDownloadBase() + '_成片.mp4'
  const a = document.createElement('a')
  a.href = composeUrl('video')
  a.download = name
  document.body.appendChild(a)
  a.click()
  window.setTimeout(() => a.remove(), 100)
  toast('已交给浏览器下载：' + name, 'ok')
}

async function downloadSrt() {
  const pid = story.project?.id || ''
  if (!pid) { toast('还没有激活的项目', 'err'); return }
  const name = composeDownloadBase() + '_字幕.srt'
  try {
    const res = await fetch(composeSrtUrl(pid, scope.value, snap.value?.mtime || 0))
    if (!res.ok) throw new Error('HTTP ' + res.status)
    const blob = await res.blob()
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = name
    document.body.appendChild(a)
    a.click()
    window.setTimeout(() => { a.remove(); URL.revokeObjectURL(url) }, 500)
    toast('已交给浏览器下载：' + name, 'ok')
  } catch (e: any) {
    toast('下载字幕失败：' + (e?.message || e), 'err')
  }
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
    <PageHeader title="合成" :step="6" :total="6" sub="把已选成片拼成一条视频；可合成全部场次，也可只合成某一场。选片变化会提示重新合成。">
      <template #meta>
        <StatusBadge :tone="statusTone" :label="statusLabel" />
        <StatusBadge v-if="stale" tone="warn" label="选片已更换" />
      </template>
      <template #actions>
        <button class="btn sm" :disabled="loading" @click="load()">
          <span v-if="loading" class="spin"></span><Icon v-else name="refresh" :size="13" />{{ loading ? '刷新中…' : '刷新' }}
        </button>
      </template>
    </PageHeader>

    <div v-if="snapErr" class="card" style="border-color:var(--err);color:var(--err)">读取合成状态失败：{{ snapErr }}</div>

    <!-- 范围 + 概览 + 操作 -->
    <div class="card cmp-toolbar">
      <div class="row">
        <label class="small muted" for="cmp-scope">合成范围</label>
        <select id="cmp-scope" class="inp cmp-scope-select" :value="scope" :disabled="running || starting" @change="onScopeChange">
          <option value="all">全部场次（{{ allReady }}/{{ allTotal }} 镜）</option>
          <option v-for="sc in scenes" :key="sc.id" :value="sc.id">
            {{ sc.id }} {{ sc.title || '' }}（{{ sc.ready }}/{{ sc.total }} 镜）
          </option>
        </select>
        <label class="cmp-sub-toggle" title="按分镜台词生成中文字幕并烧录进成片；首次会逐镜识别语音，之后命中缓存">
          <input type="checkbox" v-model="subtitleOn" :disabled="running || starting" />
          <span>合成时加字幕</span>
        </label>
        <span class="pill" :class="missing.length ? 'warn' : (total ? 'ok' : '')">{{ scopeName }} · 已选成片 {{ readyCount }} / {{ total }} 镜</span>
        <span class="pill">预计时长 {{ totalDur.toFixed(1) }}s</span>
        <span v-if="state.status === 'done' && hasVideo" class="pill ok">
          已合成 {{ Number(state.duration || 0).toFixed(1) }}s · {{ state.width }}×{{ state.height }}
        </span>
        <span v-if="state.partial" class="pill warn">部分合成 · 缺 {{ (state.skipped || []).length }} 镜</span>
        <span v-if="stale" class="pill warn">选片已更换 · 需重新合成</span>
        <span v-if="subChanged" class="pill warn">字幕设置已更改 · 需重新合成</span>
        <span class="grow"></span>
        <button v-if="hasVideo" class="btn sm" @click="download"><Icon name="download" :size="13" />下载 MP4</button>
        <button v-if="hasSrt" class="btn sm" @click="downloadSrt"><Icon name="download" :size="13" />下载 SRT</button>
        <button v-if="hasVideo || state.status !== 'idle'" class="btn sm ghost" :disabled="running || clearing" @click="clearCompose">
          <span v-if="clearing" class="spin"></span><Icon v-else name="trash" :size="13" />{{ clearing ? '清空中…' : '清空' }}
        </button>
        <button class="btn primary" :disabled="running || starting || clearing || !readyCount" @click="startCompose">
          <span v-if="running || starting" class="spin"></span><Icon v-else name="film" :size="14" />
          {{ btnLabel }}
        </button>
      </div>
      <div v-if="missing.length" class="cmp-missing">
        <span class="small muted">还有 {{ missing.length }} 个镜头没有选定成片，点击可去出片页定位：</span>
        <button v-for="sid in missing" :key="sid" class="btn xs cmp-missing-chip" :title="`去出片页定位 ${sid}`" @click="goShot(sid)">
          {{ sid }}
        </button>
        <span v-if="readyCount" class="hint" style="margin:0 0 0 4px">可先合成已有的 {{ readyCount }} 镜预览，全部选好后再重新合成。</span>
      </div>
    </div>

    <!-- 横向四步进度 -->
    <div class="card cmp-stepper" aria-label="合成进度">
      <div v-for="(s, i) in steps" :key="s.n" class="cmp-step-h" :class="s.cls">
        <span class="cmp-step-num">{{ s.cls === 'done' ? '✓' : s.n }}</span>
        <div class="cmp-step-txt">
          <b>{{ s.label }}</b>
          <span>{{ s.desc }}</span>
        </div>
        <Icon v-if="i < steps.length - 1" class="cmp-step-arrow" name="chevron-right" :size="14" />
      </div>
    </div>

    <!-- 左：成片预览 / 右：成片信息 -->
    <div class="cmp-main">
      <div class="card cmp-preview">
        <div class="card-head">
          <span class="card-title" role="heading" aria-level="2">{{ viewShot ? ('镜头 ' + viewShot + (previewShot?.title ? ' · ' + previewShot.title : '')) : (scopeName + ' 合成成片') }}</span>
          <span v-if="viewShot" class="pill info">正在查看单个镜头</span>
          <span class="grow"></span>
          <button v-if="viewShot" class="btn xs" @click="viewShot = ''"><Icon name="film" :size="12" />回到合成成片</button>
        </div>

        <template v-if="viewShot">
          <VideoCoverPlayer v-if="previewShot && previewShot.vid" :key="previewShot.vid" :src="wb.archiveVideoUrl(previewShot.vid)"
                            :poster="wb.archivePosterUrl(previewShot.vid, { w: 640, t: wb.archive[previewShot.vid]?.mtime || 0 })"
                            player-class="preview-media" label="播放该镜头成片" />
          <div v-else class="empty">
            这个镜头还没有选定成片。<br />
            <button class="btn sm" style="margin-top:8px" @click="goShot(viewShot)"><Icon name="video" :size="13" />去出片页定位 {{ viewShot }}</button>
          </div>
        </template>

        <template v-else>
          <div v-if="hasVideo" class="cmp-player">
            <VideoCoverPlayer :key="videoSrc" :src="videoSrc" :poster="posterSrc" player-class="preview-media" label="播放合成成片" />
            <div v-if="stale" class="cmp-stale">
              <Icon name="alert" :size="14" />
              选片列表在合成后发生了变化，这条成片已不对应当前镜头，请点上方「{{ btnLabel }}」重新合成。
            </div>
          </div>
          <div v-else-if="running" class="cmp-placeholder">
            <div class="cmp-ring">{{ state.progress || 0 }}<small>%</small></div>
            <div class="muted small">{{ state.step || '准备合成…' }}</div>
          </div>
          <div v-else class="empty">
            还没有合成成片。<br />
            {{ readyCount ? '点上方「开始合成」把已选成片拼成一条完整视频。' : '先到「出片」页给镜头生成视频并「设为成片」，再回来合成。' }}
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
          <div class="card-head"><span class="card-title" role="heading" aria-level="2">成片信息</span></div>
          <div class="cmp-kv"><span class="k">状态</span>
            <span class="v">
              <StatusBadge :tone="statusTone" :label="statusLabel" />
              <span v-if="state.partial" class="pill warn">部分</span>
              <span v-if="stale" class="pill warn">已过期</span>
            </span>
          </div>
          <div class="cmp-kv"><span class="k">成片</span><span class="v">{{ hasVideo ? (state.width + '×' + state.height + ' · ' + Number(state.duration || 0).toFixed(1) + 's') : '—' }}</span></div>
          <div class="cmp-kv"><span class="k">镜头数</span><span class="v">{{ state.count || 0 }} / {{ total }}</span></div>
          <div class="cmp-kv"><span class="k">字幕</span>
            <span class="v">
              <span>{{ subSummary }}</span>
              <span v-if="state.status === 'done' && subMeta.enabled" class="pill" :class="subCount ? 'ok' : 'warn'">{{ subCount ? '已烧录' : '无字幕' }}</span>
            </span>
          </div>
          <div v-if="subWarn" class="cmp-sub-warn"><Icon name="alert" :size="13" />{{ subWarn }}</div>
          <div class="cmp-kv"><span class="k">合成时间</span><span class="v">{{ fmtTime(state.finished_at) }}</span></div>
          <div v-if="state.error" class="live-err" style="margin-top:8px">{{ state.error }}</div>
        </div>
      </div>
    </div>

    <!-- 胶条 -->
    <div class="card cmp-film">
      <div class="card-head">
        <span class="card-title" role="heading" aria-level="2">分镜胶条</span>
        <span class="pill">{{ total }} 镜</span>
        <span class="small muted">宽度按时长比例排布 · 点某一格查看该镜头成片</span>
        <span class="grow"></span>
        <button class="btn sm" @click="router.push('/produce')"><Icon name="video" :size="13" />去出片页</button>
      </div>
      <div v-if="loading && !snap" class="empty">正在读取项目分镜…</div>
      <div v-else-if="!clips.length" class="empty">这个范围还没有分镜。先去「故事」页写大纲 / 剧本，再到「分镜」页生成分镜、去「出片」页生成视频。</div>
      <div v-else class="cmp-strip-wrap">
        <div class="cmp-strip">
          <div v-for="c in clips" :key="c.shot" class="cmp-clip" :class="{ pending: !c.ready, on: viewShot === c.shot }"
               :style="{ width: c.width + 'px' }" :title="c.shot + ' · ' + (c.title || '') + ' · ' + c.dur.toFixed(1) + 's' + (c.ready ? '' : '（未出片）')"
               @click="viewShot = c.shot">
            <div class="cmp-clip-pic">
              <img v-if="c.ready" :src="wb.archivePosterUrl(c.vid, { w: 160, t: wb.archive[c.vid]?.mtime || 0 })" alt="" loading="lazy" decoding="async" @error="(e: any) => (e.target.style.display = 'none')" />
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