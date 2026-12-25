<script setup lang="ts">
import { onMounted } from 'vue'
import { useWorkbenchStore } from '@/stores/workbench'
import Modal from './Modal.vue'
import Icon from './Icon.vue'

const props = defineProps<{ code?: string; name?: string; picked?: string }>()
const emit = defineEmits<{ (e: 'close'): void; (e: 'pick', iid: string): void; (e: 'generate'): void }>()
const wb = useWorkbenchStore()

onMounted(() => { wb.loadImages() })
</script>

<template>
  <Modal :title="'选图' + (props.code ? ' · ' + props.code + ' ' + (props.name || '') : '')" wide @close="emit('close')">
    <template #head>
      <button class="btn sm" @click="wb.loadImages()"><Icon name="refresh" :size="13" />刷新</button>
      <button class="btn sm primary" :disabled="wb.imageJobs.some(j => j.status === 'running')" @click="emit('generate')"><Icon name="sparkles" :size="13" />按提示词生图</button>
    </template>
    <div v-if="!wb.images.length" class="empty">
      图库里还没有图片。<br />点右上角「按提示词生图」直接用这个资产的提示词出图（卡片顶部看进度，完成后自动设为主图）；也可以生成后点图片绑定。
    </div>
    <div v-else class="img-grid">
      <div v-for="it in wb.images" :key="it.id" class="img-item" :title="it.prompt_zh || it.prompt || ''" @click="emit('pick', it.id)">
        <div class="pic"><img :src="wb.imageUrl(it)" loading="lazy" alt="" /></div>
        <div class="cap">{{ (it.prompt_zh || it.prompt || it.id || '').slice(0, 26) }}</div>
        <span v-if="props.picked === it.id" class="tag ok" style="position:absolute;top:5px;left:5px">当前主图</span>
      </div>
    </div>
    <div v-if="wb.imagesDir" class="hint" style="margin-top:10px">图片库目录：{{ wb.imagesDir }}</div>
  </Modal>
</template>