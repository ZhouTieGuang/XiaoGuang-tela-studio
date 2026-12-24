<script setup lang="ts">
withDefaults(defineProps<{
  title: string
  step?: number
  total?: number
  sub?: string
}>(), { total: 5 })
</script>

<template>
  <header class="page-head">
    <div class="page-head-main">
      <div v-if="step" class="ph-step">第 {{ step }} 步 <span>/ 共 {{ total }} 步</span></div>
      <div class="ph-title-row">
        <h1 class="page-title">{{ title }}</h1>
        <slot name="badge" />
      </div>
      <div v-if="sub || $slots.sub" class="page-sub"><slot name="sub">{{ sub }}</slot></div>
    </div>
    <div class="page-head-side">
      <slot name="meta" />
      <slot name="actions" />
    </div>
  </header>
</template>