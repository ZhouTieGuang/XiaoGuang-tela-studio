<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useWorkbenchStore } from '@/stores/workbench'
import { getModels } from '@/api'
import { toast } from '@/toast'
import Modal from './Modal.vue'

/* 全局「切换图片/视频模型」确认框：任何页面调用 wb.requestMode(target) 都会弹出（已在 App.vue 挂载一次） */
const wb = useWorkbenchStore()
const switchInfo = ref<any>(null)

watch(() => wb.switchTarget, async (t) => {
  if (!t) { switchInfo.value = null; return }
  try {
    switchInfo.value = await getModels()
  } catch { switchInfo.value = null }
})

const swTargetCk = computed(() => {
  const t = wb.switchTarget
  const im = (switchInfo.value && switchInfo.value.image) || {}
  const vd = (switchInfo.value && switchInfo.value.video) || {}
  return t === 'image' ? (im.checkpoint || im.configured || 'ideogram_4.6_int8_convrot.safetensors') : (vd.checkpoint || '')
})
const swCanLoad = computed(() => {
  const t = wb.switchTarget
  if (t === 'image') return !switchInfo.value || !!(switchInfo.value.image && switchInfo.value.image.ready)
  if (t === 'video') return !switchInfo.value || !!(switchInfo.value.video && switchInfo.value.video.ready !== false && switchInfo.value.video.exists !== false)
  return false
})
const swWarn = computed(() => {
  const t = wb.switchTarget
  const info = switchInfo.value
  if (!info) return ''
  if (t === 'image' && info.image && !info.image.ready) {
    const miss = (info.image.missing || []).map((x: any) => x.subdir + '\\' + x.want).join('、')
    return '图片模型还没下载完整，缺少：' + (miss || '（组件缺失）') + '。去「设置 → 图片模型」查看下载提示。'
  }
  if (t === 'video' && info.video && (info.video.ready === false || info.video.exists === false)) {
    return (info.video.error || ('找不到视频模型文件：' + (info.video.checkpoint || '（未配置）'))) + ' 去「设置 → 视频模型」查看下载提示。'
  }
  return ''
})
function switchUiOnly() {
  const t = wb.switchTarget
  if (!t) return
  wb.switchTarget = ''
  wb.setMode(t)
  toast(t === 'image' ? '已切到图片界面（模型未切换）' : '已切到视频界面（模型未切换）', 'ok')
}
</script>

<template>
  <Modal v-if="wb.switchTarget" :title="'切换到' + (wb.switchTarget === 'image' ? '图片生成' : '视频生成') + '？'" @close="wb.switchTarget = ''">
    <div class="field">
      <div class="lbl">当前模型</div>
      <div class="card" style="padding:8px 10px"><b>{{ wb.servedCheckpoint().replace('.safetensors', '') || '—' }}</b>
        <span class="muted small">（{{ wb.servedMode() === 'image' ? '图片模型' : '视频模型' }}）</span></div>
    </div>
    <div class="field">
      <div class="lbl">目标模型</div>
      <div class="card" style="padding:8px 10px"><b>{{ String(swTargetCk).replace('.safetensors', '') || '—' }}</b>
        <span class="muted small">（{{ wb.switchTarget === 'image' ? '图片模型' : '视频模型' }}）</span></div>
    </div>
    <p class="hint" style="margin:0 0 8px">
      切换需要先卸载当前模型（结束 tela serve，释放显存），再用目标模型重新启动加载（约 15–60 秒），期间不能生成；视频与图片的提示词、参考素材会分别保留，切回即恢复，最近图片 / 任务 / 归档都会保留。
    </p>
    <p v-if="swWarn" class="hint" style="color:var(--err);margin:0 0 8px">{{ swWarn }}</p>
    <div v-if="wb.switching" class="row" style="margin-top:6px">
      <span class="spin"></span><span class="small">{{ wb.switchPhase }}</span>
    </div>
    <div v-else-if="wb.switchPhase" class="small" style="color:var(--err)">{{ wb.switchPhase }}</div>
    <template #foot>
      <button v-if="wb.switchTarget === 'image'" class="btn ghost" :disabled="wb.switching" @click="switchUiOnly">仅切界面（不卸载）</button>
      <button class="btn" :disabled="wb.switching" @click="wb.switchTarget = ''">取消</button>
      <button class="btn primary" :disabled="wb.switching || !swCanLoad" @click="!wb.switching && wb.confirmSwitchModel(wb.switchTarget)">
        <span v-if="wb.switching" class="spin"></span>
        {{ wb.switching ? '正在切换…' : (wb.switchTarget === 'image' ? '卸载视频模型并加载图片模型' : '卸载图片模型并加载视频模型') }}
      </button>
    </template>
  </Modal>
</template>