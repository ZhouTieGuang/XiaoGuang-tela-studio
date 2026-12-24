<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useAppStore } from '@/stores/app'
import { useWorkbenchStore } from '@/stores/workbench'
import { getRuntimeLogs, getSettings, patchSettings, comfyStatus as apiComfyStatus, getCheckpoints, getLoras, getModels } from '@/api'
import { toast } from '@/toast'
import Icon from '@/components/Icon.vue'
import HelpTip from '@/components/HelpTip.vue'
import UpdatePanel from '@/components/UpdatePanel.vue'
import PageHeader from '@/components/PageHeader.vue'
import {
  parseVideoArgs, composeVideoArgs, parseImageArgs, composeImageArgs,
  splitArgTokens, joinArgTokens, fmtBytes,
  type VideoArgs, type ImageArgs,
} from '@/utils/settingsArgs'

const app = useAppStore()
const wb = useWorkbenchStore()
const route = useRoute()
const router = useRouter()

type Tab = 'llm' | 'server' | 'video' | 'image' | 'engine' | 'paths' | 'upgrade'
const TABS: { k: Tab; label: string; icon: string; group: string }[] = [
  { k: 'llm', label: 'LLM 接入', icon: 'sparkles', group: '接入与服务' },
  { k: 'server', label: 'tela serve', icon: 'server', group: '接入与服务' },
  { k: 'video', label: '视频模型', icon: 'film', group: '模型与引擎' },
  { k: 'image', label: '图片模型', icon: 'image', group: '模型与引擎' },
  { k: 'engine', label: '生图引擎', icon: 'palette', group: '模型与引擎' },
  { k: 'paths', label: '路径与输出', icon: 'folder', group: '输出与维护' },
  { k: 'upgrade', label: 'Tela 升级', icon: 'download', group: '输出与维护' },
]
const tabGroups = computed(() => {
  const out: { name: string; items: typeof TABS }[] = []
  for (const t of TABS) {
    const g = out.find(x => x.name === t.group)
    if (g) g.items.push(t)
    else out.push({ name: t.group, items: [t] })
  }
  return out
})
/** 兼容旧链接：?tab=models 映射到「视频模型」，其余旧 tab 名保持不变 */
function normalizeTab(raw: string): Tab | null {
  if (raw === 'models') return 'video'
  return TABS.some(x => x.k === raw) ? raw as Tab : null
}
function selectTab(k: Tab) {
  tab.value = k
  router.replace({ query: { ...route.query, tab: k } })
}
const tab = ref<Tab>('llm')
watch(() => route.query.tab, (t) => {
  const raw = String(t || '')
  const v = normalizeTab(raw)
  if (v) tab.value = v
  if (raw === 'models') router.replace({ query: { ...route.query, tab: 'video' } })
}, { immediate: true })

/* ---------- LLM ---------- */
const llmForm = reactive({
  provider: 'sensenova', base_url: '', model: '', api_key: '',
  reasoning_effort: 'low', temperature: 0.8,
})
function syncLlmForm() {
  llmForm.provider = app.llm.provider || 'sensenova'
  llmForm.base_url = app.llm.base_url || ''
  llmForm.model = app.llm.model || ''
  llmForm.reasoning_effort = app.llm.reasoning_effort || 'low'
  llmForm.temperature = app.llm.temperature != null ? app.llm.temperature : 0.8
  llmForm.api_key = ''
}
function onProviderChange() {
  const p = app.llm.presets[llmForm.provider]
  if (p && p.base_url) llmForm.base_url = p.base_url
  if (p && p.model) llmForm.model = p.model
}
async function saveLlm() {
  try {
    await app.saveLlm({
      provider: llmForm.provider,
      base_url: llmForm.base_url.trim(),
      model: llmForm.model.trim(),
      api_key: llmForm.api_key.trim(),
      reasoning_effort: llmForm.reasoning_effort,
      temperature: parseFloat(String(llmForm.temperature)) || 0.8,
    })
    llmForm.api_key = ''
    toast('LLM 设置已保存', 'ok')
  } catch (e: any) { toast('保存失败：' + e.message, 'err') }
}
async function clearKey() {
  try { await app.saveLlm({ clear_key: true }); toast('已清除已存 Key', 'ok') }
  catch (e: any) { toast('清除失败：' + e.message, 'err') }
}

/* ---------- 服务 ---------- */
const logText = ref('')
const logLoading = ref(false)
async function loadLog() {
  logLoading.value = true
  try {
    const d: any = await getRuntimeLogs(120)
    logText.value = d.text || '（日志为空）'
  } catch (e: any) { logText.value = '读取日志失败：' + e.message }
  finally { logLoading.value = false }
}
const phaseText = computed(() => {
  const p = app.server.phase
  if (p === 'ready') return app.server.health && app.server.health.jobs_in_progress ? '就绪 · 生成中' : '就绪'
  if (p === 'starting') return '正在加载权重…'
  if (p === 'failed') return '启动失败'
  return '未连接 / 已停止'
})
const vramText = computed(() => {
  const h = app.server.health
  if (!h || !h.vram_total_mb) return '—'
  return ((h.vram_total_mb - h.vram_free_mb) / 1024).toFixed(1) + ' / ' + (h.vram_total_mb / 1024).toFixed(1) + ' GB'
})
const telaVersion = computed(() => app.server.telaVersion || (app.server.health && app.server.health.version) || '')
const telaAbi = computed(() => {
  const a = app.server.telaAbi !== '' && app.server.telaAbi !== undefined && app.server.telaAbi !== null
    ? app.server.telaAbi
    : (app.server.health && app.server.health.abi_version)
  return (a === '' || a === undefined || a === null) ? '' : String(a)
})

/* ---------- 配置（模型 / 路径） ---------- */
const cfgForm = reactive({
  output_dir: '', archive_dir: '', tela_exe: '', listen: '', api_key: '', audio_soft: false,
  engine_dir: '', model_dir: '', workspace_dir: '',
  video_ck: '', video_args: '', image_ck: '', image_args: '',
})
const resolvedPaths = ref<Record<string, string>>({})
const configPath = ref('')
const ckpts = ref<string[]>([])
const loras = ref<any[]>([])
const modelInfo = ref<any>(null)
const modelLoading = ref(false)
const videoMissingFiles = computed<any[]>(() => {
  const missing = modelInfo.value && modelInfo.value.video && modelInfo.value.video.missing
  return Array.isArray(missing) ? missing.filter((x: any) => x && x.want) : []
})
const loadingCfg = ref(false)
const saveState = ref<'idle' | 'saving' | 'saved' | 'error'>('idle')
let saveTimer: number | null = null
let saveSeq = 0

const videoCkOptions = computed(() => {
  const arr = ckpts.value.slice()
  if (cfgForm.video_ck && !arr.includes(cfgForm.video_ck)) arr.unshift(cfgForm.video_ck)
  return arr
})
const imageCkOptions = computed(() => {
  const arr = ckpts.value.slice()
  if (cfgForm.image_ck && !arr.includes(cfgForm.image_ck)) arr.unshift(cfgForm.image_ck)
  return arr
})

const videoArgs = reactive<VideoArgs>(parseVideoArgs(''))
const imageArgs = reactive<ImageArgs>(parseImageArgs(''))
const videoExtra = ref('')
const imageExtra = ref('')

const saveStateText = computed(() => {
  if (loadingCfg.value) return '读取中…'
  if (saveState.value === 'saving') return '保存中…'
  if (saveState.value === 'saved') return '已自动保存'
  if (saveState.value === 'error') return '保存失败'
  return '改动即自动保存'
})

function syncStructuredFromConfig() {
  const va = parseVideoArgs(cfgForm.video_args)
  Object.assign(videoArgs, va)
  videoArgs.loras = va.loras.map(x => ({ ...x }))
  videoArgs.rest = va.rest.slice()
  videoExtra.value = joinArgTokens(va.rest)
  const ia = parseImageArgs(cfgForm.image_args)
  Object.assign(imageArgs, ia)
  imageArgs.rest = ia.rest.slice()
  imageExtra.value = joinArgTokens(ia.rest)
}
function composeVideoNow() {
  videoArgs.rest = splitArgTokens(videoExtra.value)
  cfgForm.video_args = composeVideoArgs(videoArgs)
}
function composeImageNow() {
  imageArgs.rest = splitArgTokens(imageExtra.value)
  cfgForm.image_args = composeImageArgs(imageArgs)
}
function scheduleModelsSave(delay = 450) {
  if (loadingCfg.value) return
  saveState.value = 'saving'
  if (saveTimer) window.clearTimeout(saveTimer)
  saveTimer = window.setTimeout(() => { saveTimer = null; saveModels(true) }, delay)
}
function onVideoArgChange() {
  composeVideoNow()
  scheduleModelsSave(200)
}
function onVideoExtraInput() {
  composeVideoNow()
  scheduleModelsSave(650)
}
function onImageArgChange() {
  composeImageNow()
  scheduleModelsSave(200)
}
function onImageExtraInput() {
  composeImageNow()
  scheduleModelsSave(650)
}
function loraOptions(cur: string) {
  const items = loras.value.slice()
  if (cur && !items.some(x => x.name === cur)) items.unshift({ name: cur, bytes: 0, kind: 'video', missing: true })
  return items
}
function loraOptionLabel(x: any) {
  const size = x.bytes ? ' · ' + fmtBytes(x.bytes) : (x.missing ? ' · 未找到文件' : '')
  const tag = x.kind === 'video' ? ' · H3' : ''
  return x.name + size + tag
}
function addLora() {
  const used = new Set((videoArgs.loras || []).map(x => x.name))
  const pick = loras.value.find(x => x.kind === 'video' && !used.has(x.name))
    || loras.value.find(x => !used.has(x.name))
  if (!videoArgs.loras) videoArgs.loras = []
  videoArgs.loras.push({ name: pick ? pick.name : '', strength: 1, mode: 'branch' })
  composeVideoNow()
  scheduleModelsSave(120)
}
function removeLora(i: number) {
  videoArgs.loras.splice(i, 1)
  composeVideoNow()
  scheduleModelsSave(120)
}
function onLoraChange() {
  composeVideoNow()
  scheduleModelsSave(180)
}

const imgEngine = reactive({
  provider: 'comfyui', base_url: '', model: '', text_encoder: '', vae: '',
  steps: 8, cfg: 1.0, sampler: 'res_multistep', scheduler: 'simple', shift: 3, timeout: 300,
})
const comfyTesting = ref(false)
const comfyStatus = ref<any>(null)
const comfyErr = ref('')
function syncImgEngine(c: any) {
  imgEngine.provider = (c && c.image_provider === 'tela') ? 'tela' : 'comfyui'
  const k = (c && c.comfyui) || {}
  imgEngine.base_url = k.base_url || 'http://127.0.0.1:8001'
  imgEngine.model = k.model || 'z_image_turbo_int8_convrot.safetensors'
  imgEngine.text_encoder = k.text_encoder || 'qwen_3_4b_fp8_mixed.safetensors'
  imgEngine.vae = k.vae || 'ae.safetensors'
  imgEngine.steps = k.steps != null ? k.steps : 8
  imgEngine.cfg = k.cfg != null ? k.cfg : 1.0
  imgEngine.sampler = k.sampler || 'res_multistep'
  imgEngine.scheduler = k.scheduler || 'simple'
  imgEngine.shift = k.shift != null ? k.shift : 3
  imgEngine.timeout = k.timeout != null ? k.timeout : 300
}
async function testComfy() {
  comfyTesting.value = true
  comfyErr.value = ''
  try {
    const d: any = await apiComfyStatus(imgEngine.base_url.trim())
    comfyStatus.value = d
    if (d.ok) {
      toast(`ComfyUI 已连接${d.version ? ' · v' + d.version : ''}${d.device ? ' · ' + d.device : ''}`, 'ok')
      if (d.comfyui) {
        // 服务端返回实际生效的 z-image 模板参数，回填只读缺省
        imgEngine.model = d.comfyui.model || imgEngine.model
        imgEngine.text_encoder = d.comfyui.text_encoder || imgEngine.text_encoder
        imgEngine.vae = d.comfyui.vae || imgEngine.vae
      }
    } else {
      comfyErr.value = d.error || '连接失败'
    }
  } catch (e: any) { comfyErr.value = e.message; comfyStatus.value = null }
  finally { comfyTesting.value = false }
}
async function saveEngine() {
  try {
    await patchSettings({
      image_provider: imgEngine.provider,
      comfyui: {
        base_url: imgEngine.base_url.trim(),
        model: imgEngine.model.trim(),
        text_encoder: imgEngine.text_encoder.trim(),
        vae: imgEngine.vae.trim(),
        steps: Number(imgEngine.steps) || 8,
        cfg: Number(imgEngine.cfg) || 1.0,
        sampler: imgEngine.sampler.trim() || 'res_multistep',
        scheduler: imgEngine.scheduler.trim() || 'simple',
        shift: Number(imgEngine.shift) || 3,
        timeout: Number(imgEngine.timeout) || 300,
      },
    })
    await app.refreshServer()
    toast(`生图引擎已保存：${imgEngine.provider === 'comfyui' ? 'ComfyUI · z-image' : 'Tela 本地 · Ideogram 4.6'}`, 'ok')
  } catch (e: any) { toast('保存失败：' + e.message, 'err') }
}

async function loadConfig() {
  loadingCfg.value = true
  try {
    const d: any = await getSettings()
    const c = d.config || {}
    syncImgEngine(c)
    configPath.value = d.config_path || ''
    cfgForm.output_dir = c.output_dir || ''
    cfgForm.archive_dir = c.archive_dir || ''
    cfgForm.tela_exe = c.tela_exe || ''
    cfgForm.listen = c.listen || ''
    const p = c.paths || {}
    cfgForm.engine_dir = p.engine || ''
    cfgForm.model_dir = p.models || ''
    cfgForm.workspace_dir = p.workspace || ''
    resolvedPaths.value = d.resolved || {}
    cfgForm.api_key = ''
    cfgForm.audio_soft = !!c.audio_soft
    const ms = c.models || {}
    cfgForm.video_ck = (ms.video && ms.video.checkpoint) || ''
    cfgForm.video_args = (ms.video && ms.video.extra_args) || ''
    cfgForm.image_ck = (ms.image && ms.image.checkpoint) || ''
    cfgForm.image_args = (ms.image && ms.image.extra_args) || ''
    syncStructuredFromConfig()
    saveState.value = 'idle'
  } catch (e: any) { toast('读取配置失败：' + e.message, 'err') }
  finally { loadingCfg.value = false }
}
async function loadCkpts() {
  try {
    const d: any = await getCheckpoints()
    ckpts.value = (d.data || []).map((x: any) => x.name)
  } catch {}
}
async function loadLoras() {
  try {
    const r: any = await getLoras()
    loras.value = (r && r.loras) || []
  } catch { loras.value = loras.value || [] }
}
async function loadModelInfo() {
  modelLoading.value = true
  try {
    modelInfo.value = await getModels()
  } catch {}
  finally { modelLoading.value = false }
}
async function saveModels(auto = false) {
  if (saveTimer) { window.clearTimeout(saveTimer); saveTimer = null }
  composeVideoNow()
  composeImageNow()
  const seq = ++saveSeq
  saveState.value = 'saving'
  try {
    await patchSettings({
      models: {
        video: { checkpoint: cfgForm.video_ck, extra_args: cfgForm.video_args },
        image: { checkpoint: cfgForm.image_ck, extra_args: cfgForm.image_args },
      },
    })
    if (seq === saveSeq) saveState.value = 'saved'
    await app.refreshServer()
    if (!auto) toast('模型配置已保存；重启 tela serve 后生效', 'ok')
  } catch (e: any) {
    if (seq === saveSeq) saveState.value = 'error'
    toast('保存失败：' + e.message, 'err')
  }
}
async function savePaths() {
  try {
    const body: any = {
      output_dir: cfgForm.output_dir,
      archive_dir: cfgForm.archive_dir,
      listen: cfgForm.listen,
      audio_soft: cfgForm.audio_soft,
      paths: {
        engine: cfgForm.engine_dir.trim(),
        models: cfgForm.model_dir.trim(),
        workspace: cfgForm.workspace_dir.trim(),
      },
    }
    if (cfgForm.api_key.trim()) body.api_key = cfgForm.api_key.trim()
    const r: any = await patchSettings(body)
    if (r && r.resolved) resolvedPaths.value = r.resolved
    cfgForm.api_key = ''
    await loadConfig()
    await app.refreshServer()
    toast('设置已保存', 'ok')
  } catch (e: any) { toast('保存失败：' + e.message, 'err') }
}

onMounted(async () => {
  syncLlmForm()
  await app.loadLlm()
  syncLlmForm()
  await app.refreshServer()
  await loadConfig()
  loadCkpts()
  loadLoras()
  loadModelInfo()
  if (tab.value === 'server') loadLog()
  if (tab.value === 'upgrade') app.refreshUpdate(false, true).catch(() => {})
})
watch(tab, (t) => {
  if (t === 'server') loadLog()
  if (t === 'video' || t === 'image') { loadLoras(); loadModelInfo() }
  if (t === 'upgrade') app.refreshUpdate(false, true).catch(() => {})
})
onBeforeUnmount(() => {
  if (saveTimer) {
    window.clearTimeout(saveTimer); saveTimer = null
    if (!loadingCfg.value) saveModels(true)
  }
})
</script>

<template>
  <div class="page">
    <PageHeader title="设置" sub="按分区配置 LLM、tela serve、视频 / 图片模型、生图引擎与输出。长表单参数改动会自动保存。">
      <template #actions>
        <span class="hint" style="margin:0" v-if="configPath">配置文件：{{ configPath }}</span>
      </template>
    </PageHeader>

    <div class="settings-grid">
      <div class="settings-nav">
        <template v-for="g in tabGroups" :key="g.name">
          <div class="settings-nav-title">{{ g.name }}</div>
          <button v-for="t in g.items" :key="t.k" :class="{ on: tab === t.k }" @click="selectTab(t.k)">
            <Icon :name="t.icon" :size="15" />{{ t.label }}
            <span v-if="t.k === 'upgrade' && app.update.has_update" class="tag acc" style="margin-left:auto">新版本</span>
          </button>
        </template>
      </div>

      <div>
        <!-- ============ LLM ============ -->
        <div v-if="tab === 'llm'" class="card">
          <div class="card-head">
            <span class="card-title">LLM 接入（编剧 / 分镜师的大脑）</span>
            <span class="grow"></span>
            <span class="pill" :class="app.llm.provider === 'mock' ? 'info' : (app.llm.has_key ? 'ok' : 'err')">
              {{ app.llm.provider === 'mock' ? 'Mock 测试模式' : (app.llm.has_key ? '已配置 Key · 尾号 ' + app.llm.key_tail : '未配置 Key') }}
            </span>
          </div>

          <div class="llm-preset-row">
            <button v-for="(p, k) in app.llm.presets" :key="k" class="chip" :class="{ on: llmForm.provider === k }"
                    @click="llmForm.provider = String(k); onProviderChange()">{{ p.label }}</button>
          </div>

          <div class="field">
            <label class="lbl">服务商</label>
            <select class="inp" v-model="llmForm.provider" @change="onProviderChange">
              <option value="sensenova">商汤 SenseNova（sensenova-6.9-flash · 多模态，线上）</option>
              <option value="custom">自定义（OpenAI 兼容：DeepSeek / 硅基流动 / Ollama…）</option>
              <option value="mock">Mock 测试（不出网，返回内置样例）</option>
            </select>
          </div>
          <div class="field">
            <label class="lbl">Base URL</label>
            <input class="inp" v-model="llmForm.base_url" placeholder="https://token.sensenova.cn/v1" />
            <div class="hint">OpenAI 兼容地址，后端自动拼接 /chat/completions</div>
          </div>
          <div class="field">
            <label class="lbl">模型名</label>
            <input class="inp" v-model="llmForm.model" placeholder="sensenova-6.9-flash" />
          </div>
          <div class="field">
            <label class="lbl">API Key <span v-if="app.llm.key_tail" class="faint">（已存尾号 {{ app.llm.key_tail }}）</span></label>
            <input class="inp" type="password" v-model="llmForm.api_key" placeholder="留空 = 沿用已保存的 Key" autocomplete="new-password" />
            <div class="hint">Key 存在本机项目目录 config/studio.json，不进浏览器</div>
          </div>
          <div class="story-two" style="gap:10px">
            <div class="field">
              <label class="lbl">思考强度 reasoning_effort</label>
              <select class="inp" v-model="llmForm.reasoning_effort">
                <option value="low">low · 轻思考，出字快（推荐）</option>
                <option value="none">none · 关闭思考，最快</option>
                <option value="high">high · 增强思考</option>
                <option value="max">max · 深度思考，最慢</option>
              </select>
            </div>
            <div class="field">
              <label class="lbl">温度 temperature（0 更稳，1 更放开；商汤上限 1）</label>
              <input class="inp" type="number" step="0.1" min="0" max="1" v-model.number="llmForm.temperature" />
            </div>
          </div>
          <div class="row" style="margin-top:4px">
            <button class="btn primary" @click="saveLlm"><Icon name="check" :size="14" />保存 LLM 设置</button>
            <button class="btn danger" @click="clearKey">清除已存 Key</button>
          </div>
        </div>

        <!-- ============ 服务 ============ -->
        <template v-else-if="tab === 'server'">
          <div class="card">
            <div class="card-head">
              <span class="card-title">tela serve 服务</span>
              <span class="grow"></span>
              <button class="btn sm" @click="app.refreshServer()"><Icon name="refresh" :size="13" />刷新状态</button>
            </div>
            <div class="param-grid">
              <div class="field"><label class="lbl">状态</label><div><i class="dot" :class="app.server.phase === 'ready' ? 'on' : (app.server.phase === 'starting' ? 'busy' : 'off')" style="margin-right:6px"></i>{{ phaseText }}</div></div>
              <div class="field"><label class="lbl">显卡 / 版本</label><div>{{ (app.server.health && app.server.health.gpu) || '—' }} <span class="muted" v-if="telaVersion">· Tela v{{ telaVersion }}<template v-if="telaAbi"> · ABI v{{ telaAbi }}</template></span></div></div>
              <div class="field"><label class="lbl">显存</label><div class="mono">{{ vramText }}</div></div>
              <div class="field"><label class="lbl">队列 / 进行中</label><div class="mono">{{ app.server.health ? (app.server.health.jobs_queued || 0) + ' / ' + (app.server.health.jobs_in_progress || 0) : '—' }}</div></div>
              <div class="field" style="grid-column:1/-1"><label class="lbl">当前加载模型</label>
                <div class="mono small">{{ app.server.model && app.server.model.checkpoint ? app.server.model.checkpoint : '—' }} <span class="muted">（{{ app.server.model && app.server.model.mode === 'image' ? '图片模型' : '视频模型' }}）</span></div>
              </div>
            </div>
            <div v-if="app.server.error" class="hint" style="color:var(--err)">{{ app.server.error }}</div>
            <div class="row" style="margin-top:6px">
              <button v-if="app.server.phase !== 'ready'" class="btn primary" @click="app.startServer()"><Icon name="power" :size="14" />启动</button>
              <button class="btn" @click="app.stopServer()"><Icon name="stop" :size="14" />停止</button>
              <button class="btn" @click="app.restartServer()"><Icon name="refresh" :size="14" />重启（重新读配置）</button>
            </div>
          </div>
          <div class="card">
            <div class="card-head">
              <span class="card-title">服务日志（最后 120 行）</span>
              <span class="grow"></span>
              <button class="btn sm" :disabled="logLoading" @click="loadLog"><Icon name="refresh" :size="13" />刷新</button>
            </div>
            <pre class="rawbox" style="max-height:340px">{{ logText || '点「刷新」读取…' }}</pre>
          </div>
        </template>

        <!-- ============ 生图引擎 ============ -->
        <template v-else-if="tab === 'engine'">
          <div class="card">
            <div class="card-head">
              <span class="card-title">生图引擎（资产「生图」/ 工作台图片生成走哪条通道）</span>
              <span class="grow"></span>
              <span class="pill" :class="imgEngine.provider === 'comfyui' ? 'ok' : 'info'">
                当前：{{ imgEngine.provider === 'comfyui' ? 'ComfyUI · z-image' : 'Tela · Ideogram 4.6' }}
              </span>
            </div>
            <div class="row" style="gap:8px;flex-wrap:wrap;margin-bottom:10px">
              <button class="chip" :class="{ on: imgEngine.provider === 'comfyui' }" @click="imgEngine.provider = 'comfyui'">
                ComfyUI · z-image（默认 · 快 · 不占 tela serve 显存）
              </button>
              <button class="chip" :class="{ on: imgEngine.provider === 'tela' }" @click="imgEngine.provider = 'tela'">
                Tela 本地 · Ideogram 4.6（支持参考图与 --lora）
              </button>
            </div>
            <div class="hint" style="margin:0 0 10px">
              ComfyUI 通道是纯文生图（不支持参考图）；参考图 /「拿主图再生成」需要选 Tela · Ideogram（tela serve 要加载图片模型）。两条通道同一时间只跑一个生图任务；视频任务进行中会拒绝提交（共用显卡）。
            </div>

            <template v-if="imgEngine.provider === 'comfyui'">
              <div class="story-two" style="gap:10px">
                <div class="field">
                  <label class="lbl">ComfyUI 地址 base_url</label>
                  <div class="row" style="gap:8px">
                    <input class="inp grow" v-model="imgEngine.base_url" placeholder="http://127.0.0.1:8001" />
                    <button class="btn sm" :disabled="comfyTesting" @click="testComfy">
                      <span v-if="comfyTesting" class="spin"></span><Icon v-else name="link" :size="13" />测试连接
                    </button>
                  </div>
                </div>
                <div class="field">
                  <label class="lbl">z-image 采样步数 steps / cfg</label>
                  <div class="row" style="gap:8px">
                    <input class="inp" type="number" min="1" max="30" style="width:92px" v-model.number="imgEngine.steps" />
                    <input class="inp" type="number" step="0.1" style="width:92px" v-model.number="imgEngine.cfg" />
                  </div>
                </div>
              </div>
              <div class="story-two" style="gap:10px">
                <div class="field">
                  <label class="lbl">sampler / scheduler</label>
                  <div class="row" style="gap:8px">
                    <input class="inp" style="width:150px" v-model="imgEngine.sampler" placeholder="res_multistep" />
                    <input class="inp" style="width:120px" v-model="imgEngine.scheduler" placeholder="simple" />
                  </div>
                </div>
                <div class="field">
                  <label class="lbl">shift / 超时 timeout（秒）</label>
                  <div class="row" style="gap:8px">
                    <input class="inp" type="number" step="0.1" style="width:92px" v-model.number="imgEngine.shift" />
                    <input class="inp" type="number" min="30" max="1800" style="width:92px" v-model.number="imgEngine.timeout" />
                  </div>
                </div>
              </div>
              <div class="story-two" style="gap:10px">
                <div class="field">
                  <label class="lbl">扩散模型 model（models/diffusion_models）</label>
                  <input class="inp" v-model="imgEngine.model" placeholder="z_image_turbo_int8_convrot.safetensors" />
                </div>
                <div class="field">
                  <label class="lbl">文本编码器 text_encoder / VAE</label>
                  <div class="row" style="gap:8px">
                    <input class="inp grow" v-model="imgEngine.text_encoder" placeholder="qwen_3_4b_fp8_mixed.safetensors" />
                    <input class="inp" style="width:130px" v-model="imgEngine.vae" placeholder="ae.safetensors" />
                  </div>
                </div>
              </div>
              <div v-if="comfyStatus && comfyStatus.ok" class="hint" style="margin:0 0 8px;color:var(--ok)">
                ✓ 已连接 {{ comfyStatus.url }} · ComfyUI v{{ comfyStatus.version || '?' }}
                <template v-if="comfyStatus.vram_total"> · 显存 {{ ((comfyStatus.vram_total - (comfyStatus.vram_free || 0)) / 1024).toFixed(1) }} / {{ (comfyStatus.vram_total / 1024).toFixed(1) }} GB 已用</template>
                <template v-if="comfyStatus.device"> · {{ comfyStatus.device }}</template>
              </div>
              <div v-if="comfyErr" class="hint" style="margin:0 0 8px;color:var(--err)">✗ {{ comfyErr }}（确认 ComfyUI Desktop / 8001 端口已启动）</div>
              <div class="hint" style="margin:0 0 8px">提示：z-image int8 常驻约 5.9GB 显存；如果 tela serve 正加载着视频模型（约 7GB），可能显存不足，先在「tela serve 服务」里停止或等它空闲。</div>
            </template>
            <div v-else class="hint" style="margin:0 0 10px">
              Tela 本地通道：需要 tela serve 加载 Ideogram 图片模型（在「片场」页切到图片生成时确认加载）。支持最多 4 张参考图（含「拿主图再生成」）。「图片模型」分区的「其它启动参数」里的 `--lora 文件名:权重:fold` 或 `:branch` 就是图片 LoRA 参数。
            </div>

            <div class="row">
              <button class="btn primary" @click="saveEngine"><Icon name="check" :size="14" />保存生图引擎</button>
              <span class="hint" style="margin:0">保存后立即生效（生图不需要重启 tela serve；切到 Tela 通道时需 tela serve 已加载 Ideogram）</span>
            </div>
          </div>
        </template>

        <!-- ============ 视频模型 ============ -->
        <template v-else-if="tab === 'video'">
          <div class="card">
            <div class="card-head">
              <span class="card-title">视频模型（视频生成 · H3）</span>
              <span class="grow"></span>
              <button class="btn sm ghost" :disabled="modelLoading" @click="loadModelInfo(); loadLoras()"><Icon name="refresh" :size="13" />刷新组件状态</button>
            </div>
            <div class="field">
              <label class="lbl param-label">checkpoint <i>主模型权重</i>
                <HelpTip text="要加载的视频主模型权重文件（如 minimax-h3-ref2va-int4.safetensors）。切换视频 / 图片模型时，会按这里的 checkpoint 与启动参数重启 tela serve。" />
              </label>
              <select class="inp" v-model="cfgForm.video_ck" @change="scheduleModelsSave(120)">
                <option value="">（未选择）</option>
                <option v-for="n in videoCkOptions" :key="n" :value="n">{{ n }}</option>
              </select>
            </div>
            <div class="param-grid">
              <div class="field">
                <label class="lbl param-label">DiT 量化 <i>--quant dit</i>
                  <HelpTip text="视频主模型 DiT 的计算精度。w4a8＝4bit 权重 × 8bit 激活，INT4 量化权重（当前 minimax-h3-ref2va-int4）推荐用它；int8 配 INT8 权重；bf16 是原始精度最慢；nvfp4 / nvfp4a8 仅 Blackwell 显卡有意义。选「自动」则不传该参数，由 tela 按权重文件自行判断（INT4 权重会自动用 w4a8）。" />
                </label>
                <select class="inp" v-model="videoArgs.dit" @change="onVideoArgChange">
                  <option value="">自动（按权重判断）</option>
                  <option value="w4a8">w4a8 · 4bit 权重 × 8bit 激活</option>
                  <option value="int8">int8 · 8bit 权重</option>
                  <option value="w4a4">w4a4 · 4bit 权重 × 4bit 激活</option>
                  <option value="nvfp4">nvfp4 · Blackwell 原生 FP4</option>
                  <option value="nvfp4a8">nvfp4a8 · FP4 权重 + 8bit 激活</option>
                  <option value="bf16">bf16 · 原始精度（最慢）</option>
                </select>
              </div>
              <div class="field">
                <label class="lbl param-label">Spark 稀疏注意力 <i>--spark</i>
                  <HelpTip text="Spark 稀疏注意力加速开关。开启（on）后跳过大部分不重要的注意力块，长视频 / 多参考图时提速明显，官方建议视频生成常开；关闭（off）是稠密注意力，最稳但更慢。选「默认」则不写该参数（显式传了 --checkpoint 时默认不开启）。" />
                </label>
                <select class="inp" v-model="videoArgs.spark" @change="onVideoArgChange">
                  <option value="">默认（不指定）</option>
                  <option value="on">开启 on（推荐）</option>
                  <option value="off">关闭 off（稠密注意力）</option>
                </select>
              </div>
              <div class="field">
                <label class="lbl param-label">显存预算 <i>--vram-budget</i>
                  <HelpTip text="限制 tela 最多使用多少显存（GB）。8G 显存填 7，16G 可填 12~14：越接近物理显存，常驻显存的权重越多、越快；显存不够时 tela 会把部分层流式换入内存，变慢但不容易爆显存。留空＝自动，由 tela 自行判断。" />
                </label>
                <span class="unit"><input class="inp" type="number" min="1" max="96" step="0.5" placeholder="自动" v-model="videoArgs.vram" @change="onVideoArgChange" /><em>GB</em></span>
              </div>
              <div class="field">
                <label class="lbl param-label">内存预算 <i>--ram-budget · 可空</i>
                  <HelpTip text="显存不足时，允许 tela 最多借用多少系统内存（GB）来流式存放权重。留空＝自动；机器内存较小（如 16G）或同时开很多程序时，建议明确填 8~16 防止把系统内存占满。" />
                </label>
                <span class="unit"><input class="inp" type="number" min="1" max="256" step="1" placeholder="自动" v-model="videoArgs.ram" @change="onVideoArgChange" /><em>GB</em></span>
              </div>
            </div>
            <details class="settings-fold" :open="videoArgs.loras.filter(l => l.name).length > 0">
              <summary>LoRA 适配器与其它启动参数 <span class="muted small">（已配置 {{ videoArgs.loras.filter(l => l.name).length }} 个 LoRA）</span></summary>
              <div class="fold-body">
            <div class="field">
              <label class="lbl param-label">LoRA 适配器 <i>--lora · 可叠加多个</i>
                <HelpTip text="LoRA 按「文件 : 强度 : 模式」传给 --lora。模式：branch＝运行时分支，INT4/NVFP4 量化权重选它（当前 AnyFlow 4 步 LoRA 用 branch）；fold＝折叠进权重，INT8/BF16 权重选它（启动慢但推理快）；ref＝参考行分支，仅 codec 类 LoRA 用；自动＝不写模式由 tela 判断。强度 1.0 为原强度，常调 0.6~1.2。点「＋ 添加 LoRA」可再叠一个，已装的 LoRA 从下拉里选（自动扫描模型目录 loras\\）。" />
              </label>
              <div class="lora-list">
                <div v-for="(lr, i) in videoArgs.loras" :key="i" class="lorarow">
                  <select class="inp" v-model="lr.name" title="LoRA 文件" @change="onLoraChange">
                    <option value="">（不加载）</option>
                    <option v-for="x in loraOptions(lr.name)" :key="x.name" :value="x.name">{{ loraOptionLabel(x) }}</option>
                  </select>
                  <input class="inp" type="number" step="0.05" min="0" max="3" title="强度（1.0 为原强度）" v-model.number="lr.strength" @change="onLoraChange" />
                  <select class="inp" v-model="lr.mode" title="加载方式" @change="onLoraChange">
                    <option value="">自动</option>
                    <option value="branch">branch</option>
                    <option value="fold">fold</option>
                    <option value="ref">ref</option>
                  </select>
                  <button class="btn sm ghost" type="button" title="移除这条 LoRA" @click="removeLora(i)"><Icon name="x" :size="13" /></button>
                </div>
                <div v-if="!videoArgs.loras.length" class="loraempty">未加载 LoRA（纯底模生成）。点下方按钮可添加模型目录里已下载的 LoRA。</div>
              </div>
              <div><button class="btn sm" type="button" @click="addLora"><Icon name="plus" :size="13" />添加 LoRA</button></div>
            </div>
            <div class="field">
              <label class="lbl param-label">其它启动参数 <i>原样追加到命令行末尾</i>
                <HelpTip text="没拆成上面表单的 tela serve 启动参数，按空格分隔原样拼接。例如：--preset anyflow2-ref2va、--text-encoder xxx.safetensors、--cuda-graph on、--preload-codecs off。一般留空即可。" />
              </label>
              <input class="inp mono" v-model="videoExtra" @input="onVideoExtraInput" placeholder="留空即可；例：--cuda-graph on --spark-topk 0.15" />
            </div>
              </div>
            </details>

            <details class="settings-fold" :open="!!(modelInfo && modelInfo.video && !modelInfo.video.ready)">
              <summary>视频模型组件状态
                <span class="muted small" v-if="modelLoading">· 检查中…</span>
                <span class="small" v-else-if="modelInfo && modelInfo.video" :style="{ color: modelInfo.video.ready ? 'var(--ok)' : 'var(--warn)' }">
                  · {{ modelInfo.video.ready ? '组件就绪' : '缺少文件 / 未配置' }}
                </span>
              </summary>
              <div class="fold-body">
              <div v-if="modelInfo && modelInfo.video" class="model-stack">
                <div v-for="x in modelInfo.video.stack" :key="x.key" class="stack-item" :class="x.ok ? 'ok' : 'bad'">
                  {{ x.ok ? '✓' : '✗' }} {{ x.subdir }}\{{ x.want || '（未选择模型）' }}<template v-if="x.size"> · {{ x.size }}</template>
                </div>
                <div v-if="!modelInfo.video.ready" class="hint" style="color:var(--warn);flex-basis:100%;margin:2px 0 0">
                  <div>{{ modelInfo.video.error }}</div>
                  <div v-if="modelInfo.video.root">模型目录：<span class="mono">{{ modelInfo.video.root }}</span></div>
                  <div v-for="m in videoMissingFiles" :key="m.key" style="margin-top:4px">
                    <div>
                      {{ m.role }}：<span class="mono">{{ m.subdir }}\{{ m.want }}</span>
                      <a v-if="m.hf_url" :href="m.hf_url" target="_blank" rel="noopener noreferrer" style="margin-left:6px">去 Hugging Face 下载</a>
                    </div>
                    <div class="mono small muted" style="word-break:break-all">放到：{{ m.target }}</div>
                  </div>
                  <div v-if="!modelInfo.video.configured" class="small" style="margin-top:4px">请先下载模型文件，再在上方 checkpoint 中选择。</div>
                </div>
              </div>
              <div v-else class="hint">尚未读取组件状态（点右上角「刷新组件状态」）</div>
              </div>
            </details>
            <div class="save-bar">
              <button class="btn primary" @click="saveModels()"><Icon name="check" :size="14" />保存模型配置</button>
              <span class="hint" style="margin:0">参数改动会自动保存；点「tela serve → 重启」后生效</span>
              <span class="grow"></span>
              <span class="pill" :class="saveState === 'error' ? 'err' : (saveState === 'saved' ? 'ok' : '')">{{ saveStateText }}</span>
            </div>
          </div>
        </template>

        <!-- ============ 图片模型 ============ -->
        <template v-else-if="tab === 'image'">
          <div class="card">
            <div class="card-head">
              <span class="card-title">图片模型（图片生成 · Ideogram 4.6）</span>
              <span class="grow"></span>
              <button class="btn sm ghost" :disabled="modelLoading" @click="loadModelInfo(); loadLoras()"><Icon name="refresh" :size="13" />刷新组件状态</button>
            </div>
            <div class="field">
              <label class="lbl param-label">checkpoint <i>主模型权重</i>
                <HelpTip text="图片主模型权重文件（ideogram_4.6_int8_convrot.safetensors）。切换到图片模式时按这里的配置重启 tela serve；还要同时放好文本编码器 qwen3vl_8b_int8_convrot.safetensors 和 flux2-vae.safetensors，下方会显示组件状态。" />
              </label>
              <select class="inp" v-model="cfgForm.image_ck" @change="scheduleModelsSave(120)">
                <option value="">（未选择）</option>
                <option v-for="n in imageCkOptions" :key="n" :value="n">{{ n }}</option>
              </select>
            </div>
            <div class="param-grid">
              <div class="field">
                <label class="lbl param-label">采样步数 <i>--steps</i>
                  <HelpTip text="去噪采样步数。Ideogram 4.6 官方推荐 12 步（默认 12）；调大更慢、细节提升很小，超过 16 步收益基本没有。" />
                </label>
                <input class="inp" type="number" min="1" max="100" step="1" placeholder="12" v-model="imageArgs.steps" @change="onImageArgChange" />
              </div>
              <div class="field">
                <label class="lbl param-label">采样器 <i>--sampler</i>
                  <HelpTip text="Ideogram 4.6 是 CFG-free 模型，只支持 euler 采样器（官方预设就是 euler）。留空和选 euler 等价。" />
                </label>
                <select class="inp" v-model="imageArgs.sampler" @change="onImageArgChange">
                  <option value="">默认（euler）</option>
                  <option value="euler">euler</option>
                </select>
              </div>
              <div class="field">
                <label class="lbl param-label">DiT 量化 <i>--quant dit</i>
                  <HelpTip text="图片主模型 DiT 精度：int8 对应 ideogram_4.6_int8_convrot.safetensors（9GB，推荐，官方默认）；bf16 需要 ideogram_4.6_bf16.safetensors（18GB，质量上限但慢很多）。选「自动」由 tela 按权重判断。" />
                </label>
                <select class="inp" v-model="imageArgs.dit" @change="onImageArgChange">
                  <option value="">自动</option>
                  <option value="int8">int8</option>
                  <option value="bf16">bf16</option>
                </select>
              </div>
              <div class="field">
                <label class="lbl param-label">文本编码器 <i>--quant text</i>
                  <HelpTip text="文本编码器 Qwen3-VL-8B 的精度：int8 需要 qwen3vl_8b_int8_convrot.safetensors（8.8GB，推荐）；bf16 需要 qwen3vl_8b_bf16.safetensors（16.4GB，显存和耗时更大）。" />
                </label>
                <select class="inp" v-model="imageArgs.text" @change="onImageArgChange">
                  <option value="">自动</option>
                  <option value="int8">int8</option>
                  <option value="bf16">bf16</option>
                </select>
              </div>
              <div class="field">
                <label class="lbl param-label">显存预算 <i>--vram-budget</i>
                  <HelpTip text="限制 Ideogram 4.6 最多使用多少显存（GB）。8G 显存填 7，16G 可填 12~14；越低越省显存但越慢（tela 会流式换入权重）。留空＝自动。" />
                </label>
                <span class="unit"><input class="inp" type="number" min="1" max="96" step="0.5" placeholder="自动" v-model="imageArgs.vram" @change="onImageArgChange" /><em>GB</em></span>
              </div>
            </div>
            <div class="field">
              <label class="lbl param-label">其它启动参数 <i>原样追加到命令行末尾</i>
                <HelpTip text="没拆成上面表单的 tela serve 启动参数，原样拼接。例如 --vae flux2-vae.safetensors。注意 Ideogram 4.6 只允许 vae / snapback 两个 option，snapback 由每次生成请求自动控制（单图开、多图关），不要写在这里。" />
              </label>
              <input class="inp mono" v-model="imageExtra" @input="onImageExtraInput" placeholder="留空即可；例：--vae flux2-vae.safetensors" />
            </div>
            <details class="settings-fold" :open="!!(modelInfo && modelInfo.image && !modelInfo.image.ready)">
              <summary>图片模型组件状态
                <span class="muted small" v-if="modelLoading">· 检查中…</span>
                <span class="small" v-else-if="modelInfo && modelInfo.image" :style="{ color: modelInfo.image.ready ? 'var(--ok)' : 'var(--warn)' }">
                  · {{ modelInfo.image.ready ? '组件就绪' : '未下载完整' }}
                </span>
              </summary>
              <div class="fold-body">
              <div v-if="modelInfo && modelInfo.image" class="model-stack">
                <div v-for="x in modelInfo.image.stack" :key="x.key" class="stack-item" :class="x.ok ? 'ok' : 'bad'">
                  {{ x.ok ? '✓' : '✗' }} {{ x.subdir }}\{{ x.want }}
                </div>
                <div class="stack-item" :class="modelInfo.image.tokenizer_ok ? 'ok' : 'bad'">
                  {{ modelInfo.image.tokenizer_ok ? '✓' : '✗' }} qwen2-tokenizer（tela 自带）
                </div>
                <div v-if="!modelInfo.image.ready" class="hint" style="color:var(--warn);flex-basis:100%;margin:2px 0 0">
                  未下载完整：去 Hugging Face {{ modelInfo.image.hf_repo }} 下载后放到 {{ modelInfo.image.root }}
                  <div v-if="modelInfo.image.download_cmd" class="mono" style="margin-top:4px;word-break:break-all">{{ modelInfo.image.download_cmd }}</div>
                </div>
              </div>
              <div v-else class="hint">尚未读取组件状态（点右上角「刷新组件状态」）</div>
              </div>
            </details>
            <div class="hint" style="margin:0 0 8px">LoRA 支持：Ideogram 4.6 可在上方「其它启动参数」里追加 `--lora 文件名:1.0:fold`（或 `:branch`）。图片模型的 LoRA 目录与视频共用 loras\\。</div>
            <div class="save-bar">
              <button class="btn primary" @click="saveModels()"><Icon name="check" :size="14" />保存模型配置</button>
              <span class="hint" style="margin:0">参数改动会自动保存；切到 Tela 图片模型需重启 tela serve 后生效</span>
              <span class="grow"></span>
              <span class="pill" :class="saveState === 'error' ? 'err' : (saveState === 'saved' ? 'ok' : '')">{{ saveStateText }}</span>
            </div>
          </div>
        </template>

        <!-- ============ 路径与输出 ============ -->
        <template v-else-if="tab === 'paths'">
          <div class="card">
            <div class="card-head">
              <span class="card-title">路径与接口</span>
              <span class="grow"></span>
              <span class="hint" style="margin:0" v-if="configPath">配置文件：{{ configPath }}</span>
            </div>
            <div class="field">
              <label class="lbl">工作数据目录 paths.workspace</label>
              <input class="inp" v-model="cfgForm.workspace_dir" placeholder="workspace（相对项目根；也可填绝对路径）" />
              <div class="hint">项目 / 媒体 / 导入 / 草稿 / 备份 / 日志都落在这里；当前：{{ resolvedPaths.workspace || '—' }}</div>
            </div>
            <div class="field">
              <label class="lbl">模型目录 paths.models</label>
              <input class="inp" v-model="cfgForm.model_dir" placeholder="models（相对项目根；也可填绝对路径，如 E:\AITools\ComfyUI\models）" />
              <div class="hint">模型权重的根目录，下面按 diffusion_models / text_encoders / vae / loras / checkpoints 摆放；models/ 里可以用目录联接挂已有模型目录。当前：{{ resolvedPaths.models || '—' }}</div>
            </div>
            <div class="field">
              <label class="lbl">引擎目录 paths.engine</label>
              <input class="inp" v-model="cfgForm.engine_dir" placeholder="runtime/tela（相对项目根；也可填绝对路径）" />
              <div class="hint">Tela 发行包（bin/ lib/ assets/ presets/ include/）所在目录，升级时直接解压到这里；tela.exe 自动取 &lt;引擎目录&gt;/bin/tela.exe，当前：{{ cfgForm.tela_exe || '—' }}</div>
            </div>
            <div class="field">
              <label class="lbl">tela serve 监听 listen</label>
              <input class="inp" v-model="cfgForm.listen" placeholder="127.0.0.1:8765" />
            </div>
            <div class="field">
              <label class="lbl">输出目录 output_dir（未用归档时的默认输出，留空 = 默认）</label>
              <input class="inp" v-model="cfgForm.output_dir" placeholder="留空 = 默认" />
            </div>
            <div class="field">
              <label class="lbl">归档目录 archive_dir（成片长期保存位置，留空 = workspace/media/videos）</label>
              <input class="inp" v-model="cfgForm.archive_dir" placeholder="留空 = workspace/media/videos" />
            </div>
            <div class="field">
              <label class="lbl">tela API Key api_key（留空 = 不改）</label>
              <input class="inp" type="password" v-model="cfgForm.api_key" placeholder="tela serve 没设鉴权就留空" autocomplete="new-password" />
            </div>
            <label class="row" style="cursor:pointer;margin-bottom:10px">
              <input type="checkbox" v-model="cfgForm.audio_soft" /> 音频软编码 audio_soft（兼容性更好）
            </label>
            <div class="row">
              <button class="btn primary" @click="savePaths"><Icon name="check" :size="14" />保存设置</button>
              <span class="hint" style="margin:0">端口 / tela 路径等改完需要重启控制台；其余下次启动 tela serve 生效</span>
            </div>
          </div>
          <div class="card">
            <div class="card-head"><span class="card-title">下载命名</span></div>
            <div class="field">
              <label class="lbl">文件名模板 <i>用于「下载 MP4」默认文件名</i></label>
              <input class="inp mono" v-model="wb.out.tpl" placeholder="tela_{date}_{time}_{seed}" />
              <div class="hint">可用占位符：<code>{date}</code> <code>{time}</code> <code>{seed}</code> <code>{id}</code> <code>{model}</code>。修改后自动保存在本机；成片归档仍按任务 ID 存到上面的 archive_dir，并可直接下载。</div>
            </div>
          </div>
        </template>

        <!-- ============ Tela 升级 ============ -->
        <template v-else-if="tab === 'upgrade'">
          <UpdatePanel />
        </template>
      </div>
    </div>
  </div>
</template>