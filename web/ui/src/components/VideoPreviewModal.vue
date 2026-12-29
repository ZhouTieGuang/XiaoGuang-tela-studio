<script setup lang="ts">
import { computed, ref } from 'vue'
import { useWorkbenchStore } from '@/stores/workbench'
import Modal from './Modal.vue'
import Icon from './Icon.vue'

const wb = useWorkbenchStore()
const job = computed(() => wb.previewJob)
const ctx = computed(() => wb.prefillCtx)
const binding = ref(false)

async function doBind() {
  if (!job.value || binding.value || wb.bindBusy) return
  binding.value = true
  try { await wb.bindVideoToShot(job.value.id) } finally { binding.value = false }
}
</script>

<template>
  <Modal v-if="job" :title="'成片 · ' + job.id.slice(-12)" wide @close="wb.closePreview()">
    <div class="preview-meta">
      <span v-if="job.size"><b>{{ job.size }}</b></span>
      <span v-if="job.frames"><b>{{ job.frames }}f</b> · {{ (Number(job.frames) / 24).toFixed(1) }}s</span>
      <span v-if="job.seed !== undefined && job.seed !== null">seed <b>{{ job.seed }}</b></span>
      <span v-if="job.archived" class="pill ok">已归档</span>
    </div>
    <div v-if="wb.previewLoading" class="empty">正在读取视频…</div>
    <div v-else-if="wb.previewError" class="empty" style="color:var(--err)">{{ wb.previewError }}</div>
    <video v-else-if="wb.previewUrl" class="preview-media" :src="wb.previewUrl" controls autoplay playsinline></video>
    <div v-if="job.prompt" class="preview-prompt">
      <div class="preview-prompt-label">提示词</div>
      <div class="preview-prompt-text">{{ job.prompt }}</div>
    </div>
    <template #foot>
      <button v-if="ctx && ctx.type === 'shot'" class="btn ok" :disabled="ctx.bound.includes(job.id) || binding || wb.bindBusy"
              @click="doBind">
        <span v-if="binding || wb.bindBusy" class="spin"></span>
        {{ (binding || wb.bindBusy) ? '设为成片中…' : (ctx.bound.includes(job.id) ? '已设为 ' + ctx.shot + ' 成片' : '↩ 设为 ' + ctx.shot + ' 成片') }}
      </button>
      <button class="btn" @click="wb.downloadJob(job)"><Icon name="download" :size="14" />下载 MP4</button>
      <button class="btn primary" @click="wb.closePreview()">关闭</button>
    </template>
  </Modal>
</template>