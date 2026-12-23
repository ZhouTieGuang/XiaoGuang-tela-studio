<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { useStoryStore, type Asset, type Speaker } from '@/stores/story'
import { useWorkbenchStore } from '@/stores/workbench'
import { useAppStore } from '@/stores/app'
import { studio } from '@/api'
import { copyText } from '@/util'
import { toast } from '@/toast'
import Icon from '@/components/Icon.vue'
import ImagePickerModal from '@/components/ImagePickerModal.vue'
import Modal from '@/components/Modal.vue'

const story = useStoryStore()
const wb = useWorkbenchStore()
const app = useAppStore()

const GROUPS = [
  { key: 'characters' as const, label: '人物资产', hint: 'C 编号' },
  { key: 'props' as const, label: '道具资产', hint: 'P 编号' },
  { key: 'scenes' as const, label: '场景资产', hint: 'SC 编号' },
]
const ST_OPTIONS = [
  { v: 'existing', label: '沿用现图' },
  { v: 'need_image', label: '需出图' },
  { v: 'optional', label: '可选' },
]
const ST_CLS: Record<string, string> = { existing: 'ok', need_image: 'warn', optional: '' }
const ST_CN: Record<string, string> = { existing: '沿用现图', need_image: '需出图', optional: '可选' }

const filter = ref<'all' | 'characters' | 'props' | 'scenes'>('all')
const pickFor = ref<Asset | null>(null)
const viewImg = ref<{ url: string; title: string; sub: string } | null>(null)
const speakersDraft = ref('')
const submitting = ref<Record<string, boolean>>({})

const assets = computed(() => story.project?.assets || { characters: [], props: [], scenes: [] })
const total = computed(() => (assets.value.characters?.length || 0) + (assets.value.props?.length || 0) + (assets.value.scenes?.length || 0))
const boundCount = computed(() => {
  let n = 0
  for (const g of GROUPS) for (const a of (assets.value as any)[g.key] || []) if (a.picked) n++
  return n
})
const providerLabel = computed(() => wb.imageProvider() === 'tela' ? 'Tela · Ideogram' : 'ComfyUI · z-image')

/* ---------- 一键生图（服务端串行批量队列） ---------- */
const batchBusy = ref(false)
let batchTimer: number | null = null
let batchPollBusy = false
let batchWasRunning = false
let batchToastShownFor = 0

const batchInfo = computed(() => (wb.batch && wb.batch.kind === 'asset_image') ? wb.batch : null)
const batchRunning = computed(() => !!batchInfo.value && batchInfo.value.status === 'running')
const pendingAssets = computed(() => {
  const out: Asset[] = []
  for (const g of GROUPS) {
    for (const a of (((assets.value as any)[g.key] || []) as Asset[])) {
      if (!a.picked && (a.image_prompt || '').trim()) out.push(a)
    }
  }
  return out
})
const pendingCount = computed(() => pendingAssets.value.length)
const batchRunningItem = computed(() => (batchInfo.value?.items || []).find(x => x.status === 'running') || null)
const batchPercent = computed(() => {
  const b = batchInfo.value
  if (!b || !b.total) return 0
  const base = b.processedCount ?? (b.doneCount + b.failedCount)
  const cur = batchRunningItem.value
  const partial = cur ? Math.max(0, Math.min(99, cur.progress || 0)) / 100 : 0
  return Math.min(100, Math.round(((base + partial) / b.total) * 100))
})
const batchFailedItems = computed(() => (batchInfo.value?.items || []).filter(x => x.status === 'failed'))

function stopBatchPoll() {
  if (batchTimer != null) { window.clearTimeout(batchTimer); batchTimer = null }
}
function scheduleBatchPoll(delay = 800) {
  if (batchTimer != null) return
  batchTimer = window.setTimeout(() => { batchTimer = null; pollBatch() }, delay)
}
async function pollBatch() {
  if (batchPollBusy) { scheduleBatchPoll(900); return }
  batchPollBusy = true
  try {
    await wb.loadBatch()
    const b = batchInfo.value
    if (!b) return
    await wb.loadImageJobs()
    if (b.status === 'running') {
      batchWasRunning = true
      scheduleBatchPoll(700)
      return
    }
    if (batchWasRunning) {
      batchWasRunning = false
      await story.load()
      syncSpeakers()
      await wb.loadImageJobs()
      if (Date.now() - batchToastShownFor > 1500) {
        batchToastShownFor = Date.now()
        if (b.status === 'cancelled') {
          toast(`已取消一键生图：已完成 ${b.doneCount} 个` + (b.failedCount ? `，失败 ${b.failedCount} 个` : ''), 'ok')
        } else if (b.status === 'failed') {
          toast(`一键生图中断：${b.error || '未知错误'}（成功 ${b.doneCount} / 失败 ${b.failedCount}）`, 'err')
        } else {
          toast(`一键生图完成：成功 ${b.doneCount} 个` + (b.failedCount ? `，失败 ${b.failedCount} 个` : '') +
            (b.skippedNote ? `（${b.skippedNote}）` : ''), b.failedCount ? 'err' : 'ok')
        }
      }
    }
  } catch {} finally {
    batchPollBusy = false
  }
}

async function genAllAssets() {
  if (batchRunning.value || batchBusy.value) return
  const provider = wb.imageProvider()
  if (provider === 'tela' && app.server.phase === 'ready' && wb.servedMode() !== 'image') {
    wb.switchTarget = 'image'
    return
  }
  if (!pendingCount.value) { toast('没有需要生图的资产：都已有主图或提示词为空', 'ok'); return }
  batchBusy.value = true
  try {
    await story.flushNow()
    const b = await wb.startBatch('asset_image', story.project?.id)
    batchWasRunning = true
    toast(`已开始一键生图：${b.total} 个资产排队生成` + (b.skippedNote ? `（${b.skippedNote}）` : '') +
      '，后台依次执行，刷新页面不中断', 'ok')
    scheduleBatchPoll(300)
  } catch (e: any) {
    if (/图片模型|切到图片模型|不是图片模型/.test(e.message || '')) { wb.switchTarget = 'image'; return }
    toast('一键生图启动失败：' + e.message, 'err')
  } finally {
    batchBusy.value = false
  }
}

async function cancelBatch() {
  if (!batchRunning.value) return
  await wb.cancelBatch()
  toast('已请求取消：当前这张生成完后停止排队', 'ok')
  scheduleBatchPoll(300)
}

function syncSpeakers() {
  speakersDraft.value = (story.project?.speakers || []).map(s => `${s.id}=${s.name}`).join('、')
}
onMounted(async () => {
  await story.flushNow()
  await story.load()
  syncSpeakers()
  await wb.loadImages()
  await wb.loadImageJobs()
  await wb.loadBatch()
  if (batchInfo.value && batchInfo.value.status === 'running') {
    batchWasRunning = true
    pollBatch()
  }
})
onBeforeUnmount(() => { stopBatchPoll() })

function imgUrl(iid: string) { return '/__studio/images/' + encodeURIComponent(iid) + '/file' }

function imageMetaText(iid: string): string {
  const it = wb.images.find(x => x.id === iid)
  const parts: string[] = []
  if (it?.w && it?.h) parts.push(`${it.w}×${it.h}`)
  else if (it?.size) parts.push(String(it.size).replace('x', '×'))
  const ts = Number((it as any)?.createdAt || 0)
  if (ts > 0) {
    const d = new Date(ts * 1000)
    const pad = (n: number) => String(n).padStart(2, '0')
    parts.push(`${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`)
  }
  if (!parts.length && iid) parts.push(iid.slice(-8))
  return parts.join(' · ') || '历史图片'
}

function viewImage(a: Asset, iid?: string) {
  const id = iid || a.picked || ''
  if (!id) { openPick(a); return }
  const isMain = a.picked === id
  viewImg.value = {
    url: imgUrl(id),
    title: `${a.code} ${a.name || ''} · ${isMain ? '当前主图' : '历史图'}`,
    sub: imageMetaText(id) + ' · ' + id,
  }
}

function setStatus(a: Asset, v: string) {
  a.status = v
  story.saveAssets()
}

async function pick(iid: string) {
  const a = pickFor.value
  if (!a) return
  try {
    const d = await studio('/story/asset-image', { method: 'POST', json: { code: a.code, iid, make_picked: true } })
    const updated = d.asset || {}
    a.images = updated.images || a.images
    a.picked = updated.picked || iid
    if (updated.status) a.status = updated.status
    story.savedAt = Math.floor(Date.now() / 1000)
    pickFor.value = null
    toast(`已绑为 ${a.code} 主参考图` + (d.status_changed ? '，状态改为「沿用现图」' : ''), 'ok')
  } catch (e: any) { toast('绑定失败：' + e.message, 'err') }
}

function unbind(a: Asset, iid: string) {
  a.images = (a.images || []).filter(x => x !== iid)
  if (a.picked === iid) a.picked = a.images[a.images.length - 1] || ''
  story.saveAssets()
  toast('已解除绑定', 'ok')
}

function pickMain(a: Asset, iid: string) {
  if (a.picked === iid) return
  a.picked = iid
  story.saveAssets()
}

function openPick(a: Asset) { pickFor.value = a }

/** 卡片上的生图任务（正在跑或 10 分钟内刚失败），用于进度条/报错 */
function jobFor(a: Asset) { return wb.assetImageJob(a.code) }
function isImgRunning(a: Asset) { return jobFor(a)?.status === 'running' || !!submitting.value[a.code] }

/**
 * 直接在卡片上生图（不弹窗）：提交服务端后台任务 → 卡片顶部进度条 → 完成后自动设为主图。
 * withRef=true 时带当前主图作为参考（仅 Tela · Ideogram 通道支持）。
 */
async function genAsset(a: Asset, withRef = false) {
  if (batchRunning.value) { toast('一键生图正在排队执行，等它结束再单独操作', 'ok'); return }
  if (isImgRunning(a)) { toast(`${a.code} 正在生图，等它完成`, 'ok'); return }
  if (!(a.image_prompt || '').trim()) { toast(`${a.code} 的 image_prompt 是空的，先写提示词`, 'err'); return }
  const provider = wb.imageProvider()
  if (withRef && provider !== 'tela') {
    toast('ComfyUI · z-image 是文生图，不支持参考图；已按文生图提交（要图生图请到设置里切 Tela · Ideogram）', 'err')
  }
  submitting.value[a.code] = true
  try {
    // 从服务端取统一处理过的提示词（带风格锚句）和该资产默认尺寸
    const pre = await studio('/story/prefill?type=asset&code=' + encodeURIComponent(a.code))
    if (provider === 'tela') {
      if (app.server.phase !== 'ready') { toast('Tela 服务还没就绪：先到设置/片场页启动 tela serve，或把生图引擎切到 ComfyUI', 'err'); return }
      if (wb.servedMode() !== 'image') { wb.switchTarget = 'image'; return }
    }
    await wb.startImageJob({
      prompt: pre.styled_prompt || pre.prompt || a.image_prompt,
      size: pre.size || (String(a.code || '').toUpperCase().startsWith('P') ? '896x1152' : '768x1344'),
      refIids: (withRef && provider === 'tela' && (a.picked || pre.picked)) ? [a.picked || pre.picked] : [],
      owner: { type: 'asset', code: a.code },
    })
    toast(`${a.code} 已提交生图（${providerLabel.value}）`, 'ok')
  } catch (e: any) {
    if (/图片模型|切到图片模型|不是图片模型/.test(e.message || '')) { wb.switchTarget = 'image'; return }
    toast(`${a.code} 生图失败：` + e.message, 'err')
  } finally {
    submitting.value[a.code] = false
  }
}

async function cp(text?: string) {
  if (!text) return
  const ok = await copyText(text)
  toast(ok ? '已复制到剪贴板' : '复制失败：请手动选中复制', ok ? 'ok' : 'err')
}

function parseSpeakers(text: string): Speaker[] {
  const out: Speaker[] = []
  const re = /(S\d{1,2})\s*[=＝:：]\s*([^、,，;；\n]+)/gi
  let m: RegExpExecArray | null
  while ((m = re.exec(text))) {
    const id = m[1].toUpperCase()
    if (!out.some(x => x.id === id)) out.push({ id, name: m[2].trim() })
  }
  return out
}
function saveSpeakers() {
  const arr = parseSpeakers(speakersDraft.value)
  const old = story.project?.speakers || []
  if (JSON.stringify(arr) === JSON.stringify(old.map(s => ({ id: s.id, name: s.name })))) return
  story.saveSpeakers(arr)
  toast('说话人已保存：' + (arr.map(s => s.id + '=' + s.name).join('、') || '（空）'), 'ok')
}
</script>

<template>
  <div class="page">
    <div class="page-head">
      <h1 class="page-title">资产</h1>
      <span class="page-sub">第 3 步 · 点击图片看大图；点缩略图下方「选为这张」切换主参考图；「生图」直接在卡片上跑（刷新页面不中断）；当前生图引擎：{{ providerLabel }}</span>
      <span class="grow"></span>
      <span class="save-badge" :class="{ saving: story.saving }">{{ story.saving ? '保存中…' : '已自动保存' }}</span>
    </div>

    <div class="card">
      <div class="row">
        <b>说话人</b>
        <input class="inp" style="flex:1;min-width:240px" v-model="speakersDraft"
               placeholder="S1=赵云、S2=曹操（用顿号分隔，格式 S编号=名字）" @blur="saveSpeakers" @keyup.enter="saveSpeakers" />
        <span class="hint" style="margin:0">分镜台词里的 (S1) 与后续配音对应这里</span>
      </div>
    </div>

    <div class="card" style="margin-top:12px">
      <div class="row">
        <button class="chip" :class="{ on: filter === 'all' }" @click="filter = 'all'">全部 {{ total }}</button>
        <button v-for="g in GROUPS" :key="g.key" class="chip" :class="{ on: filter === g.key }" @click="filter = g.key">
          {{ g.label }} {{ assets[g.key]?.length || 0 }}
        </button>
        <span class="grow"></span>
        <span class="pill ok">已绑主图 {{ boundCount }} / {{ total }}</span>
        <button class="btn sm primary" :disabled="batchRunning || batchBusy || !pendingCount" @click="genAllAssets">
          <span v-if="batchRunning || batchBusy" class="spin"></span><Icon v-else name="sparkles" :size="13" />
          {{ batchRunning ? `一键生图中 ${batchInfo!.doneCount}/${batchInfo!.total}` : (batchBusy ? '提交中…' : `一键生图（${pendingCount}）`) }}
        </button>
        <button v-if="batchRunning" class="btn sm" :disabled="!!batchInfo!.cancelRequested" @click="cancelBatch">
          {{ batchInfo!.cancelRequested ? '取消中…' : '取消' }}
        </button>
        <button class="btn sm" @click="story.load().then(syncSpeakers)"><Icon name="refresh" :size="13" />刷新</button>
      </div>
    </div>

    <div v-if="batchInfo" class="card" style="margin-top:12px" :style="{ borderColor: batchRunning ? 'rgba(224,168,74,.45)' : '' }">
      <div class="row">
        <template v-if="batchRunning">
          <span class="spin"></span>
          <b>一键生图进行中</b>
          <span class="pill">{{ batchInfo.doneCount + batchInfo.failedCount }} / {{ batchInfo.total }}</span>
          <span v-if="batchRunningItem">正在生成 <b>{{ batchRunningItem.key }}</b><span v-if="batchRunningItem.name"> {{ batchRunningItem.name }}</span> · {{ batchRunningItem.progress || 0 }}%</span>
          <span v-else-if="batchInfo.current">正在准备 {{ batchInfo.current }}…</span>
          <span class="faint small">{{ batchInfo.cancelRequested ? '取消中（等当前这张结束）…' : '服务端串行排队，刷新/关掉页面也会继续' }}</span>
        </template>
        <template v-else>
          <span class="pill" :class="batchInfo.status === 'done' ? (batchInfo.failedCount ? 'warn' : 'ok') : (batchInfo.status === 'cancelled' ? '' : 'err')">
            {{ batchInfo.status === 'done' ? (batchInfo.failedCount ? '完成（有失败）' : '已完成') : (batchInfo.status === 'cancelled' ? '已取消' : '已中断') }}
          </span>
          <b>上次一键生图：成功 {{ batchInfo.doneCount }} 个{{ batchInfo.failedCount ? `，失败 ${batchInfo.failedCount} 个` : '' }}</b>
          <span v-if="batchInfo.skippedNote" class="faint small">{{ batchInfo.skippedNote }}</span>
          <span v-if="batchInfo.error" class="job-err" style="margin:0">{{ batchInfo.error }}</span>
        </template>
        <span class="grow"></span>
        <span v-if="batchInfo.total" class="small muted">{{ batchPercent }}%</span>
      </div>
      <div v-if="batchInfo.total" class="bar" style="margin-top:8px"><i :style="{ width: Math.max(2, batchPercent) + '%' }"></i></div>
      <div v-if="batchFailedItems.length" class="small" style="margin-top:8px;color:var(--err);max-height:120px;overflow:auto">
        <div v-for="it in batchFailedItems" :key="it.key"><b>{{ it.key }}</b> {{ it.name || '' }}：{{ it.error || '失败' }}</div>
      </div>
    </div>

    <div v-if="!total" class="card" style="margin-top:12px">
      <div class="empty">
        还没有资产。资产是在「分镜」页生成某场分镜时由 LLM 自动提取的（人物 C / 道具 P / 场景 SC），<br />
        生成后会直接出现在这里，绑好主参考图就能用于镜头生视频。
      </div>
    </div>

    <template v-for="g in GROUPS" :key="g.key">
      <div v-if="filter === 'all' || filter === g.key" class="asset-group">
        <div class="asset-group-title">
          <span>{{ g.label }}</span>
          <span class="tag">{{ assets[g.key]?.length || 0 }}</span>
          <span class="faint small">{{ g.hint }}</span>
        </div>
        <div v-if="!(assets[g.key] || []).length" class="empty" style="padding:12px">暂无{{ g.label }}</div>
        <div v-else class="asset-grid">
          <div v-for="a in assets[g.key]" :key="a.code" class="asset-card" :class="{ bound: !!a.picked, running: jobFor(a)?.status === 'running' }">
            <div v-if="jobFor(a)" class="job-strip">
              <template v-if="jobFor(a)!.status === 'running'">
                <div class="job-line">
                  <span class="spin"></span>
                  <span>生图中 {{ jobFor(a)!.progress }}%</span>
                  <span v-if="jobFor(a)!.elapsed != null">· {{ jobFor(a)!.elapsed }}s</span>
                  <span class="truncate">{{ jobFor(a)!.stage || '' }}</span>
                </div>
                <div class="bar"><i :style="{ width: Math.max(2, jobFor(a)!.progress || 0) + '%' }"></i></div>
              </template>
              <div v-else class="job-err">生图失败：{{ jobFor(a)!.error || '未知错误' }}</div>
            </div>

            <div class="asset-top">
              <span class="code">{{ a.code }}</span>
              <input class="inp nm" v-model="a.name" @input="story.saveAssets()" placeholder="名称" />
              <select class="inp" :value="a.status" @change="setStatus(a, ($event.target as HTMLSelectElement).value)">
                <option v-for="o in ST_OPTIONS" :key="o.v" :value="o.v">{{ o.label }}</option>
              </select>
            </div>

            <div class="asset-main">
              <div class="asset-pic" :title="a.picked ? '点击查看大图' : '点击选图'" @click="a.picked ? viewImage(a, a.picked) : openPick(a)">
                <template v-if="a.picked">
                  <img :src="imgUrl(a.picked)" alt="" />
                  <span class="pic-zoom">看大图</span>
                </template>
                <template v-else>
                  <div>
                    <Icon name="image" :size="20" /><br />未绑图<br /><span class="faint">点击选图</span>
                  </div>
                </template>
              </div>
              <div class="asset-fields">
                <div class="row" style="gap:6px">
                  <span class="pill" :class="ST_CLS[a.status] || ''">{{ ST_CN[a.status] || a.status }}</span>
                  <span v-if="a.appears" class="faint small truncate" style="max-width:140px" :title="a.appears">出现：{{ a.appears }}</span>
                  <span class="grow"></span>
                  <button class="btn xs" @click="openPick(a)"><Icon name="image" :size="12" />选图</button>
                  <button class="btn xs primary" :disabled="batchRunning || isImgRunning(a) || !a.image_prompt" @click="genAsset(a)">
                    <span v-if="isImgRunning(a)" class="spin"></span><Icon v-else name="sparkles" :size="12" />
                    {{ isImgRunning(a) ? '生图中…' : '生图' }}
                  </button>
                </div>
                <textarea class="inp" rows="2" v-model="a.image_prompt" placeholder="生图提示词 image_prompt（点「生图」直接出图；风格锚句自动加在最前面）"
                          @input="story.saveAssets()"></textarea>
                <textarea class="inp" rows="1" v-model="a.negative" placeholder="负面提示词 negative（可空）"
                          @input="story.saveAssets()"></textarea>
              </div>
            </div>

            <textarea class="inp" rows="1" v-model="a.notes" placeholder="备注 / 锁定要点 notes"
                      style="font-size:12px;color:var(--text-2)" @input="story.saveAssets()"></textarea>

            <div class="thumbs hist-thumbs">
              <div v-for="iid in a.images || []" :key="iid" class="thumb-card" :class="{ on: a.picked === iid }">
                <div class="thumb-sm" :class="{ on: a.picked === iid }" title="点击查看大图" @click="viewImage(a, iid)">
                  <img :src="imgUrl(iid)" alt="" />
                  <button class="x" title="解绑" @click.stop="unbind(a, iid)">×</button>
                </div>
                <button class="thumb-info" :class="{ on: a.picked === iid }"
                        :title="a.picked === iid ? '当前主参考图' : '点这里选为这张主参考图（图片本体点击看大图）'"
                        @click="pickMain(a, iid)">
                  <span class="ti-main">{{ a.picked === iid ? '当前主图' : '选为这张' }}</span>
                  <span class="ti-sub">{{ imageMetaText(iid) }}</span>
                </button>
              </div>
              <button class="thumb-add" title="从图库选图绑定" @click="openPick(a)"><Icon name="plus" :size="16" /></button>
            </div>

            <div class="row small" style="gap:6px">
              <button class="btn xs ghost" :disabled="!a.image_prompt" @click="cp(a.image_prompt)"><Icon name="copy" :size="12" />复制提示词</button>
              <button class="btn xs ghost" :disabled="!a.picked || batchRunning || isImgRunning(a)" @click="genAsset(a, true)"
                      :title="wb.imageProvider() === 'tela' ? '带主图作参考再生成一张（自动设为主图）' : 'z-image 为文生图，不支持参考图'">
                <Icon name="refresh" :size="12" />拿主图再生成
              </button>
              <span class="grow"></span>
              <span v-if="a.picked" class="pill ok">主参考图已绑定</span>
            </div>
          </div>
        </div>
      </div>
    </template>

    <ImagePickerModal v-if="pickFor" :code="pickFor.code" :name="pickFor.name" :picked="pickFor.picked"
                      @close="pickFor = null" @pick="pick" @generate="genAsset(pickFor!, false); pickFor = null" />

    <Modal v-if="viewImg" :title="viewImg.title" wide @close="viewImg = null">
      <template #head>
        <a class="btn sm" :href="viewImg.url" target="_blank" rel="noopener">新窗口打开原图</a>
      </template>
      <div class="asset-viewer">
        <img :src="viewImg.url" class="preview-img" alt="" />
        <div class="preview-meta" style="margin-top:10px;margin-bottom:0">
          <span>{{ viewImg.sub }}</span>
        </div>
      </div>
    </Modal>
  </div>
</template>

<style scoped>
.asset-pic .pic-zoom {
  position: absolute; right: 4px; bottom: 4px; padding: 1px 5px; border-radius: 5px;
  background: rgba(0, 0, 0, .62); color: #fff; font-size: 10px; opacity: 0; transition: opacity .15s; pointer-events: none;
}
.asset-pic:hover .pic-zoom { opacity: 1; }
.hist-thumbs { align-items: flex-start; gap: 8px; }
.thumb-card { width: 84px; flex: none; display: flex; flex-direction: column; gap: 4px; min-width: 0; }
.thumb-card .thumb-sm { width: 84px; height: 84px; border-radius: 8px; }
.thumb-card .thumb-sm .x { width: 17px; height: 17px; line-height: 17px; font-size: 11px; }
.thumb-info {
  width: 100%; border: 1px solid var(--line); background: var(--bg); color: var(--text-2);
  border-radius: 6px; padding: 3px 4px; cursor: pointer; text-align: center; line-height: 1.25;
  display: flex; flex-direction: column; gap: 1px; min-width: 0;
}
.thumb-info:hover { border-color: var(--acc); color: var(--text); }
.thumb-info.on { border-color: var(--ok); color: var(--ok); background: rgba(99, 189, 127, .08); cursor: default; }
.thumb-info .ti-main { font-size: 11px; font-weight: 650; }
.thumb-info .ti-sub { font-size: 10px; color: var(--dim); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.thumb-add { width: 84px; height: 84px; }
.asset-viewer { display: flex; flex-direction: column; align-items: center; }
.asset-viewer .preview-img { max-height: 68vh; }
</style>