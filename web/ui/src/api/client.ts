/* 统一 API 客户端（P4）：/api/v1 资源面 + 错误包络解析 + SSE POST */

export const API_BASE = '/api/v1'

export class ApiError extends Error {
  status: number
  code: string
  details: any
  data: any
  constructor(message: string, opts: { status?: number; code?: string; details?: any; data?: any } = {}) {
    super(message)
    this.name = 'ApiError'
    this.status = opts.status ?? 0
    this.code = opts.code || ''
    this.details = opts.details
    this.data = opts.data
  }
}

/** 把 /api/v1 路径或已带前缀的路径转成可直接放进 <img>/<a> 的 URL */
export function apiUrl(path: string): string {
  if (!path) return ''
  if (/^(https?:|blob:|data:)/.test(path)) return path
  if (path.startsWith('/api/') || path.startsWith('/v1/')) return path
  return API_BASE + (path.startsWith('/') ? path : '/' + path)
}

export function qs(params?: Record<string, any>): string {
  if (!params) return ''
  const sp = new URLSearchParams()
  for (const [k, v] of Object.entries(params)) {
    if (v === undefined || v === null || v === '') continue
    sp.set(k, String(v))
  }
  const s = sp.toString()
  return s ? '?' + s : ''
}

function parseError(status: number, data: any): ApiError {
  let code = ''
  let message = ''
  let details: any = undefined
  if (data && typeof data === 'object') {
    const e = (data as any).error
    if (typeof e === 'string') message = e
    else if (e && typeof e === 'object') {
      code = String(e.code || '')
      message = String(e.message || e.code || '')
      details = e.details
    } else if ((data as any).detail) {
      const d = (data as any).detail
      message = typeof d === 'string' ? d : JSON.stringify(d)
    }
  }
  return new ApiError(message || ('HTTP ' + status), { status, code, details, data })
}

export type ApiOpts = RequestInit & { json?: any; query?: Record<string, any> }

/** 所有 Studio API 调用入口：url 以 / 开头时自动加 /api/v1 前缀 */
export async function api<T = any>(url: string, opts: ApiOpts = {}): Promise<T> {
  const { json, query, ...init } = opts as any
  const target = apiUrl(url) + qs(query)
  const headers: Record<string, string> = { ...(init.headers || {}) }
  let body = init.body
  if (json !== undefined) {
    headers['Content-Type'] = 'application/json'
    body = JSON.stringify(json)
  }
  let res: Response
  try {
    res = await fetch(target, { credentials: 'same-origin', ...init, headers, body })
  } catch (e: any) {
    throw new ApiError('连接失败：' + (e && e.message ? e.message : e), { code: 'network_error' })
  }
  const text = await res.text()
  let data: any = null
  try { data = text ? JSON.parse(text) : null } catch { data = { raw: text } }
  if (!res.ok || (data && typeof data === 'object' && data.ok === false)) {
    throw parseError(res.status, data)
  }
  return data as T
}

export interface SseHandlers {
  delta?: (d: string) => void
  reasoning?: (r: string) => void
  note?: (n: string, ev: any) => void
  error?: (e: Error) => void
}

/** SSE 流式 POST（大纲/剧本/分镜生成）：delta 逐段文本；note 进度提示；返回最终事件对象 */
export async function ssePost(path: string, body: any, h: SseHandlers = {}, opts: { signal?: AbortSignal } = {}): Promise<any> {
  const r = await fetch(apiUrl(path), {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
    signal: opts.signal,
  })
  if (!r.ok || !r.body) {
    let t = ''
    try {
      const j = await r.json()
      t = typeof j.error === 'string' ? j.error : (j.error && j.error.message) || ''
    } catch {}
    throw new ApiError(t || ('HTTP ' + r.status), { status: r.status })
  }
  const rd = r.body.getReader()
  const dec = new TextDecoder()
  let buf = ''
  let err: Error | null = null
  let fin: any = null
  for (;;) {
    const { done, value } = await rd.read()
    if (done) break
    buf += dec.decode(value, { stream: true })
    let i: number
    while ((i = buf.indexOf('\n\n')) >= 0) {
      const blk = buf.slice(0, i)
      buf = buf.slice(i + 2)
      for (const line of blk.split('\n')) {
        if (!line.startsWith('data:')) continue
        const p = line.slice(5).trim()
        if (!p || p === '[DONE]') continue
        try {
          const o = JSON.parse(p)
          if (o.error) {
            err = new Error(typeof o.error === 'string' ? o.error : JSON.stringify(o.error))
            h.error && h.error(err)
          } else if (o.reasoning) {
            h.reasoning && h.reasoning(String(o.reasoning))
          } else if (o.delta) {
            h.delta && h.delta(o.delta)
          } else if (o.note) {
            h.note && h.note(String(o.note), o)
          } else {
            fin = o
          }
        } catch {}
      }
    }
  }
  if (err) throw err
  return fin
}