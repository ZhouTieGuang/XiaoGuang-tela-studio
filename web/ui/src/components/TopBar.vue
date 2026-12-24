<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { useAppStore } from '@/stores/app'
import { useWorkbenchStore } from '@/stores/workbench'
import { getRuntimeLogs, openArchiveDir } from '@/api'
import { toast } from '@/toast'
import Icon from './Icon.vue'
import TaskCenter from './TaskCenter.vue'

const app = useAppStore()
const wb = useWorkbenchStore()
const router = useRouter()

const menuOpen = ref(false)
const popOpen = ref(false)
const logOpen = ref(false)
const logText = ref('')
const hoverItem = ref<string>('')

const phaseLabel = computed(() => {
  const p = app.server.phase
  const h = app.server.health
  if (p === 'ready') return h && h.jobs_in_progress ? '生成中' : '就绪'
  if (p === 'starting') return '加载权重…'
  if (p === 'failed') return '启动失败'
  return '未连接'
})
const dotCls = computed(() => {
  const p = app.server.phase
  if (p === 'ready') return app.server.health && app.server.health.jobs_in_progress ? 'busy' : 'on'
  if (p === 'starting') return 'busy'
  return 'off'
})
const vramText = computed(() => {
  const h = app.server.health
  if (!h || !h.vram_total_mb) return '—'
  return ((h.vram_total_mb - h.vram_free_mb) / 1024).toFixed(1) + ' / ' + (h.vram_total_mb / 1024).toFixed(1) + ' GB'
})
const vramPct = computed(() => {
  const h = app.server.health
  if (!h || !h.vram_total_mb) return 0
  return Math.min(100, Math.max(0, (h.vram_total_mb - h.vram_free_mb) / h.vram_total_mb * 100))
})
const modelText = computed(() => {
  const m = app.server.model || {}
  const ck = m.checkpoint || ''
  if (!ck) return '未加载模型'
  const kind = (m.mode === 'image' || m.mode === 'video') ? m.mode : (/ideogram/i.test(ck) ? 'image' : 'video')
  return ck.replace(/\.safetensors$/, '') + ' · ' + (kind === 'image' ? '图片模型' : '视频模型') + ' · 已加载'
})
const gpuText = computed(() => (app.server.health && app.server.health.gpu) || '')
const queueText = computed(() => {
  const h = app.server.health
  return h ? `${h.jobs_queued || 0} / ${h.jobs_in_progress || 0}` : '—'
})
const telaVersion = computed(() => app.server.telaVersion || (app.server.health && app.server.health.version) || '')
const telaAbi = computed(() => {
  const a = app.server.telaAbi !== '' && app.server.telaAbi !== undefined && app.server.telaAbi !== null
    ? app.server.telaAbi
    : (app.server.health && app.server.health.abi_version)
  return (a === '' || a === undefined || a === null) ? '' : String(a)
})

function toggleMenu() { menuOpen.value = !menuOpen.value; popOpen.value = false }
function togglePop() {
  popOpen.value = !popOpen.value
  menuOpen.value = false
  if (popOpen.value) { app.refreshServer(); if (logOpen.value) loadLog() }
}
function closeAll() { menuOpen.value = false; popOpen.value = false }

async function loadLog() {
  try {
    const d: any = await getRuntimeLogs(80)
    logText.value = d.text || '（日志为空）'
  } catch (e: any) { logText.value = '读取日志失败：' + e.message }
}
function toggleLog() { logOpen.value = !logOpen.value; if (logOpen.value) loadLog() }

async function openProject(id: string) {
  menuOpen.value = false
  if (id === app.activeId) return
  try {
    await app.selectProject(id)
    toast('已切换到项目「' + (app.activeProject?.name || '') + '」', 'ok')
    if (router.currentRoute.value.path === '/gen') { /* 留在当前页 */ } else router.push('/story')
  } catch (e: any) { toast('切换失败：' + e.message, 'err') }
}
function goProjects() { menuOpen.value = false; router.push('/projects') }
function goNew() { menuOpen.value = false; router.push({ path: '/projects', query: { new: '1' } }) }
async function openDir() { try { await openArchiveDir() } catch {} }

function onDocClick(e: MouseEvent) {
  const t = e.target as HTMLElement
  if (t && (t.closest('.proj-wrap') || t.closest('.srv-wrap'))) return
  closeAll()
}
onMounted(() => document.addEventListener('click', onDocClick))
onUnmounted(() => document.removeEventListener('click', onDocClick))
</script>

<template>
  <header class="topbar">
    <div class="proj-wrap">
      <button class="proj-btn" title="切换项目 / 管理全部项目" @click="toggleMenu">
        <Icon name="folder" :size="15" />
        <span class="nm">{{ app.activeProject?.name || '未命名项目' }}</span>
        <Icon name="chevron-down" :size="14" />
      </button>
      <div v-if="menuOpen" class="proj-menu">
        <div v-for="p in app.projects" :key="p.id" class="proj-item" :class="{ on: p.id === app.activeId }"
             @click="openProject(p.id)">
          <div class="t">
            <b>{{ p.name }}</b>
            <span>{{ p.scenes }} 场 · {{ p.shots }} 镜 · {{ p.assets }} 资产 · {{ p.updated_at ? new Date(p.updated_at * 1000).toLocaleString() : '—' }}</span>
          </div>
          <Icon v-if="p.id === app.activeId" name="check" :size="15" />
        </div>
        <div class="sep"></div>
        <div class="proj-item" @click="goProjects">
          <Icon name="folder" :size="15" /><b class="proj-item-txt">项目库（管理全部项目）</b>
        </div>
        <div class="proj-item" @click="goNew">
          <Icon name="plus" :size="15" /><b class="proj-item-txt">新建项目</b>
        </div>
      </div>
    </div>

    <div class="topbar-spacer"></div>

    <TaskCenter />

    <div class="srv-wrap">
      <button class="srv-pill" @click="togglePop" :title="modelText + (telaVersion ? ' · Tela v' + telaVersion : '')">
        <i class="dot" :class="dotCls"></i>
        <span class="txt">{{ phaseLabel }}<template v-if="gpuText"> · {{ gpuText }}</template></span>
      </button>
      <div v-if="popOpen" class="popover">
        <div class="pop-row"><span class="k">状态</span><span><i class="dot" :class="dotCls" style="margin-right:6px"></i>{{ phaseLabel }}
          <span class="muted" v-if="telaVersion"> · Tela v{{ telaVersion }}<template v-if="telaAbi"> · ABI v{{ telaAbi }}</template></span></span></div>
        <div class="pop-row"><span class="k">当前模型</span><span class="truncate" style="max-width:230px" :title="modelText">{{ modelText }}</span></div>
        <div class="pop-row" style="display:block">
          <div class="row" style="justify-content:space-between;margin-bottom:4px"><span class="k muted">显存</span><span class="mono small">{{ vramText }}</span></div>
          <div class="bar"><i :style="{ width: vramPct + '%' }"></i></div>
        </div>
        <div class="pop-row"><span class="k">队列 / 进行中</span><span class="mono">{{ queueText }}</span></div>
        <div v-if="app.server.error" class="pop-row" style="color:var(--err)"><span>{{ app.server.error }}</span></div>
        <div class="row" style="margin-top:8px">
          <button v-if="app.server.phase !== 'ready'" class="btn sm primary" @click="app.startServer()"><Icon name="power" :size="13" />启动</button>
          <button class="btn sm" @click="app.stopServer()"><Icon name="stop" :size="13" />停止</button>
          <button class="btn sm" @click="app.restartServer()"><Icon name="refresh" :size="13" />重启</button>
          <button class="btn sm ghost" @click="openDir">打开归档目录</button>
          <button class="btn sm ghost" @click="toggleLog">{{ logOpen ? '收起日志' : '服务日志' }}</button>
        </div>
        <pre v-if="logOpen" class="pop-log">{{ logText }}</pre>
      </div>
    </div>

    <button v-if="app.update.needs_install" class="llm-chip update-chip"
            @click="router.push({ path: '/settings', query: { tab: 'upgrade' } })"
            :title="'未检测到 Tela 引擎，点击一键安装 v' + (app.update.latest_version || '最新版')">
      <Icon name="download" :size="13" />
      <span>安装 Tela 引擎</span>
    </button>
    <button v-else-if="app.update.has_update" class="llm-chip update-chip"
            @click="router.push({ path: '/settings', query: { tab: 'upgrade' } })"
            :title="'发现 Tela 新版本 v' + app.update.latest_version + '，点击查看更新内容'">
      <Icon name="arrow-up" :size="13" />
      <span>新版本 v{{ app.update.latest_version }}</span>
    </button>

    <button class="llm-chip" :class="{ warn: app.llm.provider !== 'mock' && !app.llm.has_key }"
            @click="router.push({ path: '/settings', query: { tab: 'llm' } })" :title="app.llmText">
      <span>{{ app.llmText }}</span>
      <span v-if="app.llm.model" class="long muted small">（{{ app.llm.model }}）</span>
    </button>

    <button class="btn ghost icon" :title="app.theme === 'dark' ? '切到浅色' : '切到深色'" @click="app.toggleTheme()">
      <Icon :name="app.theme === 'dark' ? 'sun' : 'moon'" :size="17" />
    </button>
  </header>
</template>