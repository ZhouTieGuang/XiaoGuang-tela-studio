<script setup lang="ts">
import { computed, ref } from 'vue'
import { useWorkbenchStore } from '@/stores/workbench'
import Icon from './Icon.vue'

// P3：底部「任务台」改名「日志」——任务进度/成片管理都在「片场」页，
// 这里只做一条简洁的日志流：时间 + 状态 + 短 id + 进度/错误/提示词摘要。
const wb = useWorkbenchStore()
const open = ref(false)

const activeTasks = computed(() => wb.jobs.filter(j => wb.activeStatus(j.status)))
const topActive = computed(() => activeTasks.value[0] || null)
const logs = computed(() => {
  const ids = new Set(activeTasks.value.map(j => j.id))
  const recent = wb.jobs.filter(j => !ids.has(j.id)).slice(0, 8)
  return [...activeTasks.value, ...recent]
})

function stageOf(j: any) {
  if (j.status === 'queued') return '排队中'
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

function timeOf(j: any) {
  const ts = Number(j.finishedAt || j.updatedAt || j.createdAt || 0)
  if (!ts) return '--:--:--'
  const d = new Date(ts * 1000)
  const p = (n: number) => String(n).padStart(2, '0')
  return `${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`
}

function summaryOf(j: any) {
  if (j.status === 'failed') return j.error || '任务失败'
  if (j.status === 'cancelled') return j.error || '任务已取消'
  if (wb.activeStatus(j.status)) {
    const tail = j.prompt ? ' · ' + String(j.prompt).slice(0, 48) : ''
    return `${stageOf(j)}${tail}`
  }
  return j.prompt || j.error || '—'
}

function pillClass(j: any) {
  if (j.status === 'completed') return 'ok'
  if (j.status === 'failed') return 'err'
  if (j.status === 'queued') return 'warn'
  if (j.status === 'running' || j.status === 'queued' || j.status === 'submitted' || j.status === 'pending') return 'info'
  return ''
}
</script>

<template>
  <footer class="dock">
    <div class="dock-bar" @click="open = !open">
      <Icon name="clock" :size="15" />
      <b style="font-weight:600;color:var(--text)">日志</b>
      <template v-if="topActive">
        <span class="spin" style="border-color:rgba(224,168,74,.3);border-top-color:var(--acc)"></span>
        <span>进行中 {{ activeTasks.length }} · {{ stageOf(topActive) }} {{ Math.round(topActive.progress || 0) }}%</span>
      </template>
      <span v-else class="muted">没有进行中的任务</span>
      <span class="grow"></span>
      <span class="muted small">最近 {{ wb.jobs.length }} 条 · 点击{{ open ? '收起' : '展开' }}</span>
      <Icon :name="open ? 'chevron-down' : 'chevron-up'" :size="14" />
    </div>
    <div v-if="open" class="dock-body">
      <div v-if="!logs.length" class="empty">暂无日志。生成与合成进度请到「片场」页查看。</div>
      <div v-for="j in logs" :key="j.id" class="dock-task">
        <div class="info">
          <div class="l1">
            <span class="mono small muted">{{ timeOf(j) }}</span>
            <span class="pill" :class="pillClass(j)">{{ wb.statusText(j.status) }}</span>
            <span class="mono small">{{ j.id.slice(-8) }}</span>
            <span v-if="j.size || j.frames" class="mono small muted">{{ j.size || '' }}<template v-if="j.size && j.frames"> · </template>{{ j.frames ? j.frames + 'f' : '' }}</span>
            <b v-if="wb.activeStatus(j.status)" class="mono small" style="color:var(--acc)">{{ Math.round(j.progress || 0) }}%</b>
          </div>
          <div v-if="wb.activeStatus(j.status)" class="bar" style="margin:3px 0"><i :style="{ width: Math.max(3, j.progress || 0) + '%' }"></i></div>
          <div class="l2">{{ summaryOf(j) }}</div>
        </div>
      </div>
    </div>
  </footer>
</template>