/* 模型 / 服务模式切换域 */
import { ref, computed, type Ref } from 'vue'
import { api as rawApi, switchModel as apiSwitchModel } from '@/api'
import { LS, sleep } from '@/util'
import { toast } from '@/toast'
import { useAppStore } from '@/stores/app'
import { isIdeogram } from './types'

export function useModels(ctx: {
  mode: Ref<'video' | 'image'>
  form: any
  busy: Ref<boolean>
  imgBusy: Ref<boolean>
  onSetMode?: (m: 'video' | 'image') => void
}) {
  const app = useAppStore()
  const { mode, form, busy, imgBusy } = ctx

  const switching = ref(false)
  const switchTarget = ref<'video' | 'image' | ''>('')
  const switchPhase = ref('')

  function servedCheckpoint() { return (app.server.model && app.server.model.checkpoint) || '' }
  function servedMode(): 'video' | 'image' | '' {
    const ck = servedCheckpoint()
    if (!ck) return ''
    const m = app.server.model || {}
    if (m.mode === 'image' || m.mode === 'video') return m.mode
    return isIdeogram(ck) ? 'image' : 'video'
  }

  const models = ref<any[]>([])
  const videoModels = computed(() => models.value.filter(x => !x.upscaler))
  const upscalers = computed(() => models.value.filter(x => x.upscaler))

  async function refreshModels() {
    try {
      // Tela 引擎模型目录（经 Studio 反向代理直通 Tela /v1/models）
      const m: any = await rawApi('/v1/models')
      models.value = (m && m.data) || []
      if (!form.model && videoModels.value.length) form.model = videoModels.value[0].id
    } catch {}
  }

  function setMode(m: 'video' | 'image') {
    const next: 'video' | 'image' = m === 'image' ? 'image' : 'video'
    // 交给 workbench 同步切换两套提示词 / 参考素材 / 上下文
    if (ctx.onSetMode) { ctx.onSetMode(next); return }
    mode.value = next
    LS.set('mode', next)
  }

  function requestMode(target: 'video' | 'image') {
    if (target === mode.value || switching.value || busy.value || imgBusy.value) return
    // 生图引擎是 ComfyUI 时不经过 tela serve：切到图片模式只切界面，不需要卸载/重载模型
    if (target === 'image' && app.imageProvider !== 'tela') { setMode(target); return }
    if (app.server.phase !== 'ready' || !servedCheckpoint()) { setMode(target); return }
    const curIsImage = servedMode() === 'image'
    if ((target === 'image') === curIsImage) { setMode(target); return }
    switchTarget.value = target
  }

  async function confirmSwitchModel(target: 'video' | 'image') {
    if (switching.value) return
    switching.value = true
    switchPhase.value = '正在卸载当前模型并加载' + (target === 'image' ? '图片模型' : '视频模型') + '…'
    try {
      const r: any = await apiSwitchModel(target)
      if (!r || !r.ok) { switchPhase.value = (r && r.error) || '切换失败'; return }
      for (let i = 0; i < 450; i++) {
        await sleep(1200)
        await app.refreshServer()
        const st = app.server
        switchPhase.value = st.phase === 'ready' ? '新模型加载完成'
          : (st.health ? '正在加载权重…' : '正在启动 tela serve…')
        if (st.phase === 'ready') {
          setMode(target)
          switchTarget.value = ''
          switching.value = false
          toast('已加载 ' + String((st.model && st.model.checkpoint) || '').replace(/\.safetensors$/, ''), 'ok')
          return
        }
        if (st.phase === 'failed') { switchPhase.value = '加载失败：' + (st.error || '看服务日志'); return }
      }
      switchPhase.value = '等待模型加载超时，看看服务日志'
    } catch (e: any) {
      switchPhase.value = '切换失败：' + e.message
    } finally {
      switching.value = false
    }
  }

  return {
    switching, switchTarget, switchPhase,
    models, videoModels, upscalers,
    servedCheckpoint, servedMode, refreshModels, setMode, requestMode, confirmSwitchModel,
  }
}