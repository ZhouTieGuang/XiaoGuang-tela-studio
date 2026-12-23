<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { useAppStore } from '@/stores/app'
import { useWorkbenchStore } from '@/stores/workbench'
import { toasts } from '@/toast'
import RailNav from '@/components/RailNav.vue'
import TopBar from '@/components/TopBar.vue'
import StageTabs from '@/components/StageTabs.vue'
import TaskDock from '@/components/TaskDock.vue'
import VideoPreviewModal from '@/components/VideoPreviewModal.vue'
import ImagePreviewModal from '@/components/ImagePreviewModal.vue'
import SwitchModelModal from '@/components/SwitchModelModal.vue'

const app = useAppStore()
const wb = useWorkbenchStore()
const bootError = ref('')

onMounted(async () => {
  try {
    await app.boot()
    await wb.boot()
  } catch (e: any) {
    bootError.value = '启动失败：' + (e && e.message ? e.message : e)
  }
})
</script>

<template>
  <div class="app">
    <RailNav />
    <div class="main">
      <TopBar />
      <StageTabs />
      <div class="content">
        <div v-if="bootError" class="card" style="border-color:var(--err);color:var(--err)">{{ bootError }}</div>
        <div v-else-if="!app.booted" class="empty">正在连接 Tela Studio…</div>
        <router-view v-else />
      </div>
      <TaskDock />
    </div>
    <VideoPreviewModal />
    <ImagePreviewModal />
    <SwitchModelModal />
    <div class="toasts">
      <div v-for="t in toasts" :key="t.id" class="toast" :class="t.kind">{{ t.msg }}</div>
    </div>
  </div>
</template>