// REST API 封装：统一携带 Cookie 与 X-UMD-API CSRF 校验头
async function req<T>(method: string, path: string, body?: unknown): Promise<T> {
  const opts: RequestInit = {
    method,
    credentials: 'same-origin',
    headers: { 'X-UMD-API': '1' },
  }
  if (body !== undefined) {
    opts.headers = { ...opts.headers, 'Content-Type': 'application/json' }
    opts.body = JSON.stringify(body)
  }
  const resp = await fetch(path, opts)
  const data = await resp.json().catch(() => ({}))
  if (!resp.ok) {
    const msg = (data as { detail?: string }).detail || `请求失败 (${resp.status})`
    throw new Error(msg)
  }
  return data as T
}

export const api = {
  get: <T>(p: string) => req<T>('GET', p),
  post: <T>(p: string, b?: unknown) => req<T>('POST', p, b),
  patch: <T>(p: string, b?: unknown) => req<T>('PATCH', p, b),
  del: <T>(p: string) => req<T>('DELETE', p),
  panRpc: async <T = any>(method: string, params: Record<string, unknown> = {}): Promise<T> => {
    const r = await req<{ result: T }>('POST', '/api/pan/rpc', { method, params })
    return r.result
  },
  uploadForm: async <T = any>(path: string, fd: FormData): Promise<T> => {
    const resp = await fetch(path, {
      method: 'POST',
      credentials: 'same-origin',
      headers: { 'X-UMD-API': '1' },
      body: fd,
    })
    const data = await resp.json().catch(() => ({}))
    if (!resp.ok) throw new Error((data as { detail?: string }).detail || `上传失败 (${resp.status})`)
    return data as T
  },
  uploadCookie: async (name: string, file: File) => {
    const fd = new FormData()
    fd.append('file', file)
    const resp = await fetch(`/api/cookies/${encodeURIComponent(name)}`, {
      method: 'POST',
      credentials: 'same-origin',
      headers: { 'X-UMD-API': '1' },
      body: fd,
    })
    const data = await resp.json().catch(() => ({}))
    if (!resp.ok) throw new Error((data as { detail?: string }).detail || '上传失败')
    return data as { ok: boolean; name: string; count: number; valid?: boolean; who?: string }
  },
}

export interface QualityOption {
  index: number
  label: string
  height: number
  ext: string
  size: number
  size_text: string
  audio_only: boolean
  width?: number
  pixel_height?: number
  vbr?: number
  stream_mode?: string
  original?: boolean | null
  codec: string
  hdr: boolean
  kind: string
  note: string
}

export interface ParsedVideo {
  url: string
  title: string
  platform: string
  duration: number
  uploader: string
  thumbnail: string
  locked: string
  is_gallery: boolean
  gallery_summary: string
  gallery_count: number
  bili_cookie?: boolean
  gallery_items?: {index:number; width:number; height:number; original:boolean}[]
  has_danmaku: boolean
  has_subs: boolean
  is_live: boolean
  downloaded_before?: boolean
  options: QualityOption[]
}

export interface ParseCard {
  id: string
  kind: 'video' | 'pan' | 'telegram'
  url: string
  provider?: string
  provider_name?: string
  link?: Record<string, any>
  status: 'loading' | 'ready' | 'error'
  stage: string
  error: string
  why?: { title: string; hint: string; action: string; raw: string } | null
  video?: ParsedVideo | null
  share?: any
  tg_open?: any
  need_passcode?: boolean
  need_login?: boolean
  created_at: number
}

export interface VideoTask {
  priority?: number
  id: number
  url: string
  title: string
  platform: string
  uploader: string
  thumbnail: string
  quality: string
  ext: string
  status: string
  stage: string
  progress: number
  speed: number
  eta: number | null
  downloaded: number
  total: number
  filepath: string
  out_dir: string
  error: string
  note: string
  live: boolean
  extras: string[]
  created_at: number
}

export interface PanTask {
  priority?: number
  id: string
  provider: string
  name: string
  status: string
  size: number
  downloaded: number
  speed?: number
  eta?: number
  error?: string
  savePath?: string
  dir?: string
}

export interface TgHubTask {
  priority?: number
  id: string
  source: 'telethon' | 'public'
  title: string
  filename: string
  channel: string
  url: string
  out_dir: string
  filepath: string
  status: string
  stage: string
  progress: number
  downloaded: number
  total: number
  speed: number
  error: string
  sha256?: string
  created_at: number
}

export interface Section {
  id: number
  name: string
  icon: string
  platform: string
  kind: 'video' | 'pan'
  builtin: number
  hidden?: number
}

export interface HistoryItem {
  id: number
  title: string
  platform: string
  uploader: string
  url: string
  quality?: string
  filepath?: string
  size: number
  ts: number
  section_id?: number
  kind?: string
  count?: number
  info?: string
  exists?: boolean
}

export function fmtBytes(n: number | undefined | null): string {
  if (!n || n <= 0) return '-'
  const u = ['B', 'KB', 'MB', 'GB', 'TB']
  let i = 0
  let v = n
  while (v >= 1024 && i < u.length - 1) {
    v /= 1024
    i++
  }
  return `${v.toFixed(v >= 100 || i === 0 ? 0 : 1)} ${u[i]}`
}

export function fmtSpeed(n: number | undefined | null): string {
  return !n ? '' : n >= 1048576 ? (n/1048576).toFixed(2)+' MiB/s' : (n/1024).toFixed(1)+' KiB/s'
}

export function fmtDur(sec: number | undefined | null): string {
  const s = Math.floor(sec || 0)
  if (s <= 0) return ''
  const h = Math.floor(s / 3600)
  const m = Math.floor((s % 3600) / 60)
  const r = s % 60
  return h > 0 ? `${h}:${String(m).padStart(2, '0')}:${String(r).padStart(2, '0')}` : `${m}:${String(r).padStart(2, '0')}`
}

export function fmtEta(sec: number | undefined | null): string {
  if (!sec || sec <= 0) return ''
  if (sec < 60) return `${Math.ceil(sec)}秒`
  if (sec < 3600) return `${Math.floor(sec / 60)}分${Math.ceil(sec % 60)}秒`
  return `${Math.floor(sec / 3600)}时${Math.floor((sec % 3600) / 60)}分`
}

export function fmtTime(ts: number | undefined | null): string {
  if (!ts) return ''
  return new Date(ts * 1000).toLocaleString('zh-CN', { hour12: false, month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit' })
}
