<script setup lang="ts">
import { computed, ref } from 'vue'
import { useWorkbenchStore } from '@/stores/workbench'
import Modal from './Modal.vue'
import Icon from './Icon.vue'

const wb = useWorkbenchStore()
const it = computed(() => wb.previewImage)
const ctx = computed(() => wb.prefillCtx)
const replaceTarget = ref('')

const imgRefs = computed(() =>
  wb.refs.map((r, i) => ({ r, l: wb.labels[i] })).filter(x => x.r.kind === 'image' && x.l))

async function doReplace() {
  if (!replaceTarget.value || !it.value) return
  await wb.replaceRefWithImage(replaceTarget.value, it.value)
  replaceTarget.value = ''
}
async function doAddRef() {
  if (it.value) await wb.addImageAsRef(it.value)
}
</script>

<template>
  <Modal v-if="it" :title="'图片 · ' + (it.size || '').replace('x', '×')" wide @close="wb.previewImage = null">
    <div class="preview-meta">
      <span v-if="it.w && it.h"><b>{{ it.w }}×{{ it.h }}</b></span>
      <span v-if="it.seed !== '' && it.seed !== undefined && it.seed !== null">seed <b>{{ it.seed }}</b></span>
      <span v-if="it.steps">steps <b>{{ it.steps }}</b></span>
      <span v-if="it.elapsed"><b>{{ it.elapsed }}s</b></span>
      <span v-if="it.refsCount">参考 <b>{{ it.refsCount }}</b> 张</span>
      <span v-if="it.createdAt"><b>{{ new Date(it.createdAt * 1000).toLocaleTimeString() }}</b></span>
      <span v-if="it.model" class="mono"><b>{{ String(it.model).replace('.safetensors', '') }}</b></span>
    </div>
    <img class="preview-img" :src="wb.imageUrl(it)" alt="" />
    <p v-if="it.prompt_zh || it.prompt" class="muted small" style="margin:10px 0 0;max-height:90px;overflow:auto;line-height:1.6">{{ it.prompt_zh || it.prompt }}</p>
    <template #foot>
      <button v-if="ctx && ctx.type === 'asset'" class="btn ok" :disabled="ctx.bound.includes(it.id)"
              @click="wb.bindImageToAsset(it)">
        {{ ctx.bound.includes(it.id) ? '已绑 ' + ctx.code : '↩ 绑为 ' + ctx.code + ' 主参考图' }}
      </button>
      <button class="btn" @click="doAddRef">＋ 加入参考素材</button>
      <template v-if="imgRefs.length">
        <select v-model="replaceTarget" class="inp" style="width:150px;height:32px">
          <option value="">替换到参考图…</option>
          <option v-for="x in imgRefs" :key="x.r.id" :value="x.r.id">{{ x.l.tag }} · {{ (x.r.role || x.r.name || '').slice(0, 14) }}</option>
        </select>
        <button class="btn" :disabled="!replaceTarget" @click="doReplace">替换</button>
      </template>
      <button class="btn" @click="wb.downloadImage(it)"><Icon name="download" :size="14" />下载</button>
      <button class="btn danger" @click="wb.deleteImage(it)"><Icon name="trash" :size="14" />删除</button>
      <button class="btn primary" @click="wb.previewImage = null">关闭</button>
    </template>
  </Modal>
</template>