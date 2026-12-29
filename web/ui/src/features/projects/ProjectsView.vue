<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useAppStore, type ProjectSummary } from '@/stores/app'
import { fmtTime } from '@/util'
import { toast } from '@/toast'
import Icon from '@/components/Icon.vue'
import Modal from '@/components/Modal.vue'
import PageHeader from '@/components/PageHeader.vue'
import StatusBadge from '@/components/StatusBadge.vue'

const app = useAppStore()
const route = useRoute()
const router = useRouter()

const showNew = ref(false)
const newName = ref('')
const newTheme = ref('')
const newStyle = ref('real')
const newAspect = ref('9:16')
const creating = ref(false)
const openingId = ref('')
const renaming = ref(false)
const deleting = ref(false)
const ASPECT_OPTIONS = [
  { id: '9:16', label: '9:16 竖屏', desc: '短视频 / 抖音竖屏（默认）', w: 9, h: 16 },
  { id: '16:9', label: '16:9 横屏', desc: '宽银幕 / B站横屏', w: 16, h: 9 },
  { id: '3:4', label: '3:4 竖屏', desc: '竖版人像 / 小红书', w: 3, h: 4 },
  { id: '4:3', label: '4:3 横屏', desc: '经典影视横屏', w: 4, h: 3 },
  { id: '1:1', label: '1:1 方形', desc: '正方形画幅', w: 1, h: 1 },
]

const curNewStyle = computed(() => app.styleOf(newStyle.value))
const styleGroups = computed(() => {
  const map = app.styleGroups || {}
  const order = ['live_action', 'cg3d', 'chinese_ink', 'illustration', 'animation', 'stop_motion']
  const keys = [...order.filter(k => app.styles.some(s => s.group === k)), ...Array.from(new Set(app.styles.map(s => s.group))).filter(k => !order.includes(k))]
  return keys.map(k => ({ key: k, label: map[k] || k, items: app.styles.filter(s => s.group === k) }))
})

const renameTarget = ref<ProjectSummary | null>(null)
const renameText = ref('')
const deleteTarget = ref<ProjectSummary | null>(null)

onMounted(async () => {
  await app.refreshProjects()
  if (route.query.new === '1') showNew.value = true
})

function openNew() {
  newName.value = ''
  newTheme.value = ''
  newStyle.value = app.stylesDefault || 'real'
  newAspect.value = '9:16'
  showNew.value = true
}

async function create() {
  if (creating.value) return
  const nm = newName.value.trim() || (newTheme.value.trim().slice(0, 16) || '未命名项目')
  creating.value = true
  try {
    await app.createProject(nm, newTheme.value.trim(), newStyle.value || app.stylesDefault || 'real', newAspect.value)
    showNew.value = false
    toast('已创建项目「' + nm + '」', 'ok')
    router.push('/story')
  } catch (e: any) {
    toast('创建失败：' + e.message, 'err')
  } finally {
    creating.value = false
  }
}

async function openProject(p: ProjectSummary) {
  if (openingId.value) return
  if (p.id === app.activeId) { router.push('/story'); return }
  openingId.value = p.id
  try {
    await app.selectProject(p.id)
    toast('已打开项目「' + p.name + '」', 'ok')
    router.push('/story')
  } catch (e: any) {
    toast('切换失败：' + e.message, 'err')
  } finally { openingId.value = '' }
}

function askRename(p: ProjectSummary) {
  renameTarget.value = p
  renameText.value = p.name
}
async function doRename() {
  if (renaming.value) return
  const p = renameTarget.value
  if (!p) return
  const nm = renameText.value.trim()
  if (!nm) { toast('项目名不能为空', 'err'); return }
  renaming.value = true
  try {
    await app.renameProject(p.id, nm)
    renameTarget.value = null
    toast('已重命名', 'ok')
  } catch (e: any) { toast('重命名失败：' + e.message, 'err') }
  finally { renaming.value = false }
}

async function doDelete() {
  if (deleting.value) return
  const p = deleteTarget.value
  if (!p) return
  deleting.value = true
  try {
    await app.deleteProject(p.id)
    deleteTarget.value = null
    toast('已删除项目「' + p.name + '」', 'ok')
  } catch (e: any) { toast('删除失败：' + e.message, 'err') }
  finally { deleting.value = false }
}
</script>

<template>
  <div class="page">
    <PageHeader title="项目" sub="一部片子一个项目。打开已有项目继续编辑，或新建项目开始。">
      <template #actions>
        <button class="btn primary" @click="openNew"><Icon name="plus" :size="15" />新建项目</button>
      </template>
    </PageHeader>

    <div class="card">
      <div v-if="!app.projects.length" class="empty">
        还没有项目。点右上角「新建项目」，填个名字（或直接写主题）开始。
      </div>
      <div v-else class="proj-grid" :class="{ 'is-busy': !!openingId }">
        <div v-for="p in app.projects" :key="p.id" class="proj-card" :class="{ on: p.id === app.activeId, 'is-busy': openingId === p.id }" @click="openProject(p)">
          <div class="row" style="gap:6px">
            <div class="nm grow truncate">{{ p.name }}</div>
            <StatusBadge v-if="p.id === app.activeId" tone="ok" label="当前" />
          </div>
          <div class="theme clamp2">{{ p.theme || p.title || '（还没写主题）' }}</div>
          <div class="meta">
            <span v-if="p.style_label" class="tag"><Icon name="palette" :size="11" style="vertical-align:-1px" /> {{ p.style_label }}</span>
            <span class="tag" title="项目画幅比例"><Icon name="film" :size="11" style="vertical-align:-1px" /> {{ p.aspect_label || p.aspect || '9:16 竖屏' }}</span>
            <span class="tag">{{ p.scenes }} 场</span>
            <span class="tag">{{ p.shots }} 镜</span>
            <span class="tag">{{ p.assets }} 资产</span>
            <span class="tag dim" style="background:transparent;color:var(--dim)">{{ fmtTime(p.updated_at || p.created_at) }}</span>
          </div>
          <div class="foot" @click.stop>
            <button class="btn sm" :class="{ primary: p.id === app.activeId }" :disabled="!!openingId" @click="openProject(p)">
              <span v-if="openingId === p.id" class="spin"></span>
              {{ openingId === p.id ? '打开中…' : (p.id === app.activeId ? '继续编辑' : '打开') }}
              <Icon v-if="openingId !== p.id" name="chevron-right" :size="13" />
            </button>
            <span class="grow"></span>
            <button class="btn sm ghost" title="重命名" aria-label="重命名项目" :disabled="!!openingId" @click="askRename(p)"><Icon name="edit" :size="13" /></button>
            <button class="btn sm ghost" title="删除" aria-label="删除项目" style="color:var(--err)" :disabled="!!openingId" @click="deleteTarget = p"><Icon name="trash" :size="13" /></button>
          </div>
        </div>
      </div>
    </div>

    <!-- 新建项目 -->
    <Modal v-if="showNew" title="新建项目" sm @close="showNew = false">
      <div class="field">
        <label class="lbl">项目名称</label>
        <input class="inp" v-model="newName" placeholder="例如：赤壁之战（留空则用主题前几个字）" @keyup.enter="create" />
      </div>
      <div class="field">
        <label class="lbl">主题 / 原著要求（可选，创建后也能在故事页改）</label>
        <textarea class="inp" rows="3" v-model="newTheme" placeholder="例如：赤壁之战，10 场左右，突出火攻与周瑜诸葛亮"></textarea>
      </div>
      <div class="field">
        <label class="lbl">画面风格（创建后也能在故事页切换）</label>
        <div class="row" style="gap:8px">
          <select class="inp grow" v-model="newStyle">
            <optgroup v-for="g in styleGroups" :key="g.key" :label="g.label">
              <option v-for="s in g.items" :key="s.id" :value="s.id">{{ s.label }}（{{ s.id }}）</option>
            </optgroup>
          </select>
          <span class="pill">{{ curNewStyle?.family_label || '' }}</span>
        </div>
        <div class="hint" style="margin:6px 0 0">{{ curNewStyle ? curNewStyle.anchor : '风格库加载中…' }}</div>
      </div>
      <div class="field">
        <label class="lbl">画幅比例（决定分镜/视频输出尺寸与空镜场景构图，创建后仍可在故事页调整）</label>
        <div class="aspect-opts">
          <button v-for="a in ASPECT_OPTIONS" :key="a.id" type="button" class="aspect-opt" :class="{ on: newAspect === a.id }"
                  :title="a.desc" @click="newAspect = a.id">
            <span class="aspect-box-wrap"><span class="aspect-box" :style="{ width: (a.w >= a.h ? 28 : Math.round(28 * a.w / a.h)) + 'px', height: (a.h >= a.w ? 28 : Math.round(28 * a.h / a.w)) + 'px' }"></span></span>
            <span class="aspect-name">{{ a.label }}</span>
            <span class="aspect-desc">{{ a.desc }}</span>
          </button>
        </div>
      </div>
      <template #foot>
        <button class="btn" @click="showNew = false">取消</button>
        <button class="btn primary" :disabled="creating" @click="create">
          <span v-if="creating" class="spin"></span>{{ creating ? '创建中…' : '创建并进入故事页' }}
        </button>
      </template>
    </Modal>

    <!-- 重命名 -->
    <Modal v-if="renameTarget" title="重命名项目" sm @close="renameTarget = null">
      <input class="inp" v-model="renameText" @keyup.enter="doRename" />
      <template #foot>
        <button class="btn" :disabled="renaming" @click="renameTarget = null">取消</button>
        <button class="btn primary" :disabled="renaming" @click="doRename">
          <span v-if="renaming" class="spin"></span>{{ renaming ? '保存中…' : '保存' }}
        </button>
      </template>
    </Modal>

    <!-- 删除确认 -->
    <Modal v-if="deleteTarget" title="删除项目" sm @close="deleteTarget = null">
      <p style="margin:0 0 6px">确定删除项目「<b>{{ deleteTarget.name }}</b>」？</p>
      <p class="hint" style="margin:0">项目的大纲、剧本、分镜、资产、绑定的成片记录都会删掉，不可恢复。已生成的图片 / 归档视频文件本身不会被删。</p>
      <template #foot>
        <button class="btn" :disabled="deleting" @click="deleteTarget = null">取消</button>
        <button class="btn danger" :disabled="deleting" @click="doDelete">
          <span v-if="deleting" class="spin"></span>{{ deleting ? '删除中…' : '确认删除' }}
        </button>
      </template>
    </Modal>
  </div>
</template>