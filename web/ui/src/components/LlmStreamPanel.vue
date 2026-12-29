<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'

const props = defineProps<{
  reasoning?: string
  text?: string
  note?: string
  thinking?: boolean
  reconnecting?: boolean
  /** 是否正在生成（显示动态状态点） */
  running?: boolean
}>()

const reasoning = computed(() => props.reasoning || '')
const text = computed(() => props.text || '')
const active = computed(() => !!props.running || !!props.thinking || !!props.reconnecting)

const noteText = computed(() => {
  const n = String(props.note || '').trim()
  if (!n) return ''
  if (n === 'reasoning') return '模型正在思考…'
  if (n === 'truncated') return '输出达到长度上限，正在压缩要求后重试…'
  if (n === 'retry') return '上次输出不完整，正在重试…'
  return n
})

const statusText = computed(() => {
  if (props.reconnecting) return '连接中断，正在自动重连…'
  if (noteText.value) return noteText.value
  if (reasoning.value && !text.value) return '模型思考中，已思考 ' + reasoning.value.length + ' 字…'
  if (text.value) return '模型输出中…'
  if (active.value) return '等待模型响应…'
  return '已结束'
})

const reasonEl = ref<HTMLElement | null>(null)
const textEl = ref<HTMLElement | null>(null)
function stickBottom(el: HTMLElement | null) {
  if (!el) return
  el.scrollTop = el.scrollHeight
}
watch(reasoning, () => nextTick(() => stickBottom(reasonEl.value)))
watch(text, () => nextTick(() => stickBottom(textEl.value)))
</script>

<template>
  <div class="llm-stream">
    <div class="llm-stream-head">
      <span class="llm-dot" :class="{ on: active && !reconnecting, re: !!reconnecting }"></span>
      <span class="llm-status">{{ statusText }}</span>
      <span class="llm-counts">
        <span v-if="reasoning.length">思考 {{ reasoning.length }} 字</span>
        <span v-if="text.length">输出 {{ text.length }} 字</span>
      </span>
    </div>
    <div v-if="reasoning" class="reason-block">
      <div class="reason-k">思考过程（实时）</div>
      <pre ref="reasonEl" class="rawbox reason-box">{{ reasoning }}</pre>
    </div>
    <div v-if="text" class="reason-block">
      <div class="reason-k">模型输出（实时）</div>
      <pre ref="textEl" class="rawbox llm-out-box">{{ text }}</pre>
    </div>
    <div v-if="!reasoning && !text" class="llm-wait">
      <span v-if="active" class="spin"></span>
      <span>{{ reconnecting ? '网络恢复后会自动接上，已生成的内容不会丢失…' : '模型还没有返回内容，正在等待首个响应…' }}</span>
    </div>
  </div>
</template>