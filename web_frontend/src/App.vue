<script setup lang="ts">
import TrafficPanel from "./components/TrafficPanel.vue"
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { api, fmtTime } from './api'
import DownloadsView from './components/DownloadsView.vue'
import HistoryView from './components/HistoryView.vue'
import LoginScreen from './components/LoginScreen.vue'
import ParseCards from './components/ParseCards.vue'
import SettingsOverlay from './components/SettingsOverlay.vue'
import SparkLogo from './components/SparkLogo.vue'
import TelegramView from './components/TelegramView.vue'
import Delegate from './components/integrations/Delegate.vue'
import { doLogout, showToast, store, updateSetting } from './store'

const sourceIcons = {
  bilibili: 'M7 3l3 3m7-3-3 3M5 7h14q3 0 3 3v8q0 3-3 3H5q-3 0-3-3v-8q0-3 3-3M8 12v3m8-3v3',
  x: 'M4 4h5l11 16h-5ZM4 20l6.8-7.7M13.2 10 19 4',
  youtube: 'M5 5h14q3 0 3 3v8q0 3-3 3H5q-3 0-3-3V8q0-3 3-3M10 9l5 3-5 3Z',
  telegram: 'M2 11 22 3l-4 18-7-6-3 2-1-4Zm5 2 10-6-6 8',
  pan: 'M6 19a5 5 0 0 1-1-10 7 7 0 0 1 13-1 5.5 5.5 0 0 1 0 11Z',
  bt: 'M4 4v9a8 8 0 0 0 16 0V4h-5v9a3 3 0 0 1-6 0V4ZM4 8h5m6 0h5',
}
const sources = [
  ['bilibili','B站','视频或番剧链接'], ['x','X','帖子链接'], ['youtube','YouTube','视频或播放列表链接'],
  ['telegram','Telegram','频道地址'], ['pan','网盘','分享链接和提取码'], ['bt','BT / 磁力','磁力链接'],
] as const
const source = ref<typeof sources[number] | null>(null)
function settings(tab: typeof store.settingsTab = 'accounts') {
  store.mobileDrawerOpen = false
  store.settingsTab = tab
  store.settingsOpen = true
}
const inputText = ref('')
const delegate = ref<InstanceType<typeof Delegate>>()
const submitting = ref(false)
const searchQ = ref('')
const searchResults = ref<any[]>([])

const activeDownloadCount = computed(() => {
  const v = store.videoTasks.filter((t) => ['queued', 'running', 'merging'].includes(t.status)).length
  const p = store.panTasks.filter((t) => ['queued', 'running'].includes(t.status)).length
  const tgh = store.tgHubTasks.filter((t) => ['queued', 'running'].includes(t.status)).length
  return v + p + tgh
})

const videoSections = computed(() => store.sections.filter((s) => s.kind === 'video' && !s.hidden))
const panSections = computed(() => store.sections.filter((s) => s.kind === 'pan' && !s.hidden))

async function submitParse() {
  const text = inputText.value.trim()
  if (!text) return
  if (delegate.value && /^(?:magnet:\?\S+|https?:\/\/[^?#\s]+\.torrent(?:[?#]\S*)?)$/i.test(text)) return delegate.value.open(text)
  await parseLocal(text)
}

async function parseLocal(text:string) {
  submitting.value = true
  try {
    await api.post('/api/parse', { text })
    if(inputText.value.trim()===text) inputText.value = ''
    store.tab = 'home'
  } catch (e) {
    showToast((e as Error).message)
  } finally {
    submitting.value = false
  }
}

async function mobileSmartAction() {
  if (inputText.value.trim()) {
    await submitParse()
    return
  }
  // 手机版忠实还原：输入框为空时点击黑色圆按钮「粘贴并解析」
  try {
    const clip = await navigator.clipboard.readText()
    if (!clip.trim()) {
      showToast('剪贴板为空，请先复制链接')
      return
    }
    inputText.value = clip
    await submitParse()
  } catch {
    showToast('请长按输入框手动粘贴链接')
  }
}

function onComposerKeydown(e: KeyboardEvent) {
  if (e.key === 'Enter' && !e.shiftKey) {
    e.preventDefault()
    submitParse()
  }
}

async function downloadAllCards() {
  const readyVideos = store.cards.filter((c) => c.kind === 'video' && c.status === 'ready')
  for (const c of readyVideos) {
    await api.post(`/api/parse/${c.id}/download`, { option_index: 0 }).catch(() => {})
  }
  if (readyVideos.length) showToast(`已提交 ${readyVideos.length} 个视频任务`)
}

async function clearAllCards() {
  for (const c of [...store.cards]) {
    await api.del(`/api/parse/${c.id}`).catch(() => {})
  }
}

function goTab(tab: 'home' | 'downloads' | 'telegram' | 'history' | 'logs', sectionId: number | null = null) {
  source.value = null
  store.tgBrowse = false
  store.tab = tab
  store.sectionFilter = sectionId
  store.mobileDrawerOpen = false
  if (tab === 'logs') loadLogs()
}

async function loadLogs() {
  try {
    const r = await api.get<{ logs: any[] }>('/api/logs?limit=300')
    store.logs = r.logs || []
  } catch { /* ignore */ }
}

async function copyAllLogs() {
  const text = store.logs.map((l) => `[${fmtTime(l.ts)}] [${l.level}] ${l.message}`).join('\n')
  try {
    await navigator.clipboard.writeText(text)
    showToast('已复制全部日志（敏感信息已打码）')
  } catch {
    showToast('复制失败')
  }
}

async function runGlobalSearch() {
  if (!searchQ.value.trim()) { searchResults.value = []; return }
  try {
    const r = await api.get<{ items: any[] }>(`/api/history?tab=downloads&search=${encodeURIComponent(searchQ.value.trim())}&limit=30`)
    searchResults.value = r.items || []
  } catch { /* ignore */ }
}

function onGlobalKeydown(e: KeyboardEvent) {
  if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k') {
    e.preventDefault()
    store.searchOpen = !store.searchOpen
  } else if (e.key === 'Escape') {
    store.searchOpen = false
    store.settingsOpen = false
    store.mobileSheetOpen = false
  }
}

onMounted(() => window.addEventListener('keydown', onGlobalKeydown))
onUnmounted(() => window.removeEventListener('keydown', onGlobalKeydown))
</script>

<template>
  <!-- 加载态 -->
  <div v-if="!store.checked" class="login-page">
    <SparkLogo :size="36" :thinking="true" />
  </div>

  <!-- 未登录：纯登录页，绝不渲染侧边栏 -->
  <LoginScreen v-else-if="!store.loggedIn" />

  <!-- 已登录主壳层 -->
  <div v-else class="app-shell">
    <!-- 移动端抽屉遮罩 -->
    <div v-if="store.mobileDrawerOpen" class="mobile-drawer-mask" @click="store.mobileDrawerOpen = false"></div>

    <!-- 左侧侧边栏（桌面常驻可折叠 / 手机滑出抽屉） -->
    <aside class="sidebar" :class="{ collapsed: store.sidebarCollapsed, 'mobile-open': store.mobileDrawerOpen }">
      <div class="sb-header">
        <div class="sb-brand serif" v-show="!store.sidebarCollapsed || store.mobileDrawerOpen">
          <SparkLogo :size="22" />
          <span>链接解析下载器</span>
        </div>
        <button
          class="btn icon-only"
          title="收起/展开侧边栏"
          @click="store.mobileDrawerOpen ? (store.mobileDrawerOpen = false) : updateSetting({ sidebar_collapsed: !store.sidebarCollapsed })"
        >
          ☰
        </button>
      </div>

      <div class="sb-scroll">
        <button class="sb-new-btn" @click="goTab('home')">
          <span class="sb-plus-circle">+</span>
          <span v-show="!store.sidebarCollapsed || store.mobileDrawerOpen">解析新链接</span>
        </button>

        <button class="nav-item" @click="store.searchOpen = true; store.mobileDrawerOpen = false">
          <span>⌕</span>
          <span v-show="!store.sidebarCollapsed || store.mobileDrawerOpen">搜索</span>
          <span v-show="!store.sidebarCollapsed || store.mobileDrawerOpen" class="hint" style="margin-left: auto; font-size: 11px">Ctrl+K</span>
        </button>

        <button class="nav-item" :class="{ active: store.tab === 'downloads' }" @click="goTab('downloads')">
          <span>↓</span>
          <span v-show="!store.sidebarCollapsed || store.mobileDrawerOpen">下载任务</span>
          <span v-if="activeDownloadCount" class="nav-badge">{{ activeDownloadCount }}</span>
        </button>

        <button class="nav-item" :class="{ active: store.tab === 'history' && !store.sectionFilter }" @click="goTab('history', null)">
          <span>◷</span>
          <span v-show="!store.sidebarCollapsed || store.mobileDrawerOpen">媒体库</span>
        </button>

        <div class="sb-group-title" v-show="!store.sidebarCollapsed || store.mobileDrawerOpen">下载来源</div>
        <button v-for="item in sources" :key="item[0]" class="nav-item" :title="item[1]"
          :class="{ active: source?.[0] === item[0] && ['home','telegram'].includes(store.tab) }"
          @click="goTab(item[0] === 'telegram' ? 'telegram' : 'home'); source = item">
          <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.65" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
            <path :d="sourceIcons[item[0]]" />
          </svg>
          <span v-show="!store.sidebarCollapsed || store.mobileDrawerOpen">{{ item[1] }}</span>
        </button>
        <button class="nav-item" @click="settings()"><span>⚙</span><span v-show="!store.sidebarCollapsed || store.mobileDrawerOpen">设置</span></button>

        <template v-if="!store.sidebarCollapsed || store.mobileDrawerOpen">
          <details class="library-sections" :open="store.tab === 'history'">
            <summary>媒体库分区</summary>
          <div class="sb-group-title"><span>视频分区</span></div>
          <button
            v-for="s in videoSections"
            :key="s.id"
            class="nav-item"
            :class="{ active: store.tab === 'history' && store.sectionFilter === s.id }"
            @click="goTab('history', s.id)"
          >
            <span>▸</span>
            <span>{{ s.name }}</span>
          </button>

          <div class="sb-group-title"><span>网盘与 Telegram 分区</span></div>
          <button
            v-for="s in panSections"
            :key="s.id"
            class="nav-item"
            :class="{ active: store.tab === 'history' && store.sectionFilter === s.id }"
            @click="goTab('history', s.id)"
          >
            <span>◈</span>
            <span>{{ s.name }}</span>
          </button>

          </details>
          <template v-if="store.recentDownloads.length">
            <div class="sb-group-title"><span>最近下载</span></div>
            <button
              v-for="item in store.recentDownloads.slice(0, 6)"
              :key="item.id"
              class="nav-item"
              @click="goTab('history', null)"
            >
              <span style="overflow: hidden; text-overflow: ellipsis">{{ item.title }}</span>
            </button>
          </template>
        </template>
      </div>

      <!-- 底部账号区（桌面与手机抽屉均完整保留：设置 / 主题 / 退出登录） -->
      <div class="sb-footer">
        <span class="avatar-circle">{{ (store.settings.nickname || store.user.username || 'U').slice(0, 1).toUpperCase() }}</span>
        <div v-show="!store.sidebarCollapsed || store.mobileDrawerOpen" class="sb-user-meta">
          <div class="sb-user-name">{{ store.settings.nickname || store.user.username }}</div>
          <div class="sb-user-sub">
            <span class="dot-live" :class="{ off: !store.connected }"></span>
            <span>{{ store.connected ? '实时连接' : '轮询重连' }}</span>
          </div>
        </div>
        <button
          v-show="!store.sidebarCollapsed || store.mobileDrawerOpen"
          class="btn icon-only"
          title="设置"
          @click="settings()"
        >
          ⚙
        </button>
        <button
          v-show="!store.sidebarCollapsed || store.mobileDrawerOpen"
          class="btn icon-only"
          title="退出登录"
          @click="doLogout"
        >
          ⏻
        </button>
      </div>
    </aside>

    <!-- 右侧主列 -->
    <div class="main-col">
      <!-- 移动端顶栏（忠实对齐 Android MainActivity.kt：左上汉堡、中标题、右上带角标下载） -->
      <header class="mobile-topbar">
        <button class="btn icon-only" aria-label="打开菜单" @click="store.mobileDrawerOpen = true">☰</button>
        <span class="serif" style="font-size: 16px; font-weight: 600">
          {{ store.tab === 'home' ? '链接解析下载器' : store.tab === 'downloads' ? '下载任务' : store.tab === 'history' ? '媒体库' : store.tab === 'telegram' ? 'Telegram' : '日志' }}
        </span>
        <button class="btn icon-only" style="position: relative" aria-label="下载队列" @click="goTab('downloads')">
          ↓
          <span
            v-if="activeDownloadCount"
            class="nav-badge"
            style="position: absolute; top: 0; right: -2px; padding: 0 5px; font-size: 10px"
          >
            {{ activeDownloadCount }}
          </span>
        </button>
      </header>

      <main class="main-scroll">
        <!-- 首页 / 解析结果 -->
        <div v-if="store.tab === 'home'" class="page-wrap">
          <div v-if="source" class="row spread source-intro">
            <div><b>{{ source[1] }}</b><div class="hint">粘贴{{ source[2] }}后开始解析</div></div>
            <button v-if="source[0] !== 'bt' && source[0] !== 'telegram'" class="btn" @click="settings(source[0])">{{ source[1] }} 账号设置</button>
          </div>
          <!-- 无解析卡片时展示 Claude 风格居中问候与大输入框 -->
          <div v-if="!store.cards.length" class="hero-home">
            <div class="hero-greeting">
              <SparkLogo :size="36" :thinking="submitting" />
              <h1 class="serif">{{ store.greeting }}</h1>
            </div>

            <div class="composer-wrap">
              <div class="composer-box desktop-composer">
                <textarea
                  v-model="inputText"
                  class="composer-input"
                  rows="2"
                  placeholder="粘贴视频、图文、网盘分享、磁力链接或 Telegram 链接（支持一次多条，Enter 解析）"
                  @keydown="onComposerKeydown"
                ></textarea>
                <div class="composer-bar">
                  <div class="composer-chips">
                    <button
                      class="chip"
                      :class="{ on: store.settings.save_cover }"
                      @click="updateSetting({ save_cover: !store.settings.save_cover })"
                    >
                      封面
                    </button>
                    <button
                      class="chip"
                      :class="{ on: store.settings.save_danmaku }"
                      @click="updateSetting({ save_danmaku: !store.settings.save_danmaku })"
                    >
                      弹幕
                    </button>
                    <button
                      class="chip"
                      :class="{ on: store.settings.save_subs }"
                      @click="updateSetting({ save_subs: !store.settings.save_subs })"
                    >
                      字幕
                    </button>
                  </div>
                  <button class="send-btn" :disabled="submitting || !inputText.trim()" title="开始解析" @click="submitParse">
                    ↑
                  </button>
                </div>
              </div>
              <div class="composer-sub">
                <Delegate ref="delegate" @local="parseLocal" @submitted="(text)=>{if(inputText.trim()===text) inputText=''}" />
                <span class="desktop-composer">支持抖音 / B站 / YouTube / X / 百度·夸克·123·Mega·PikPak / BT 磁力 / Telegram</span>
                <button class="btn small" @click="store.settingsOpen = true; store.settingsTab = 'download'">下载设置</button>
              </div>
            </div>
          </div>

          <!-- 有解析卡片时展示紧凑输入栏 + 混排卡片 -->
          <div v-else>
            <div class="page-header">
              <div class="row">
                <h1 class="page-h1 serif">解析结果</h1>
                <span class="tag">{{ store.cards.length }}</span>
              </div>
              <div class="row">
                <Delegate ref="delegate" @local="parseLocal" @submitted="(text)=>{if(inputText.trim()===text) inputText=''}" />
                <button class="btn primary small" @click="downloadAllCards">全部下载</button>
                <button class="btn small" @click="clearAllCards">清空</button>
              </div>
            </div>

            <div class="composer-box desktop-composer" style="margin-bottom: 16px">
              <div class="row">
                <textarea
                  v-model="inputText"
                  class="composer-input"
                  rows="1"
                  style="min-height: 32px; flex: 1"
                  placeholder="继续粘贴更多链接…"
                  @keydown="onComposerKeydown"
                ></textarea>
                <button class="send-btn" :disabled="submitting || !inputText.trim()" @click="submitParse">↑</button>
              </div>
            </div>

            <ParseCards />
          </div>
        </div>

        <!-- 下载页 -->
        <DownloadsView v-else-if="store.tab === 'downloads'" />

        <!-- Telegram Hub（tdata 导入 / 原生 MTProto / 官方 Desktop 接力 / 公开频道免登录解析） -->
        <TelegramView v-else-if="store.tab === 'telegram'" />

        <!-- 历史记录与媒体库 -->
        <HistoryView v-else-if="store.tab === 'history'" />

        <!-- 日志页 -->
        <div v-else-if="store.tab === 'logs'" class="page-wrap">
          <div class="page-header">
            <h1 class="page-h1 serif">运行日志</h1>
            <div class="row">
              <button class="btn small" @click="loadLogs">刷新</button>
              <button class="btn primary small" @click="copyAllLogs">复制全部</button>
            </div>
          </div>
          <div class="card mono" style="max-height: 70vh; overflow-y: auto; line-height: 1.65; white-space: pre-wrap; word-break: break-all">
            <div v-if="!store.logs.length" class="hint">暂无日志</div>
            <div v-for="(l, idx) in store.logs" :key="idx">
              <span class="hint">[{{ fmtTime(l.ts) }}]</span> [{{ l.level }}] {{ l.message }}
            </div>
          </div>
        </div>
      </main>
      <TrafficPanel compact />

      <!-- 移动端底部吸底输入框（忠实移植 Android Compose：左「+」弹出开关底栏，右智能按钮） -->
      <div v-if="store.tab === 'home'" class="mobile-composer-dock">
        <div class="composer-box" style="padding: 8px 10px; border-radius: 22px">
          <div class="row" style="flex-wrap: nowrap; align-items: flex-end">
            <button class="btn icon-only" aria-label="下载选项" @click="store.mobileSheetOpen = true">+</button>
            <textarea
              v-model="inputText"
              class="composer-input"
              rows="1"
              style="min-height: 32px; padding-top: 5px; font-size: 14.5px"
              placeholder="粘贴链接解析…"
              @keydown="onComposerKeydown"
            ></textarea>
            <button
              class="send-btn"
              :class="{ 'paste-mode': !inputText.trim() }"
              :disabled="submitting"
              :title="inputText.trim() ? '解析' : '粘贴并解析'"
              @click="mobileSmartAction"
            >
              {{ inputText.trim() ? '↑' : '📋' }}
            </button>
          </div>
        </div>
      </div>
    </div>

    <!-- 移动端「+」底部选项表（BottomSheet） -->
    <div v-if="store.mobileSheetOpen" class="overlay-mask" style="align-items: flex-end; padding: 0" @click.self="store.mobileSheetOpen = false">
      <div class="modal-card" style="border-radius: 18px 18px 0 0; max-width: 100%; padding-bottom: calc(20px + env(safe-area-inset-bottom))">
        <div class="row spread" style="margin-bottom: 10px">
          <b>下载选项</b>
          <button class="btn icon-only" @click="store.mobileSheetOpen = false">✕</button>
        </div>
        <div class="setting-row">
          <span>保存封面</span>
          <button class="toggle" :class="{ on: store.settings.save_cover }" @click="updateSetting({ save_cover: !store.settings.save_cover })"></button>
        </div>
        <div class="setting-row">
          <span>保存弹幕（B站）</span>
          <button class="toggle" :class="{ on: store.settings.save_danmaku }" @click="updateSetting({ save_danmaku: !store.settings.save_danmaku })"></button>
        </div>
        <div class="setting-row">
          <span>保存字幕</span>
          <button class="toggle" :class="{ on: store.settings.save_subs }" @click="updateSetting({ save_subs: !store.settings.save_subs })"></button>
        </div>
        <div class="row" style="margin-top: 14px">
          <button class="btn" style="flex: 1" @click="store.mobileSheetOpen = false; store.settingsOpen = true; store.settingsTab = 'accounts'">
            账号与授权
          </button>
          <button class="btn" style="flex: 1" @click="store.mobileSheetOpen = false; store.settingsOpen = true; store.settingsTab = 'pan'">
            网盘账号
          </button>
        </div>
      </div>
    </div>

    <!-- Ctrl+K 全局搜索浮层 -->
    <div v-if="store.searchOpen" class="overlay-mask" @click.self="store.searchOpen = false">
      <div class="modal-card" style="max-width: 560px">
        <div class="row" style="margin-bottom: 12px">
          <input
            v-model="searchQ"
            class="input"
            style="flex: 1"
            placeholder="搜索已下载的视频与历史记录…"
            autofocus
            @input="runGlobalSearch"
          />
          <button class="btn small" @click="store.searchOpen = false">关闭</button>
        </div>
        <div v-if="!searchResults.length" class="hint" style="padding: 18px 0; text-align: center">输入关键词搜索</div>
        <div v-for="r in searchResults" :key="r.id" class="file-row" style="cursor: pointer" @click="store.searchOpen = false; goTab('history', null)">
          <span class="tag">{{ r.platform }}</span>
          <span style="flex: 1; overflow: hidden; text-overflow: ellipsis; white-space: nowrap">{{ r.title }}</span>
        </div>
      </div>
    </div>

    <!-- 覆盖式设置面板 -->
    <SettingsOverlay v-if="store.settingsOpen" />

    <!-- 底部深色胶囊 Toast -->
    <div v-if="store.toast" class="toast-pill">{{ store.toast }}</div>
  </div>
</template>
