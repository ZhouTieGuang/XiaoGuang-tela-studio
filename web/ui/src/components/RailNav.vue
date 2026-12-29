<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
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
  { to: '/shots', icon: 'clapper', label: '分镜', cnt: shots.value.length ? String(shots.value.length) : '', title: `分镜 · 共 ${shots.value.length} 镜` },
  { to: '/assets', icon: 'layers', label: '资产', cnt: assetTotal.value ? `${assetBound.value}/${assetTotal.value}` : '', title: `资产 · 已绑主图 ${assetBound.value}/${assetTotal.value}` },
  { to: '/produce', icon: 'video', label: '出片', cnt: shots.value.length ? `${picked.value}/${shots.value.length}` : '', title: `出片 · 已有成片 ${picked.value}/${shots.value.length} 镜` },
  { to: '/compose', icon: 'scissors', label: '合成', cnt: shots.value.length ? `${picked.value}/${shots.value.length}` : '', title: `合成 · 已有成片 ${picked.value}/${shots.value.length} 镜` },
])

/* 次级入口：桌面直接排在底栏；手机端收进「更多」面板，底栏保留 6 个主舞台 + 更多 */
const extras = [
  { to: '/gen/archive', icon: 'film', label: '归档成片', title: '归档成片 · 片场已归档视频' },
  { to: '/gen/images', icon: 'image', label: '归档图片', title: '归档图片 · 全部已生成图片' },
  { to: '/gen', icon: 'sparkles', label: '片场', title: '片场 · 自由生图 / 生视频' },
  { to: '/settings', icon: 'settings', label: '设置', title: '设置' },
]

const isOn = (to: string) => route.path === to || route.path.startsWith(to + '/')
const exactOn = (to: string) => route.path === to
const extrasOn = computed(() => extras.some(e => exactOn(e.to)))

const moreOpen = ref(false)
function go(to: string) { moreOpen.value = false; router.push(to) }
function onKey(e: KeyboardEvent) { if (e.key === 'Escape') moreOpen.value = false }
watch(() => route.path, () => { moreOpen.value = false })
onMounted(() => window.addEventListener('keydown', onKey))
onUnmounted(() => window.removeEventListener('keydown', onKey))
</script>

<template>
  <aside class="rail" aria-label="主导航">
    <button class="rail-logo" title="项目库" aria-label="项目库 · 返回项目列表" @click="router.push('/projects')">光</button>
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
    <button v-for="e in extras" :key="e.to" class="rail-btn rail-extra" :class="{ on: exactOn(e.to) }"
            :title="e.title" @click="router.push(e.to)">
      <span class="rail-ico"><Icon :name="e.icon" :size="19" /></span>
      <span class="rail-lbl">{{ e.label }}</span>
    </button>
    <!-- 手机端：更多面板（桌面由 .rail-more 的 display:none 隐藏） -->
    <button class="rail-btn rail-more" :class="{ on: extrasOn || moreOpen }"
            :aria-expanded="moreOpen" aria-haspopup="menu" aria-label="更多入口"
            title="更多 · 归档成片 / 归档图片 / 片场 / 设置" @click="moreOpen = !moreOpen">
      <span class="rail-ico"><Icon name="dots" :size="19" /></span>
      <span class="rail-lbl">更多</span>
    </button>
    <template v-if="moreOpen">
      <div class="rail-more-mask" @click="moreOpen = false"></div>
      <div class="rail-more-pop" role="menu" aria-label="更多入口">
        <button v-for="e in extras" :key="e.to" role="menuitem" :class="{ on: exactOn(e.to) }" @click="go(e.to)">
          <Icon :name="e.icon" :size="18" />
          <span>{{ e.label }}</span>
        </button>
      </div>
    </template>
  </aside>
</template>