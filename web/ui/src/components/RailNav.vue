<script setup lang="ts">
import { useRoute, useRouter } from 'vue-router'
import Icon from './Icon.vue'

const route = useRoute()
const router = useRouter()

const items = [
  { to: '/projects', icon: 'folder', label: '项目' },
  { to: '/story', icon: 'book', label: '故事' },
  { to: '/script', icon: 'script', label: '剧本' },
  { to: '/assets', icon: 'layers', label: '资产' },
  { to: '/shots', icon: 'clapper', label: '分镜' },
  { to: '/compose', icon: 'scissors', label: '合成' },
  { to: '/gen', icon: 'sparkles', label: '片场' },
]
const isOn = (to: string) => route.path === to || (to !== '/projects' && route.path.startsWith(to))
</script>

<template>
  <aside class="rail">
    <div class="rail-logo" title="Tela Studio">T</div>
    <button v-for="it in items" :key="it.to" class="rail-btn" :class="{ on: isOn(it.to) }"
            :title="it.label" @click="router.push(it.to)">
      <Icon :name="it.icon" :size="19" />
      <span>{{ it.label }}</span>
    </button>
    <div class="rail-grow"></div>
    <button class="rail-btn" :class="{ on: route.path.startsWith('/settings') }" title="设置"
            @click="router.push('/settings')">
      <Icon name="settings" :size="19" />
      <span>设置</span>
    </button>
  </aside>
</template>