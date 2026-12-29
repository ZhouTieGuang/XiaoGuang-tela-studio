import { defineStore } from 'pinia'
import { ref, reactive, computed } from 'vue'
import {
  getStyles, listProjects, createProject as apiCreateProject, activateProject, renameProject as apiRenameProject,
  deleteProject as apiDeleteProject, getRuntime, getHealth, getLlm, saveLlm as apiSaveLlm,
  startRuntime, stopRuntime, restartRuntime, getUpdateStatus, startUpgrade as apiStartUpgrade,
} from '@/api'
import { useStoryStore } from './story'
import { toast } from '@/toast'

export interface ProjectSummary {
  id: string; name: string; title: string; theme: string
  scenes: number; shots: number; assets: number
  style?: string; style_label?: string
  aspect?: string; aspect_label?: string
  created_at: number; updated_at: number
}

export interface StyleCard {
  id: string; label: string; family: string; group: string
  family_label?: string; group_label?: string
  anchor: string; negative?: string
}

export interface ServerState {
  phase: string
  health: any
  config: any
  managed: boolean
  error: string
  model: any
  activeMode: string
  telaVersion: string
  telaAbi: number | string
  log: string
  launcher: boolean
}

export interface UpdateJob {
  phase: string
  kind?: string
  message: string
  progress: number
  downloaded: number
  total: number
  asset_name: string
  target_version: string
  installed_version: string
  error: string
  backup_path: string
  warning?: string
  started_at: number
  finished_at: number
  output?: string
  active?: boolean
}
export interface UpdateState {
  checked: boolean
  checking: boolean
  checked_at: number
  check_error: string
  installed: boolean
  needs_install: boolean
  current_version: string
  latest_version: string
  has_update: boolean
  release: any
  asset: any
  asset_error: string
  cuda_variant: string
  install_dir: string
  repo: string
  job: UpdateJob
  loading: boolean
}
const idleJob = (): UpdateJob => ({
  phase: 'idle', kind: '', message: '', progress: 0, downloaded: 0, total: 0,
  asset_name: '', target_version: '', installed_version: '', error: '',
  backup_path: '', warning: '', started_at: 0, finished_at: 0, active: false,
})

export const useAppStore = defineStore('app', () => {
  const projects = ref<ProjectSummary[]>([])
  const activeId = ref('')
  const booted = ref(false)
  const theme = ref<'dark' | 'light'>('dark')

  const server = reactive<ServerState>({
    phase: 'unknown', health: null, config: null, managed: false, error: '',
    model: null, activeMode: 'video', telaVersion: '', telaAbi: '', log: '', launcher: false,
  })
  /** 服务启停进行中标记：'' | 'start' | 'stop' | 'restart'，所有入口共用以防重复提交 */
  const serverAction = ref<'' | 'start' | 'stop' | 'restart'>('')

  const update = reactive<UpdateState>({
    checked: false, checking: false, checked_at: 0, check_error: '',
    installed: true, needs_install: false,
    current_version: '', latest_version: '', has_update: false,
    release: null, asset: null, asset_error: '', cuda_variant: '', install_dir: '',
    repo: 'sfumato-ai/tela', job: idleJob(), loading: false,
  })

  const llm = reactive({
    provider: 'sensenova', base_url: '', model: '', temperature: 0.8,
    reasoning_effort: 'low', has_key: false, key_tail: '',
    presets: {} as Record<string, { label: string; base_url: string; model: string }>,
  })

  const activeProject = computed(() => projects.value.find(p => p.id === activeId.value) || null)

  /* ---------- 画面风格库（33 张内置风格卡） ---------- */
  const styles = ref<StyleCard[]>([])
  const stylesDefault = ref('real')
  const styleGroups = ref<Record<string, string>>({})
  function styleOf(id?: string): StyleCard | null {
    const sid = id || stylesDefault.value || 'real'
    return styles.value.find(s => s.id === sid) || styles.value.find(s => s.id === stylesDefault.value) || null
  }
  async function loadStyles() {
    try {
      const d: any = await getStyles()
      styles.value = Array.isArray(d.styles) ? d.styles : []
      stylesDefault.value = d.default || 'real'
      styleGroups.value = d.groups || {}
    } catch {}
  }
  /** 是否用 ComfyUI 生图（默认），false = 原 Tela 本机 Ideogram 通道 */
  const imageProvider = computed<string>(() => (server.config && server.config.image_provider) || 'comfyui')
  const comfyBaseUrl = computed<string>(() => (server.config && server.config.comfyui && server.config.comfyui.base_url) || 'http://127.0.0.1:8001')
  const llmText = computed(() => {
    const p = llm.presets[llm.provider] || { label: llm.provider }
    if (llm.provider === 'mock') return 'LLM · Mock 测试模式'
    return 'LLM · ' + (p.label || llm.provider) + (llm.has_key ? ' · 已配置' : ' · 未配置 Key')
  })

  function applyTheme() {
    document.documentElement.dataset.theme = theme.value
    try { localStorage.setItem('telaUi.theme', theme.value) } catch {}
  }
  function initTheme() {
    try {
      const t = localStorage.getItem('telaUi.theme')
      if (t === 'light' || t === 'dark') theme.value = t
    } catch {}
    applyTheme()
  }
  function toggleTheme() {
    theme.value = theme.value === 'dark' ? 'light' : 'dark'
    applyTheme()
  }

  async function loadProjects() {
    const d: any = await listProjects()
    projects.value = d.projects || []
    activeId.value = d.active || ''
  }

  async function selectProject(id: string) {
    if (!id || id === activeId.value) return
    const st = useStoryStore()
    await st.flushNow()
    const d: any = await activateProject(id)
    activeId.value = d.active
    projects.value = d.projects || []
    st.setProject(d.project)
  }

  async function createProject(name: string, themeText = '', style = '', aspect = '') {
    const st = useStoryStore()
    await st.flushNow()
    const body: any = { name, theme: themeText }
    if (style) body.style = style
    if (aspect) body.aspect = aspect
    const d: any = await apiCreateProject(body)
    activeId.value = d.active
    projects.value = d.projects || []
    st.setProject(d.project)
    return d
  }

  async function renameProject(id: string, name: string) {
    const d: any = await apiRenameProject(id, name)
    projects.value = d.projects || []
    if (id === activeId.value) {
      const st = useStoryStore()
      if (st.project) { st.project.name = d.summary?.name || name }
    }
  }

  async function refreshProjects() {
    try { await loadProjects() } catch {}
  }

  async function deleteProject(id: string) {
    const st = useStoryStore()
    if (id === activeId.value) await st.flushNow()
    const d: any = await apiDeleteProject(id)
    activeId.value = d.active
    projects.value = d.projects || []
    await st.load()
  }

  async function refreshServer() {
    try {
      const st: any = await getRuntime()
      server.launcher = true
      server.phase = st.phase || (st.health && st.health.ready ? 'ready' : 'idle')
      server.health = st.health || null
      server.telaVersion = st.tela_version || (st.health && st.health.version) || ''
      server.telaAbi = (st.tela_abi !== undefined && st.tela_abi !== null) ? st.tela_abi
        : ((st.health && st.health.abi_version !== undefined && st.health.abi_version !== null) ? st.health.abi_version : '')
      server.config = st.config || null
      server.managed = !!st.managed
      server.error = st.error || ''
      server.log = st.log_tail || ''
      server.model = st.model || null
      server.activeMode = st.active_mode || (st.config && st.config.active_mode) || 'video'
    } catch {
      server.launcher = false
      try {
        // 新 /api/v1/health 聚合包络：{ ok, status, app, tela: { ready, health }, ... }
        const h: any = await getHealth()
        const tela = (h && h.tela) || {}
        server.phase = tela.ready ? 'ready' : 'starting'
        server.health = tela.health || null
        server.telaVersion = (tela.health && tela.health.version) || ''
        server.telaAbi = (tela.health && tela.health.abi_version !== undefined && tela.health.abi_version !== null) ? tela.health.abi_version : ''
        server.config = null
        server.managed = false
        server.error = ''
        server.model = null
      } catch (e2: any) {
        server.phase = 'offline'
        server.health = null
        server.telaVersion = ''
        server.telaAbi = ''
        server.config = null
        server.managed = false
        server.error = e2.message || ''
        server.model = null
      }
    }
  }

  async function loadLlm() {
    try {
      const d: any = await getLlm()
      llm.provider = d.provider || 'sensenova'
      llm.base_url = d.base_url || ''
      llm.model = d.model || ''
      llm.temperature = d.temperature != null ? d.temperature : 0.8
      llm.reasoning_effort = d.reasoning_effort || 'low'
      llm.has_key = !!d.has_key
      llm.key_tail = d.key_tail || ''
      llm.presets = d.presets || {}
    } catch (e: any) {
      toast('读取 LLM 配置失败：' + e.message, 'err')
    }
  }

  async function saveLlm(payload: any) {
    await apiSaveLlm(payload)
    await loadLlm()
  }

  async function startServer() {
    if (serverAction.value) return
    serverAction.value = 'start'
    try {
      const r: any = await startRuntime()
      await refreshServer()
      if (r && r.ok) toast('已请求启动 tela serve', 'ok')
    } catch (e: any) { toast('启动失败：' + e.message, 'err') }
    finally { serverAction.value = '' }
  }
  async function stopServer() {
    if (serverAction.value) return
    serverAction.value = 'stop'
    try {
      await stopRuntime()
      await refreshServer()
      toast('已停止 tela serve', 'ok')
    } catch (e: any) { toast('停止失败：' + e.message, 'err') }
    finally { serverAction.value = '' }
  }
  async function restartServer() {
    if (serverAction.value) return
    serverAction.value = 'restart'
    try {
      toast('正在重启 tela serve…')
      await restartRuntime()
      await refreshServer()
      toast('tela serve 已重启', 'ok')
    } catch (e: any) { toast('重启失败：' + e.message, 'err') }
    finally { serverAction.value = '' }
  }

  /* ---------- Tela 一键升级 ---------- */
  function applyUpdatePayload(d: any) {
    if (!d) return
    update.checked = !!d.checked
    update.checking = !!d.checking
    update.checked_at = d.checked_at || 0
    update.check_error = d.check_error || ''
    if (typeof d.installed === 'boolean') update.installed = d.installed
    update.needs_install = !!d.needs_install
    update.current_version = d.current_version || ''
    update.latest_version = d.latest_version || ''
    update.has_update = !!d.has_update
    update.release = d.release || null
    update.asset = d.asset || null
    update.asset_error = d.asset_error || ''
    update.cuda_variant = d.cuda_variant || ''
    update.install_dir = d.install_dir || ''
    if (d.repo) update.repo = d.repo
    if (d.job) update.job = Object.assign(idleJob(), d.job)
  }
  function notifyUpdate() {
    if (update.needs_install && update.latest_version) {
      try {
        const seen = localStorage.getItem('telaInstallNotified') || ''
        if (seen === update.latest_version) return
        localStorage.setItem('telaInstallNotified', update.latest_version)
      } catch {}
      toast('未检测到 Tela 引擎，可到「设置 → Tela 升级」一键安装 v' + update.latest_version, 'ok')
      return
    }
    if (!update.has_update || !update.latest_version) return
    try {
      const seen = localStorage.getItem('telaUpdateNotified') || ''
      if (seen === update.latest_version) return
      localStorage.setItem('telaUpdateNotified', update.latest_version)
    } catch {}
    toast('发现 Tela 新版本 v' + update.latest_version + '，可到「设置 → Tela 升级」查看更新内容', 'ok')
  }
  async function refreshUpdate(force = false, silent = false) {
    if (update.loading && !force) return null
    update.loading = true
    try {
      const d: any = await getUpdateStatus(force)
      applyUpdatePayload(d)
      notifyUpdate()
      return d
    } catch (e: any) {
      if (!silent) update.check_error = e.message || String(e)
      if (force) throw e
      return null
    } finally {
      update.loading = false
    }
  }
  async function startUpgrade() {
    const d: any = await apiStartUpgrade()
    if (d && d.job) update.job = Object.assign(idleJob(), d.job)
    return d
  }

  async function boot() {
    initTheme()
    // 冷启动并行加载：项目列表 / 风格库 / LLM 配置互不依赖
    await Promise.all([
      loadProjects().catch((e: any) => toast('读取项目列表失败：' + e.message, 'err')),
      loadStyles(),
      loadLlm(),
    ])
    await Promise.all([
      refreshServer(),
      useStoryStore().load().catch(() => {}),
    ])
    booted.value = true
    const kickUpdate = async () => {
      try {
        const d: any = await refreshUpdate(false, true)
        if (d && !d.checked && !d.check_error) window.setTimeout(kickUpdate, 3500)
      } catch {}
    }
    window.setTimeout(kickUpdate, 600)
    // P4：移除 5s 服务状态 / 15s 升级检查的常驻轮询（状态变化由用户操作后的 refresh 调用或 SSE 事件驱动）
  }

  return {
    projects, activeId, booted, theme, server, serverAction, llm, update,
    activeProject, llmText,
    styles, stylesDefault, styleGroups, styleOf, loadStyles, imageProvider, comfyBaseUrl,
    toggleTheme, loadProjects, selectProject, createProject, renameProject, deleteProject, refreshProjects,
    refreshServer, loadLlm, saveLlm, boot,
    startServer, stopServer, restartServer,
    refreshUpdate, startUpgrade,
  }
})