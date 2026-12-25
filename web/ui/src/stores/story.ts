import { defineStore } from 'pinia'
import { ref, computed } from 'vue'
import { getStory, saveStory } from '@/api'
import { useAppStore } from './app'
import { toast } from '@/toast'

export interface Speaker { id: string; name: string }
export interface Asset {
  code: string; name: string; status: string; appears?: string
  image_prompt?: string; negative?: string; notes?: string
  images: string[]; picked: string
}
export interface Assets { characters: Asset[]; props: Asset[]; scenes: Asset[] }
export interface ShotMedia { videos: string[]; picked: string }
export interface Validation { validator_ok?: boolean; issues?: string[]; [k: string]: any }
export interface Shot {
  id: string; scene?: string; title?: string; frames?: number
  refs?: any[]; dialogue?: { speaker: string; text: string }[]
  prompt?: string; start_state?: string; end_state?: string
  [k: string]: any
}
export interface Scene {
  id: string; title: string; gist?: string; script?: string; confirmed?: boolean
  shots?: Shot[]; validation?: Validation; generated?: boolean
  [k: string]: any
}
export interface StoryProject {
  id: string; name: string; theme: string; outline: string; title: string
  style?: string
  aspect?: string
  scenes: Scene[]; speakers: Speaker[]; assets: Assets; shot_media: Record<string, ShotMedia>
  created_at?: number; updated_at?: number
}

export function parseOutline(text: string): { title: string; scenes: Scene[] } {
  let title = ''
  const scenes: Scene[] = []
  for (const raw of (text || '').split(/\r?\n/)) {
    const line = raw.trim()
    if (!line) continue
    if (!title) {
      const tm = line.match(/^《(.+?)》/)
      if (tm) { title = tm[1].trim().slice(0, 80); continue }
    }
    const m = line.match(/^(S\d{1,2})\s*[｜|]\s*(.+?)\s*[｜|]\s*(.+)$/)
    if (m) {
      scenes.push({
        id: m[1].toUpperCase(), title: m[2].trim().slice(0, 40), gist: m[3].trim().slice(0, 300),
        script: '', confirmed: false, shots: [], validation: {}, generated: false,
      })
    }
  }
  return { title, scenes }
}

export function emptyAssets(): Assets {
  return { characters: [], props: [], scenes: [] }
}

export const useStoryStore = defineStore('story', () => {
  const project = ref<StoryProject | null>(null)
  const loading = ref(false)
  const saving = ref(false)
  const savedAt = ref(0)
  const error = ref('')
  const revision = ref<number | null>(null)

  let pending: Record<string, any> | null = null
  let timer: number | null = null

  async function activePid(): Promise<string> {
    const app = useAppStore()
    if (!app.activeId) { try { await app.loadProjects() } catch {} }
    return app.activeId || ''
  }

  async function load() {
    loading.value = true
    try {
      const pid = await activePid()
      if (!pid) { project.value = null; revision.value = null; error.value = ''; return }
      const d: any = await getStory(pid)
      const p = d.project as StoryProject
      if (!p) { project.value = null; error.value = '项目不存在'; return }
      if (!p.assets) p.assets = emptyAssets()
      if (!p.shot_media) p.shot_media = {}
      if (!p.style) p.style = 'real'
      project.value = p
      revision.value = d.revision != null ? d.revision : (p as any).revision != null ? (p as any).revision : null
      savedAt.value = d.updated_at || p.updated_at || 0
      error.value = ''
    } catch (e: any) {
      error.value = e.message
    } finally {
      loading.value = false
    }
  }

  /** 切换项目时直接用接口返回的项目覆盖（丢弃旧项目的待保存内容） */
  function setProject(p: StoryProject) {
    if (timer) { clearTimeout(timer); timer = null }
    pending = null
    if (!p.assets) p.assets = emptyAssets()
    if (!p.shot_media) p.shot_media = {}
    if (!p.style) p.style = 'real'
    project.value = p
    revision.value = (p as any).revision != null ? (p as any).revision : null
    savedAt.value = p.updated_at || 0
    error.value = ''
  }

  function scheduleSave(patch: Record<string, any>) {
    pending = Object.assign(pending || {}, patch)
    if (timer) clearTimeout(timer)
    timer = window.setTimeout(() => { timer = null; flush() }, 700)
  }

  async function flush(): Promise<void> {
    if (!pending || !project.value) return
    const body: any = pending
    pending = null
    saving.value = true
    try {
      const pid = await activePid()
      if (!pid) throw new Error('还没有激活的项目')
      const payload: any = { ...body }
      if (revision.value != null) payload.base_revision = revision.value
      const d: any = await saveStory(pid, payload)
      if (d.revision != null) {
        revision.value = d.revision
        ;(project.value as any).revision = d.revision
      }
      savedAt.value = d.updated_at || Math.floor(Date.now() / 1000)
    } catch (e: any) {
      if (e && e.status === 409 && e.code === 'revision_conflict') {
        toast('项目已在其他窗口更新，正在重新加载最新内容', 'err')
        try { await load() } catch {}
      } else {
        toast('保存失败：' + e.message, 'err')
      }
      pending = Object.assign(body, pending || {})
    } finally {
      saving.value = false
    }
  }

  function flushNow(): Promise<void> {
    if (timer) { clearTimeout(timer); timer = null }
    return flush()
  }

  // ---- 故事页操作 ----
  function setTheme(text: string) {
    if (!project.value) return
    project.value.theme = text
    scheduleSave({ theme: text })
  }

  function setTitle(text: string) {
    if (!project.value) return
    project.value.title = text
    scheduleSave({ title: text })
  }

  function setOutline(text: string) {
    if (!project.value) return
    project.value.outline = text
    scheduleSave({ outline: text })
  }

  function setName(name: string) {
    if (!project.value) return
    project.value.name = name
    scheduleSave({ name })
  }

  /** 改项目画幅比例（9:16 / 16:9 / 3:4 / 4:3 / 1:1）：对后续分镜构图描述、空镜生图与视频输出尺寸生效 */
  function setAspect(aspect: string) {
    if (!project.value) return
    project.value.aspect = aspect
    scheduleSave({ aspect })
  }

  /** 改画面风格（内置风格卡 id）：分镜/资产提示词与生图都会按新风格来 */
  function setStyle(styleId: string) {
    if (!project.value) return
    project.value.style = styleId
    scheduleSave({ style: styleId })
  }

  /** 后端已落盘的大纲结果直接同步到本地（不再 PUT） */
  function applyOutlineResult(res: { outline: string; title?: string; name?: string; scenes: Scene[]; revision?: number; updated_at?: number }) {
    if (!project.value) return
    project.value.outline = res.outline || ''
    if (res.title) project.value.title = res.title
    if (res.name) project.value.name = res.name
    project.value.scenes = res.scenes || []
    if (res.revision != null) { revision.value = res.revision; (project.value as any).revision = res.revision }
    savedAt.value = res.updated_at || Math.floor(Date.now() / 1000)
  }

  /** 手动改大纲文本后重新解析场次（保留同 id 已写好的剧本/分镜） */
  function applyOutlineText(text: string) {
    if (!project.value) return
    const { title, scenes } = parseOutline(text)
    const old = new Map((project.value.scenes || []).map(s => [s.id, s]))
    for (const sc of scenes) {
      const o = old.get(sc.id)
      if (o && (o.script || '').trim()) {
        sc.script = o.script
        sc.generated = o.generated
        sc.shots = o.shots || []
        sc.validation = o.validation || {}
      }
    }
    project.value.outline = text
    if (title) project.value.title = title
    project.value.scenes = scenes
    scheduleSave({ outline: text, title: project.value.title, scenes })
    return scenes.length
  }

  function renumber() {
    if (!project.value) return
    const scenes = project.value.scenes
    const oldMedia: Record<string, ShotMedia> = {}
    for (const [k, v] of Object.entries(project.value.shot_media || {})) {
      if (v && typeof v === 'object') oldMedia[k.trim().toUpperCase()] = v
    }
    // 先收集存活镜头的旧镜号 -> 新镜号映射，再统一改写，保证 from_shot 与 shot_media 一起迁移
    const oldToNew: Record<string, string> = {}
    let seq = 1
    for (const s of scenes) {
      const shots = Array.isArray(s.shots) ? s.shots : []
      for (const sh of shots) {
        if (!sh || typeof sh !== 'object') continue
        const oldId = String(sh.id || '').replace(/\s+/g, '').toUpperCase()
        if (oldId && !(oldId in oldToNew)) oldToNew[oldId] = 'SH' + String(seq).padStart(2, '0')
        seq++
      }
    }
    const nextMedia: Record<string, ShotMedia> = {}
    seq = 1
    scenes.forEach((s, i) => {
      const newSceneId = 'S' + String(i + 1).padStart(2, '0')
      s.id = newSceneId
      const shots = Array.isArray(s.shots) ? s.shots : []
      for (const sh of shots) {
        if (!sh || typeof sh !== 'object') continue
        const oldId = String(sh.id || '').replace(/\s+/g, '').toUpperCase()
        const newId = 'SH' + String(seq).padStart(2, '0')
        seq++
        sh.id = newId
        sh.scene = newSceneId
        if (Array.isArray(sh.refs)) {
          for (const r of sh.refs) {
            if (!r || r.type !== 'prev_tail') continue
            let fr = String(r.from_shot || '').replace(/\s+/g, '').toUpperCase()
            if (!fr) {
              const m = /^TAIL[_-]?(SH\d+)$/i.exec(String(r.asset || ''))
              fr = m ? m[1].toUpperCase() : ''
            }
            const mappedFr = oldToNew[fr] || fr
            if (mappedFr) {
              r.from_shot = mappedFr
              r.asset = 'TAIL_' + mappedFr
            }
          }
        }
        if (oldMedia[oldId] && oldToNew[oldId] === newId) {
          nextMedia[newId] = oldMedia[oldId]
        }
      }
      if (s.validation && Array.isArray(s.validation.issues)) {
        s.validation = {
          ...s.validation,
          issues: s.validation.issues.map((msg) =>
            String(msg).replace(/\bSH\d+\b/g, (tok) => oldToNew[tok] || tok),
          ),
        }
      }
    })
    project.value.shot_media = nextMedia
  }

  function touchScene(i: number) {
    if (!project.value) return
    const sc = project.value.scenes[i]
    if (sc) sc.generated = !!(sc.script || '').trim()
    scheduleSave({ scenes: project.value.scenes })
  }

  function moveScene(i: number, dir: -1 | 1) {
    if (!project.value) return
    const arr = project.value.scenes
    const j = i + dir
    if (j < 0 || j >= arr.length) return
    const t = arr[i]; arr[i] = arr[j]; arr[j] = t
    renumber()
    scheduleSave({ scenes: arr, shot_media: project.value.shot_media, keep_client_scene_validation: true })
  }

  function deleteScene(i: number) {
    if (!project.value) return
    project.value.scenes.splice(i, 1)
    renumber()
    scheduleSave({ scenes: project.value.scenes, shot_media: project.value.shot_media, keep_client_scene_validation: true })
  }

  /** 流式接口（/scene/stream、/storyboard/stream）在后端已自行落盘，这里只更新内存 */
  function applySceneScript(index: number, script: string, rev?: number, updatedAt?: number) {
    if (!project.value) return
    const sc = project.value.scenes[index]
    if (!sc) return
    sc.script = script
    sc.generated = !!script.trim()
    if (rev != null) { revision.value = rev; (project.value as any).revision = rev }
    savedAt.value = updatedAt || Math.floor(Date.now() / 1000)
  }

  function applySceneShots(sceneId: string, shots: Shot[], validation: Validation, rev?: number, updatedAt?: number) {
    if (!project.value) return
    const sc = project.value.scenes.find(s => s.id === sceneId)
    if (!sc) return
    sc.shots = shots
    sc.validation = validation || {}
    sc.generated = true
    if (rev != null) { revision.value = rev; (project.value as any).revision = rev }
    savedAt.value = updatedAt || Math.floor(Date.now() / 1000)
  }

  function saveAssets() {
    if (!project.value) return
    scheduleSave({ assets: project.value.assets })
  }

  function saveSpeakers(speakers: Speaker[]) {
    if (!project.value) return
    project.value.speakers = speakers
    scheduleSave({ speakers })
  }

  function saveShotMedia() {
    if (!project.value) return
    scheduleSave({ shot_media: project.value.shot_media })
  }

  /** 找到某资产（跨三组） */
  function findAsset(code: string): Asset | null {
    if (!project.value || !project.value.assets) return null
    const up = (code || '').toUpperCase()
    for (const g of ['characters', 'props', 'scenes'] as const) {
      for (const a of project.value.assets[g] || []) {
        if ((a.code || '').toUpperCase() === up) return a
      }
    }
    return null
  }

  const allShots = computed<Shot[]>(() => {
    const out: Shot[] = []
    for (const sc of project.value?.scenes || []) for (const s of sc.shots || []) out.push(s)
    return out
  })
  const assetCount = computed(() => {
    const a = project.value?.assets
    if (!a) return 0
    return (a.characters?.length || 0) + (a.props?.length || 0) + (a.scenes?.length || 0)
  })

  return {
    project, loading, saving, savedAt, error, revision,
    load, setProject, scheduleSave, flush, flushNow,
    setTheme, setTitle, setOutline, setName, setStyle, setAspect, applyOutlineResult, applyOutlineText,
    renumber, touchScene, moveScene, deleteScene,
    applySceneScript, applySceneShots, saveAssets, saveSpeakers, saveShotMedia,
    findAsset, allShots, assetCount,
  }
})