<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { useWorkbenchStore } from '@/stores/workbench'
import Modal from './Modal.vue'
import Icon from './Icon.vue'

const props = defineProps<{ code?: string; name?: string; picked?: string; busy?: boolean }>()
const emit = defineEmits<{ (e: 'close'): void; (e: 'pick', iid: string): void; (e: 'generate'): void }>()
const wb = useWorkbenchStore()
const refreshing = ref(false)

async function refresh() {
  if (refreshing.value) return
  refreshing.value = true
  try { await wb.loadImages() } finally { refreshing.value = false }
}

onMounted(() => { refresh() })
</script>

<template>
  <Modal :title="'选图' + (props.code ? ' · ' + props.code + ' ' + (props.name || '') : '')" wide @close="emit('close')">
    <template #head>
      <button class="btn sm" :disabled="refreshing" @click="refresh">
        <span v-if="refreshing" class="spin"></span><Icon v-else name="refresh" :size="13" />{{ refreshing ? '刷新中…' : '刷新' }}
      </button>
      <button class="btn sm primary" :disabled="wb.imageJobs.some(j => j.status === 'running')" @click="emit('generate')"><Icon name="sparkles" :size="13" />按提示词生图</button>
    </template>
    <div v-if="!wb.images.length" class="empty">
      图库里还没有图片。<br />点右上角「按提示词生图」直接用这个资产的提示词出图（卡片顶部看进度，完成后自动设为主图）；也可以生成后点图片绑定。
    </div>
    <div v-else class="img-grid" :class="{ 'is-busy': props.busy }" :aria-busy="props.busy ? 'true' : 'false'">
      <div v-for="it in wb.images" :key="it.id" class="img-item" :title="it.prompt_zh || it.prompt || ''" @click="!props.busy && emit('pick', it.id)">
        <div class="pic"><img :src="wb.imageThumb(it, 320)" loading="lazy" decoding="async" alt="" /></div>
        <div class="cap">{{ (it.prompt_zh || it.prompt || it.id || '').slice(0, 26) }}</div>
        <span v-if="props.picked === it.id" class="tag ok" style="position:absolute;top:5px;left:5px">当前主图</span>
      </div>
    </div>
    <div v-if="props.busy" class="hint" style="margin-top:10px;display:flex;align-items:center;gap:6px"><span class="spin"></span>正在绑定主图…</div>
    <div v-if="wb.imagesDir" class="hint" style="margin-top:10px">图片库目录：{{ wb.imagesDir }}</div>
  </Modal>
</template>