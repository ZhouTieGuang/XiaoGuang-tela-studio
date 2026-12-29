<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { useAppStore } from '@/stores/app'
import { useWorkbenchStore } from '@/stores/workbench'
import { fmtBytes } from '@/util'
import Icon from '@/components/Icon.vue'
import PageHeader from '@/components/PageHeader.vue'
import StatusBadge from '@/components/StatusBadge.vue'

const app = useAppStore()
const wb = useWorkbenchStore()
const router = useRouter()

const q = ref('')
const source = ref<'all' | 'shot' | 'free'>('all')
const sort = ref<'new' | 'elapsed'>('new')
const refreshing = ref(false)
const PAGE = 60
const shown = ref(PAGE)

async function reload() {
  if (refreshing.value) return
  refreshing.value = true
  try {
    await wb.refreshArchive()
  } finally {
    refreshing.value = false
  }
}

onMounted(() => { reload() })

function metaOf(x: any): any {
  return (x && x.meta) || {}
}

function arcTime(x: any): number {
  const m = metaOf(x)
  const up = m.upstream || {}
  return Number(m.archived_at || m.created_at || up.created_at || x?.mtime || 0) || 0
}

function arcElapsed(x: any): number | null {
  const v = x?.elapsed ?? x?.meta?.elapsed ?? x?.meta?.upstream?.elapsed_s
  if (v === null || v === undefined || v === '' || Number.isNaN(+v)) return null
  return Math.round(+v)
}

function ownerShot(x: any): string {
  const o = metaOf(x).owner
  return o && o.type === 'shot' ? String(o.shot || '') : ''
}

function ownerProject(x: any): string {
  const o = metaOf(x).owner
  return o ? String(o.project || '') : ''
}

function canJumpShot(x: any): boolean {
  return !!ownerShot(x) && ownerProject(x) === app.activeId
}

function summaryOf(x: any): string {
  const p = String(metaOf(x).prompt_zh || metaOf(x).prompt || '').trim()
  if (!p) return String(x?.id || '')
  const m = p.match(/(?:^|\n)summary:\s*\n?\s*([^\n]+)/i)
  if (m && m[1] && m[1].trim()) return m[1].replace(/^\[reference generation\]\s*/i, '').trim()
  const lines = p.split(/\r?\n/).map(s => s.trim()).filter(Boolean)
  const line = lines.find(s => !/^[a-z_]+:\s*$/i.test(s) && !/^summary:\s*$/i.test(s))
  return line || p.slice(0, 140)
}

function fmtDate(ts: number): string {
  if (!ts) return ''
  const d = new Date(ts * 1000)
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`
}

const shotCount = computed(() => wb.archiveList.filter(x => !!ownerShot(x)).length)

const list = computed(() => {
  const kw = q.value.trim().toLowerCase()
  const arr = wb.archiveList.filter(x => {
    if (!x || !x.id) return false
    const shot = ownerShot(x)
    if (source.value === 'shot' && !shot) return false
    if (source.value === 'free' && shot) return false
    if (!kw) return true
    const m = metaOf(x)
    const hay = [x.id, shot, m.prompt_zh || '', m.prompt || '', m.size || '', m.model || ''].join(' ').toLowerCase()
    return hay.includes(kw)
  })
  if (sort.value === 'elapsed') return [...arr].sort((a, b) => (arcElapsed(b) || 0) - (arcElapsed(a) || 0))
  return [...arr].sort((a, b) => arcTime(b) - arcTime(a))
})

const visible = computed(() => list.value.slice(0, shown.value))

watch([q, source, sort], () => { shown.value = PAGE })

function resetFilter() {
  q.value = ''
  source.value = 'all'
  sort.value = 'new'
}

function toJob(x: any) {
  const m = metaOf(x)
  const up = m.upstream || {}
  return {
    id: x.id,
    createdAt: m.created_at || up.created_at || x.mtime || 0,
    prompt: m.prompt_zh || m.prompt || '',
    model: m.model || up.model || '',
    size: m.size || up.size || '',
    frames: m.frames || up.frames || undefined,
    seed: (m.seed !== undefined && m.seed !== null) ? m.seed : (up.seed ?? -1),
    status: 'completed',
    progress: 100,
    archived: true,
    elapsed: arcElapsed(x) ?? undefined,
  }
}

function open(x: any) {
  wb.openPreview(toJob(x))
}

function download(x: any) {
  wb.downloadJob(toJob(x))
}

function goShot(x: any) {
  const sid = ownerShot(x)
  if (!sid) return
  router.push({ path: '/produce', query: { shot: sid } })
}
</script>

<template>
  <div class="page archive-page">
    <PageHeader title="归档成片" sub="片场生成并自动归档的全部视频，按归档时间从新到旧排列；tela 重启后仍可播放。">
      <template #meta>
        <StatusBadge tone="ok" :label="'共 ' + wb.archiveList.length + ' 条'" />
      </template>
      <template #actions>
        <button class="btn" :disabled="refreshing" @click="reload">
          <span v-if="refreshing" class="spin"></span>
          <Icon v-else name="refresh" :size="14" />刷新
        </button>
        <button class="btn primary" @click="router.push('/gen')">
          <Icon name="sparkles" :size="14" />回片场生成
        </button>
      </template>
    </PageHeader>

    <div class="card archive-toolbar">
      <div class="row" style="gap:8px">
        <input class="inp archive-search" v-model="q" placeholder="搜索提示词 / 成片 ID / 镜头号" aria-label="搜索归档成片" />
        <select class="inp archive-filter" v-model="source" aria-label="按来源筛选">
          <option value="all">全部来源（{{ wb.archiveList.length }}）</option>
          <option value="shot">分镜成片（{{ shotCount }}）</option>
          <option value="free">自由生成（{{ wb.archiveList.length - shotCount }}）</option>
        </select>
        <select class="inp archive-filter" v-model="sort" aria-label="排序方式">
          <option value="new">最新归档</option>
          <option value="elapsed">耗时最长</option>
        </select>
        <span class="grow"></span>
        <span class="small muted">显示 {{ list.length }} / {{ wb.archiveList.length }} 条</span>
      </div>
    </div>

    <div v-if="!wb.archiveList.length" class="card">
      <div class="empty">归档里还没有视频。去「片场」生成视频，完成后会自动归档到这里（tela 重启后仍可播放）。</div>
    </div>
    <div v-else-if="!list.length" class="card">
      <div class="empty">
        没有匹配的归档成片，换个关键词或筛选条件试试。
        <div style="margin-top:10px"><button class="btn sm" @click="resetFilter">清空筛选</button></div>
      </div>
    </div>
    <template v-else>
      <div class="archive-page-grid">
        <article v-for="x in visible" :key="x.id" class="arc-card">
          <button type="button" class="arc-pic-btn" :aria-label="'预览归档成片：' + summaryOf(x)" @click="open(x)">
            <span class="pic">
              <span class="arc-play">▶</span>
              <img :src="wb.archivePosterUrl(x.id, { w: 360, t: x.mtime || 0 })" loading="lazy" decoding="async" alt=""
                   @error="(e: any) => { e.target.style.visibility = 'hidden' }" />
            </span>
            <span v-if="ownerShot(x)" class="arc-badge shot">分镜 {{ ownerShot(x) }}</span>
            <span v-if="arcElapsed(x) != null" class="arc-badge dur" title="视频生成总耗时">{{ arcElapsed(x) }}s</span>
          </button>
          <div class="arc-body">
            <div class="arc-title clamp3" :title="summaryOf(x)">{{ summaryOf(x) }}</div>
            <div class="arc-meta">
              <span v-if="metaOf(x).size">{{ metaOf(x).size }}</span>
              <span v-if="metaOf(x).frames">{{ metaOf(x).frames }}f · {{ (Number(metaOf(x).frames) / 24).toFixed(1) }}s</span>
              <span v-if="fmtDate(arcTime(x))">{{ fmtDate(arcTime(x)) }}</span>
              <span v-if="x.size" :title="fmtBytes(x.size)">{{ fmtBytes(x.size) }}</span>
              <span class="mono">{{ String(x.id).slice(-8) }}</span>
            </div>
            <div class="arc-foot">
              <button v-if="canJumpShot(x)" class="btn xs ghost" @click="goShot(x)">去出片 {{ ownerShot(x) }}</button>
              <span v-else-if="ownerShot(x)" class="small muted">分镜 {{ ownerShot(x) }} · 其他项目</span>
              <span class="grow"></span>
              <button class="btn xs" @click="open(x)"><Icon name="play" :size="12" />预览</button>
              <button class="btn xs ghost icon" title="下载 MP4" aria-label="下载 MP4" @click="download(x)">
                <Icon name="download" :size="13" />
              </button>
            </div>
          </div>
        </article>
      </div>
      <div v-if="visible.length < list.length" class="row" style="margin-top:14px;justify-content:center">
        <button class="btn" @click="shown += PAGE">加载更多（还剩 {{ list.length - visible.length }} 条）</button>
      </div>
    </template>

    <div v-if="wb.archiveDir" class="hint" style="margin-top:12px">归档目录：{{ wb.archiveDir }}</div>
  </div>
</template>