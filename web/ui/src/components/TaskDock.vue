<script setup lang="ts">
import { computed, ref } from 'vue'
import { useWorkbenchStore } from '@/stores/workbench'
import Icon from './Icon.vue'

const wb = useWorkbenchStore()
const open = ref(false)

const activeTasks = computed(() => wb.jobs.filter(j => wb.activeStatus(j.status)))
const topActive = computed(() => activeTasks.value[0] || null)
const recent = computed(() => {
  const ids = new Set(activeTasks.value.map(j => j.id))
  return wb.jobs.filter(j => !ids.has(j.id)).slice(0, 6)
})
const shotCtx = computed(() => (wb.prefillCtx && wb.prefillCtx.type === 'shot' ? wb.prefillCtx : null))

function stageOf(j: any) {
  if (j.status === 'queued') return '排队中 · 等待 GPU'
  if (j.status === 'failed') return '失败'
  if (j.status === 'cancelled') return '已取消'
  if (j.status === 'completed') return '完成'
  const p = j.progress || 0
  if (p <= 2) return '准备任务'
  if (p < 18) return '编码参考 / 文本'
  if (p < 92) return '扩散采样'
  if (p < 100) return '解码 / 编码视频'
  return '收尾'
}
</script>

<template>
  <footer class="dock">
    <div class="dock-bar" @click="open = !open">
      <Icon name="film" :size="15" />
      <b style="font-weight:600;color:var(--text)">任务台</b>
      <template v-if="topActive">
        <span class="spin" style="border-color:rgba(224,168,74,.3);border-top-color:var(--acc)"></span>
        <span>进行中 {{ activeTasks.length }} · {{ stageOf(topActive) }} {{ Math.round(topActive.progress || 0) }}%</span>
      </template>
      <span v-else class="muted">没有进行中的任务 · 最近 {{ wb.jobs.length }} 条</span>
      <span class="grow"></span>
      <span class="muted small">点击{{ open ? '收起' : '展开' }}</span>
      <Icon :name="open ? 'chevron-down' : 'chevron-up'" :size="14" />
    </div>
    <div v-if="open" class="dock-body">
      <div v-if="!activeTasks.length && !recent.length" class="empty">还没有生成任务。去「片场」页提交一个视频任务吧。</div>
      <div v-for="j in activeTasks" :key="j.id" class="dock-task">
        <div class="cover">
          <img v-if="wb.livePreviewUrl(j.id)" :src="wb.livePreviewUrl(j.id)" alt="" />
          <span v-else-if="j.status !== 'queued'" class="spin"></span>
          <span v-else>…</span>
        </div>
        <div class="info">
          <div class="l1">
            <span class="pill" :class="j.status === 'queued' ? 'warn' : 'info'">{{ wb.statusText(j.status) }}</span>
            <span class="mono small">{{ j.id.slice(-8) }}</span>
            <span class="mono small">{{ j.size }} · {{ j.frames }}f</span>
            <b class="mono small" style="color:var(--acc)">{{ Math.round(j.progress || 0) }}%</b>
          </div>
          <div class="bar" style="margin:3px 0 3px"><i :style="{ width: Math.max(3, j.progress || 0) + '%' }"></i></div>
          <div class="l2">{{ stageOf(j) }} · {{ (j.prompt || '').slice(0, 60) }}</div>
        </div>
      </div>
      <div v-for="j in recent" :key="j.id" class="dock-task">
        <div class="cover">
          <img v-if="wb.jobCoverSrc(j)" :src="wb.jobCoverSrc(j)" alt="" @error="(e:any) => e.target.remove()" />
          <span v-else>▶</span>
        </div>
        <div class="info">
          <div class="l1">
            <span class="pill" :class="j.status === 'completed' ? 'ok' : (j.status === 'failed' ? 'err' : '')">{{ wb.statusText(j.status) }}</span>
            <span class="mono small">{{ j.id.slice(-8) }}</span>
            <span class="mono small">{{ j.size || '' }} · {{ j.frames || '?' }}f</span>
            <button class="btn xs" @click.stop="wb.openPreview(j)">预览</button>
            <button v-if="shotCtx && (j.archived || wb.archive[j.id])" class="btn xs ok" :disabled="shotCtx.bound.includes(j.id)"
                    @click.stop="wb.bindVideoToShot(j.id)">
              {{ shotCtx.bound.includes(j.id) ? '已设为 ' + shotCtx.shot + ' 成片' : '↩ 设为 ' + shotCtx.shot + ' 成片' }}
            </button>
          </div>
          <div class="l2">{{ j.error || j.prompt || '—' }}</div>
        </div>
      </div>
    </div>
  </footer>
</template>