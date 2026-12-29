/* Studio API v1 端点封装（契约由 docs/openapi.json 生成到 ./schema.d.ts）
 * 组件/Store 只通过这里访问后端，不再散落各接口路径。 */
import { api, apiUrl, qs, ssePost, ApiError, API_BASE, type ApiOpts, type SseHandlers } from './client'
import type { components } from './schema'

type Schemas = components['schemas']

export { api, apiUrl, qs, ssePost, ApiError, API_BASE }
export type { ApiOpts, SseHandlers }
export type { paths, components, operations } from './schema'

/* ---------- 系统 / 设置 ---------- */
export const getHealth = () => api('/health')
export const getRuntime = () => api('/runtime')
export const startRuntime = () => api('/runtime/start', { method: 'POST', json: {} })
export const stopRuntime = () => api('/runtime/stop', { method: 'POST', json: {} })
export const restartRuntime = () => api('/runtime/restart', { method: 'POST', json: {} })
export const getRuntimeLogs = (tail = 80) => api('/runtime/logs', { query: { tail } })
export const getUpdateStatus = (force = false) => api('/runtime/update', { query: force ? { force: 1 } : undefined })
export const startUpgrade = () => api('/runtime/update', { method: 'POST', json: {} })
export const switchModel = (mode: 'video' | 'image') => api('/runtime/switch-model', { method: 'POST', json: { mode } })
export const openArchiveDir = () => api('/runtime/open-dir', { method: 'POST', json: {} })

export const getSettings = () => api('/settings')
export const patchSettings = (body: any) => api('/settings', { method: 'PATCH', json: body })
export const getModels = () => api('/models')
export const getLoras = () => api('/loras')
export const getStyles = () => api('/styles')
export const getCheckpoints = () => api('/checkpoints')
export const getModelAssets = () => api('/model-assets')
export const getUiState = () => api('/ui-state')
export const patchUiState = (body: any) => api('/ui-state', { method: 'PATCH', json: body })
export const comfyStatus = (baseUrl: string) => api('/comfy/status', { method: 'POST', json: { base_url: baseUrl } })
export const getLlm = () => api('/llm')
export const saveLlm = (body: any) => api('/llm', { method: 'PATCH', json: body })
export const llmChat = (body: any) => api('/llm/chat', { method: 'POST', json: body })
// 中文编辑稿 → 实际提交模型的英文发送稿（只读预览；提交任务时后端仍会强制翻译）
export const translatePreview = (body: any): Promise<any> =>
  api('/translate/preview', { method: 'POST', json: body })

/* ---------- 项目 / 故事 / 剧本 / 分镜 ---------- */
export const listProjects = () => api('/projects')
export const createProject = (body: any) => api('/projects', { method: 'POST', json: body })
export const renameProject = (pid: string, name: string) =>
  api('/projects/' + encodeURIComponent(pid), { method: 'PATCH', json: { name } })
export const activateProject = (pid: string) =>
  api('/projects/' + encodeURIComponent(pid) + '/activate', { method: 'POST', json: {} })
export const deleteProject = (pid: string) =>
  api('/projects/' + encodeURIComponent(pid), { method: 'DELETE' })

export const getStory = (pid: string) => api('/projects/' + encodeURIComponent(pid) + '/story')
export const saveStory = (pid: string, body: any) =>
  api('/projects/' + encodeURIComponent(pid) + '/story', { method: 'PUT', json: body })
export const storyExportUrl = (pid: string, type: 'assets' | 'storyboard', scene = '') =>
  apiUrl('/projects/' + encodeURIComponent(pid) + '/story/export') + qs({ type, scene })

export const streamOutline = (pid: string, body: any, h: SseHandlers = {}, opts: { signal?: AbortSignal } = {}) =>
  ssePost('/projects/' + encodeURIComponent(pid) + '/outline:stream', body, h, opts)
export const streamSceneScript = (pid: string, sid: string, body: any, h: SseHandlers = {}, opts: { signal?: AbortSignal } = {}) =>
  ssePost('/projects/' + encodeURIComponent(pid) + '/scenes/' + encodeURIComponent(sid) + '/script:stream', body, h, opts)
export const streamSceneStoryboard = (pid: string, sid: string, body: any, h: SseHandlers = {}, opts: { signal?: AbortSignal } = {}) =>
  ssePost('/projects/' + encodeURIComponent(pid) + '/scenes/' + encodeURIComponent(sid) + '/storyboard:stream', body, h, opts)

/* LLM 生成任务（后端托管，可重连续传）：start 启动返回 task，随后用 stream 订阅 */
export const startOutlineTask = (pid: string, body: any) =>
  api('/projects/' + encodeURIComponent(pid) + '/outline:start', { method: 'POST', json: body })
export const startSceneScriptTask = (pid: string, sid: string, body: any) =>
  api('/projects/' + encodeURIComponent(pid) + '/scenes/' + encodeURIComponent(sid) + '/script:start', { method: 'POST', json: body })
export const startSceneStoryboardTask = (pid: string, sid: string, body: any) =>
  api('/projects/' + encodeURIComponent(pid) + '/scenes/' + encodeURIComponent(sid) + '/storyboard:start', { method: 'POST', json: body })
export const listLlmTasks = (pid: string, q: Record<string, any> = {}) =>
  api('/projects/' + encodeURIComponent(pid) + '/llm-tasks', { query: q })
export const getLlmTask = (tid: string) =>
  api('/llm-tasks/' + encodeURIComponent(tid))
export const cancelLlmTask = (tid: string) =>
  api('/llm-tasks/' + encodeURIComponent(tid) + '/cancel', { method: 'POST', json: {} })
export const llmTaskStreamUrl = (tid: string) =>
  apiUrl('/llm-tasks/' + encodeURIComponent(tid) + '/stream')

export const assetPrefill = (pid: string, code: string) =>
  api('/projects/' + encodeURIComponent(pid) + '/assets/' + encodeURIComponent(code) + '/prefill')
export const assetBind = (pid: string, code: string, body: { iid: string; make_picked?: boolean }) =>
  api('/projects/' + encodeURIComponent(pid) + '/assets/' + encodeURIComponent(code) + '/bind', { method: 'POST', json: body })
export const assetGenerate = (pid: string, code: string, body: any) =>
  api('/projects/' + encodeURIComponent(pid) + '/assets/' + encodeURIComponent(code) + '/generate', { method: 'POST', json: body })
export const shotPrefill = (pid: string, sid: string) =>
  api('/projects/' + encodeURIComponent(pid) + '/shots/' + encodeURIComponent(sid) + '/prefill')
export const shotBind = (pid: string, sid: string, body: { vid: string; make_picked?: boolean; manual?: boolean }) =>
  api('/projects/' + encodeURIComponent(pid) + '/shots/' + encodeURIComponent(sid) + '/bind', { method: 'POST', json: body })

/* ---------- 任务 / 事件 / 批量 / 草稿 ---------- */
export const eventsUrl = () => apiUrl('/events')
export const listJobs = (q: Record<string, any> = {}) => api<Schemas['JobListResponse']>('/jobs', { query: q })
export const getJob = (jid: string) => api<Schemas['JobEnvelope']>('/jobs/' + encodeURIComponent(jid))
export const cancelJob = (jid: string) =>
  api<Schemas['JobEnvelope']>('/jobs/' + encodeURIComponent(jid) + '/cancel', { method: 'POST', json: {} })

export const listImageJobs = (activeOnly = false) =>
  api<Schemas['ImageJobListResponse']>('/image-jobs', { query: activeOnly ? { active_only: true } : undefined })
export const submitImageJob = (body: any) => api<Schemas['ImageJobSubmitResponse']>('/image-jobs', { method: 'POST', json: body })
export const cancelImageJob = (jid: string) =>
  api<Schemas['JobEnvelope']>('/image-jobs/' + encodeURIComponent(jid) + '/cancel', { method: 'POST', json: {} })

export const listVideoJobs = () => api<Schemas['VideoJobListResponse']>('/video-jobs')
export const submitVideoJob = (body: any) => api<Schemas['VideoJobSubmitResponse']>('/video-jobs', { method: 'POST', json: body })
export const videoJobStreamUrl = (jid: string) => apiUrl('/video-jobs/' + encodeURIComponent(jid) + '/stream')
export const videoJobPreviewUrl = (jid: string, t = 0) =>
  apiUrl('/video-jobs/' + encodeURIComponent(jid) + '/preview') + (t ? '?t=' + t : '')

export const getBatch = () => api<Schemas['BatchEnvelope']>('/batches')
export const startBatch = (pid: string, body: any) =>
  api<Schemas['BatchStartResponse']>('/projects/' + encodeURIComponent(pid) + '/batches', { method: 'POST', json: body })
export const cancelBatch = () => api<Schemas['BatchEnvelope']>('/batches/cancel', { method: 'POST', json: {} })
export const cancelBatchById = (bid: string) =>
  api<Schemas['BatchEnvelope']>('/batches/' + encodeURIComponent(bid) + '/cancel', { method: 'POST', json: {} })

export const getDraft = () => api('/draft')
export const saveDraft = (body: any) => api('/draft', { method: 'PUT', json: body })
export const draftFileUrl = (fid: string, opts: { w?: number; v?: number } = {}) =>
  apiUrl('/draft/files/' + encodeURIComponent(fid)) + qs({ w: opts.w || undefined, v: opts.v || undefined })
export async function uploadDraftFile(fid: string, file: Blob): Promise<boolean> {
  try {
    const r = await fetch(draftFileUrl(fid), {
      method: 'PUT',
      headers: { 'Content-Type': (file as File).type || 'application/octet-stream' },
      body: file,
    })
    return r.ok
  } catch { return false }
}
export const deleteDraftFile = (fid: string) => api('/draft/files/' + encodeURIComponent(fid), { method: 'DELETE' })

/* ---------- 媒体 / 归档 / 合成 ---------- */
export const listImages = () => api('/images')
/** 把片场自定义参考图存入图片库，返回 { image: { id, ... } } */
export const importImage = (body: { data: string; name?: string; w?: number; h?: number }) =>
  api('/images', { method: 'POST', json: body })
export const deleteImage = (iid: string) => api('/images/' + encodeURIComponent(iid), { method: 'DELETE' })
/** 图片文件 URL。w>0 时取服务端生成的缩略图（省流量：列表/卡片/抽屉用）；w=0 为原图（下载、提交模型、看大图） */
export const imageFileUrl = (iid: string, mtime = 0, w = 0) =>
  apiUrl('/images/' + encodeURIComponent(iid) + '/file') + qs({ variant: 'jpg', w: w || undefined, t: mtime || undefined })

export const listArchive = () => api('/archive')
export const archiveVideoUrl = (aid: string) => apiUrl('/archive/' + encodeURIComponent(aid) + '/video')
/** 成片封面 URL。opts.w 取缩略图（封面墙/胶条用），opts.t 传 mtime 以便浏览器长缓存 */
export const archivePosterUrl = (aid: string, opts: { w?: number; t?: number } = {}) =>
  apiUrl('/archive/' + encodeURIComponent(aid) + '/poster') + qs({ w: opts.w || undefined, t: opts.t || undefined })
export const archiveStart = (aid: string, meta: any) =>
  api('/archive/' + encodeURIComponent(aid), { method: 'POST', json: meta })
export const archiveDelete = (aid: string) => api('/archive/' + encodeURIComponent(aid), { method: 'DELETE' })

export const getCompose = (pid: string, scope = 'all') =>
  api('/projects/' + encodeURIComponent(pid) + '/compose', { query: { scope } })
export const startCompose = (pid: string, scope = 'all', body: any = {}) =>
  api('/projects/' + encodeURIComponent(pid) + '/compose', { method: 'POST', query: { scope }, json: body })
export const clearCompose = (pid: string, scope = 'all') =>
  api('/projects/' + encodeURIComponent(pid) + '/compose', { method: 'DELETE', query: { scope } })
export const composeVideoUrl = (pid: string, scope = 'all', t = 0) =>
  apiUrl('/projects/' + encodeURIComponent(pid) + '/compose/video') + qs({ scope, t: t || undefined })
export const composePosterUrl = (pid: string, scope = 'all', t = 0, w = 0) =>
  apiUrl('/projects/' + encodeURIComponent(pid) + '/compose/poster') + qs({ scope, t: t || undefined, w: w || undefined })
export const composeSrtUrl = (pid: string, scope = 'all', t = 0) =>
  apiUrl('/projects/' + encodeURIComponent(pid) + '/compose/srt') + qs({ scope, t: t || undefined })

export const draft = { get: getDraft, save: saveDraft, fileUrl: draftFileUrl, uploadFile: uploadDraftFile }