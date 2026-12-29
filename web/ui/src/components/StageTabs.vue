<script setup lang="ts">
import { computed } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useStoryStore } from '@/stores/story'

const route = useRoute()
const router = useRouter()
const story = useStoryStore()

const SHOW = ['/story', '/script', '/shots', '/assets', '/produce', '/compose', '/gen']
const show = computed(() => SHOW.includes(route.path))

const pickedCount = computed(() => story.allShots.filter(s => !!(story.project?.shot_media || {})[s.id]?.picked).length)
const scriptDone = computed(() => (story.project?.scenes || []).filter(s => (s.script || '').trim()).length)

const tabs = computed(() => [
  { to: '/story', label: '故事', cnt: story.project?.scenes?.length || 0 },
  { to: '/script', label: '剧本', cnt: scriptDone.value },
  { to: '/shots', label: '分镜', cnt: story.allShots.length || 0 },
  { to: '/assets', label: '资产', cnt: story.assetCount || 0 },
  { to: '/produce', label: '出片', cnt: pickedCount.value },
  { to: '/compose', label: '合成', cnt: pickedCount.value },
  { to: '/gen', label: '片场', cnt: 0 },
])
</script>

<template>
  <nav v-if="show" class="stage-tabs">
    <a v-for="t in tabs" :key="t.to" class="stage-tab" :class="{ on: route.path === t.to }"
       @click="router.push(t.to)">
      <span>{{ t.label }}</span>
      <span v-if="t.cnt" class="cnt">{{ t.cnt }}</span>
    </a>
  </nav>
</template>