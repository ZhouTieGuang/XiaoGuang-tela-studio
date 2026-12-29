<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { useAppStore } from '@/stores/app'
import { toast } from '@/toast'
import Icon from '@/components/Icon.vue'
import Modal from '@/components/Modal.vue'
import { fmtBytes } from '@/utils/settingsArgs'

const app = useAppStore()
const checking = ref(false)
const confirmOpen = ref(false)
const starting = ref(false)
const startError = ref('')
const nowTick = ref(Date.now())
let poll = 0
let finishSeen = 0
let clock = 0

const currentVer = computed(() => app.update.checked
  ? (app.update.current_version || '')
  : (app.update.current_version || app.server.telaVersion || ''))
const release = computed<any>(() => app.update.release || {})
const job = computed(() => app.update.job || {})
const active = computed(() => !!(job.value && job.value.active))
const needsInstall = computed(() => !!app.update.needs_install || (app.update.checked && !!app.update.latest_version && !currentVer.value))
const jobIsInstall = computed(() => job.value.kind === 'install' || needsInstall.value)
const canUpgrade = computed(() => (app.update.has_update || needsInstall.value) && !active.value && !!(app.update.asset && app.update.asset.url) && !app.update.asset_error)

const PHASE_LABEL: Record<string, string> = {
  idle: '空闲', queued: '准备中', downloading: '下载安装包', verifying: '校验 SHA256',
  extracting: '解压并验证版本', backing_up: '准备安装目录 / 备份', replacing: '替换运行时文件',
  restarting: '启动 tela serve', done: '完成', failed: '失败',
}
const phaseLabel = computed(() => {
  if (job.value.phase === 'queued') return jobIsInstall.value ? '准备安装' : '准备升级'
  if (job.value.phase === 'backing_up') return jobIsInstall.value ? '准备安装目录' : '停止服务并备份旧版'
  if (job.value.phase === 'replacing') return jobIsInstall.value ? '安装运行时文件' : '替换运行时文件'
  if (job.value.phase === 'restarting') return jobIsInstall.value ? '启动 tela serve' : '重启 tela serve'
  if (job.value.phase === 'done') return jobIsInstall.value ? '安装完成' : '升级完成'
  if (job.value.phase === 'failed') return jobIsInstall.value ? '安装失败' : '升级失败'
  return PHASE_LABEL[job.value.phase] || job.value.phase || '空闲'
})
const progressPct = computed(() => Math.max(0, Math.min(100, Number(job.value.progress) || 0)))
const progressed = computed(() => ['downloading', 'verifying', 'extracting', 'backing_up', 'replacing', 'restarting', 'done', 'failed'].includes(job.value.phase))

const checkedAtText = computed(() => {
  const t = app.update.checked_at
  if (!t) return '尚未检查'
  return new Date(t * 1000).toLocaleString()
})
const publishedText = computed(() => {
  const s = release.value && release.value.published_at
  if (!s) return ''
  const d = new Date(s)
  return isNaN(d.getTime()) ? String(s) : d.toLocaleString()
})
const assetText = computed(() => {
  const a = app.update.asset
  if (!a) return ''
  const size = a.size ? ' · ' + fmtBytes(a.size) : ''
  return a.name + size
})
const elapsedText = computed(() => {
  if (!job.value.started_at) return ''
  const end = job.value.finished_at || (active.value ? nowTick.value / 1000 : job.value.finished_at)
  if (!end) return ''
  const s = Math.max(0, Math.round(end - job.value.started_at))
  return s >= 60 ? `${Math.floor(s / 60)} 分 ${s % 60} 秒` : `${s} 秒`
})

async function doCheck() {
  if (checking.value || app.update.loading) return
  checking.value = true
  try {
    const d = await app.refreshUpdate(true)
    if (d && d.needs_install) toast(`未检测到 Tela 引擎，可一键安装 v${d.latest_version}`, 'ok')
    else if (d && d.has_update) toast(`发现新版本 v${d.latest_version}`, 'ok')
    else toast('当前已是最新版本' + (currentVer.value ? ' v' + currentVer.value : ''), 'ok')
  } catch (e: any) {
    toast('检查更新失败：' + (e.message || e), 'err')
  } finally {
    checking.value = false
  }
}

function openConfirm() {
  if (!canUpgrade.value) return
  startError.value = ''
  confirmOpen.value = true
}
function closeConfirm() {
  if (starting.value || active.value) return
  confirmOpen.value = false
}
async function doUpgrade() {
  if (starting.value || active.value) return
  starting.value = true
  startError.value = ''
  try {
    await app.startUpgrade()
    confirmOpen.value = false
    ensurePoll()
  } catch (e: any) {
    startError.value = e.message || String(e)
    toast((needsInstall.value ? '启动安装失败：' : '启动升级失败：') + startError.value, 'err')
  } finally {
    starting.value = false
  }
}

async function tick() {
  try {
    const d = await app.refreshUpdate(false, true)
    if (d && d.job && !d.job.active) {
      stopPoll()
      await app.refreshServer()
      if (d.job.phase === 'done') {
        app.refreshUpdate(false, true).catch(() => {})
        await app.refreshUpdate(false, true).catch(() => {})
      }
    }
  } catch {}
}
function stopPoll() {
  if (poll) { window.clearInterval(poll); poll = 0 }
}
function ensurePoll() {
  if (active.value && !poll) poll = window.setInterval(tick, 1000)
  if (!active.value) stopPoll()
}

watch(() => job.value.active, () => ensurePoll(), { immediate: true })
watch(() => job.value.finished_at, async (v: number) => {
  if (!v || v === finishSeen) return
  finishSeen = v
  await app.refreshServer().catch(() => {})
  if (job.value.phase === 'done') {
    const ver = job.value.installed_version || job.value.target_version || ''
    if (job.value.kind === 'install') {
      toast(job.value.warning ? `Tela 引擎 v${ver} 已安装完成，请下载/配置模型` : `Tela 引擎 v${ver} 已安装完成，服务已启动`, 'ok')
    } else {
      toast(`Tela 已升级到 v${ver}，服务已重启`, 'ok')
    }
    app.refreshUpdate(false, true).catch(() => {})
  } else if (job.value.phase === 'failed') {
    toast((job.value.kind === 'install' ? '安装失败：' : '升级失败：') + (job.value.error || '查看升级状态'), 'err')
  }
})

onMounted(async () => {
  await app.refreshUpdate(false, true).catch(() => {})
  ensurePoll()
  clock = window.setInterval(() => { if (active.value) nowTick.value = Date.now() }, 1000)
})
onUnmounted(() => {
  stopPoll()
  if (clock) window.clearInterval(clock)
})
</script>

<template>
  <div>
    <!-- 版本与检查更新 -->
    <div class="card">
      <div class="card-head">
        <span class="card-title" role="heading" aria-level="2">Tela 版本与更新</span>
        <span class="grow"></span>
        <button class="btn sm" :disabled="checking || app.update.loading || active" @click="doCheck">
          <span v-if="checking || app.update.loading" class="spin"></span>
          <Icon v-else name="refresh" :size="13" />
          {{ checking || app.update.loading ? '正在检查…' : '检查更新' }}
        </button>
      </div>

      <div class="param-grid">
        <div class="field">
          <label class="lbl">当前版本</label>
          <div class="mono" style="font-size:15px;font-weight:700">
            {{ currentVer ? 'v' + currentVer : '未安装' }}
            <span v-if="app.server.telaAbi !== '' && app.server.telaAbi !== undefined && app.server.telaAbi !== null" class="muted small" style="font-weight:400"> · ABI v{{ app.server.telaAbi }}</span>
          </div>
        </div>
        <div class="field">
          <label class="lbl">GitHub 最新版本</label>
          <div>
            <template v-if="app.update.latest_version">
              <span class="mono" style="font-size:15px;font-weight:700">v{{ app.update.latest_version }}</span>
              <span v-if="needsInstall" class="tag acc" style="margin-left:6px">可安装</span>
              <span v-else-if="app.update.has_update" class="tag acc" style="margin-left:6px">可升级</span>
              <span v-else-if="app.update.checked" class="tag ok" style="margin-left:6px">已是最新</span>
            </template>
            <span v-else class="muted">{{ app.update.checking ? '正在后台检查…' : '尚未获取' }}</span>
          </div>
        </div>
        <div class="field">
          <label class="lbl">上次检查</label>
          <div class="small muted">{{ checkedAtText }}</div>
        </div>
        <div class="field">
          <label class="lbl">安装目录</label>
          <div class="mono small truncate" :title="app.update.install_dir">{{ app.update.install_dir || '未识别（检查 tela_exe 路径）' }}</div>
        </div>
      </div>

      <div v-if="app.update.check_error" class="update-alert err">
        <Icon name="alert" :size="14" /> 检查更新失败：{{ app.update.check_error }}
      </div>
      <div v-else-if="needsInstall && app.update.latest_version" class="update-alert warn">
        <Icon name="download" :size="14" />
        未检测到 Tela 引擎：将安装 <b>v{{ app.update.latest_version }}</b>
        <span v-if="assetText" class="muted small"> · {{ assetText }}</span>
        <div class="small" style="margin-top:4px">安装完成后会自动写入 Tela 运行时并启动服务；模型文件不会自动下载，缺少模型时会提示下载路径与来源。</div>
      </div>
      <div v-else-if="app.update.checked && !app.update.has_update" class="update-alert ok">
        <Icon name="check" :size="14" /> 当前已是最新版本
        <span class="muted small" v-if="app.update.cuda_variant"> · 安装包通道 {{ app.update.cuda_variant }}</span>
      </div>
      <div v-else-if="app.update.has_update" class="update-alert warn">
        <Icon name="arrow-up" :size="14" />
        发现新版本 <b>v{{ app.update.latest_version }}</b>（当前 v{{ currentVer || '?' }}）
        <span v-if="assetText" class="muted small"> · {{ assetText }}</span>
      </div>
      <div v-if="app.update.asset_error" class="update-alert err">
        <Icon name="alert" :size="14" /> {{ app.update.asset_error }}
      </div>

      <div class="row" style="margin-top:4px">
        <button class="btn primary" :disabled="!canUpgrade" @click="openConfirm">
          <Icon :name="needsInstall ? 'download' : 'arrow-up'" :size="14" />
          {{ needsInstall ? ('安装 Tela 引擎 v' + (app.update.latest_version || '…')) : ('立即升级到 v' + (app.update.latest_version || '…')) }}
        </button>
        <a v-if="release.url" class="btn ghost sm" :href="release.url" target="_blank" rel="noopener noreferrer">
          <Icon name="link" :size="13" />在 GitHub 查看 Release
        </a>
        <span class="hint" style="margin:0" v-if="active">{{ needsInstall ? '安装进行中，请稍候…' : '升级进行中，请稍候…' }}</span>
        <span class="hint" style="margin:0" v-else-if="!app.update.has_update && !needsInstall && app.update.checked">有新版本时会自动提醒</span>
      </div>
    </div>

    <!-- 升级/安装进度 -->
    <div v-if="progressed || active" class="card">
      <div class="card-head">
        <span class="card-title" role="heading" aria-level="2">{{ jobIsInstall ? '安装进度' : '升级进度' }}</span>
        <span class="grow"></span>
        <span class="tag" :class="job.phase === 'done' ? 'ok' : (job.phase === 'failed' ? 'err' : 'acc')">{{ phaseLabel }}</span>
        <span v-if="elapsedText" class="small muted">{{ elapsedText }}</span>
      </div>
      <div class="bar" :class="{ err: job.phase === 'failed' }" style="height:8px">
        <i :style="{ width: (job.phase === 'failed' ? Math.max(6, progressPct) : progressPct) + '%' }"></i>
      </div>
      <div class="row" style="margin-top:8px;justify-content:space-between">
        <span class="small" :style="{ color: job.phase === 'failed' ? 'var(--err)' : (job.phase === 'done' ? 'var(--ok)' : 'var(--text-2)') }">
          {{ job.message || phaseLabel }}
        </span>
        <span class="mono small muted">{{ progressPct }}%</span>
      </div>
      <div v-if="job.phase === 'downloading' && job.downloaded" class="hint">
        已下载 {{ fmtBytes(job.downloaded) }}<template v-if="job.total"> / {{ fmtBytes(job.total) }}</template>
      </div>
      <div v-if="job.error" class="update-alert err" style="margin-top:10px;white-space:pre-wrap">
        <Icon name="alert" :size="14" /> {{ job.error }}
      </div>
      <div v-if="job.backup_path" class="hint mono" style="word-break:break-all">
        旧版本备份：{{ job.backup_path }}
      </div>
      <div v-if="job.phase === 'done'" class="update-alert" :class="job.warning ? 'warn' : 'ok'" style="margin-top:10px">
        <Icon :name="job.warning ? 'alert' : 'check'" :size="14" />
        <span v-if="job.kind === 'install'">
          Tela 引擎已安装，当前版本 v{{ job.installed_version || job.target_version }}<template v-if="!job.warning">，tela serve 已自动启动。</template><template v-else>。</template>
        </span>
        <span v-else>
          升级完成，当前版本 v{{ job.installed_version || job.target_version }}，tela serve 已自动重启。
        </span>
      </div>
      <div v-if="job.warning" class="update-alert warn" style="margin-top:8px">
        <Icon name="alert" :size="14" />
        <div>
          <div>{{ job.warning }}</div>
          <router-link class="btn sm" style="margin-top:6px" :to="{ path: '/settings', query: { tab: 'video' } }">
            去「视频模型 / 图片模型」查看模型状态与下载提示
          </router-link>
        </div>
      </div>
    </div>

    <!-- Release Notes -->
    <div v-if="app.update.checked && release" class="card">
      <div class="card-head">
        <span class="card-title" role="heading" aria-level="2">Release Notes</span>
        <span class="tag acc" v-if="release.tag_name">{{ release.tag_name }}</span>
        <span class="small muted" v-if="publishedText">{{ publishedText }}</span>
      </div>
      <div class="hint" style="margin:0 0 8px" v-if="release.name">{{ release.name }}</div>
      <pre class="release-notes">{{ release.notes || '（该 Release 没有填写说明）' }}</pre>
    </div>

    <!-- 安装/升级确认弹窗 -->
    <Modal v-if="confirmOpen" :title="needsInstall ? ('确认安装 Tela 引擎：v' + app.update.latest_version) : ('确认升级 Tela：v' + (currentVer || '?') + ' → v' + app.update.latest_version)" wide @close="closeConfirm">
      <div class="update-alert warn" style="margin-top:0">
        <Icon name="alert" :size="14" />
        <span v-if="needsInstall">将下载并安装 Tela 引擎到目标目录，仅写入 Tela 运行时文件（bin / lib / assets / presets / include 等），不会动 Studio 的项目、成片和本地草稿。模型权重不会自动下载，安装后缺少模型时会给出文件清单和下载提示。</span>
        <span v-else>升级会停止并重启 <b>tela serve</b>：正在生成的任务会被中断（有任务时系统已阻止升级）。升级只替换 Tela 运行时文件（bin / lib / assets / presets / include 等），不会动 Studio 的项目、成片和备份。</span>
      </div>
      <div class="param-grid" style="margin-top:10px">
        <div class="field"><label class="lbl">安装包</label><div class="mono small">{{ assetText || '—' }}</div></div>
        <div class="field"><label class="lbl">安装通道</label><div class="mono small">{{ app.update.cuda_variant || '—' }}</div></div>
        <div class="field"><label class="lbl">安装目录</label><div class="mono small" style="word-break:break-all">{{ app.update.install_dir || '—' }}</div></div>
        <div class="field"><label class="lbl">失败处理</label><div class="small muted">{{ needsInstall ? '安装失败自动清理已写入的运行时文件，不会影响 Studio 项目与已有文件' : '替换前自动备份旧版；替换或启动失败自动回滚并重新拉起旧服务' }}</div></div>
      </div>
      <div class="field" style="margin-top:2px">
        <label class="lbl">Release Notes · {{ release.tag_name || ('v' + app.update.latest_version) }}</label>
        <pre class="release-notes" style="max-height:300px">{{ release.notes || '（该 Release 没有填写说明）' }}</pre>
      </div>
      <div v-if="startError" class="update-alert err"><Icon name="alert" :size="14" /> {{ startError }}</div>
      <template #foot>
        <button class="btn" :disabled="starting" @click="closeConfirm">取消</button>
        <button class="btn primary" :disabled="starting || active || !canUpgrade" @click="doUpgrade">
          <span v-if="starting" class="spin"></span>
          <Icon v-else :name="needsInstall ? 'download' : 'arrow-up'" :size="14" />
          {{ starting ? (needsInstall ? '正在启动安装…' : '正在启动升级…') : (needsInstall ? '确认安装 Tela 引擎' : '确认升级并重启服务') }}
        </button>
      </template>
    </Modal>
  </div>
</template>