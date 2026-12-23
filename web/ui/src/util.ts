/* 小工具：沿用旧工作台 localStorage 前缀 telaStudio.*，设置可以无缝带过来 */

export const LS = {
  get<T = any>(k: string, d: T): T {
    try {
      const v = localStorage.getItem('telaStudio.' + k)
      return v ? (JSON.parse(v) as T) : d
    } catch { return d }
  },
  set(k: string, v: any) {
    try { localStorage.setItem('telaStudio.' + k, JSON.stringify(v)) } catch {}
  },
}

export const uid = () => 'r' + Date.now().toString(36) + Math.random().toString(36).slice(2, 6)
export const clamp = (v: number, a: number, b: number) => Math.min(b, Math.max(a, v))
export const pad2 = (n: number) => String(n).padStart(2, '0')
export const fmtBytes = (b: number) => (b > 1048576 ? (b / 1048576).toFixed(1) + ' MB' : Math.round((b || 0) / 1024) + ' KB')
export const sleep = (ms: number) => new Promise<void>(r => setTimeout(r, ms))

export function fmtDur(s: number) {
  s = Math.max(0, Math.round(s || 0))
  return s >= 60 ? Math.floor(s / 60) + 'm' + pad2(s % 60) + 's' : s + 's'
}

export function fmtTime(ts?: number) {
  if (!ts) return '—'
  const d = new Date(ts * 1000)
  const now = Date.now()
  const diff = Math.floor(now / 1000 - ts)
  if (diff >= 0 && diff < 60) return '刚刚'
  if (diff >= 0 && diff < 3600) return Math.floor(diff / 60) + ' 分钟前'
  if (diff >= 0 && diff < 86400) return Math.floor(diff / 3600) + ' 小时前'
  return `${d.getFullYear()}-${pad2(d.getMonth() + 1)}-${pad2(d.getDate())} ${pad2(d.getHours())}:${pad2(d.getMinutes())}`
}

export function clock(ts?: number) {
  try { return new Date((ts || Math.floor(Date.now() / 1000)) * 1000).toTimeString().slice(0, 8) } catch { return '' }
}

/** 复制文本（非 https 局域网 IP 下 navigator.clipboard 可能不可用，降级 execCommand） */
export async function copyText(text: string): Promise<boolean> {
  try {
    if (navigator.clipboard && window.isSecureContext) {
      await navigator.clipboard.writeText(text)
      return true
    }
  } catch {}
  try {
    const ta = document.createElement('textarea')
    ta.value = text
    ta.style.position = 'fixed'
    ta.style.opacity = '0'
    document.body.appendChild(ta)
    ta.select()
    const ok = document.execCommand('copy')
    ta.remove()
    return ok
  } catch { return false }
}