<script setup lang="ts">
import { nextTick, onMounted, onUnmounted, ref } from 'vue'
import Icon from './Icon.vue'

defineProps<{ title?: string; wide?: boolean; sm?: boolean }>()
const emit = defineEmits<{ (e: 'close'): void }>()

const box = ref<HTMLElement | null>(null)
const closeBtn = ref<HTMLButtonElement | null>(null)
let prevFocus: HTMLElement | null = null

function focusables(): HTMLElement[] {
  const root = box.value
  if (!root) return []
  return Array.from(root.querySelectorAll<HTMLElement>(
    'a[href], button:not([disabled]), textarea:not([disabled]), input:not([disabled]), select:not([disabled]), [tabindex]:not([tabindex="-1"])',
  )).filter(el => el.offsetParent !== null || el === document.activeElement)
}

function onKey(e: KeyboardEvent) {
  if (e.key === 'Escape') { emit('close'); return }
  if (e.key !== 'Tab') return
  const list = focusables()
  if (!list.length) { e.preventDefault(); return }
  const first = list[0]
  const last = list[list.length - 1]
  const active = document.activeElement as HTMLElement | null
  const inside = !!(active && box.value && box.value.contains(active))
  if (e.shiftKey) {
    if (!inside || active === first) { e.preventDefault(); last.focus() }
  } else if (!inside || active === last) {
    e.preventDefault(); first.focus()
  }
}

onMounted(() => {
  prevFocus = document.activeElement as HTMLElement | null
  document.addEventListener('keydown', onKey, true)
  nextTick(() => closeBtn.value?.focus())
})
onUnmounted(() => {
  document.removeEventListener('keydown', onKey, true)
  if (prevFocus && prevFocus.isConnected) { try { prevFocus.focus() } catch {} }
})
</script>

<template>
  <Teleport to="body">
    <div class="mask" @mousedown.self="emit('close')">
      <div ref="box" class="modal" :class="{ wide, sm }" role="dialog" aria-modal="true"
           :aria-label="title || '对话框'" tabindex="-1">
        <div class="modal-head">
          <h3>{{ title }}</h3>
          <span class="grow"></span>
          <slot name="head" />
          <button ref="closeBtn" class="btn ghost icon sm" aria-label="关闭" title="关闭" @click="emit('close')"><Icon name="x" :size="15" /></button>
        </div>
        <div class="modal-body"><slot /></div>
        <div v-if="$slots.foot" class="modal-foot"><slot name="foot" /></div>
      </div>
    </div>
  </Teleport>
</template>