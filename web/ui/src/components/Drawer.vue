<script setup lang="ts">
import { nextTick, onMounted, onUnmounted, ref } from 'vue'
import Icon from './Icon.vue'

withDefaults(defineProps<{ title?: string; width?: number }>(), { width: 480 })
const emit = defineEmits<{ (e: 'close'): void }>()
const closeBtn = ref<HTMLButtonElement | null>(null)

function onKey(e: KeyboardEvent) { if (e.key === 'Escape') emit('close') }
onMounted(() => {
  document.addEventListener('keydown', onKey)
  nextTick(() => closeBtn.value?.focus())
})
onUnmounted(() => document.removeEventListener('keydown', onKey))
</script>

<template>
  <Teleport to="body">
    <div class="drawer-mask" @mousedown.self="emit('close')">
      <aside class="drawer" role="dialog" aria-modal="true" :aria-label="title || '详情'" :style="{ width: width + 'px' }">
        <div class="drawer-head">
          <h3>{{ title }}</h3>
          <span class="grow"></span>
          <slot name="head" />
          <button ref="closeBtn" class="btn ghost icon sm" aria-label="关闭" @click="emit('close')">
            <Icon name="x" :size="15" />
          </button>
        </div>
        <div class="drawer-body"><slot /></div>
        <div v-if="$slots.foot" class="drawer-foot"><slot name="foot" /></div>
      </aside>
    </div>
  </Teleport>
</template>