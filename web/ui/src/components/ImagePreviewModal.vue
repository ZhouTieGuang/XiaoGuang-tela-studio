<script setup lang="ts">
import { computed, ref } from 'vue'
import { useWorkbenchStore } from '@/stores/workbench'
import Modal from './Modal.vue'
import Icon from './Icon.vue'

const wb = useWorkbenchStore()
const it = computed(() => wb.previewImage)
const ctx = computed(() => wb.prefillCtx)
const replaceTarget = ref('')
/* 同一时间只允许一个绑定/替换/删除动作进行中，避免连点重复提交 */
const acting = ref<'' | 'bind' | 'addref' | 'replace' | 'delete'>('')
const busy = computed(() => !!acting.value)
const bindBusy = computed(() => acting.value === 'bind' || wb.bindBusy)

const imgRefs = computed(() =>
  wb.refs.map((r, i) => ({ r, l: wb.labels[i] })).filter(x => x.r.kind === 'image' && x.l))

async function doBind() {
  if (!it.value || busy.value || wb.bindBusy) return
  acting.value = 'bind'
  try { await wb.bindImageToAsset(it.value) } finally { acting.value = '' }
}
async function doReplace() {
  if (!replaceTarget.value || !it.value || busy.value) return
  acting.value = 'replace'
  try {
    await wb.replaceRefWithImage(replaceTarget.value, it.value)
    replaceTarget.value = ''
  } finally { acting.value = '' }
}
async function doAddRef() {
  if (!it.value || busy.value) return
  acting.value = 'addref'
  try { await wb.addImageAsRef(it.value) } finally { acting.value = '' }
}
async function doDelete() {
  if (!it.value || busy.value) return
  acting.value = 'delete'
  try { await wb.deleteImage(it.value) } finally { acting.value = '' }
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
    <img class="preview-img" :src="wb.imageThumb(it, 1280)" decoding="async" alt="" />
    <p v-if="it.prompt_zh || it.prompt" class="muted small" style="margin:10px 0 0;max-height:90px;overflow:auto;line-height:1.6">{{ it.prompt_zh || it.prompt }}</p>
    <template #foot>
      <button v-if="ctx && ctx.type === 'asset'" class="btn ok" :disabled="ctx.bound.includes(it.id) || busy || wb.bindBusy"
              @click="doBind">
        <span v-if="bindBusy" class="spin"></span>
        {{ bindBusy ? '绑定中…' : (ctx.bound.includes(it.id) ? '已绑 ' + ctx.code : '↩ 绑为 ' + ctx.code + ' 主参考图') }}
      </button>
      <button class="btn" :disabled="busy" @click="doAddRef">
        <span v-if="acting === 'addref'" class="spin"></span>{{ acting === 'addref' ? '加入中…' : '＋ 加入参考素材' }}
      </button>
      <template v-if="imgRefs.length">
        <select v-model="replaceTarget" class="inp" style="width:150px;height:32px" :disabled="busy" aria-label="选择要替换的参考图">
          <option value="">替换到参考图…</option>
          <option v-for="x in imgRefs" :key="x.r.id" :value="x.r.id">{{ x.l.tag }} · {{ (x.r.role || x.r.name || '').slice(0, 14) }}</option>
        </select>
        <button class="btn" :disabled="!replaceTarget || busy" @click="doReplace">
          <span v-if="acting === 'replace'" class="spin"></span>{{ acting === 'replace' ? '替换中…' : '替换' }}
        </button>
      </template>
      <button class="btn" @click="wb.downloadImage(it)"><Icon name="download" :size="14" />下载</button>
      <button class="btn danger" :disabled="busy" @click="doDelete">
        <span v-if="acting === 'delete'" class="spin"></span><Icon v-else name="trash" :size="14" />{{ acting === 'delete' ? '删除中…' : '删除' }}
      </button>
      <button class="btn primary" @click="wb.previewImage = null">关闭</button>
    </template>
  </Modal>
</template>