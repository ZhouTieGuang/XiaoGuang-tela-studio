<script setup lang="ts">
import { computed, ref } from 'vue'
import { useRouter } from 'vue-router'
import { useWorkbenchStore } from '@/stores/workbench'
import { promptBrief } from '@/util'
import { toast } from '@/toast'
import Icon from './Icon.vue'
import Drawer from './Drawer.vue'
import StatusBadge from './StatusBadge.vue'

type EntryState = 'active' | 'failed' | 'done' | 'cancelled'
interface TaskEntry {
  key: string
  kind: 'batch' | 'video' | 'image'
  state: EntryState
  title: string
  detail: string
  progress: number | null
  time: number
  raw: any
  owner?: { type?: string; shot?: string; code?: string }
}

const wb = useWorkbenchStore()
const router = useRouter()
const open = ref(false)
const filter = ref<'all' | 'active' | 'failed'>('all')
const refreshing = ref(false)
const cancelling = ref(false)
const openingKey = ref('')

const BATCH_LABEL: Record<string, string> = { asset_image: '一键生图', shot_video: '一键生成视频' }

function stageOf(j: any) {
  if (j.status === 'queued') return '排队中'
  if (j.status === 'failed') return '失败'
  if (j.status === 'cancelled') return '已取消'
  if (j.status === 'completed' || j.status === 'done') return '完成'
  const p = j.progress || 0
  if (p <= 2) return '准备任务'
  if (p < 18) return '编码参考 / 文本'
  if (p < 92) return '扩散采样'
  if (p < 100) return '解码 / 编码'
  return '收尾'
}

const entries = computed<TaskEntry[]>(() => {
  const out: TaskEntry[] = []
  const b: any = wb.batch
  if (b) {
    const total = b.total || 0
    const base = b.processedCount ?? ((b.doneCount || 0) + (b.failedCount || 0))
    const cur = (b.items || []).find((x: any) => x.status === 'running')
    const pct = total ? Math.min(100, Math.round(((base + (cur ? Math.min(99, cur.progress || 0) / 100 : 0)) / total) * 100)) : 0
    const state: EntryState = b.status === 'running' ? 'active' : b.status === 'failed' ? 'failed' : b.status === 'cancelled' ? 'cancelled' : 'done'
    out.push({
      key: 'batch', kind: 'batch', state, raw: b,
      title: BATCH_LABEL[b.kind] || '批量任务',
      detail: b.status === 'running'
        ? `${base}/${total} 已完成${cur?.name ? ' · 当前 ' + cur.name : ''}${cur?.scene ? ' · ' + cur.scene : ''}`
        : `${b.doneCount || 0} 成功${b.failedCount ? '，' + b.failedCount + ' 失败' : ''}${b.error ? ' · ' + b.error : ''}`,
      progress: b.status === 'running' ? pct : null,
      time: b.startedAt || b.updatedAt || 0,
    })
  }
  for (const j of wb.jobs as any[]) {
    const active = wb.activeStatus(j.status)
    const state: EntryState = active ? 'active' : j.status === 'failed' ? 'failed' : j.status === 'cancelled' ? 'cancelled' : 'done'
    const owner = j.owner || {}
    out.push({
      key: 'v:' + j.id, kind: 'video', state, raw: j, owner,
      title: owner.type === 'shot' && owner.shot ? `镜头 ${owner.shot} · 视频` : `视频任务 ${String(j.id || '').slice(-6)}`,
      detail: j.status === 'failed' ? (j.error || '生成失败') : active ? `${stageOf(j)} · ${Math.round(j.progress || 0)}%` : promptBrief(j.prompt),
      progress: active ? (j.progress || 0) : null,
      time: Number(j.finishedAt || j.updatedAt || j.createdAt || 0),
    })
  }
  for (const j of wb.imageJobs as any[]) {
    const active = j.status === 'running'
    const state: EntryState = active ? 'active' : j.status === 'failed' ? 'failed' : 'done'
    const owner = j.owner || {}
    out.push({
      key: 'i:' + j.id, kind: 'image', state, raw: j, owner,
      title: owner.type === 'asset' && owner.code ? `资产 ${owner.code} · 生图` : '片场 · 生图',
      detail: j.status === 'failed' ? (j.error || '生图失败') : active ? (j.stage || '生成中') : promptBrief(j.prompt_zh || j.prompt),
      progress: active ? (j.progress || 0) : null,
      time: Number(j.updatedAt || j.createdAt || 0),
    })
  }
  const active = out.filter(x => x.state === 'active').sort((a, b) => b.time - a.time)
  const rest = out.filter(x => x.state !== 'active').sort((a, b) => b.time - a.time).slice(0, 16)
  return [...active, ...rest]
})

const activeCount = computed(() => entries.value.filter(x => x.state === 'active').length)
const failedCount = computed(() => entries.value.filter(x => x.state === 'failed').length)
const topActive = computed(() => entries.value.find(x => x.state === 'active') || null)
const shown = computed(() => {
  if (filter.value === 'active') return entries.value.filter(x => x.state === 'active')
  if (filter.value === 'failed') return entries.value.filter(x => x.state === 'failed')
  return entries.value
})

function timeOf(ts: number) {
  if (!ts) return '--:--'
  const d = new Date(ts * 1000)
  const p = (n: number) => String(n).padStart(2, '0')
  return `${p(d.getHours())}:${p(d.getMinutes())}`
}
function badgeOf(e: TaskEntry) {
  if (e.state === 'active') return { tone: 'info' as const, label: e.progress != null ? `${Math.round(e.progress)}%` : '进行中' }
  if (e.state === 'failed') return { tone: 'err' as const, label: '失败' }
  if (e.state === 'cancelled') return { tone: 'muted' as const, label: '已取消' }
  return { tone: 'ok' as const, label: '完成' }
}
function canOpen(e: TaskEntry) {
  if (e.state !== 'done') return false
  if (e.kind === 'video') return true
  if (e.kind === 'image') return !!(e.raw.result && e.raw.result.iid)
  return false
}

async function openEntry(e: TaskEntry) {
  if (openingKey.value) return
  if (e.kind === 'video') { wb.openPreview(e.raw); return }
  if (e.kind === 'image') {
    const iid = e.raw.result && e.raw.result.iid
    if (!iid) return
    openingKey.value = e.key
    try {
      let it = wb.images.find((x: any) => x.id === iid)
      if (!it) { await wb.loadImages(); it = wb.images.find((x: any) => x.id === iid) }
      if (it) wb.previewImage = it
      else toast('图片已不在图片库中', 'err')
    } catch (err: any) {
      toast('打开图片失败：' + err.message, 'err')
    } finally { openingKey.value = '' }
  }
}

function goHandle(e: TaskEntry) {
  open.value = false
  if (e.kind === 'video' && e.owner?.type === 'shot' && e.owner.shot) {
    router.push({ path: '/produce', query: { shot: e.owner.shot } })
    return
  }
  if (e.kind === 'image' && e.owner?.type === 'asset' && e.owner.code) {
    router.push({ path: '/assets', query: { asset: e.owner.code } })
    return
  }
  if (e.kind === 'batch') {
    router.push(e.raw.kind === 'shot_video' ? '/produce' : '/assets')
    return
  }
  router.push('/gen')
}

async function cancelBatch() {
  if (cancelling.value) return
  cancelling.value = true
  try {
    await wb.cancelBatch()
    toast('已请求取消：当前这一项结束后停止排队', 'ok')
  } catch (e: any) { toast('取消失败：' + e.message, 'err') }
  finally { cancelling.value = false }
}
async function refreshAll() {
  if (refreshing.value) return
  refreshing.value = true
  try {
    await Promise.allSettled([wb.loadServerJobs(), wb.loadImageJobs(), wb.loadBatch()])
  } finally { refreshing.value = false }
}
</script>

<template>
  <div class="task-center">
    <button class="task-btn" :class="{ busy: activeCount > 0 }" :aria-label="activeCount ? `任务中心，${activeCount} 个任务进行中` : '任务中心'" :title="activeCount ? `有 ${activeCount} 个任务进行中，点击查看任务中心` : '任务中心'" @click="open = true">
      <span v-if="activeCount" class="spin"></span><Icon v-else name="clock" :size="15" />
      <span class="task-txt">{{ activeCount ? `任务 ${activeCount}` : '任务' }}</span>
      <span v-if="failedCount && !activeCount" class="task-fail" :title="`${failedCount} 个任务失败`">{{ failedCount }}</span>
    </button>

    <button v-if="activeCount && !open" class="task-mini" @click="open = true">
      <span class="spin"></span>
      <span class="truncate">{{ topActive?.title }} · {{ topActive?.detail }}</span>
      <span class="grow"></span>
      <span class="task-mini-cta">查看任务</span>
    </button>

    <Drawer v-if="open" title="任务中心" :width="460" @close="open = false">
      <template #head>
        <button class="btn sm ghost" :disabled="refreshing" @click="refreshAll">
          <Icon name="refresh" :size="13" :class="{ spin: refreshing }" />刷新
        </button>
      </template>
      <div class="task-tabs">
        <button class="chip" :class="{ on: filter === 'all' }" @click="filter = 'all'">全部</button>
        <button class="chip" :class="{ on: filter === 'active' }" @click="filter = 'active'">进行中 {{ activeCount || '' }}</button>
        <button class="chip" :class="{ on: filter === 'failed' }" @click="filter = 'failed'">失败 {{ failedCount || '' }}</button>
      </div>
      <div v-if="!shown.length" class="empty">
        {{ filter === 'failed' ? '没有失败的任务。' : filter === 'active' ? '当前没有进行中的任务。' : '暂无任务记录。生成图片、视频或批量任务后会出现在这里。' }}
      </div>
      <div v-else class="task-list">
        <div v-for="e in shown" :key="e.key" class="task-item" :class="e.state">
          <div class="task-item-head">
            <span class="task-kind">{{ e.kind === 'batch' ? '批量' : e.kind === 'video' ? '视频' : '图片' }}</span>
            <b class="truncate">{{ e.title }}</b>
            <StatusBadge :tone="badgeOf(e).tone" :label="badgeOf(e).label" :dot="e.state !== 'active' && e.state !== 'failed'" />
            <span class="mono small muted">{{ timeOf(e.time) }}</span>
          </div>
          <div class="task-item-detail clamp2">{{ e.detail || '—' }}</div>
          <div v-if="e.progress != null" class="bar" style="margin-top:6px"><i :style="{ width: Math.max(3, e.progress) + '%' }"></i></div>
          <div class="task-item-actions">
            <button v-if="e.kind === 'batch' && e.state === 'active'" class="btn sm danger" :disabled="cancelling" @click="cancelBatch">
              <span v-if="cancelling" class="spin"></span>{{ cancelling ? '取消中…' : '取消批量' }}
            </button>
            <button v-if="canOpen(e)" class="btn sm" :disabled="openingKey === e.key" @click="openEntry(e)">
              <span v-if="openingKey === e.key" class="spin"></span>{{ openingKey === e.key ? '读取中…' : (e.kind === 'video' ? '查看视频' : '查看图片') }}
            </button>
            <button v-if="e.state === 'failed'" class="btn sm" @click="goHandle(e)">去处理</button>
          </div>
        </div>
      </div>
    </Drawer>
  </div>
</template>