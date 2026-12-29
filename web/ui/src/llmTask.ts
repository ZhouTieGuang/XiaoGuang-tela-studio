/* 后端托管的 LLM 生成任务：GET SSE 订阅（可断线重连，用 snapshot 全量对齐）。 */
import { api, apiUrl } from './api/client'

export interface LlmTaskInfo {
  id: string
  op: 'outline' | 'script' | 'storyboard' | string
  project_id: string
  scene_id: string
  scene_index: number
  index?: number
  status: 'running' | 'done' | 'error' | 'cancelled' | string
  seq: number
  text: string
  reasoning: string
  note: string
  error: string
  result?: any
  text_len: number
  reasoning_len: number
  created_at: number
  updated_at: number
  finished_at: number
  deduped?: boolean
}

export interface FollowHandlers {
  onSnapshot?: (task: LlmTaskInfo) => void
  onReasoning?: (delta: string) => void
  onDelta?: (delta: string) => void
  onNote?: (note: string, ev: any) => void
  /** 重连状态：attempt>0 表示第几次重连尝试；0 表示已重新连上 */
  onReconnect?: (attempt: number) => void
}

export interface FollowOutcome {
  status: 'done' | 'error' | 'cancelled' | 'aborted'
  result?: any
  error?: string
  task?: LlmTaskInfo
}

export class LlmTaskGoneError extends Error {
  constructor(msg = '任务已失效（服务可能重启过），请重新发起生成') {
    super(msg)
    this.name = 'LlmTaskGoneError'
  }
}

function abortErr(): Error {
  const e = new Error('aborted')
  e.name = 'AbortError'
  return e
}

function isAbort(e: any): boolean {
  return !!e && (e.name === 'AbortError' || /aborted/i.test(String(e.message || '')))
}

function sleepAbortable(ms: number, signal?: AbortSignal): Promise<void> {
  return new Promise((resolve, reject) => {
    if (signal?.aborted) { reject(abortErr()); return }
    const t = window.setTimeout(() => { cleanup(); resolve() }, ms)
    const onAbort = () => { window.clearTimeout(t); cleanup(); reject(abortErr()) }
    const cleanup = () => signal?.removeEventListener('abort', onAbort)
    signal?.addEventListener('abort', onAbort, { once: true })
  })
}

function parseEventBlock(blk: string): any {
  const parts: string[] = []
  for (const line of blk.split('\n')) {
    if (line.startsWith('data:')) parts.push(line.slice(5).trimStart())
  }
  if (!parts.length) return null
  const raw = parts.join('\n').trim()
  if (!raw || raw === '[DONE]') return null
  try { return JSON.parse(raw) } catch { return null }
}

const IDLE_MS = 35000
const MAX_ATTEMPTS = 140

/**
 * 跟随一个后端 LLM 任务直到终态。
 * - 网络断开 / 35s 无心跳时自动退避重连；每次重连先收 snapshot（全量替换已累积的思考/正文），
 *   再继续收增量，因此刷新页面或断网重连都不会丢内容；
 * - opts.signal 中止仅停止本地监听（服务端任务继续跑），返回 { status: 'aborted' }；
 * - 任务不存在（服务重启）抛 LlmTaskGoneError。
 */
export async function followLlmTask(tid: string, h: FollowHandlers = {}, opts: { signal?: AbortSignal } = {}): Promise<FollowOutcome> {
  const url = apiUrl('/llm-tasks/' + encodeURIComponent(tid) + '/stream')
  let attempt = 0
  let reconnecting = false
  for (;;) {
    if (opts.signal?.aborted) return { status: 'aborted' }
    const ac = new AbortController()
    let idleTimer = 0
    const touch = () => {
      if (idleTimer) window.clearTimeout(idleTimer)
      idleTimer = window.setTimeout(() => { try { ac.abort() } catch {} }, IDLE_MS)
    }
    const onOuterAbort = () => { try { ac.abort() } catch {} }
    opts.signal?.addEventListener('abort', onOuterAbort, { once: true })
    let lastTask: LlmTaskInfo | undefined
    try {
      touch()
      const res = await fetch(url, {
        method: 'GET',
        headers: { Accept: 'text/event-stream' },
        cache: 'no-store',
        credentials: 'same-origin',
        signal: ac.signal,
      })
      if (res.status === 404) throw new LlmTaskGoneError()
      if (!res.ok || !res.body) throw new Error('HTTP ' + res.status)
      const rd = res.body.getReader()
      const dec = new TextDecoder()
      let buf = ''
      for (;;) {
        const { done, value } = await rd.read()
        if (done) break
        touch()
        buf += dec.decode(value, { stream: true })
        let i = 0
        while ((i = buf.indexOf('\n\n')) >= 0) {
          const blk = buf.slice(0, i)
          buf = buf.slice(i + 2)
          const ev = parseEventBlock(blk)
          if (!ev || !ev.type) continue
          if (ev.type === 'snapshot') {
            const task = ev.task as LlmTaskInfo
            lastTask = task
            if (reconnecting) { reconnecting = false; h.onReconnect?.(0) }
            attempt = 0
            h.onSnapshot?.(task)
            if (task.status === 'done') return { status: 'done', result: task.result, task }
            if (task.status === 'error') return { status: 'error', error: task.error || '生成失败', task }
            if (task.status === 'cancelled') return { status: 'cancelled', task }
            continue
          }
          if (ev.type === 'reasoning') { h.onReasoning?.(String(ev.delta || '')); continue }
          if (ev.type === 'delta') { h.onDelta?.(String(ev.delta || '')); continue }
          if (ev.type === 'note') { h.onNote?.(String(ev.note || ''), ev); continue }
          if (ev.type === 'ping') continue
          if (ev.type === 'done') return { status: 'done', result: ev.result, task: lastTask }
          if (ev.type === 'error') return { status: 'error', error: String(ev.message || '生成失败'), task: lastTask }
          if (ev.type === 'cancelled') return { status: 'cancelled', task: lastTask }
        }
      }
      // 流正常结束却没有终态事件：多半是代理/网络断开，走重连
    } catch (e: any) {
      if (opts.signal?.aborted) return { status: 'aborted' }
      if (e instanceof LlmTaskGoneError) throw e
      // 404 以外的错误（网络断开、空闲超时、连接重置）都在下面退避重连
      if (e instanceof Error && e.name === 'LlmTaskGoneError') throw e
      if (!isAbort(e) && e instanceof TypeError) {
        // fetch 网络错误：继续重试
      }
    } finally {
      if (idleTimer) window.clearTimeout(idleTimer)
      opts.signal?.removeEventListener('abort', onOuterAbort)
      try { ac.abort() } catch {}
    }
    attempt++
    if (attempt > MAX_ATTEMPTS) {
      return { status: 'error', error: '连接 Studio 失败：请确认本地服务还在运行（生成任务在服务端可能仍在继续）', task: lastTask }
    }
    reconnecting = true
    h.onReconnect?.(attempt)
    const delay = attempt <= 1 ? 400 : attempt === 2 ? 800 : attempt === 3 ? 1600 : 3000
    try {
      await sleepAbortable(delay, opts.signal)
    } catch {
      return { status: 'aborted' }
    }
  }
}

/** 查找项目当前运行中的任务（op: outline / script / storyboard；可按场次过滤） */
export async function findActiveLlmTask(pid: string, op: string, sceneId?: string): Promise<LlmTaskInfo | null> {
  try {
    const r: any = await api('/projects/' + encodeURIComponent(pid) + '/llm-tasks', { query: { active: 1, limit: 50 } })
    const tasks: LlmTaskInfo[] = Array.isArray(r?.tasks) ? r.tasks : []
    const wantSid = String(sceneId || '').trim().toUpperCase()
    for (const t of tasks) {
      if (t.op !== op) continue
      if (wantSid && String(t.scene_id || '').toUpperCase() !== wantSid) continue
      return t
    }
  } catch {}
  return null
}