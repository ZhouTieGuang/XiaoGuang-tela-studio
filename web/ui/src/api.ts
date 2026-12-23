/* 统一 API / SSE 封装：与 tela-studio.py 的 /__studio/* 及反代的 /v1/* 对话 */

export async function api<T = any>(url: string, opts: RequestInit & { json?: any } = {}): Promise<T> {
  const { json, ...init } = opts as any
  const headers: Record<string, string> = { ...(init.headers || {}) }
  let body = init.body
  if (json !== undefined) {
    headers['Content-Type'] = 'application/json'
    body = JSON.stringify(json)
  }
  let res: Response
  try {
    res = await fetch(url, { ...init, headers, body })
  } catch (e: any) {
    throw new Error('连接失败：' + (e && e.message ? e.message : e))
  }
  const text = await res.text()
  let data: any = null
  try { data = text ? JSON.parse(text) : null } catch { data = { raw: text } }
  if (!res.ok || (data && data.ok === false)) {
    let msg = ''
    if (data) {
      if (typeof data.error === 'string') msg = data.error
      else if (data.error && typeof data.error === 'object') msg = data.error.message || data.error.code || JSON.stringify(data.error)
    }
    const err: any = new Error(msg || ('HTTP ' + res.status))
    err.status = res.status
    err.data = data
    throw err
  }
  return data as T
}

export const studio = <T = any>(p: string, opts: any = {}) => api<T>('/__studio' + p, opts)

export interface SseHandlers {
  delta?: (d: string) => void
  note?: (n: string, ev: any) => void
  error?: (e: Error) => void
}

/** SSE 流式 POST：delta 逐段文本；note 进度提示；返回除 delta/note/error 之外的最终事件对象 */
export async function ssePost(url: string, body: any, h: SseHandlers = {}): Promise<any> {
  const r = await fetch(url, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  })
  if (!r.ok || !r.body) {
    let t = ''
    try {
      const j = await r.json()
      t = typeof j.error === 'string' ? j.error : (j.error && j.error.message) || ''
    } catch {}
    throw new Error(t || ('HTTP ' + r.status))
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