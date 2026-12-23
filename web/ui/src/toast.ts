import { reactive } from 'vue'

export interface ToastItem { id: number; msg: string; kind: string }

export const toasts = reactive<ToastItem[]>([])
let seq = 1

export function toast(msg: string, kind: '' | 'ok' | 'err' = '') {
  const id = seq++
  toasts.push({ id, msg, kind })
  window.setTimeout(() => {
    const i = toasts.findIndex(t => t.id === id)
    if (i >= 0) toasts.splice(i, 1)
  }, kind === 'err' ? 6500 : 3500)
}