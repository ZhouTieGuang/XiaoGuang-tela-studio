/* 片场生成域：常量、类型与纯函数（从原 stores/workbench.ts 拆出） */

export const FPS = 24
export const FRAME_STEP = 17
export const FRAME_BASE = 5
export const DUR_SECONDS = [1, 2, 3, 4, 5, 6, 7, 8, 9, 10]
export const snapUpFrames = (x: number) => x + (FRAME_BASE - (x % FRAME_STEP) + FRAME_STEP) % FRAME_STEP
export const snapFrames = (sec: number) => snapUpFrames(Math.max(1, Math.round(sec * FPS)))
export const DURS = DUR_SECONDS.map(snapFrames)

// 视频分辨率：按 H3 原生 768p（短边 768、32 对齐）为「中」档默认，另给高/低两挡；group 用于下拉分组展示
export const SIZES = [
  { k: '0.92mp', label: '自适应 0.92mp', group: '引擎自适应' },
  { k: '1536x864', label: '1536×864 · 高', group: '16:9 横屏' },
  { k: '1344x768', label: '1344×768 · 中（原生·默认）', group: '16:9 横屏' },
  { k: '1024x576', label: '1024×576 · 低（快）', group: '16:9 横屏' },
  { k: '864x1536', label: '864×1536 · 高', group: '9:16 竖屏' },
  { k: '768x1344', label: '768×1344 · 中（原生·默认）', group: '9:16 竖屏' },
  { k: '576x1024', label: '576×1024 · 低（快）', group: '9:16 竖屏' },
  { k: '864x1152', label: '864×1152 · 高', group: '3:4 竖屏' },
  { k: '768x1024', label: '768×1024 · 中（原生·默认）', group: '3:4 竖屏' },
  { k: '576x768', label: '576×768 · 低（快）', group: '3:4 竖屏' },
  { k: '1152x864', label: '1152×864 · 高', group: '4:3 横屏' },
  { k: '1024x768', label: '1024×768 · 中（原生·默认）', group: '4:3 横屏' },
  { k: '768x576', label: '768×576 · 低（快）', group: '4:3 横屏' },
  { k: '960x960', label: '960×960 · 高', group: '1:1 方形' },
  { k: '768x768', label: '768×768 · 中（原生·默认）', group: '1:1 方形' },
  { k: '576x576', label: '576×576 · 低（快）', group: '1:1 方形' },
]
// 各画幅的视频分辨率三档：中档 = H3 原生 768p，也是新建/切换项目后的默认档位
export const VIDEO_SIZE_TIERS: Record<string, { high: string; medium: string; low: string }> = {
  '16:9': { high: '1536x864', medium: '1344x768', low: '1024x576' },
  '9:16': { high: '864x1536', medium: '768x1344', low: '576x1024' },
  '3:4': { high: '864x1152', medium: '768x1024', low: '576x768' },
  '4:3': { high: '1152x864', medium: '1024x768', low: '768x576' },
  '1:1': { high: '960x960', medium: '768x768', low: '576x576' },
}
export const DEFAULT_PROJECT_ASPECT = '9:16'
/** 某画幅的默认（中档）视频分辨率；未知画幅回退到后端默认画幅 9:16 */
export function defaultVideoSize(aspect?: string): string {
  const t = VIDEO_SIZE_TIERS[String(aspect || '').trim()] || VIDEO_SIZE_TIERS[DEFAULT_PROJECT_ASPECT]
  return t.medium
}
/** 某画幅的合法档位（高/中/低） */
export function videoSizeTiers(aspect?: string): string[] {
  const t = VIDEO_SIZE_TIERS[String(aspect || '').trim()] || VIDEO_SIZE_TIERS[DEFAULT_PROJECT_ASPECT]
  return [t.high, t.medium, t.low]
}
export const IMG_SIZES = [
  { k: '1024x1024', label: '1024×1024 · 方图 1:1' },
  { k: '768x1344', label: '768×1344 · 竖图 9:16' },
  { k: '1344x768', label: '1344×768 · 横图 16:9' },
  { k: '1024x576', label: '1024×576 · 横屏 16:9' },
  { k: '576x1024', label: '576×1024 · 竖屏 9:16' },
  { k: '1216x832', label: '1216×832 · 横图 3:2' },
  { k: '832x1216', label: '832×1216 · 竖图 2:3' },
]
export const REF_LIMITS = { image: 9, video: 3, audio: 3, total: 12 }

export interface RefItem {
  id: string
  draftId?: string
  kind: 'image' | 'video' | 'audio'
  file: File | Blob | null
  url: string
  name: string
  bytes: number
  w: number
  h: number
  role: string
  /** 从分镜预填时对应的资产编号（如 C02 / P05 / SC03），用于写回分镜参考槽 */
  asset?: string
  /** 自定义参考图已存入图片库后的图片 id（无资产编号时用于写回分镜参考槽） */
  iid?: string
  /** 用户自行上传/选择的自定义参考图（不是资产库主图），写回时以 iid 存入分镜 refs */
  custom?: boolean
  sizeMode: 'match' | 'mp' | 'max'
  sizeMp: number
  win: string
  promptOnly: boolean
  autoDesc?: string
  missing?: boolean
  draftUploaded?: boolean
  restored?: boolean
}

export interface Job {
  id: string
  createdAt: number
  prompt: string
  model?: string
  size?: string
  frames?: number
  seed?: any
  status: string
  progress: number
  error?: string | null
  poster?: string
  archived?: boolean
  missing?: boolean
  elapsed?: number
  first_frame?: boolean
  tela?: any
  fromArchive?: boolean
  owner?: { type: string; shot?: string; code?: string; [k: string]: any }
  bound?: boolean
}

export interface BatchItem {
  key: string
  name?: string
  group?: string
  scene?: string
  status: 'pending' | 'running' | 'done' | 'failed' | 'skipped' | string
  progress?: number
  stage?: string
  error?: string
  prefillCtx?: any
  job?: string
  iid?: string
  vid?: string
  elapsed?: number
}
export interface BatchState {
  kind: 'asset_image' | 'shot_video' | string
  project?: string
  scene?: string
  status: 'running' | 'done' | 'failed' | 'cancelled' | string
  items: BatchItem[]
  total: number
  doneCount: number
  failedCount: number
  skippedCount: number
  processedCount?: number
  skippedPre?: number
  skippedNote?: string
  current?: string
  error?: string
  cancelRequested?: boolean
  startedAt?: number
  updatedAt?: number
  finishedAt?: number
}

export interface ImageJob {
  id: string
  kind: 'image'
  status: 'running' | 'done' | 'failed'
  progress: number
  stage?: string
  createdAt: number
  updatedAt?: number
  owner?: { type: string; code?: string; [k: string]: any }
  prompt?: string
  size?: string
  model?: string
  provider?: string
  elapsed?: number
  error?: string
  requested_refs?: number
  refs_used?: number
  result?: { iid: string; id?: string; w?: number; h?: number; size?: string; seed?: any; model?: string; elapsed?: number } | null
  bound?: any
}

export interface ImageItem {
  id: string
  createdAt?: number
  prompt?: string
  size?: string
  w?: number
  h?: number
  seed?: any
  model?: string
  steps?: any
  sampler?: string
  elapsed?: number
  refsCount?: number
  mtime?: number
  [k: string]: any
}

export type PrefillCtx =
  | { type: 'asset'; code: string; name: string; project?: string; bound: string[] }
  | { type: 'shot'; shot: string; project?: string; bound: string[] }

export const defForm = () => ({
  model: '', size: defaultVideoSize(), frames: 73, seed: -1 as any,
  steps: '', sampler: '', cfg: '', shift: '', audio: '',
  guidance: '', slg: '', denoise: '', crf: 16, pixfmt: '', upscaler: '',
  refmod: '', neg: '', dial: '', extra: '', facefix: false, remake: false,
  prompt: '',
})

export const activeStatus = (s: string) => s === 'queued' || s === 'in_progress'
export const statusText = (s: string) => (({ queued: '排队', in_progress: '生成中', completed: '完成', failed: '失败', cancelled: '取消' }) as any)[s] || s
export const isIdeogram = (name: any) => /ideogram/i.test(String(name || ''))

export function readAsDataUrl(file: Blob): Promise<string> {
  return new Promise((res, rej) => {
    const fr = new FileReader()
    fr.onload = () => res(fr.result as string)
    fr.onerror = () => rej(new Error('读取参考文件失败'))
    fr.readAsDataURL(file)
  })
}
export function blobToDataUrl(blob: Blob): Promise<string> {
  return new Promise((res, rej) => { const fr = new FileReader(); fr.onload = () => res(fr.result as string); fr.onerror = rej; fr.readAsDataURL(blob) })
}
export function loadImageEl(src: string): Promise<HTMLImageElement> {
  return new Promise((res, rej) => { const i = new Image(); i.onload = () => res(i); i.onerror = () => rej(new Error('图片解码失败')); i.src = src })
}