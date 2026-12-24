/* 全局 SSE 事件总线：唯一一条 /api/v1/events 长连接，替代各页面 setInterval 轮询。
 * 事件类型：job.updated / image.updated / batch.updated / media.created / project.updated / runtime.changed */
import { ref } from 'vue'
import { eventsUrl } from '@/api'

export type BusHandler = (payload: any, ev: { id?: string; type: string; at?: number }) => void

export const EVENT_TYPES = ['job.updated', 'image.updated', 'batch.updated', 'compose.updated', 'media.created', 'project.updated', 'runtime.changed'] as const

class EventBus {
  readonly connected = ref(false)
  readonly lastEventAt = ref(0)
  private handlers = new Map<string, Set<BusHandler>>()
  private es: EventSource | null = null
  private retry = 0
  private retryTimer: number | null = null
  private started = false

  on(type: string, fn: BusHandler): () => void {
    let set = this.handlers.get(type)
    if (!set) { set = new Set(); this.handlers.set(type, set) }
    set.add(fn)
    return () => { set && set.delete(fn) }
  }

  private dispatch(type: string, env: any) {
    this.lastEventAt.value = Date.now()
    const payload = env && typeof env === 'object' && 'data' in env ? env.data : env
    const meta = { id: env && env.id != null ? String(env.id) : undefined, type, at: env && env.at }
    const set = this.handlers.get(type)
    if (set) for (const fn of Array.from(set)) { try { fn(payload, meta) } catch (e) { console.error('[events] handler error', type, e) } }
    const any = this.handlers.get('*')
    if (any) for (const fn of Array.from(any)) { try { fn(payload, meta) } catch {} }
  }

  private connect() {
    if (this.es || typeof EventSource === 'undefined') return
    let es: EventSource
    try { es = new EventSource(eventsUrl(), { withCredentials: true }) } catch { this.scheduleReconnect(); return }
    this.es = es
    es.onopen = () => { this.connected.value = true; this.retry = 0 }
    es.onerror = () => {
      this.connected.value = false
      // 浏览器会自动带 Last-Event-ID 重连；只有彻底 CLOSED 时才手动重建
      if (es.readyState === EventSource.CLOSED && this.es === es) {
        try { es.close() } catch {}
        this.es = null
        this.scheduleReconnect()
      }
    }
    for (const t of EVENT_TYPES) {
      es.addEventListener(t, (e: MessageEvent) => {
        let env: any = null
        try { env = JSON.parse(e.data) } catch { env = null }
        if (!env) return
        this.dispatch(t, env)
      })
    }
  }

  private scheduleReconnect() {
    if (this.retryTimer) return
    const delay = Math.min(10000, 800 * Math.pow(1.6, Math.min(this.retry, 6)))
    this.retry += 1
    this.retryTimer = window.setTimeout(() => {
      this.retryTimer = null
      this.connect()
    }, delay)
  }

  start() {
    if (this.started) { if (!this.es) this.connect(); return }
    this.started = true
    this.connect()
  }

  stop() {
    this.started = false
    if (this.retryTimer) { clearTimeout(this.retryTimer); this.retryTimer = null }
    if (this.es) { try { this.es.close() } catch {}; this.es = null }
    this.connected.value = false
  }
}

/** 全局单例（页面生命周期内只有一条事件连接） */
export const eventBus = new EventBus()