/* 图片生成域：图片库、服务端后台生图任务（SSE 驱动，无轮询）、资产任务状态 */
import { ref, type Ref } from 'vue'
import { listImages, deleteImage as apiDeleteImage, imageFileUrl, listImageJobs as fetchImageJobs, submitImageJob } from '@/api'
import { toast } from '@/toast'
import { useAppStore } from '@/stores/app'
import { useStoryStore } from '@/stores/story'
import { isIdeogram, type ImageItem, type ImageJob, type PrefillCtx } from './types'

export function useImageGen(ctx: {
  busy: Ref<boolean>
  imgBusy: Ref<boolean>
  switchTarget: Ref<'video' | 'image' | ''>
  servedMode: () => 'video' | 'image' | ''
  servedCheckpoint: () => string
  form: any
  imgParams: any
  prefillCtx?: Ref<PrefillCtx | null>
  draft: {
    saveDraftNow: () => Promise<void>
    cancelDraftTimer: () => void
    buildImageRefs: (ideo: boolean) => Promise<any[]>
    saveDraftNowSync?: () => void
  }
  refs: Ref<any[]>
}) {
  const app = useAppStore()
  const story = useStoryStore()
  const { busy, imgBusy, switchTarget, servedMode, servedCheckpoint, form, imgParams, refs } = ctx

  const images = ref<ImageItem[]>([])
  const imagesDir = ref('')
  const previewImage = ref<ImageItem | null>(null)
  const imageJobs = ref<ImageJob[]>([])
  const activeGenJobId = ref('')
  let imgJobsHydrated = false
  const imgJobsSeen = new Set<string>()

  function imageProvider(): 'comfyui' | 'tela' {
    return app.imageProvider === 'tela' ? 'tela' : 'comfyui'
  }

  function imageUrl(it: ImageItem) { return imageFileUrl(it.id, it.mtime || 0) }
  /** 缩略图 URL（服务端按 w 生成 JPEG 并长缓存）：网格/卡片/抽屉缩略图一律用它，原图只在看大图/下载/提交模型时请求 */
  function imageThumb(it: { id: string; mtime?: number }, w = 360) { return imageFileUrl(it.id, it.mtime || 0, w) }

  async function loadImages() {
    try {
      const d: any = await listImages()
      images.value = Array.isArray(d.images) ? d.images : []
      if (d.dir) imagesDir.value = d.dir
    } catch {}
  }

  function currentImageModelName() {
    const sc = servedCheckpoint()
    if (sc && isIdeogram(sc)) return sc
    return form.model || ''
  }

  function upsertImageJob(j: ImageJob) {
    if (!j || !j.id) return
    const i = imageJobs.value.findIndex(x => x.id === j.id)
    if (i >= 0) imageJobs.value[i] = { ...imageJobs.value[i], ...j }
    else imageJobs.value.unshift(j)
    imageJobs.value.sort((a, b) => (b.createdAt || 0) - (a.createdAt || 0))
    if (imageJobs.value.length > 40) imageJobs.value = imageJobs.value.slice(0, 40)
  }

  /** 某资产当前正在跑（或 10 分钟内刚失败）的生图任务：卡片进度条 / 报错用 */
  function assetImageJob(code: string): ImageJob | null {
    const up = (code || '').toUpperCase()
    const list = imageJobs.value.filter(j => j.owner && j.owner.type === 'asset' && String(j.owner.code || '').toUpperCase() === up)
    const running = list.find(j => j.status === 'running')
    if (running) return running
    const failed = list.find(j => j.status === 'failed' && (Date.now() / 1000 - (j.updatedAt || j.createdAt || 0)) < 600)
    return failed || null
  }

  /** 处理已完成/失败的生图任务：toast、刷新图片库、刷新故事（资产主图回填） */
  async function settleImageJobs() {
    let needImages = false, assetDone = false
    let newDoneGen: ImageJob | null = null
    for (const j of imageJobs.value) {
      if (j.status === 'running') continue
      const key = j.id + ':' + j.status
      if (imgJobsSeen.has(key)) continue
      imgJobsSeen.add(key)
      const owner = j.owner || { type: 'gen' }
      const result = j.result || ({} as any)
      const secs = (j.elapsed != null ? j.elapsed : result.elapsed)
      const secTxt = (secs !== '' && secs != null) ? ' · ' + secs + 's' : ''
      const fromWorkbench = owner.type === 'gen' || (!!activeGenJobId.value && j.id === activeGenJobId.value)
      function finishWorkbenchJob() {
        if (!fromWorkbench) return
        imgBusy.value = false
        if (j.id === activeGenJobId.value) activeGenJobId.value = ''
      }
      if (j.status === 'done') {
        needImages = true
        if (owner.type === 'asset') {
          assetDone = true
          const assetCtx = ctx.prefillCtx?.value
          const iid = String(result.iid || result.id || '')
          const bindFailed = !!(j.bound && j.bound.ok === false)
          if (assetCtx && assetCtx.type === 'asset' && String(assetCtx.code).toUpperCase() === String(owner.code || '').toUpperCase()
              && iid && !bindFailed && !assetCtx.bound.includes(iid)) {
            assetCtx.bound.push(iid)
          }
          finishWorkbenchJob()
          if (bindFailed) {
            toast(`${owner.code} 图片已生成，但自动设为主图失败：${j.bound?.error || '绑定失败'}${secTxt}`, 'err')
          } else {
            const st = j.bound && j.bound.status_changed ? '，状态改为「沿用现图」' : ''
            toast(`${owner.code} 图片已生成并设为主图${st}${secTxt}`, 'ok')
          }
        } else if (owner.type === 'gen') {
          finishWorkbenchJob()
          newDoneGen = j
          toast('图片已生成' + secTxt, 'ok')
        } else {
          toast('图片已生成' + secTxt, 'ok')
        }
      } else if (j.status === 'failed') {
        finishWorkbenchJob()
        const fkey = j.id + ':fail'
        if (!imgJobsSeen.has(fkey)) {
          imgJobsSeen.add(fkey)
          toast((owner.type === 'asset' && owner.code ? owner.code + ' ' : '') + '图片生成失败：' + (j.error || '未知错误'), 'err')
        }
      }
    }
    if (needImages) {
      await loadImages()
      if (newDoneGen) {
        const iid = (newDoneGen.result && newDoneGen.result.iid) || ''
        const it = images.value.find(x => x.id === iid)
        if (it) previewImage.value = it
      }
      if (assetDone) {
        try { await story.flushNow(); await story.load() } catch {}
      }
    }
    // 有工作台生图任务在跑时，按钮保持转圈
    if (imageJobs.value.some(j => j.status === 'running' && (
      (j.owner || {}).type === 'gen' || (!!activeGenJobId.value && j.id === activeGenJobId.value)
    ))) imgBusy.value = true
  }

  async function loadImageJobs() {
    try {
      const d: any = await fetchImageJobs()
      const list: ImageJob[] = Array.isArray(d.jobs) ? d.jobs : []
      for (const j of list) {
        const prev = imageJobs.value.find(x => x.id === j.id)
        if (prev && prev.status !== 'running' && j.status === 'running') j.status = prev.status
        upsertImageJob(j)
      }
      // 首次加载服务端历史任务时只把它们标记为“已看过”，不重放历史成功/失败提示
      if (!imgJobsHydrated) {
        imgJobsHydrated = true
        for (const j of imageJobs.value) {
          if (j.status === 'running') continue
          imgJobsSeen.add(j.id + ':' + j.status)
          if (j.status === 'failed') imgJobsSeen.add(j.id + ':fail')
        }
      }
      await settleImageJobs()
    } catch {}
  }

  /** SSE image.updated 事件入口：直接合并服务端推来的任务快照并结算 */
  async function onImageUpdated(job: ImageJob) {
    if (!job || !job.id) return
    const prev = imageJobs.value.find(x => x.id === job.id)
    if (prev && prev.status !== 'running' && job.status === 'running') return
    upsertImageJob(job)
    await settleImageJobs()
  }

  async function startImageJob(opts: {
    prompt: string; size?: string; steps?: any; seed?: any
    refIids?: string[]; refsData?: string[]
    owner?: { type: string; code?: string; [k: string]: any }
  }): Promise<ImageJob> {
    const prompt = (opts.prompt || '').trim()
    if (!prompt) throw new Error('生图提示词为空')
    const body: any = { prompt, size: opts.size || '1024x1024', owner: opts.owner || { type: 'gen' } }
    const num = (v: any) => (v === '' || v === null || v === undefined || Number.isNaN(+v)) ? null : +v
    if (num(opts.steps) !== null) body.steps = +opts.steps
    const sd = num(opts.seed)
    if (sd !== null && sd >= 0) body.seed = sd
    if (opts.refIids && opts.refIids.length) body.ref_iids = opts.refIids.slice(0, 4)
    if (opts.refsData && opts.refsData.length) body.refs_data = opts.refsData.slice(0, 4)
    const d: any = await submitImageJob(body)
    const job = d.job as ImageJob
    if (job && job.id) {
      upsertImageJob(job)
      if ((job.owner || {}).type === 'gen') imgBusy.value = true
      // 后续进度由 SSE image.updated 推送，无需轮询
    }
    return job
  }

  async function generateImage() {
    if (imgBusy.value || busy.value) return
    const provider = imageProvider()
    if (!(form.prompt || '').trim()) { toast('先写提示词', 'err'); return }
    if (app.server.health && app.server.health.jobs_in_progress > 0) { toast('视频任务正在生成，等它跑完再出图（GPU 一次只跑一个）', 'err'); return }
    if (provider === 'tela') {
      if (app.server.phase !== 'ready') { toast('服务还没就绪，先启动 tela serve', 'err'); return }
      if (servedMode() !== 'image') { switchTarget.value = 'image'; return }
    }
    ctx.draft.cancelDraftTimer()
    ctx.draft.saveDraftNow()
    let refsData: string[] = []
    try {
      if (provider === 'tela') {
        const list = await ctx.draft.buildImageRefs(true)
        refsData = list.filter((x: any) => typeof x === 'string').slice(0, 4)
      } else if (refs.value.some(r => r.kind === 'image')) {
        toast('ComfyUI · z-image 是文生图，参考图不会送进模型（要图生图请到设置里切回 Tela · Ideogram）', 'err')
      }
    } catch (e: any) {
      toast('读取参考图失败：' + e.message, 'err'); return
    }
    imgBusy.value = true
    try {
      // 资产上下文：提交时带 owner=asset，完成后由服务端自动设为该资产主参考图
      const pctx = ctx.prefillCtx?.value && ctx.prefillCtx.value.type === 'asset' ? ctx.prefillCtx.value : null
      const owner = pctx
        ? { type: 'asset', code: pctx.code, project: pctx.project || app.activeId || '' }
        : { type: 'gen' }
      // 走服务端后台任务：刷新/关页面也会继续跑，完成后自动回填图片库并预览
      const job = await startImageJob({
        prompt: form.prompt, size: imgParams.size, steps: imgParams.steps, seed: imgParams.seed,
        refsData, owner,
      })
      if (job?.id && job.status === 'running') activeGenJobId.value = job.id
      else {
        // 极端情况下 SSE 已先一步完成/失败（或服务端直接返回终态），避免按钮一直转圈
        activeGenJobId.value = ''
        imgBusy.value = false
      }
    } catch (e: any) {
      imgBusy.value = false
      toast('图片生成提交失败：' + e.message, 'err')
    }
  }

  async function imageItemToFile(it: { id: string; mtime?: number }): Promise<File> {
    const res = await fetch(imageFileUrl(it.id, it.mtime || 0))
    if (!res.ok) throw new Error('读取图片失败 HTTP ' + res.status)
    const blob = await res.blob()
    return new File([blob], (it.id || 'image') + '.png', { type: blob.type || 'image/png' })
  }

  async function deleteImage(it: ImageItem) {
    if (!it) return
    try {
      await apiDeleteImage(it.id)
      images.value = images.value.filter(x => x.id !== it.id)
      if (previewImage.value && previewImage.value.id === it.id) previewImage.value = null
      toast('已删除', 'ok')
    } catch (e: any) { toast('删除失败：' + e.message, 'err') }
  }

  function downloadImage(it: ImageItem) {
    const a = document.createElement('a')
    a.href = imageUrl(it)
    a.download = (it.id || 'image') + '.png'
    document.body.appendChild(a); a.click()
    window.setTimeout(() => a.remove(), 100)
  }

  return {
    images, imagesDir, previewImage, imageJobs,
    imageProvider, imageUrl, imageThumb, loadImages, currentImageModelName,
    startImageJob, loadImageJobs, onImageUpdated, settleImageJobs,
    assetImageJob, generateImage, imageItemToFile, deleteImage, downloadImage,
  }
}