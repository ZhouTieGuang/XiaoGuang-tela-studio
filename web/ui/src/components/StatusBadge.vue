<script setup lang="ts">
withDefaults(defineProps<{
  tone?: 'ok' | 'warn' | 'err' | 'info' | 'acc' | 'purple' | 'muted'
  label: string
  dot?: boolean
}>(), { tone: 'muted', dot: true })
</script>

<template>
  <span class="status-badge" :class="tone">
    <i v-if="dot" class="sb-dot"></i>
    <span>{{ label }}</span>
  </span>
</template>