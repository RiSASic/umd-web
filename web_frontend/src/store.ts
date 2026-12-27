import { reactive } from 'vue'
import { api, type HistoryItem, type PanTask, type ParseCard, type Section, type TgHubTask, type VideoTask } from './api'

export type NavTab = 'home' | 'downloads' | 'telegram' | 'history' | 'logs'

export const store = reactive({
  checked: false,
  needsSetup: false,
  loggedIn: false,
  user: { id: 0, username: '' },
  version: '0.2.0',
  upstreamVersion: '2.9.7',
  greeting: '你好',

  // 导航与壳层状态（桌面侧栏 / 手机抽屉 / 设置浮层 / 搜索浮层）
  tab: 'home' as NavTab,
  sectionFilter: null as number | null,
  sidebarCollapsed: false,
  mobileDrawerOpen: false,
  settingsOpen: false,
  pendingX: '',
  tgBrowse: false,
  settingsTab: 'accounts' as 'accounts' | 'other' | 'x' | 'youtube' | 'general' | 'download' | 'network' | 'pan' | 'telegram' | 'bilibili' | 'backup' | 'security' | 'integrations',
  searchOpen: false,
  mobileSheetOpen: false,

  // 主题（完全同步上游 app/theme.py: system / light / dark + dark_oled）
  theme: 'system' as 'system' | 'light' | 'dark',
  darkOled: false,

  // 核心数据
  settings: {} as Record<string, any>,
  settingsMeta: {} as Record<string, any>,
  sections: [] as Section[],
  cards: [] as ParseCard[],
  videoTasks: [] as VideoTask[],
  panTasks: [] as PanTask[],
  tgHubTasks: [] as TgHubTask[],
  panStatus: { alive: false, version: '', error: '' },
  recentDownloads: [] as HistoryItem[],
  cookies: [] as string[],
  logs: [] as { ts: number; level: string; message: string }[],

  // 实时连接
  sse: null as EventSource | null,
  connected: false,
  toast: '' as string,
  biliQrEvent: null as any,
  panQrEvent: null as any,
  tgHubLoginEvent: null as any,
})

let toastTimer: number | null = null
let pollTimer: number | null = null

export function showToast(msg: string) {
  store.toast = msg
  if (toastTimer) window.clearTimeout(toastTimer)
  toastTimer = window.setTimeout(() => {
    store.toast = ''
  }, 2800)
}

export function applyTheme() {
  const root = document.documentElement
  const prefersDark = window.matchMedia('(prefers-color-scheme: dark)').matches
  const dark = store.theme === 'dark' || (store.theme === 'system' && prefersDark)
  root.dataset.theme = dark ? (store.darkOled ? 'oled' : 'dark') : 'light'
  const meta = document.querySelector('meta[name="theme-color"]')
  if (meta) meta.setAttribute('content', dark ? (store.darkOled ? '#000000' : '#191919') : '#fcfcfb')
}

export async function checkAuth(): Promise<void> {
  try {
    const st = await api.get<{ needs_setup: boolean; ready: boolean; auth_disabled?: boolean }>('/api/auth/status')
    store.needsSetup = st.needs_setup
    if (!st.needs_setup) {
      const me = await api.get<{ id: number; username: string }>('/api/auth/me')
      store.user = me
      store.loggedIn = true
      await loadBootstrap()
      connectSSE()
    }
  } catch {
    store.loggedIn = false
  } finally {
    store.checked = true
  }
}

export async function loadBootstrap(): Promise<void> {
  const b = await api.get<any>('/api/bootstrap')
  store.version = b.version || '0.2.0'
  store.upstreamVersion = b.upstream_version || '2.9.7'
  store.user = b.user || store.user
  store.greeting = b.greeting || '你好'
  store.settings = b.settings || {}
  store.settingsMeta = b.settings_meta || {}
  store.sections = b.sections || []
  store.cards = b.cards || []
  store.videoTasks = b.video_tasks || []
  store.panTasks = b.pan_tasks || []
  store.tgHubTasks = b.tg_hub_tasks || []
  store.panStatus = b.pan_status || { alive: false, version: '', error: '' }
  store.recentDownloads = b.recent_downloads || []
  store.cookies = b.cookies || []
  store.theme = (store.settings.theme as any) || 'system'
  store.darkOled = Boolean(store.settings.dark_oled)
  store.sidebarCollapsed = Boolean(store.settings.sidebar_collapsed)
  applyTheme()
}

export async function updateSetting(patch: Record<string, unknown>) {
  Object.assign(store.settings, patch)
  if ('theme' in patch) store.theme = patch.theme as any
  if ('dark_oled' in patch) store.darkOled = Boolean(patch.dark_oled)
  if ('sidebar_collapsed' in patch) store.sidebarCollapsed = Boolean(patch.sidebar_collapsed)
  applyTheme()
  try {
    const r = await api.patch<{ settings: Record<string, any> }>('/api/settings', patch)
    store.settings = r.settings
  } catch (e) {
    showToast((e as Error).message)
  }
}

let hadDisconnect = false

export function connectSSE() {
  if (store.sse) store.sse.close()
  const es = new EventSource('/api/events')
  store.sse = es
  es.onopen = () => {
    store.connected = true
    if (hadDisconnect && store.loggedIn) {
      hadDisconnect = false
      api.get<{ tasks: VideoTask[] }>('/api/tasks').then((r) => (store.videoTasks = r.tasks)).catch(() => {})
      api.get<{ tasks: PanTask[] }>('/api/pan/tasks').then((r) => (store.panTasks = r.tasks)).catch(() => {})
      api.get<{ cards: ParseCard[] }>('/api/parse').then((r) => (store.cards = r.cards)).catch(() => {})
    }
  }
  es.onerror = () => {
    store.connected = false
    hadDisconnect = true
  }
  es.onmessage = (ev) => {
    try {
      const msg = JSON.parse(ev.data) as { type: string; data: any }
      if (msg.type === 'parse_update') {
        upsertCard(msg.data)
      } else if (msg.type === 'parse_removed') {
        store.cards = store.cards.filter((c) => c.id !== msg.data.id)
      } else if (msg.type === 'task_update') {
        upsertVideoTask(msg.data)
      } else if (msg.type === 'task_removed') {
        store.videoTasks = store.videoTasks.filter((t) => t.id !== msg.data.id)
      } else if (msg.type === 'pan_status') {
        store.panStatus = { ...store.panStatus, ...msg.data }
      } else if (msg.type === 'pan_tasks') {
        const changed = (msg.data?.tasks || []) as PanTask[]
        const removed = new Set<string>((msg.data?.removed || []).map(String))
        if (msg.data?.full) {
          store.panTasks = changed
        } else {
          let next = store.panTasks.filter((t) => !removed.has(String(t.id)))
          for (const t of changed) {
            const idx = next.findIndex((x) => String(x.id) === String(t.id))
            if (idx >= 0) next.splice(idx, 1, t)
            else next.unshift(t)
          }
          store.panTasks = next
        }
      } else if (msg.type === 'pan_progress') {
        const items = (msg.data?.items || []) as any[]
        for (const it of items) {
          const t = store.panTasks.find((x) => String(x.id) === String(it.id))
          if (t) Object.assign(t, it)
        }
      } else if (msg.type === 'history_update') {
        refreshRecentDownloads()
      } else if (msg.type === 'bili_qr_update') {
        store.biliQrEvent = msg.data
      } else if (msg.type === 'pan_qr_update') {
        store.panQrEvent = msg.data
      } else if (msg.type === 'tg_hub_login') {
        store.tgHubLoginEvent = msg.data
      } else if (msg.type === 'tg_hub_task') {
        upsertTgHubTask(msg.data)
      } else if (msg.type === 'tg_hub_task_removed') {
        store.tgHubTasks = store.tgHubTasks.filter((t) => t.id !== msg.data.id)
      } else if (msg.type === 'log') {
        store.logs.push(msg.data)
        if (store.logs.length > 500) store.logs.shift()
      }
    } catch {
      /* ignore malformed frame */
    }
  }
  if (!pollTimer) {
    pollTimer = window.setInterval(() => {
      if (!store.connected && store.loggedIn) {
        api.get<{ tasks: VideoTask[] }>('/api/tasks').then((r) => (store.videoTasks = r.tasks)).catch(() => {})
        api.get<{ tasks: PanTask[] }>('/api/pan/tasks').then((r) => (store.panTasks = r.tasks)).catch(() => {})
      }
    }, 5000)
  }
}

function upsertCard(card: ParseCard) {
  const i = store.cards.findIndex((c) => c.id === card.id)
  if (i >= 0) store.cards.splice(i, 1, card)
  else store.cards.unshift(card)
}

function upsertVideoTask(t: VideoTask) {
  const i = store.videoTasks.findIndex((x) => x.id === t.id)
  if (i >= 0) store.videoTasks.splice(i, 1, t)
  else store.videoTasks.unshift(t)
}

function upsertTgHubTask(t: TgHubTask) {
  const i = store.tgHubTasks.findIndex((x) => x.id === t.id)
  if (i >= 0) store.tgHubTasks.splice(i, 1, t)
  else store.tgHubTasks.unshift(t)
}

export async function refreshRecentDownloads() {
  try {
    const r = await api.get<{ items: HistoryItem[] }>('/api/history?tab=downloads&limit=20')
    store.recentDownloads = r.items
  } catch {
    /* ignore */
  }
}

export async function doLogout() {
  try {
    await api.post('/api/auth/logout')
  } catch {
    /* ignore */
  }
  if (store.sse) {
    store.sse.close()
    store.sse = null
  }
  store.connected = false
  store.loggedIn = false
  store.settingsOpen = false
  store.mobileDrawerOpen = false
}
