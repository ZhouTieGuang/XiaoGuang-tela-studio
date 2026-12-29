<script setup lang="ts">
/**
 * 省流量视频播放器：未点击前只显示封面缩略图 + 播放按钮，不挂 <video>、不请求视频；
 * 点击播放后才挂 <video controls autoplay playsinline>（不静音）按需拉流。
 */
import { ref, watch } from 'vue'
import Icon from './Icon.vue'

const props = defineProps<{
  src: string
  poster?: string
  /** 外观类（shot-video / preview-media 等）套在根元素上，控制宽高与圆角 */
  playerClass?: string
  label?: string
}>()

const playing = ref(false)
const loading = ref(false)
const failed = ref(false)
const posterOk = ref(true)

watch(() => props.src, () => { playing.value = false; loading.value = false; failed.value = false })
watch(() => props.poster, () => { posterOk.value = true })

function play() {
  if (!props.src) return
  failed.value = false
  loading.value = true
  playing.value = true
}
function onLoaded() { loading.value = false }
function onError() { loading.value = false; failed.value = true; playing.value = false }
</script>

<template>
  <div class="vcover" :class="[playerClass, { 'is-playing': playing }]">
    <template v-if="playing">
      <video :key="src" :src="src" :poster="poster || undefined" controls autoplay playsinline preload="auto"
             @loadeddata="onLoaded" @canplay="onLoaded" @error="onError"></video>
      <div v-if="loading" class="vcover-loading"><span class="spin"></span><span>加载视频中…</span></div>
    </template>
    <template v-else>
      <img v-if="poster && posterOk" class="vcover-poster" :src="poster" loading="lazy" decoding="async" alt=""
           @error="posterOk = false" />
      <div v-else class="vcover-blank"><Icon name="film" :size="26" /></div>
      <button type="button" class="vcover-play" :aria-label="label || '播放视频'" :title="label || '点击播放（播放前不下载视频）'"
              @click="play">
        <span class="vc-play-ico"><Icon name="play" :size="20" /></span>
        <span class="vcover-tip">{{ failed ? '视频加载失败，点击重试' : '点击播放' }}</span>
      </button>
    </template>
  </div>
</template>