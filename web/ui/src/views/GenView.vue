<script setup lang="ts">
import { computed, onMounted, onUnmounted, reactive, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useAppStore } from '@/stores/app'
import { useWorkbenchStore, DUR_SECONDS, DURS, SIZES, IMG_SIZES, FPS, REF_LIMITS } from '@/stores/workbench'
import { fmtBytes, fmtDur } from '@/util'
import { toast } from '@/toast'
import Icon from '@/components/Icon.vue'
import Modal from '@/components/Modal.vue'

const app = useAppStore()
const wb = useWorkbenchStore()
const route = useRoute()
const router = useRouter()
const firstFrameUrl = computed(() => wb.firstFrameIid
  ? '/__studio/images/' + encodeURIComponent(wb.firstFrameIid) + '/file'
  : '')
const SAMPLER_OPTIONS = ['euler', 'lcm', 'piflow', 'res_multistep', 'res_2s', 'er_sde', 'euler_ancestral', 'dpmpp_2m', 'dpmpp_2m_sde', 'dpmpp_3m_sde']

/* ---------- 预填（从资产页 / 分镜页跳过来） ---------- */
onMounted(async () => {
  const q = route.query
  const pf = String(q.prefill || '')
  if (pf === 'asset' || pf === 'shot') {
    try {
      await wb.applyPrefill(pf, String(q.code || ''), String(q.id || ''))
    } catch (e: any) {
      toast('预填失败：' + e.message, 'err')
    }
    router.replace({ path: '/gen' })
  }
  if (wb.mode === 'image') wb.loadImages()
})

/* ---------- 计时（任务台剩余时间） ---------- */
const nowTick = ref(Date.now())
let clockTimer = 0
onMounted(() => { clockTimer = window.setInterval(() => { nowTick.value = Date.now() }, 1000) })
onUnmounted(() => clearInterval(clockTimer))

/* ---------- 提示词 ---------- */
const promptLen = computed(() => (wb.form.prompt || '').trim().length)
function onPromptInput() { wb.scheduleDraftSave() }

/* ---------- 参考素材 ---------- */
const fileInput = ref<HTMLInputElement | null>(null)
const replaceInput = ref<HTMLInputElement | null>(null)
const replaceId = ref('')
const dropHot = ref(false)

function pickFiles() { fileInput.value?.click() }
function onFileChange(e: Event) {
  const inp = e.target as HTMLInputElement
  if (inp.files && inp.files.length) wb.addFiles(inp.files)
  inp.value = ''
}
function onDrop(e: DragEvent) {
  dropHot.value = false
  const files = e.dataTransfer && e.dataTransfer.files
  if (files && files.length) wb.addFiles(files)
}
function askReplace(id: string) { replaceId.value = id; replaceInput.value?.click() }
function onReplaceChange(e: Event) {
  const inp = e.target as HTMLInputElement
  const f = inp.files && inp.files[0]
  if (f && replaceId.value) wb.replaceRefFile(replaceId.value, f)
  inp.value = ''
  replaceId.value = ''
}
function clearRefs() {
  if (!wb.refs.length) return
  wb.clearRefs()
  toast('已清空参考素材（提示词里的 <Picture N> 需要自己手动删）')
}

/* ---------- 参数 ---------- */
const durOptions = computed(() => {
  const arr = DUR_SECONDS.map((sec, i) => ({ frames: DURS[i], label: `${sec} 秒 · ${DURS[i]} 帧` }))
  if (!arr.some(o => o.frames === Number(wb.form.frames))) {
    arr.push({ frames: Number(wb.form.frames), label: `${(Number(wb.form.frames) / FPS).toFixed(1)} 秒 · ${wb.form.frames} 帧（当前）` })
  }
  return arr
})
const videoSizeOptions = computed(() => {
  const arr = SIZES.map(s => ({ k: s.k, label: s.label }))
  for (const k of wb.customSizes.video) if (!arr.some(x => x.k === k)) arr.push({ k, label: k.replace('x', '×') + ' · 自定义' })
  if (wb.form.size && !arr.some(x => x.k === wb.form.size)) arr.push({ k: wb.form.size, label: String(wb.form.size).replace('x', '×') + ' · 自定义' })
  return arr
})
const imageSizeOptions = computed(() => {
  const arr = IMG_SIZES.map(s => ({ k: s.k, label: s.label }))
  for (const k of wb.customSizes.image) if (!arr.some(x => x.k === k)) arr.push({ k, label: k.replace('x', '×') + ' · 自定义' })
  if (wb.imgParams.size && !arr.some(x => x.k === wb.imgParams.size)) arr.push({ k: wb.imgParams.size, label: String(wb.imgParams.size).replace('x', '×') + ' · 自定义' })
  return arr
})
const isCustomVideo = computed(() => wb.customSizes.video.includes(wb.form.size))
const isCustomImage = computed(() => wb.customSizes.image.includes(wb.imgParams.size))

const customModal = reactive({
  open: false, mode: 'video' as 'video' | 'image', w: 1024, h: 576, save: true,
})
function openCustomSize(m: 'video' | 'image') {
  const cur = m === 'video' ? wb.form.size : wb.imgParams.size
  const mm = /^(\d+)x(\d+)$/.exec(String(cur))
  customModal.mode = m
  customModal.w = mm ? +mm[1] : 1024
  customModal.h = mm ? +mm[2] : (m === 'video' ? 576 : 1024)
  customModal.save = true
  customModal.open = true
}
function confirmCustomSize() {
  const w = Math.round(+customModal.w), h = Math.round(+customModal.h)
  if (!w || !h || w < 64 || h < 64) { toast('宽高至少 64', 'err'); return }
  if (w % 32 || h % 32) { toast('宽高必须是 32 的倍数（如 1024×576、768×1344）', 'err'); return }
  if (w > 4096 || h > 4096) { toast('宽高不要超过 4096', 'err'); return }
  if (customModal.mode === 'image' && isComfy.value && (w > 2048 || h > 2048)) { toast('ComfyUI · z-image 单边最大 2048（建议 1024 左右）', 'err'); return }
  const k = `${w}x${h}`
  if (customModal.save) wb.addCustomSize(customModal.mode, k)
  if (customModal.mode === 'video') wb.form.size = k
  else wb.imgParams.size = k
  customModal.open = false
  toast('已使用分辨率 ' + k.replace('x', '×') + (customModal.save ? '，并保存到常用' : ''), 'ok')
}
function onVideoSizeChange(e: Event) {
  const el = e.target as HTMLSelectElement
  const v = el.value
  if (v === '__custom__') { el.value = wb.form.size; openCustomSize('video'); return }
  wb.form.size = v
}
function onImageSizeChange(e: Event) {
  const el = e.target as HTMLSelectElement
  const v = el.value
  if (v === '__custom__') { el.value = wb.imgParams.size; openCustomSize('image'); return }
  wb.imgParams.size = v
}
function randSeed() {
  const s = Math.floor(Math.random() * 1000000)
  if (wb.mode === 'image') wb.imgParams.seed = s
  else wb.form.seed = s
}

/* ---------- 生成状态 ---------- */
const isComfy = computed(() => wb.imageProvider() === 'comfyui')
const genImgJob = computed(() => wb.imageJobs.find(j => (j.owner || {}).type === 'gen' && j.status === 'running') || null)
const canGen = computed(() => {
  if (wb.switching) return false
  const img = wb.mode === 'image'
  if (img && isComfy.value) return !wb.imgBusy && !wb.busy && !(app.server.health && app.server.health.jobs_in_progress > 0)
  if (app.server.phase !== 'ready') return false
  if (img) return !wb.imgBusy && !wb.busy && !(app.server.health && app.server.health.jobs_in_progress > 0)
  return !wb.busy && !wb.imgBusy
})
const genLabel = computed(() => {
  if (wb.switching) return '正在切换模型…'
  const img = wb.mode === 'image'
  const busy = img ? wb.imgBusy : wb.busy
  if (busy) return img ? '生成图片中…' : '提交中…'
  if (img && isComfy.value) {
    if (app.server.health && app.server.health.jobs_in_progress > 0) return '视频任务进行中…'
    return '生成图片（ComfyUI · z-image）'
  }
  if (app.server.phase !== 'ready') return '服务未就绪（先启动 tela serve）'
  if (img && app.server.health && app.server.health.jobs_in_progress > 0) return '视频任务进行中…'
  return img ? '生成图片' : '生成'
})
function onGenerate() {
  if (wb.mode === 'image') wb.generateImage()
  else wb.generateVideo()
}

const servedLine = computed(() => {
  const ck = wb.servedCheckpoint()
  if (!ck) return '未加载模型'
  const m = wb.servedMode()
  return ck.replace(/\.safetensors$/, '') + '（' + (m === 'image' ? '图片模型' : '视频模型') + '）'
})
const srvDot = computed(() => {
  const p = app.server.phase
  if (p === 'ready') return app.server.health && app.server.health.jobs_in_progress ? 'busy' : 'on'
  if (p === 'starting') return 'busy'
  return 'off'
})

/* ---------- 任务 / 图片 / 归档 ---------- */
const shotCtx = computed(() => {
  const c = wb.prefillCtx
  return c && c.type === 'shot' ? c : null
})
const assetCtx = computed(() => {
  const c = wb.prefillCtx
  return c && c.type === 'asset' ? c : null
})
const liveEta = computed(() => {
  const j = wb.liveJob
  if (!j || !wb.activeStatus(j.status)) return 0
  const el = nowTick.value / 1000 - (j.createdAt || nowTick.value / 1000)
  const p = j.progress || 0
  if (p < 8 || el < 4) return 0
  return el / p * (100 - p)
})
const liveElapsed = computed(() => {
  const j = wb.liveJob
  if (!j) return 0
  return Math.max(0, nowTick.value / 1000 - (j.createdAt || nowTick.value / 1000))
})
function stageOf(j: any) {
  if (j.status === 'queued') return '排队中 · 等待 GPU'
  if (j.status === 'failed') return '失败'
  if (j.status === 'cancelled') return '已取消'
  if (j.status === 'completed') return '完成'
  const p = j.progress || 0
  if (p <= 2) return '准备任务'
  if (p < 18) return '编码参考 / 文本'
  if (p < 92) return '扩散采样'
  if (p < 100) return '解码 / 编码视频'
  return '收尾'
}
const recentJobs = computed(() =>
  wb.jobs.filter(j => !(j.id === wb.liveId && wb.activeStatus(j.status))).slice(0, 8))

const arcShowAll = ref(false)
const arcList = computed(() => (arcShowAll.value ? wb.archiveList : wb.archiveList.slice(0, 18)))
function arcElapsed(x: any): number | null {
  const v = x?.elapsed ?? x?.meta?.elapsed ?? x?.meta?.upstream?.elapsed_s
  if (v === null || v === undefined || v === '' || Number.isNaN(+v)) return null
  return Math.round(+v)
}
function previewArchive(x: any) {
  const m = x.meta || {}
  wb.openPreview({
    id: x.id, createdAt: m.created_at || x.mtime || 0, prompt: m.prompt || '',
    size: m.size || '', frames: m.frames || undefined, seed: m.seed, status: 'completed',
    progress: 100, archived: true, elapsed: arcElapsed(x) ?? undefined,
  })
}
</script>

<template>
  <div class="page">
    <div class="page-head">
      <h1 class="page-title">片场</h1>
      <span class="page-sub">自由生图 / 生视频工作台 · 参考素材 · 六段式 Prompt · 参数与最近任务</span>
    </div>
    <div v-if="wb.prefillCtx" class="banner">
      <Icon name="link" :size="15" />
      <template v-if="wb.prefillCtx.type === 'asset'">
        正在为资产 <b>{{ wb.prefillCtx.code }} {{ wb.prefillCtx.name }}</b> 出图 —— 生成后点图片上的「↩ 绑为 {{ wb.prefillCtx.code }} 主参考图」即可回绑资产库
      </template>
      <template v-else>
        正在为镜头 <b>{{ wb.prefillCtx.shot }}</b> 生视频 —— 参考图、帧数、六段式提示词已自动填好<span v-if="wb.firstFrameIid">（已启用首帧承接：上一镜尾帧作为硬首帧）</span>；生成完成后点「↩ 设为 {{ wb.prefillCtx.shot }} 成片」
      </template>
      <span class="grow"></span>
      <button class="btn xs ghost" @click="wb.clearPrefill()">取消绑定</button>
    </div>

    <div class="gen-grid">
      <!-- ================= 左列：输入 ================= -->
      <div>
        <div class="card">
          <div class="modeswitch">
            <button :class="{ on: wb.mode === 'video' }" :disabled="wb.busy || wb.imgBusy || wb.switching"
                    @click="wb.requestMode('video')">
              <Icon name="video" :size="15" />视频生成
            </button>
            <button :class="{ on: wb.mode === 'image' }" :disabled="wb.busy || wb.imgBusy || wb.switching"
                    @click="wb.requestMode('image')">
              <Icon name="image" :size="15" />图片生成
            </button>
          </div>

          <div class="prompt-wrap">
            <textarea class="inp prompt" v-model="wb.form.prompt" @input="onPromptInput"
                      :placeholder="wb.mode === 'image'
                        ? (isComfy
                          ? '静帧提示词：描述人物 / 场景 / 光影 / 构图。当前引擎 ComfyUI · z-image 为纯文生图（不支持参考图，<Picture N> 不会被送进模型）'
                          : '静帧提示词：描述人物 / 场景 / 光影 / 构图；用 <Picture 1> 引用参考图（Ideogram 模型用自然语言英文描述，写 the … from the first image）')
                        : '官方六段式提示词：镜头与景别 / 动作时间线 / 参考素材说明（<Picture N>）/ 台词 (S1) <d>[Chinese] …</d> / 物理反馈 / 结束状态'"></textarea>
            <div class="prompt-foot">
              <span>{{ promptLen }} 字 · 草稿{{ wb.draftSaving ? '保存中…' : (wb.draftSavedAt ? '已保存' : '未保存') }}</span>
              <span class="muted">提示词与参考素材自动存服务端，重启不丢</span>
            </div>
          </div>

          <div class="served-line">
            <i class="dot" :class="srvDot"></i>
            <span>当前已加载：{{ servedLine }}</span>
            <span class="grow"></span>
            <span v-if="wb.mode === 'image' && isComfy" class="small">生图引擎：ComfyUI · z-image（文生图，不走 tela serve；可在 设置 → 模型与启动参数 切换）</span>
            <span v-else-if="wb.mode === 'image' && wb.servedMode() === 'image'" class="small">Ideogram 4.6 · 自然语言描述，不支持 &lt;Picture N&gt;</span>
          </div>
        </div>

        <!-- 参考素材 -->
        <div class="card">
          <div class="card-head">
            <span class="card-title">参考素材</span>
            <span class="pill" :class="wb.refs.length >= REF_LIMITS.total ? 'warn' : ''">{{ wb.refs.length }} / {{ REF_LIMITS.total }}</span>
            <span class="small muted">图 {{ wb.refCounts.image }}/{{ REF_LIMITS.image }} · 视 {{ wb.refCounts.video }}/{{ REF_LIMITS.video }} · 音 {{ wb.refCounts.audio }}/{{ REF_LIMITS.audio }}</span>
            <span class="grow"></span>
            <button class="btn sm" @click="pickFiles"><Icon name="plus" :size="13" />添加文件</button>
            <button class="btn sm ghost" :disabled="!wb.refs.length" @click="clearRefs">清空</button>
          </div>
          <div v-if="wb.mode === 'image' && isComfy" class="hint" style="margin:0 0 8px;color:var(--warn)">
            ⚠ 当前引擎 ComfyUI · z-image 是纯文生图：这里的参考图不会送进模型（视频模式 / Tela · Ideogram 模式才用参考图）
          </div>

          <div class="ref-grid" :class="{ 'drop-hot': dropHot }"
               @dragover.prevent="dropHot = true" @dragleave="dropHot = false" @drop.prevent="onDrop">
            <div v-for="(r, i) in wb.refs" :key="r.id" class="ref-card" :class="{ missing: r.missing }">
              <div class="ref-thumb" :title="r.missing ? '文件丢失，点击重新选择' : '点击替换文件'" @click="askReplace(r.id)">
                <img v-if="r.kind === 'image' && !r.missing" :src="r.url" alt="" />
                <span v-else class="kind">{{ r.missing ? '⚠' : (r.kind === 'video' ? '🎬' : (r.kind === 'audio' ? '🎵' : '🖼')) }}</span>
                <span class="ref-tag">{{ wb.labels[i]?.tag }}</span>
                <div class="ref-tools">
                  <button title="前移" :disabled="i === 0" @click.stop="wb.moveRef(r.id, -1)">↑</button>
                  <button title="后移" :disabled="i === wb.refs.length - 1" @click.stop="wb.moveRef(r.id, 1)">↓</button>
                  <button title="移除" @click.stop="wb.removeRef(r.id)">×</button>
                </div>
              </div>
              <div class="ref-foot">
                <input class="inp" v-model="r.role" placeholder="说明，如 赵云 / 背景" @input="wb.scheduleDraftSave()" />
                <div class="ref-meta" :title="r.name">{{ r.name || r.kind }}<template v-if="r.w"> · {{ r.w }}×{{ r.h }}</template> · {{ fmtBytes(r.bytes) }}</div>
              </div>
            </div>
            <div v-if="wb.firstFrameIid && wb.mode === 'video'" class="ref-card first-frame-card" title="上一镜尾帧，提交时作为 first_frame 硬首帧发送，不占普通参考槽">
              <div class="ref-thumb">
                <img :src="firstFrameUrl" alt="" />
                <span class="ref-tag">硬首帧</span>
                <div class="ref-tools">
                  <button title="移除首帧承接" @click.stop="wb.clearFirstFrame()">×</button>
                </div>
              </div>
              <div class="ref-foot">
                <div class="ref-meta">上一镜尾帧 · 首帧承接（不占参考槽）</div>
              </div>
            </div>
            <button class="add-tile" @click="pickFiles" @dragover.prevent @drop.prevent="onDrop">
              <Icon name="plus" :size="22" />
              <span>添加参考</span>
              <span class="small" style="opacity:.75">拖进来也可以</span>
            </button>
          </div>
          <input ref="fileInput" type="file" multiple accept="image/*,video/*,audio/*" style="display:none" @change="onFileChange" />
          <input ref="replaceInput" type="file" accept="image/*,video/*,audio/*" style="display:none" @change="onReplaceChange" />
        </div>

        <!-- 参数：按模式分开 -->
        <div class="card">
          <div class="card-head">
            <span class="card-title">{{ wb.mode === 'image' ? '图片生成参数' : '视频生成参数' }}</span>
            <span class="small muted">{{ wb.mode === 'image' ? '只作用于图片生成' : '只作用于视频生成' }}</span>
          </div>

          <!-- 视频参数 -->
          <template v-if="wb.mode === 'video'">
            <div class="param-grid">
              <div class="field">
                <label class="lbl">时长</label>
                <select class="inp" :value="Number(wb.form.frames)" @change="wb.form.frames = Number(($event.target as HTMLSelectElement).value)">
                  <option v-for="o in durOptions" :key="o.frames" :value="o.frames">{{ o.label }}</option>
                </select>
              </div>
              <div class="field">
                <label class="lbl">分辨率</label>
                <div class="row" style="gap:6px;flex-wrap:nowrap">
                  <select class="inp" :value="wb.form.size" @change="onVideoSizeChange">
                    <option v-for="o in videoSizeOptions" :key="o.k" :value="o.k">{{ o.label }}</option>
                    <option value="__custom__">＋ 自定义分辨率…</option>
                  </select>
                  <button v-if="isCustomVideo" class="btn sm ghost" title="删除这个自定义分辨率" @click="wb.removeCustomSize('video', wb.form.size)"><Icon name="trash" :size="13" /></button>
                </div>
              </div>
              <div class="field">
                <label class="lbl">种子（-1 随机）</label>
                <div class="row" style="gap:6px;flex-wrap:nowrap">
                  <input class="inp" type="number" v-model="wb.form.seed" />
                  <button class="btn sm" title="随机种子" @click="randSeed">🎲</button>
                </div>
              </div>
              <div class="field">
                <label class="lbl">模型</label>
                <select class="inp" v-model="wb.form.model">
                  <option value="">（服务端当前模型）</option>
                  <option v-for="m in wb.videoModels" :key="m.id" :value="m.id">{{ String(m.id).replace('.safetensors', '') }} · {{ m.format }}</option>
                </select>
              </div>
            </div>
            <details class="adv">
              <summary>高级参数（音频 / guidance / slg / denoise / CRF / 超分 / 反向提示词 / options / 面部修复等）</summary>
              <div class="param-grid" style="margin-top:6px">
                <div class="field"><label class="lbl">steps</label><input class="inp" v-model="wb.form.steps" placeholder="默认" /></div>
                <div class="field"><label class="lbl">sampler</label>
                  <select class="inp" v-model="wb.form.sampler">
                    <option value="">默认</option>
                    <option v-for="s in SAMPLER_OPTIONS" :key="s" :value="s">{{ s }}</option>
                    <option v-if="wb.form.sampler && !SAMPLER_OPTIONS.includes(wb.form.sampler)" :value="wb.form.sampler">{{ wb.form.sampler }}</option>
                  </select>
                </div>
                <div class="field"><label class="lbl">cfg</label><input class="inp" v-model="wb.form.cfg" placeholder="默认" /></div>
                <div class="field"><label class="lbl">shift</label><input class="inp" v-model="wb.form.shift" placeholder="12/3" /></div>
                <div class="field"><label class="lbl">音频 audio</label>
                  <select class="inp" v-model="wb.form.audio">
                    <option value="">默认</option>
                    <option value="generate">generate · 生成</option>
                    <option value="forced">forced · 沿用参考</option>
                    <option value="none">none · 静音</option>
                  </select>
                </div>
                <div class="field"><label class="lbl">guidance</label><input class="inp" v-model="wb.form.guidance" placeholder="off / linear / apg:2.5" /></div>
                <div class="field"><label class="lbl">slg</label><input class="inp" v-model="wb.form.slg" placeholder="off / 8-20:scale=0.6" /></div>
                <div class="field"><label class="lbl">denoise</label><input class="inp" type="number" step="0.05" min="0" max="1" v-model="wb.form.denoise" placeholder="1" /></div>
                <div class="field"><label class="lbl">CRF（0–51）</label><input class="inp" type="number" min="0" max="51" v-model="wb.form.crf" /></div>
                <div class="field"><label class="lbl">pix-fmt</label>
                  <select class="inp" v-model="wb.form.pixfmt">
                    <option value="">默认</option>
                    <option value="yuv420p">yuv420p</option>
                    <option value="yuv444p">yuv444p</option>
                  </select>
                </div>
                <div class="field"><label class="lbl">超分 upscaler</label>
                  <select class="inp" v-model="wb.form.upscaler">
                    <option value="">关闭</option>
                    <option v-for="u in wb.upscalers" :key="u.id" :value="u.id">{{ String(u.id).replace('.safetensors', '') }}</option>
                  </select>
                </div>
                <div class="field"><label class="lbl">RefMod</label><input class="inp" v-model="wb.form.refmod" placeholder="name:1.0" /></div>
                <div class="field full"><label class="lbl">反向提示词 prompt-neg</label><input class="inp" v-model="wb.form.neg" placeholder="不希望出现的内容" /></div>
                <div class="field full"><label class="lbl">Dial 风格向量</label><input class="inp" v-model="wb.form.dial" placeholder="name:0.8 / name:0.8:hold" /></div>
                <div class="field full"><label class="lbl">附加 options（每行 key=value）</label><textarea class="inp" rows="3" v-model="wb.form.extra" placeholder="ref-tokens=full&#10;window-blend=warmup:4:5"></textarea></div>
                <div class="field full row" style="gap:16px">
                  <label class="row" style="cursor:pointer;gap:6px"><input type="checkbox" v-model="wb.form.facefix" /> facefix 面部修复</label>
                  <label class="row" style="cursor:pointer;gap:6px"><input type="checkbox" v-model="wb.form.remake" /> remake 重制模式</label>
                </div>
              </div>
              <div class="hint">lora / quant / preset / vram-budget 由 serve 启动参数决定，在「设置 → 模型与启动参数」里配置。</div>
            </details>
          </template>

          <!-- 图片参数 -->
          <template v-else>
            <div class="param-grid">
              <div class="field">
                <label class="lbl">分辨率</label>
                <div class="row" style="gap:6px;flex-wrap:nowrap">
                  <select class="inp" :value="wb.imgParams.size" @change="onImageSizeChange">
                    <option v-for="o in imageSizeOptions" :key="o.k" :value="o.k">{{ o.label }}</option>
                    <option value="__custom__">＋ 自定义分辨率…</option>
                  </select>
                  <button v-if="isCustomImage" class="btn sm ghost" title="删除这个自定义分辨率" @click="wb.removeCustomSize('image', wb.imgParams.size)"><Icon name="trash" :size="13" /></button>
                </div>
              </div>
              <div class="field">
                <label class="lbl">种子（-1 随机）</label>
                <div class="row" style="gap:6px;flex-wrap:nowrap">
                  <input class="inp" type="number" v-model="wb.imgParams.seed" />
                  <button class="btn sm" title="随机种子" @click="randSeed">🎲</button>
                </div>
              </div>
              <div class="field">
                <label class="lbl">steps（{{ isComfy ? 'z-image 默认 8' : 'Ideogram 默认 12' }}）</label>
                <input class="inp" v-model="wb.imgParams.steps" placeholder="默认" />
              </div>
              <div class="field">
                <label class="lbl">附加 options（每行一个）</label>
                <input class="inp" v-model="wb.imgParams.extra" :disabled="isComfy" :placeholder="isComfy ? 'ComfyUI 通道不支持（参数在 设置 → 生图引擎 里改）' : '例如 snapback=off / vae=xxx'" />
              </div>
            </div>
            <div class="hint" v-if="isComfy">
              ComfyUI · z-image：纯文生图，采样参数（steps / cfg / sampler / shift / 模型文件）在「设置 → 模型与启动参数 → 生图引擎」里改；分辨率单边最大 2048。
            </div>
            <div class="hint" v-else>图片模式只取图片参考（视频 / 音频参考自动忽略）。自定义分辨率宽高须为 32 的倍数，可勾选保存为常用。</div>
          </template>
        </div>

        <button class="btn primary gen-btn" :disabled="!canGen" @click="onGenerate">
          <span v-if="wb.busy || wb.imgBusy || wb.switching" class="spin"></span>
          <Icon v-else :name="wb.mode === 'image' ? 'image' : 'sparkles'" :size="16" />
          {{ genLabel }}
        </button>
      </div>

      <!-- ================= 右列：结果 ================= -->
      <div>
        <template v-if="wb.mode === 'video'">
          <!-- 当前任务 -->
          <div v-if="wb.liveJob" class="live-card" :class="{ active: wb.activeStatus(wb.liveJob.status) }" style="margin-bottom:12px">
            <div class="live-row">
              <span class="live-pct">{{ Math.round(wb.liveJob.status === 'completed' ? 100 : (wb.liveJob.progress || 0)) }}%</span>
              <span class="live-stage">{{ stageOf(wb.liveJob) }}</span>
              <span class="mono small muted">{{ wb.liveJob.id.slice(-10) }}</span>
            </div>
            <div class="bar" :class="{ err: wb.liveJob.status === 'failed' || wb.liveJob.missing }">
              <i :style="{ width: (wb.liveJob.status === 'completed' ? 100 : (wb.liveJob.progress || 0)) + '%' }"></i>
            </div>
            <div v-if="wb.livePreviewUrl(wb.liveJob.id)" class="live-preview-box">
              <span class="live-preview-tag">实时预览 · 低清</span>
              <img :src="wb.livePreviewUrl(wb.liveJob.id)" alt="实时预览" />
            </div>
            <div class="live-info">
              <span v-if="wb.liveJob.size">{{ wb.liveJob.size }}</span>
              <span v-if="wb.liveJob.frames">{{ wb.liveJob.frames }}f</span>
              <span>已用 {{ fmtDur(liveElapsed) }}</span>
              <span v-if="liveEta">剩余约 {{ fmtDur(liveEta) }}</span>
            </div>
            <div v-if="wb.liveJob.error" class="live-err">{{ wb.liveJob.error }}</div>
            <div class="row" style="margin-top:8px">
              <button v-if="wb.liveJob.status === 'completed'" class="btn sm primary" @click="wb.openPreview(wb.liveJob)">
                <Icon name="play" :size="13" />查看成片
              </button>
              <button v-if="shotCtx && (wb.liveJob.archived || wb.archive[wb.liveJob.id])" class="btn sm ok"
                      :disabled="shotCtx.bound.includes(wb.liveJob.id)" @click="wb.bindVideoToShot(wb.liveJob.id)">
                {{ shotCtx.bound.includes(wb.liveJob.id) ? '已设为 ' + shotCtx.shot + ' 成片' : '↩ 设为 ' + shotCtx.shot + ' 成片' }}
              </button>
              <button v-if="wb.activeStatus(wb.liveJob.status)" class="btn sm ghost" @click="wb.liveId = ''">隐藏</button>
            </div>
          </div>

          <!-- 最近任务 -->
          <div class="card">
            <div class="card-head">
              <span class="card-title">最近任务</span>
              <span class="pill">{{ wb.jobs.length }}</span>
              <span class="grow"></span>
              <span class="hint" style="margin:0">完成后自动归档到本机</span>
            </div>
            <div v-if="!recentJobs.length" class="empty">还没有任务。写好提示词，点左边生成按钮。</div>
            <div v-for="j in recentJobs" :key="j.id" class="job-item" @click="wb.openPreview(j)">
              <div class="jp">
                <img v-if="wb.livePreviewUrl(j.id) || wb.jobCoverSrc(j)" :src="wb.livePreviewUrl(j.id) || wb.jobCoverSrc(j)" alt="" @error="(e: any) => e.target.remove()" />
                <span v-else>▶</span>
              </div>
              <div class="jb">
                <div class="t1">
                  <span class="pill" :class="j.status === 'completed' ? 'ok' : (j.status === 'failed' ? 'err' : (wb.activeStatus(j.status) ? 'info' : ''))">{{ wb.statusText(j.status) }}</span>
                  <span class="mono small muted">{{ j.id.slice(-8) }}</span>
                  <span v-if="j.archived" class="small" style="color:var(--ok)">已归档</span>
                  <span v-else-if="j.missing" class="small" style="color:var(--err)">服务端已过期</span>
                  <span class="grow"></span>
                  <button v-if="shotCtx && (j.archived || wb.archive[j.id])" class="btn xs ok"
                          :disabled="shotCtx.bound.includes(j.id)" @click.stop="wb.bindVideoToShot(j.id)">
                    {{ shotCtx.bound.includes(j.id) ? '已绑' : '↩ 设 ' + shotCtx.shot + ' 成片' }}
                  </button>
                  <button class="btn xs" @click.stop="wb.openPreview(j)">预览</button>
                </div>
                <div class="t2 clamp2">{{ j.error || j.prompt || '—' }}</div>
                <div class="t3">
                  <span v-if="j.size">{{ j.size }}</span><span>{{ j.frames || '?' }}f</span><span>seed {{ j.seed ?? '-1' }}</span>
                  <span v-if="j.elapsed != null" :title="wb.activeStatus(j.status) ? '已用时间' : '视频生成总耗时'">{{ wb.activeStatus(j.status) ? '已用' : '耗时' }} {{ Math.round(Number(j.elapsed)) }}s</span>
                </div>
                <div v-if="wb.activeStatus(j.status)" class="bar" style="margin-top:3px"><i :style="{ width: Math.max(3, j.progress || 0) + '%' }"></i></div>
              </div>
            </div>
          </div>

          <!-- 归档 -->
          <div class="card">
            <div class="card-head">
              <span class="card-title">归档成片</span>
              <span class="pill">{{ wb.archiveList.length }}</span>
              <span class="grow"></span>
              <button class="btn sm ghost" @click="wb.refreshArchive()"><Icon name="refresh" :size="13" />刷新</button>
            </div>
            <div v-if="!wb.archiveList.length" class="empty">归档里还没有视频。生成完成的成片会自动出现在这里（tela 重启后仍可播放）。</div>
            <div v-else class="archive-grid">
              <div v-for="x in arcList" :key="x.id" class="arc-item" @click="previewArchive(x)">
                <div class="pic">
                  <span style="position:absolute;left:50%;top:50%;transform:translate(-50%,-50%);color:var(--dim);font-size:20px;pointer-events:none">▶</span>
                  <img :src="wb.archivePosterUrl(x.id) + '?t=' + (x.mtime || 0)" loading="lazy" alt="" style="position:relative"
                       @error="(e: any) => { e.target.style.visibility = 'hidden' }" />
                </div>
                <div class="cap">
                  <span class="t">{{ (x.meta && x.meta.prompt) ? x.meta.prompt : x.id }}</span>
                  <span v-if="arcElapsed(x) != null" class="arc-dur" title="视频生成总耗时">耗时 {{ arcElapsed(x) }}s</span>
                </div>
              </div>
            </div>
            <div v-if="wb.archiveList.length > 18" class="row" style="margin-top:8px;justify-content:center">
              <button class="btn sm ghost" @click="arcShowAll = !arcShowAll">{{ arcShowAll ? '收起' : '显示全部 ' + wb.archiveList.length + ' 条' }}</button>
            </div>
            <div v-if="wb.archiveDir" class="hint">归档目录：{{ wb.archiveDir }}</div>
          </div>
        </template>

        <!-- 图片模式 -->
        <template v-else>
          <div v-if="genImgJob" class="live-card active" style="margin-bottom:12px">
            <div class="live-row">
              <span class="live-pct">{{ Math.round(genImgJob.progress || 0) }}%</span>
              <span class="live-stage">{{ genImgJob.stage || '生图中' }}</span>
              <span class="mono small muted">{{ genImgJob.provider === 'comfyui' ? 'ComfyUI · z-image' : 'Tela · Ideogram' }}</span>
            </div>
            <div class="bar"><i :style="{ width: Math.max(2, genImgJob.progress || 0) + '%' }"></i></div>
            <div class="live-info">
              <span v-if="genImgJob.size">{{ genImgJob.size }}</span>
              <span v-if="genImgJob.elapsed != null">已用 {{ genImgJob.elapsed }}s</span>
              <span class="small muted">后台生成中：刷新 / 关掉页面也会继续，完成后自动进图片库</span>
            </div>
          </div>
          <div class="card">
            <div class="card-head">
              <span class="card-title">图片库</span>
              <span class="pill">{{ wb.images.length }}</span>
              <span class="grow"></span>
              <button class="btn sm" @click="wb.loadImages()"><Icon name="refresh" :size="13" />刷新</button>
            </div>
            <div v-if="!wb.images.length" class="empty">还没有图片。写好提示词，点左边「生成图片」。生成后点图片可预览 / 加参考 / 绑资产。</div>
            <div v-else class="img-grid">
              <div v-for="it in wb.images" :key="it.id" class="img-item" :title="it.prompt || ''" @click="wb.previewImage = it">
                <div class="pic"><img :src="wb.imageUrl(it)" loading="lazy" alt="" /></div>
                <div class="cap">{{ (it.prompt || it.id || '').slice(0, 28) }}</div>
                <div class="tools">
                  <button v-if="assetCtx" class="bind" :disabled="assetCtx.bound.includes(it.id)" @click.stop="wb.bindImageToAsset(it)">
                    {{ assetCtx.bound.includes(it.id) ? '已绑' : '↩ 绑 ' + assetCtx.code }}
                  </button>
                  <button @click.stop="wb.addImageAsRef(it)">＋参考</button>
                </div>
              </div>
            </div>
            <div v-if="wb.imagesDir" class="hint">图片库目录：{{ wb.imagesDir }}</div>
          </div>
        </template>
      </div>
    </div>

    <!-- 自定义分辨率 -->
    <Modal v-if="customModal.open" :title="(customModal.mode === 'video' ? '视频' : '图片') + '自定义分辨率'" sm @close="customModal.open = false">
      <div class="row" style="gap:8px;flex-wrap:nowrap">
        <div class="field grow" style="margin:0">
          <label class="lbl">宽（32 的倍数）</label>
          <input class="inp" type="number" step="32" v-model.number="customModal.w" />
        </div>
        <span style="padding-top:18px;color:var(--dim)">×</span>
        <div class="field grow" style="margin:0">
          <label class="lbl">高（32 的倍数）</label>
          <input class="inp" type="number" step="32" v-model.number="customModal.h" />
        </div>
      </div>
      <div class="hint" style="margin-top:8px">
        常用参考：1024×576（16:9）、768×1344（9:16）、1024×1024（1:1）、1344×768（横图）。
        {{ customModal.mode === 'video' ? '视频宽高最好取 32 的倍数并接近 0.5–1.5MP。' : '' }}
      </div>
      <label class="row" style="margin-top:10px;cursor:pointer;font-size:12.5px">
        <input type="checkbox" v-model="customModal.save" /> 保存到常用分辨率（下次直接在列表里选）
      </label>
      <template #foot>
        <button class="btn" @click="customModal.open = false">取消</button>
        <button class="btn primary" @click="confirmCustomSize">使用</button>
      </template>
    </Modal>
  </div>
</template>