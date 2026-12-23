<script setup lang="ts">
import { onMounted } from 'vue'
import { useWorkbenchStore } from '@/stores/workbench'
import Modal from './Modal.vue'
import Icon from './Icon.vue'

const props = defineProps<{ shot: string; exclude?: string[] }>()
const emit = defineEmits<{ (e: 'close'): void; (e: 'pick', vid: string): void }>()
const wb = useWorkbenchStore()

onMounted(() => { wb.refreshArchive() })

function arcElapsed(x: any): number | null {
  const v = x?.elapsed ?? x?.meta?.elapsed ?? x?.meta?.upstream?.elapsed_s
  if (v === null || v === undefined || v === '' || Number.isNaN(+v)) return null
  return Math.round(+v)
}
</script>

<template>
  <Modal :title="'选片 · 设为 ' + props.shot + ' 成片'" wide @close="emit('close')">
    <template #head>
      <button class="btn sm" @click="wb.refreshArchive()"><Icon name="refresh" :size="13" />刷新</button>
    </template>
    <div v-if="!wb.archiveList.length" class="empty">
      归档里还没有视频。先去「片场」页生成视频，完成后会自动归档到这里。
    </div>
    <div v-else class="archive-grid">
      <div v-for="x in wb.archiveList" :key="x.id" class="arc-item" @click="emit('pick', x.id)">
        <div class="pic">
          <span style="position:absolute;left:50%;top:50%;transform:translate(-50%,-50%);color:var(--dim);font-size:20px;pointer-events:none">▶</span>
          <img :src="wb.archivePosterUrl(x.id) + '?t=' + (x.mtime || 0)" loading="lazy" alt="" style="position:relative"
               @error="(e: any) => { e.target.style.visibility = 'hidden' }" />
        </div>
        <div class="cap">
          <span class="t"> {{ (x.meta && x.meta.prompt ? x.meta.prompt : x.id).slice(0, 30) }}</span>
          <span v-if="arcElapsed(x) != null" class="arc-dur" title="视频生成总耗时">耗时 {{ arcElapsed(x) }}s</span>
          <span v-if="props.exclude && props.exclude.includes(x.id)" class="tag ok">已选</span>
        </div>
      </div>
    </div>
  </Modal>
</template>