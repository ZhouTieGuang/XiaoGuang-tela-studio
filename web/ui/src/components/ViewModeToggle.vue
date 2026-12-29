<script setup lang="ts">
/**
 * 阅读 / 编辑 视图切换（分段按钮）。
 * 用于故事分场大纲、剧本场次、资产提示词等「长文字既要读得舒服、又要能改」的区域。
 */
defineProps<{ editing: boolean; ariaLabel?: string }>()
const emit = defineEmits<{ (e: 'update:editing', v: boolean): void }>()
</script>

<template>
  <div class="view-toggle" role="group" :aria-label="ariaLabel || '阅读与编辑视图'">
    <button type="button" :class="{ on: !editing }" :aria-pressed="!editing"
            @click="emit('update:editing', false)">阅读</button>
    <button type="button" :class="{ on: editing }" :aria-pressed="editing"
            @click="emit('update:editing', true)">编辑</button>
  </div>
</template>