<script setup lang="ts">
import { computed } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useStoryStore } from '@/stores/story'
import Icon from './Icon.vue'

const route = useRoute()
const router = useRouter()
const story = useStoryStore()

const scenes = computed(() => story.project?.scenes || [])
const scriptDone = computed(() => scenes.value.filter(s => (s.script || '').trim()).length)
const shots = computed(() => story.allShots)
const picked = computed(() => shots.value.filter(s => !!(story.project?.shot_media || {})[s.id]?.picked).length)
const assetTotal = computed(() => story.assetCount)
const assetBound = computed(() => {
  const a = story.project?.assets
  if (!a) return 0
  let n = 0
  for (const g of ['characters', 'props', 'scenes'] as const) {
    for (const it of (a[g] || [])) if ((it as any).picked) n++
  }
  return n
})

const steps = computed(() => [
  { to: '/story', icon: 'book', label: '故事', cnt: scenes.value.length ? String(scenes.value.length) : '', title: `故事 · ${scenes.value.length} 场` },
  { to: '/script', icon: 'script', label: '剧本', cnt: scenes.value.length ? `${scriptDone.value}/${scenes.value.length}` : '', title: `剧本 · 已完成 ${scriptDone.value}/${scenes.value.length} 场` },
  { to: '/assets', icon: 'layers', label: '资产', cnt: assetTotal.value ? `${assetBound.value}/${assetTotal.value}` : '', title: `资产 · 已绑主图 ${assetBound.value}/${assetTotal.value}` },
  { to: '/shots', icon: 'clapper', label: '分镜', cnt: shots.value.length ? String(shots.value.length) : '', title: `分镜 · 共 ${shots.value.length} 镜` },
  { to: '/compose', icon: 'scissors', label: '合成', cnt: shots.value.length ? `${picked.value}/${shots.value.length}` : '', title: `合成 · 已有成片 ${picked.value}/${shots.value.length} 镜` },
])

const isOn = (to: string) => route.path === to || route.path.startsWith(to + '/')
</script>

<template>
  <aside class="rail" aria-label="主导航">
    <button class="rail-logo" title="项目库" aria-label="项目库" @click="router.push('/projects')">X</button>
    <button v-for="it in steps" :key="it.to" class="rail-btn" :class="{ on: isOn(it.to) }"
            :title="it.title" @click="router.push(it.to)">
      <span class="rail-ico">
        <Icon :name="it.icon" :size="19" />
        <em v-if="it.cnt" class="rail-cnt">{{ it.cnt }}</em>
      </span>
      <span class="rail-lbl">{{ it.label }}</span>
    </button>
    <div class="rail-grow"></div>
    <div class="rail-sep"></div>
    <button class="rail-btn" :class="{ on: route.path === '/gen/archive' }" title="归档成片 · 片场已归档视频" @click="router.push('/gen/archive')">
      <span class="rail-ico"><Icon name="film" :size="19" /></span>
      <span class="rail-lbl">归档成片</span>
    </button>
    <button class="rail-btn" :class="{ on: route.path === '/gen/images' }" title="归档图片 · 全部已生成图片" @click="router.push('/gen/images')">
      <span class="rail-ico"><Icon name="image" :size="19" /></span>
      <span class="rail-lbl">归档图片</span>
    </button>
    <button class="rail-btn" :class="{ on: route.path === '/gen' }" title="片场 · 自由生图 / 生视频" @click="router.push('/gen')">
      <span class="rail-ico"><Icon name="sparkles" :size="19" /></span>
      <span class="rail-lbl">片场</span>
    </button>
    <button class="rail-btn" :class="{ on: isOn('/settings') }" title="设置" @click="router.push('/settings')">
      <span class="rail-ico"><Icon name="settings" :size="19" /></span>
      <span class="rail-lbl">设置</span>
    </button>
  </aside>
</template>