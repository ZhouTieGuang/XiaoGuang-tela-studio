/* 模型启动参数结构化解析 / 拼接（从旧 UI 迁移到 Vue 设置页）
   规则：只拆已知且合法的参数；无法识别的参数原样留在「其它启动参数」，不丢内容。 */
export interface LoraSpec {
  name: string
  strength: number | string
  mode: string
}
export interface VideoArgs {
  dit: string
  cfg: string
  vram: string
  ram: string
  spark: string
  textEncoder: string
  videoVae: string
  audioVae: string
  loras: LoraSpec[]
  loraNone: boolean
  rest: string[]
}
export interface ImageArgs {
  steps: string
  sampler: string
  cfg: string
  dit: string
  text: string
  vram: string
  textEncoder: string
  vae: string
  loras: LoraSpec[]
  loraNone: boolean
  rest: string[]
}

export function splitArgTokens(str: any): string[] {
  const re = /"([^"]*)"|'([^']*)'|(\S+)/g
  const out: string[] = []
  let m: RegExpExecArray | null
  const s = String(str || '')
  while ((m = re.exec(s))) out.push(m[1] !== undefined ? m[1] : (m[2] !== undefined ? m[2] : m[3]))
  return out
}

export function joinArgTokens(toks: any[]): string {
  return (toks || [])
    .filter(t => t !== '' && t !== null && t !== undefined)
    .map(t => /[\s"]/.test(String(t)) ? '"' + String(t).replace(/"/g, '') + '"' : String(t))
    .join(' ')
}

export function fmtNumArg(v: any): string {
  const n = Number(v)
  if (!Number.isFinite(n)) return ''
  return String(Math.round(n * 1000) / 1000)
}

export function parseGbArg(v: any): string {
  const m = String(v || '').trim().toLowerCase().match(/^(\d+(?:\.\d+)?)\s*(gb|g|mb|m)?$/)
  if (!m) return ''
  let n = parseFloat(m[1])
  if (m[2] === 'mb' || m[2] === 'm') n = n / 1024
  return fmtNumArg(n)
}

export function parseLoraPart(v: any): LoraSpec | null {
  const s = String(v || '').trim()
  if (!s || s.toLowerCase() === 'none') return null
  const parts = s.split(':')
  if (parts.length === 1) return { name: parts[0], strength: 1, mode: '' }
  const n = parseFloat(parts[1])
  if (!Number.isFinite(n)) return null
  return { name: parts[0], strength: n, mode: parts.length > 2 ? parts.slice(2).join(':') : '' }
}

const VID_DIT_VALUES = ['w4a8', 'int8', 'w4a4', 'nvfp4', 'nvfp4a8', 'bf16']
const IMG_DIT_VALUES = ['int8', 'bf16']
const IMG_TEXT_VALUES = ['int8', 'w4a8', 'int4', 'w4a16', 'nvfp4', 'nvfp4a8', 'bf16']

/* 按所选权重文件名自动推断量化（设置页自动填、也可手动改） */
export function inferVideoDit(ckpt: string): string {
  const s = String(ckpt || '').toLowerCase()
  if (!s) return ''
  if (s.includes('int4') || s.includes('w4a4')) return 'w4a8'
  if (s.includes('nvfp4')) return 'nvfp4'
  return 'int8'
}

export function inferImageDit(ckpt: string): string {
  const s = String(ckpt || '').toLowerCase()
  if (s.includes('int8')) return 'int8'
  if (s.includes('bf16')) return 'bf16'
  return ''
}

export function inferImageText(te: string): string {
  const s = String(te || '').toLowerCase()
  if (!s) return 'int8' // 不指定文本编码器时 Tela 默认用 int8 那份
  if (s.includes('w4a16')) return 'w4a16'
  if (s.includes('w4a8')) return 'w4a8'
  if (s.includes('nvfp4a8')) return 'nvfp4a8'
  if (s.includes('nvfp4')) return 'nvfp4'
  if (s.includes('bf16')) return 'bf16'
  if (s.includes('int8')) return 'int8'
  if (s.includes('int4')) return 'int4'
  return ''
}

export function parseVideoArgs(str: any): VideoArgs {
  const toks = splitArgTokens(str)
  const out: VideoArgs = {
    dit: '', cfg: '', vram: '', ram: '', spark: '',
    textEncoder: '', videoVae: '', audioVae: '',
    loras: [], loraNone: false, rest: [],
  }
  for (let i = 0; i < toks.length; i++) {
    const t = toks[i], nx = toks[i + 1]
    if (t === '--quant' && nx !== undefined) {
      if (nx.toLowerCase().startsWith('dit=') && VID_DIT_VALUES.includes(nx.slice(4).toLowerCase())) {
        out.dit = nx.slice(4).toLowerCase(); i++; continue
      }
      out.rest.push(t, nx); i++; continue
    }
    if (t === '--cfg' && nx !== undefined && Number.isFinite(Number(nx))) {
      out.cfg = fmtNumArg(nx); i++; continue
    }
    if (t === '--text-encoder' && nx !== undefined) { out.textEncoder = nx; i++; continue }
    if (t === '--video-vae' && nx !== undefined) { out.videoVae = nx; i++; continue }
    if (t === '--audio-vae' && nx !== undefined) { out.audioVae = nx; i++; continue }
    if (t === '--lora' && nx !== undefined) {
      if (nx.toLowerCase() === 'none') { out.loraNone = true; i++; continue }
      const lr = parseLoraPart(nx)
      if (lr) out.loras.push(lr); else out.rest.push(t, nx)
      i++; continue
    }
    if (t === '--vram-budget' && nx !== undefined) {
      const gb = parseGbArg(nx)
      if (gb !== '') { out.vram = gb; i++; continue }
      out.rest.push(t, nx); i++; continue
    }
    if (t === '--ram-budget' && nx !== undefined) {
      const gb = parseGbArg(nx)
      if (gb !== '') { out.ram = gb; i++; continue }
      out.rest.push(t, nx); i++; continue
    }
    if (t === '--spark' && nx !== undefined) {
      const low = String(nx).toLowerCase()
      if (low === 'on' || low === 'off') { out.spark = low; i++; continue }
    }
    out.rest.push(t)
  }
  return out
}

export function composeVideoArgs(a: VideoArgs | null): string {
  const p: string[] = []
  if (!a) return ''
  if (a.dit && a.dit !== 'auto') p.push('--quant', 'dit=' + a.dit)
  if (a.cfg !== '' && a.cfg !== null && a.cfg !== undefined) {
    const n = fmtNumArg(a.cfg)
    if (n !== '') p.push('--cfg', n)
  }
  if (a.vram !== '' && a.vram !== null && a.vram !== undefined) p.push('--vram-budget', (fmtNumArg(a.vram) || '0') + 'gb')
  if (a.ram !== '' && a.ram !== null && a.ram !== undefined) p.push('--ram-budget', (fmtNumArg(a.ram) || '0') + 'gb')
  if (a.spark === 'on' || a.spark === 'off') p.push('--spark', a.spark)
  if (a.textEncoder) p.push('--text-encoder', a.textEncoder)
  if (a.videoVae) p.push('--video-vae', a.videoVae)
  if (a.audioVae) p.push('--audio-vae', a.audioVae)
  if (a.loraNone) p.push('--lora', 'none')
  ;(a.loras || []).forEach(lr => {
    if (!lr || !lr.name) return
    const st = fmtNumArg(lr.strength === '' || lr.strength === null || lr.strength === undefined ? 1 : lr.strength) || '1'
    let v = lr.name + ':' + st
    if (lr.mode) v += ':' + lr.mode
    p.push('--lora', v)
  })
  return joinArgTokens(p.concat(a.rest || []))
}

export function parseImageArgs(str: any): ImageArgs {
  const toks = splitArgTokens(str)
  const out: ImageArgs = {
    steps: '', sampler: '', cfg: '', dit: '', text: '',
    vram: '', textEncoder: '', vae: '',
    loras: [], loraNone: false, rest: [],
  }
  for (let i = 0; i < toks.length; i++) {
    const t = toks[i], nx = toks[i + 1]
    if (t === '--steps' && nx !== undefined && /^\d+$/.test(nx)) { out.steps = nx; i++; continue }
    if (t === '--sampler' && nx !== undefined && nx.toLowerCase() === 'euler') { out.sampler = 'euler'; i++; continue }
    if (t === '--cfg' && nx !== undefined && Number.isFinite(Number(nx))) {
      out.cfg = fmtNumArg(nx); i++; continue
    }
    if (t === '--text-encoder' && nx !== undefined) { out.textEncoder = nx; i++; continue }
    if (t === '--vae' && nx !== undefined) { out.vae = nx; i++; continue }
    if (t === '--quant' && nx !== undefined) {
      const low = nx.toLowerCase()
      if (low.startsWith('dit=') && IMG_DIT_VALUES.includes(low.slice(4))) { out.dit = low.slice(4); i++; continue }
      if (low.startsWith('text=') && IMG_TEXT_VALUES.includes(low.slice(5))) { out.text = low.slice(5); i++; continue }
      out.rest.push(t, nx); i++; continue
    }
    if (t === '--vram-budget' && nx !== undefined) {
      const gb = parseGbArg(nx)
      if (gb !== '') { out.vram = gb; i++; continue }
      out.rest.push(t, nx); i++; continue
    }
    if (t === '--lora' && nx !== undefined) {
      if (nx.toLowerCase() === 'none') { out.loraNone = true; i++; continue }
      const lr = parseLoraPart(nx)
      if (lr) out.loras.push(lr); else out.rest.push(t, nx)
      i++; continue
    }
    out.rest.push(t)
  }
  return out
}

export function composeImageArgs(a: ImageArgs | null): string {
  const p: string[] = []
  if (!a) return ''
  if (a.steps !== '' && a.steps !== null && a.steps !== undefined) p.push('--steps', String(a.steps))
  if (a.sampler) p.push('--sampler', a.sampler)
  if (a.cfg !== '' && a.cfg !== null && a.cfg !== undefined) {
    const n = fmtNumArg(a.cfg)
    if (n !== '') p.push('--cfg', n)
  }
  if (a.dit && a.dit !== 'auto') p.push('--quant', 'dit=' + a.dit)
  if (a.text && a.text !== 'auto') p.push('--quant', 'text=' + a.text)
  if (a.vram !== '' && a.vram !== null && a.vram !== undefined) p.push('--vram-budget', (fmtNumArg(a.vram) || '0') + 'gb')
  if (a.textEncoder) p.push('--text-encoder', a.textEncoder)
  if (a.vae) p.push('--vae', a.vae)
  if (a.loraNone) p.push('--lora', 'none')
  ;(a.loras || []).forEach(lr => {
    if (!lr || !lr.name) return
    const st = fmtNumArg(lr.strength === '' || lr.strength === null || lr.strength === undefined ? 1 : lr.strength) || '1'
    let v = lr.name + ':' + st
    if (lr.mode) v += ':' + lr.mode
    p.push('--lora', v)
  })
  return joinArgTokens(p.concat(a.rest || []))
}

export function fmtBytes(n: number): string {
  const v = Number(n) || 0
  if (v >= 1024 * 1024 * 1024) return (v / (1024 * 1024 * 1024)).toFixed(2) + ' GB'
  if (v >= 1024 * 1024) return (v / (1024 * 1024)).toFixed(1) + ' MB'
  if (v >= 1024) return (v / 1024).toFixed(1) + ' KB'
  return v + ' B'
}