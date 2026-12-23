<script setup lang="ts">
import { onBeforeUnmount, ref } from 'vue'

defineProps<{ text: string }>()
const open = ref(false)
const btn = ref<HTMLElement | null>(null)
const tipStyle = ref<Record<string, string>>({})

function place() {
  if (!btn.value) return
  const r = btn.value.getBoundingClientRect()
  const vw = window.innerWidth, vh = window.innerHeight
  const w = Math.min(340, vw - 16)
  let left = r.left + r.width / 2 - w / 2
  left = Math.max(8, Math.min(left, vw - w - 8))
  const base: Record<string, string> = { left: left + 'px', width: w + 'px' }
  if (r.bottom > vh * 0.56) {
    base.bottom = Math.max(8, vh - r.top + 8) + 'px'
  } else {
    base.top = Math.round(r.bottom + 8) + 'px'
  }
  tipStyle.value = base
}
function show() { open.value = true; place() }
function hide() { open.value = false }
function toggle() { if (open.value) hide(); else show() }
function onDocPointer(e: MouseEvent) {
  if (!open.value) return
  if (btn.value && btn.value.contains(e.target as Node)) return
  hide()
}
function onKey(e: KeyboardEvent) { if (e.key === 'Escape') hide() }
function onViewport() { if (open.value) place() }

if (typeof document !== 'undefined') {
  document.addEventListener('click', onDocPointer, true)
  document.addEventListener('keydown', onKey)
  window.addEventListener('scroll', onViewport, true)
  window.addEventListener('resize', onViewport)
}
onBeforeUnmount(() => {
  if (typeof document !== 'undefined') {
    document.removeEventListener('click', onDocPointer, true)
    document.removeEventListener('keydown', onKey)
    window.removeEventListener('scroll', onViewport, true)
    window.removeEventListener('resize', onViewport)
  }
})
</script>

<template>
  <span ref="btn" class="q" tabindex="0" role="button" aria-label="参数说明"
        @mouseenter="show" @mouseleave="hide" @focus="show" @blur="hide" @click.stop="toggle">?</span>
  <Teleport to="body">
    <div v-if="open" class="help-tip" :style="tipStyle">{{ text }}</div>
  </Teleport>
</template>