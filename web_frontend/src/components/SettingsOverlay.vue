<script setup lang="ts">
import IntegrationPanel from "./integrations/Panel.vue"
import TrafficPanel from "./TrafficPanel.vue"
import { onMounted, onUnmounted, ref, watch } from 'vue'
import { api, fmtBytes, fmtTime } from '../api'
import { doLogout, showToast, store, updateSetting } from '../store'

import TelegramView from './TelegramView.vue'
import WebAccount from './WebAccount.vue'

const platforms = { x: 'X', telegram: 'Telegram', bilibili: 'B站', youtube: 'YouTube', pan: '网盘', other: '其他网站' }
watch(() => store.settingsTab, () => {
  document.querySelector('.settings-body')?.scrollTo(0, 0)
  store.pendingX = ''
})
onUnmounted(() => { store.pendingX = '' })

// 网络分流与并发诊断（Phase 2）
const netPlatforms = ref<string[]>([])
const netPolicy = ref<Record<string, { proxy: string; source_ip: string; has_auth?: boolean }>>({})
const netInterfaces = ref<{ iface: string; ip: string }[]>([])
const netSaving = ref(false)
const diagBusy = ref(false)
const diagResults = ref<any[]>([])

// SQLite 在线备份管理（Phase 2）
const backups = ref<any[]>([])
const backupBusy = ref(false)

async function loadNetworkPolicy() {
  try {
    const r = await api.get<any>('/api/network/policy')
    netPlatforms.value = r.platforms || []
    netPolicy.value = JSON.parse(JSON.stringify(r.policy || {}))
    netInterfaces.value = r.interfaces || []
  } catch (e) {
    showToast((e as Error).message)
  }
}

async function saveNetworkPolicy() {
  netSaving.value = true
  try {
    const r = await api.post<any>('/api/network/policy', { policy: netPolicy.value })
    netPolicy.value = JSON.parse(JSON.stringify(r.policy || {}))
    showToast('按平台出站策略已加密保存（对新任务生效）')
  } catch (e) {
    showToast((e as Error).message)
  } finally {
    netSaving.value = false
  }
}

async function runDiagnose() {
  diagBusy.value = true
  try {
    const r = await api.post<{ results: any[] }>('/api/network/diagnose', {})
    diagResults.value = r.results || []
  } catch (e) {
    showToast((e as Error).message)
  } finally {
    diagBusy.value = false
  }
}

async function loadBackups() {
  try {
    const r = await api.get<{ backups: any[] }>('/api/backups')
    backups.value = r.backups || []
  } catch (e) {
    showToast((e as Error).message)
  }
}

async function createBackup(withMedia = false) {
  backupBusy.value = true
  try {
    const r = await api.post<{ backup: any; backups: any[] }>('/api/backups', { with_media: withMedia })
    backups.value = r.backups || []
    showToast(`备份完成：${r.backup.filename}`)
  } catch (e) {
    showToast((e as Error).message)
  } finally {
    backupBusy.value = false
  }
}

async function deleteBackup(filename: string) {
  if (!confirm(`确定删除备份文件「${filename}」？`)) return
  try {
    const r = await api.del<{ backups: any[] }>(`/api/backups/${encodeURIComponent(filename)}`)
    backups.value = r.backups || []
    showToast('已删除备份')
  } catch (e) {
    showToast((e as Error).message)
  }
}

// 服务器下载目录管理（Phase 1.1）
const storageBrowse = ref<any>(null)
const storageBusy = ref(false)
const newFolderName = ref('')
const writeTestResult = ref<{ writable: boolean; path: string; message?: string; error?: string } | null>(null)

async function loadStorageBrowse(path?: string) {
  storageBusy.value = true
  writeTestResult.value = null
  try {
    const q = path ? `?path=${encodeURIComponent(path)}` : ''
    storageBrowse.value = await api.get<any>(`/api/storage/browse${q}`)
  } catch (e) {
    showToast((e as Error).message)
  } finally {
    storageBusy.value = false
  }
}

async function createSubfolder() {
  const name = newFolderName.value.trim()
  const parent = storageBrowse.value?.path
  if (!parent || !name) {
    showToast('请输入新文件夹名称')
    return
  }
  storageBusy.value = true
  try {
    const r = await api.post<{ path: string; name: string }>('/api/storage/mkdir', { parent, name })
    newFolderName.value = ''
    showToast(`已创建文件夹：${r.name}`)
    await loadStorageBrowse(parent)
  } catch (e) {
    showToast((e as Error).message)
  } finally {
    storageBusy.value = false
  }
}

async function testCurrentDirWritable() {
  const path = storageBrowse.value?.path || store.settings.download_dir
  if (!path) return
  storageBusy.value = true
  try {
    writeTestResult.value = await api.post<any>('/api/storage/test', { path })
  } catch (e) {
    writeTestResult.value = { writable: false, path, error: (e as Error).message }
  } finally {
    storageBusy.value = false
  }
}

async function setCurrentAsDefaultDir() {
  const path = storageBrowse.value?.path
  if (!path) return
  storageBusy.value = true
  try {
    const r = await api.post<{ download_dir: string; settings: Record<string, any> }>('/api/storage/default', { path })
    store.settings = r.settings
    showToast(`默认下载目录已更新为：${r.download_dir}`)
    await loadStorageBrowse(r.download_dir)
  } catch (e) {
    showToast((e as Error).message)
  } finally {
    storageBusy.value = false
  }
}

// 网盘账号状态与统一二维码扫码（Phase 1.1：复用 Go pan-engine + 服务端会话 + SSE）
const panRendered = ref(false)
const biliRendered = ref(false)
const panAccounts = ref<any[]>([])
const panLoading = ref(false)
const qrModal = ref<{
  login_id: string
  provider: string
  title: string
  image: string
  hint: string
  link: string
  link2: string
  state: string
  message: string
  error: string
  busy?: boolean
} | null>(null)
let qrTimer: number | null = null

// Telegram 状态与登录（Phase 1.1：gotd/td QR + 手机号验证码 + 2FA）
const tgStatus = ref<any>(null)
const tgApiId = ref('')
const tgApiHash = ref('')
const tgPhone = ref('')
const tgCode = ref('')
const tgPass = ref('')
const tgStep = ref<'idle' | 'qr' | 'phone' | 'code' | 'password'>('idle')
const tgQrImage = ref('')
const tgQrExpires = ref(0)
const tgCodeMeta = ref<{ via: string; len: number; nextVia: string; timeout: number }>({ via: '', len: 0, nextVia: '', timeout: 0 })
const tgHint = ref('')
const tgError = ref('')
const tgBusy = ref(false)
let tgPollTimer: number | null = null

// B 站扫码与 Cookie（Phase 1.1：服务端 login_id 会话 + SSE + 电视端长效/网页端双模式）
const biliInfo = ref<any>(null)
const biliQr = ref<{
  login_id: string
  mode: 'tv' | 'web'
  image: string
  status: string
  message: string
  tip: string
} | null>(null)
const biliBusy = ref(false)
let biliTimer: number | null = null
const cookieName = ref('douyin')
const cookieFile = ref<HTMLInputElement | null>(null)

// 修改密码
const oldPw = ref('')
const newPw = ref('')
const newPw2 = ref('')

function clearTimers() {
  if (qrTimer) { window.clearInterval(qrTimer); qrTimer = null }
  if (tgPollTimer) { window.clearInterval(tgPollTimer); tgPollTimer = null }
  if (biliTimer) { window.clearInterval(biliTimer); biliTimer = null }
}

const PAN_STATE_LABEL: Record<string, string> = {
  waiting: '等待扫码',
  scanned: '已扫码，等待手机确认',
  confirmed: '登录成功',
  expired: '二维码已过期',
  rejected: '已拒绝',
  canceled: '已取消',
  error: '登录出错',
}

const BILI_STATE_LABEL: Record<string, string> = {
  waiting: '等待扫码',
  scanned: '已扫码，请在手机确认',
  success: '登录成功',
  expired: '二维码已过期',
  error: '登录失败',
  canceled: '已取消',
}

const cookieFor = ref('')
const cookieText = ref('')
const xl = ref<any>(null)
let refreshXL: number | undefined
let xlBusy = false
let generation = 0
function closeXL() {
  generation++
  window.clearTimeout(refreshXL)
  if (xl.value?.key) api.post('/api/pan/xunlei', { key: xl.value.key, cancel: true }).catch(()=>{})
  xl.value = null
  cookieText.value = ''
  cookieFor.value = ''
}
onUnmounted(closeXL)
watch(() => store.settingsTab, closeXL)
async function stepXL(event?: MouseEvent, cookie = '') {
  if (xlBusy) return
  const current = generation
  window.clearTimeout(refreshXL)
  xlBusy = true
  try {
    const params:any = { key: xl.value?.key || '', cookie }
    if (event) {
      const box = (event.currentTarget as HTMLElement).getBoundingClientRect()
      params.x = Math.floor((event.clientX-box.left)*1100/box.width)
      params.y = Math.floor((event.clientY-box.top)*760/box.height)
    }
    xl.value ||= {}
    const result = await api.post<any>('/api/pan/xunlei', params)
    if (current !== generation) return
    if (result.done) {
      xl.value = null
      showToast('迅雷登录成功')
      await loadPanAccounts()
    } else {
      xl.value = result
      refreshXL = window.setTimeout(()=>stepXL(), 2500)
    }
  } catch(e) {
    closeXL()
    showToast((e as Error).message)
  } finally { xlBusy = false }
}
async function sendCookie(provider:string) {
  const token = cookieText.value.trim()
  closeXL()
  if (!token) return
  if (provider === 'xunlei') return stepXL(undefined, token)
  try {
    await api.panRpc('loginToken', {provider, token})
    await loadPanAccounts()
    showToast('UC 登录成功')
  } catch { showToast('UC Cookie 无效或已过期') }
}

async function loadPanAccounts() {
  if (!store.panStatus.alive) return
  panLoading.value = true
  try {
    const r = await api.panRpc('accounts')
    panAccounts.value = Array.isArray(r) ? r : []
  } catch (e) {
    showToast((e as Error).message)
  } finally {
    panLoading.value = false
  }
}

async function refreshPanAccount(provider: string) {
  try {
    await api.panRpc('refreshAccount', { provider, force: true })
    await loadPanAccounts()
    showToast('账号状态已刷新')
  } catch (e) {
    showToast((e as Error).message)
  }
}

function applyPanQrState(ev: any) {
  if (!qrModal.value || !ev || ev.login_id !== qrModal.value.login_id) return
  if (ev.image && ev.image !== qrModal.value.image) {
    panRendered.value = false
    qrModal.value.image = ev.image
  }
  if (ev.hint !== undefined) qrModal.value.hint = ev.hint
  if (ev.link !== undefined) qrModal.value.link = ev.link
  if (ev.link2 !== undefined) qrModal.value.link2 = ev.link2
  qrModal.value.state = ev.state || qrModal.value.state
  qrModal.value.message = ev.message || ''
  qrModal.value.error = ev.error || ''
  if (ev.state === 'confirmed') {
    if (qrTimer) { window.clearInterval(qrTimer); qrTimer = null }
    showToast(`${qrModal.value.title.replace(' 扫码登录', '')} 登录成功`)
    loadPanAccounts()
    window.setTimeout(() => {
      if (qrModal.value?.state === 'confirmed') qrModal.value = null
    }, 1200)
  } else if (['expired', 'rejected', 'canceled', 'error'].includes(ev.state)) {
    if (qrTimer) { window.clearInterval(qrTimer); qrTimer = null }
  }
}

async function startPanQR(provider: string, name: string) {
  if (qrTimer) { window.clearInterval(qrTimer); qrTimer = null }
  panRendered.value = false
  if (qrModal.value?.login_id) await cancelPanQR()
  qrModal.value = {
    login_id: '',
    provider,
    title: `${name} 扫码登录`,
    image: '',
    hint: '',
    link: '',
    link2: '',
    state: 'waiting',
    message: '正在向平台请求二维码…',
    error: '',
    busy: true,
  }
  try {
    const r = await api.post<any>('/api/pan/qr/start', { provider })
    qrModal.value = {
      login_id: r.login_id,
      provider,
      title: `${name} 扫码登录`,
      image: r.image || '',
      hint: r.hint || '',
      link: r.link || '',
      link2: r.link2 || '',
      state: r.state || 'waiting',
      message: r.message || '请使用手机 App 扫码登录',
      error: r.error || '',
      busy: false,
    }
    // 兜底状态轮询（主通道为 SSE pan_qr_update，兜底防移动端切后台断流）
    qrTimer = window.setInterval(async () => {
      if (!qrModal.value?.login_id) return
      try {
        const s = await api.get<any>(`/api/pan/qr/status/${encodeURIComponent(qrModal.value.login_id)}`)
        applyPanQrState(s)
      } catch { /* ignore transient */ }
    }, 2500)
  } catch (e) {
    if (qrModal.value) {
      qrModal.value.busy = false
      qrModal.value.state = 'error'
      qrModal.value.error = (e as Error).message
      qrModal.value.message = (e as Error).message
    }
  }
}

async function cancelPanQR() {
  const lid = qrModal.value?.login_id
  if (qrTimer) { window.clearInterval(qrTimer); qrTimer = null }
  qrModal.value = null
  if (lid) {
    api.post(`/api/pan/qr/cancel/${encodeURIComponent(lid)}`).catch(() => {})
  }
}

async function logoutPan(provider: string) {
  try {
    await api.panRpc('logout', { provider })
    await loadPanAccounts()
    showToast('已退出登录')
  } catch (e) {
    showToast((e as Error).message)
  }
}

async function loadTgStatus() {
  if (!store.panStatus.alive) return
  try {
    tgStatus.value = await api.panRpc('tgStatus')
  } catch (e) {
    tgStatus.value = { error: (e as Error).message }
  }
}

async function saveTgApi() {
  if (!tgApiId.value.trim() || !tgApiHash.value.trim()) {
    showToast('请填写完整的 api_id 与 api_hash')
    return
  }
  tgBusy.value = true
  try {
    await api.panRpc('tgSetApi', { apiId: Number(tgApiId.value.trim()), apiHash: tgApiHash.value.trim() })
    tgApiHash.value = ''
    showToast('Telegram API 凭据已加密保存')
    await loadTgStatus()
  } catch (e) {
    showToast((e as Error).message)
  } finally {
    tgBusy.value = false
  }
}

function applyTgLoginState(s: any) {
  if (!s || typeof s !== 'object') return
  const stage = s.stage || ''
  if (s.qrImage) tgQrImage.value = s.qrImage
  if (typeof s.expiresIn === 'number') tgQrExpires.value = s.expiresIn
  if (s.hint) tgHint.value = s.hint
  if (stage === 'done') {
    if (tgPollTimer) { window.clearInterval(tgPollTimer); tgPollTimer = null }
    tgStep.value = 'idle'
    tgQrImage.value = ''
    tgError.value = ''
    showToast('Telegram 登录成功')
    loadTgStatus()
  } else if (stage === 'password') {
    if (tgPollTimer) { window.clearInterval(tgPollTimer); tgPollTimer = null }
    tgStep.value = 'password'
    tgError.value = ''
  } else if (stage === 'error') {
    if (tgPollTimer) { window.clearInterval(tgPollTimer); tgPollTimer = null }
    tgError.value = s.error || 'Telegram 登录失败'
  }
}

async function startTgQr() {
  if (tgPollTimer) { window.clearInterval(tgPollTimer); tgPollTimer = null }
  tgError.value = ''
  tgHint.value = ''
  tgBusy.value = true
  try {
    const r = await api.panRpc('tgLoginQR')
    tgQrImage.value = r?.qrImage || ''
    tgQrExpires.value = Number(r?.expiresIn || 30)
    tgStep.value = 'qr'
    tgPollTimer = window.setInterval(async () => {
      try {
        const s = await api.panRpc('tgLoginState')
        applyTgLoginState(s)
      } catch (e) {
        tgError.value = (e as Error).message
      }
    }, 1500)
  } catch (e) {
    tgError.value = (e as Error).message
    showToast((e as Error).message)
  } finally {
    tgBusy.value = false
  }
}

async function cancelTgLogin() {
  if (tgPollTimer) { window.clearInterval(tgPollTimer); tgPollTimer = null }
  tgStep.value = 'idle'
  tgQrImage.value = ''
  tgError.value = ''
  await api.panRpc('tgCancelLogin').catch(() => {})
}

async function sendTgCode() {
  tgError.value = ''
  tgBusy.value = true
  try {
    const r = await api.panRpc('tgSendCode', { phone: tgPhone.value.trim() })
    tgCodeMeta.value = {
      via: r?.codeVia || 'app',
      len: Number(r?.codeLen || 5),
      nextVia: r?.nextVia || '',
      timeout: Number(r?.timeout || 0),
    }
    tgStep.value = 'code'
    showToast('验证码已发送到 Telegram')
  } catch (e) {
    tgError.value = (e as Error).message
    showToast((e as Error).message)
  } finally {
    tgBusy.value = false
  }
}

async function resendTgCode() {
  tgError.value = ''
  tgBusy.value = true
  try {
    const r = await api.panRpc('tgResendCode')
    tgCodeMeta.value = {
      via: r?.codeVia || 'sms',
      len: Number(r?.codeLen || 5),
      nextVia: r?.nextVia || '',
      timeout: Number(r?.timeout || 0),
    }
    showToast('已重新发送验证码')
  } catch (e) {
    tgError.value = (e as Error).message
    showToast((e as Error).message)
  } finally {
    tgBusy.value = false
  }
}

async function verifyTgCode() {
  tgError.value = ''
  tgBusy.value = true
  try {
    const r = await api.panRpc('tgSignIn', { code: tgCode.value.trim() })
    tgCode.value = ''
    applyTgLoginState(r)
  } catch (e) {
    tgError.value = (e as Error).message
    showToast((e as Error).message)
  } finally {
    tgBusy.value = false
  }
}

async function verifyTgPassword() {
  tgError.value = ''
  tgBusy.value = true
  try {
    const r = await api.panRpc('tgPassword', { password: tgPass.value })
    tgPass.value = ''
    applyTgLoginState(r)
  } catch (e) {
    tgError.value = (e as Error).message
    showToast((e as Error).message)
  } finally {
    tgBusy.value = false
  }
}

async function logoutTg() {
  try {
    await api.panRpc('tgLogout')
    tgStep.value = 'idle'
    tgQrImage.value = ''
    await loadTgStatus()
    showToast('已退出 Telegram')
  } catch (e) {
    showToast((e as Error).message)
  }
}

async function loadBiliStatus() {
  try {
    biliInfo.value = await api.get('/api/bilibili/status')
  } catch { /* ignore */ }
}

function applyBiliQrState(ev: any) {
  if (!biliQr.value || !ev) return
  if (ev.login_id && biliQr.value.login_id && ev.login_id !== biliQr.value.login_id) return
  biliQr.value.status = ev.status || biliQr.value.status
  biliQr.value.message = ev.message || ''
  if (ev.status === 'success') {
    if (biliTimer) { window.clearInterval(biliTimer); biliTimer = null }
    if (ev.account) biliInfo.value = ev.account
    else loadBiliStatus()
    showToast(ev.message || 'B站登录成功')
    window.setTimeout(() => {
      if (biliQr.value?.status === 'success') biliQr.value = null
    }, 1500)
  } else if (['expired', 'error', 'canceled'].includes(ev.status)) {
    if (biliTimer) { window.clearInterval(biliTimer); biliTimer = null }
  }
}

async function startBiliQr(mode: 'tv' | 'web' = 'tv') {
  if (biliTimer) { window.clearInterval(biliTimer); biliTimer = null }
  biliRendered.value = false
  if (biliQr.value) await cancelBiliQr()
  biliBusy.value = true
  try {
    const r = await api.post<any>(`/api/bilibili/qr/start?mode=${mode}`)
    biliQr.value = {
      login_id: r.login_id,
      mode,
      image: r.image || r.svg || '',
      status: r.status || 'waiting',
      message: r.message || '等待扫码…',
      tip: r.tip || '',
    }
    // 兜底轮询（主通道为 SSE bili_qr_update，服务端后台持续轮询 B站）
    biliTimer = window.setInterval(async () => {
      if (!biliQr.value?.login_id) return
      try {
        const p = await api.get<any>(`/api/bilibili/qr/poll?login_id=${encodeURIComponent(biliQr.value.login_id)}`)
        applyBiliQrState(p)
      } catch { /* ignore transient */ }
    }, 2500)
  } catch (e) {
    showToast((e as Error).message)
  } finally {
    biliBusy.value = false
  }
}

async function cancelBiliQr() {
  const lid = biliQr.value?.login_id
  if (biliTimer) { window.clearInterval(biliTimer); biliTimer = null }
  biliQr.value = null
  if (lid) {
    api.post(`/api/bilibili/qr/cancel?login_id=${encodeURIComponent(lid)}`).catch(() => {})
  }
}

async function logoutBili() {
  await api.post('/api/bilibili/logout')
  await loadBiliStatus()
  showToast('已退出 B站登录')
}

async function uploadCookie() {
  const f = cookieFile.value?.files?.[0]
  if (!f) { showToast('请选择 Netscape 格式的 cookies.txt'); return }
  try {
    const r = await api.uploadCookie(cookieName.value, f)
    const list = await api.get<{ names: string[] }>('/api/cookies')
    store.cookies = list.names
    showToast(`已加密保存 ${r.name}（${r.count} 条 Cookie）`)
  } catch (e) {
    showToast((e as Error).message)
  }
}

async function deleteCookie(name: string) {
  await api.del(`/api/cookies/${encodeURIComponent(name)}`)
  const list = await api.get<{ names: string[] }>('/api/cookies')
  store.cookies = list.names
  showToast(`已删除 ${name} Cookie`)
}

async function submitChangePw() {
  if (newPw.value !== newPw2.value) { showToast('两次新密码不一致'); return }
  try {
    await api.post('/api/auth/change-password', { old_password: oldPw.value, new_password: newPw.value })
    showToast('密码已修改，请重新登录')
    await doLogout()
  } catch (e) {
    showToast((e as Error).message)
  }
}

watch(() => store.biliQrEvent, (ev) => { if (ev) applyBiliQrState(ev) })
watch(() => store.panQrEvent, (ev) => { if (ev) applyPanQrState(ev) })

watch(
  () => store.settingsTab,
  (t) => {
    if (t === 'download') loadStorageBrowse(store.settings.download_dir)
    if (t === 'network') loadNetworkPolicy()
    if (t === 'backup') loadBackups()
    if (t === 'pan') loadPanAccounts()
    if (t === 'telegram') loadTgStatus()
    if (t === 'bilibili') loadBiliStatus()
  }
)

onMounted(() => {
  if (store.settingsTab === 'download') loadStorageBrowse(store.settings.download_dir)
  if (store.settingsTab === 'network') loadNetworkPolicy()
  if (store.settingsTab === 'backup') loadBackups()
  if (store.settingsTab === 'pan') loadPanAccounts()
  if (store.settingsTab === 'telegram') loadTgStatus()
  if (store.settingsTab === 'bilibili') loadBiliStatus()
})
onUnmounted(clearTimers)
</script>

<template>
  <div class="overlay-mask" @click.self="store.settingsOpen = false">
    <div class="settings-modal">
      <div class="settings-nav">
        <div style="padding: 4px 10px 10px; font-weight: 600; font-size: 15px">设置</div>
        <button class="nav-item" :class="{ active: store.settingsTab === 'accounts' || store.settingsTab in platforms }" @click="store.settingsTab = 'accounts'">账号与授权</button>
        <button class="nav-item" :class="{ active: store.settingsTab === 'general' }" @click="store.settingsTab = 'general'">外观与通用</button>
        <button class="nav-item" :class="{ active: store.settingsTab === 'download' }" @click="store.settingsTab = 'download'">下载与网络</button>
        <button class="nav-item" :class="{ active: store.settingsTab === 'network' }" @click="store.settingsTab = 'network'">分流与诊断</button>
        <button class="nav-item" @click="store.settingsOpen = false; store.tab = 'logs'">运行日志</button>
        <button class="nav-item" :class="{ active: store.settingsTab === 'integrations' }" @click="store.settingsTab = 'integrations'">开放联动</button>
        <button class="nav-item" :class="{ active: store.settingsTab === 'backup' }" @click="store.settingsTab = 'backup'">备份与恢复</button>
        <button class="nav-item" :class="{ active: store.settingsTab === 'security' }" @click="store.settingsTab = 'security'">账号安全</button>
      </div>

      <div class="settings-body">
        <div class="row spread" style="margin-bottom: 12px">
          <div style="font-size: 16px; font-weight: 600">
            {{
              {
                ...platforms, accounts: '账号与授权', general: '外观与通用',
                download: '下载与网络',
                network: '按平台代理、多网卡分流与诊断',
                integrations: '开放联动',
                backup: 'SQLite 在线备份与恢复',
                security: 'Web 账号安全',
              }[store.settingsTab]
            }}
          </div>
          <button class="btn icon-only" @click="store.settingsOpen = false">✕</button>
        </div>

        <button v-if="store.settingsTab in platforms" class="btn small" style="margin-bottom:16px" @click="store.settingsTab = 'accounts'">‹ 账号与授权</button>
        <IntegrationPanel v-if="store.settingsTab === 'integrations'" />
        <div v-else-if="store.settingsTab === 'accounts'">
          <p class="hint">选择平台，登录或检查已有授权。下载文件保存在 {{ store.settings.download_dir }}。</p>
          <button v-for="(label,key) in platforms" :key="key" class="nav-item account-link" @click="store.settingsTab = key">
            <b>{{ label }}</b><span class="hint">{{ key === 'pan' ? '百度、夸克、123、PikPak 等' : '登录与管理' }} ›</span>
          </button>
        </div>
        <WebAccount v-else-if="store.settingsTab === 'x' || store.settingsTab === 'youtube'" :key="store.settingsTab" :site="store.settingsTab"/>
        <!-- 外观与通用（改了即刻生效，对齐上游） -->
        <div v-else-if="store.settingsTab === 'general'">
          <div class="setting-row">
            <div>
              <div class="setting-title">主题外观</div>
              <div class="setting-desc">浅色暖白、深色暖灰，或跟随系统自动切换</div>
            </div>
            <select class="select" :value="store.theme" @change="updateSetting({ theme: ($event.target as HTMLSelectElement).value })">
              <option value="system">跟随系统</option>
              <option value="light">浅色</option>
              <option value="dark">深色</option>
            </select>
          </div>
          <div class="setting-row">
            <div>
              <div class="setting-title">深色纯黑模式（OLED）</div>
              <div class="setting-desc">深色模式下背景改为纯黑 #000000，卡片采用分层深灰</div>
            </div>
            <button class="toggle" :class="{ on: store.darkOled }" @click="updateSetting({ dark_oled: !store.darkOled })"></button>
          </div>
          <div class="setting-row">
            <div>
              <div class="setting-title">问候称呼</div>
              <div class="setting-desc">显示在首页问候语中</div>
            </div>
            <input
              class="input"
              style="width: 160px"
              :value="store.settings.nickname || ''"
              placeholder="留空用用户名"
              @change="updateSetting({ nickname: ($event.target as HTMLInputElement).value.trim() })"
            />
          </div>
          <div class="setting-row">
            <div>
              <div class="setting-title">引擎状态与版本</div>
              <div class="setting-desc">UMD-Web v{{ store.version }}（基于 link-downloader v{{ store.upstreamVersion }}） · 数据目录 {{ store.settingsMeta.data_dir }}</div>
            </div>
            <span class="tag" :class="store.panStatus.alive ? 'ok' : 'err'">
              pan-engine {{ store.panStatus.alive ? 'v' + store.panStatus.version : '未运行' }}
            </span>
          </div>
        </div>

        <!-- 下载与网络 -->
        <div v-else-if="store.settingsTab === 'download'">
          <TrafficPanel />
          <!-- 服务器下载目录管理（Docker 授权挂载） -->
          <div class="setting-row" style="flex-direction: column; align-items: stretch; gap: 10px; padding-bottom: 14px">
            <div class="row spread">
              <div>
                <div class="setting-title">服务器下载目录</div>
                <div class="setting-desc">
                  当前默认：<span class="mono" style="font-weight: 600">{{ store.settings.download_dir }}</span>
                  <span v-if="storageBrowse?.free_bytes"> · 可用 {{ fmtBytes(storageBrowse.free_bytes) }}</span>
                </div>
              </div>
              <button class="btn small" :disabled="storageBusy" @click="loadStorageBrowse(storageBrowse?.path || store.settings.download_dir)">刷新</button>
            </div>

            <!-- 已授权 Docker 挂载根目录快捷切换 -->
            <div v-if="storageBrowse?.roots?.length" class="row" style="flex-wrap: wrap; gap: 6px">
              <span class="hint">已授权挂载：</span>
              <button
                v-for="r in storageBrowse.roots"
                :key="r.path"
                class="btn small mono"
                :class="{ primary: storageBrowse.path === r.path }"
                @click="loadStorageBrowse(r.path)"
              >
                {{ r.path }} ({{ fmtBytes(r.free_bytes) }})
              </button>
            </div>

            <!-- 目录浏览器 -->
            <div v-if="storageBrowse" style="border: 1px solid var(--border); border-radius: 10px; padding: 10px; background: var(--bg-soft)">
              <div class="row spread" style="margin-bottom: 8px; gap: 8px">
                <div class="mono" style="font-size: 12.5px; word-break: break-all; flex: 1">
                  📂 {{ storageBrowse.path }}
                  <span class="hint">（{{ storageBrowse.dirs?.length || 0 }} 个子目录，{{ storageBrowse.file_count || 0 }} 个文件）</span>
                </div>
                <button v-if="storageBrowse.parent" class="btn small" :disabled="storageBusy" @click="loadStorageBrowse(storageBrowse.parent)">
                  ↑ 上级
                </button>
              </div>

              <div v-if="storageBrowse.dirs?.length" style="max-height: 150px; overflow-y: auto; display: flex; flex-direction: column; gap: 4px; margin-bottom: 8px">
                <button
                  v-for="d in storageBrowse.dirs"
                  :key="d.path"
                  class="btn small"
                  style="justify-content: flex-start; text-align: left"
                  @click="loadStorageBrowse(d.path)"
                >
                  📁 {{ d.name }}
                </button>
              </div>
              <div v-else class="hint" style="margin-bottom: 8px">当前目录下暂无子文件夹</div>

              <!-- 新建子文件夹 -->
              <div class="row" style="gap: 6px; margin-bottom: 8px">
                <input
                  v-model="newFolderName"
                  class="input"
                  style="flex: 1; font-size: 12.5px"
                  placeholder="在当前目录下新建子文件夹（如 movies、bilibili）"
                  @keyup.enter="createSubfolder"
                />
                <button class="btn small" :disabled="storageBusy" @click="createSubfolder">新建子文件夹</button>
              </div>

              <!-- 权限测试 & 设为默认目录 -->
              <div class="row" style="gap: 8px; flex-wrap: wrap">
                <button class="btn small" :disabled="storageBusy" @click="testCurrentDirWritable">测试写入权限</button>
                <button
                  class="btn primary small"
                  :disabled="storageBusy || storageBrowse.path === store.settings.download_dir"
                  @click="setCurrentAsDefaultDir"
                >
                  {{ storageBrowse.path === store.settings.download_dir ? '已是默认目录' : '设为默认下载目录' }}
                </button>
                <span v-if="writeTestResult" class="tag" :class="writeTestResult.writable ? 'ok' : 'err'">
                  {{ writeTestResult.writable ? (writeTestResult.message || '可正常读写') : writeTestResult.error }}
                </span>
              </div>
              <div class="hint" style="margin-top: 6px">
                视频核心、网盘引擎与 Telegram 统一使用该目录配置；修改默认目录不影响历史文件和正在执行的任务。
              </div>
            </div>
          </div>

          <div class="setting-row">
            <div>
              <div class="setting-title">自动按平台/作者分文件夹</div>
              <div class="setting-desc">支持按平台、作者或频道自动创建子目录</div>
            </div>
            <select
              class="select"
              :value="store.settings.subfolder"
              @change="updateSetting({ subfolder: ($event.target as HTMLSelectElement).value })"
            >
              <option v-for="(label, key) in store.settingsMeta.subfolder_modes || {}" :key="key" :value="key">{{ label }}</option>
            </select>
          </div>
          <div class="setting-row">
            <div>
              <div class="setting-title">同时下载数</div>
              <div class="setting-desc">视频、网盘、BT 和 Telegram Hub 共享名额（1–10）</div>
            </div>
            <input
              type="number"
              min="1"
              max="10"
              class="input"
              style="width: 80px"
              :value="store.settings.max_concurrent"
              @change="updateSetting({ max_concurrent: Number(($event.target as HTMLInputElement).value) })"
            />
          </div>
          <div class="setting-row">
            <div>
              <div class="setting-title">多连接分段数</div>
              <div class="setting-desc">单任务连接上限（fastdl 和 Go HTTP，1–32）</div>
            </div>
            <input
              type="number"
              min="1"
              max="32"
              class="input"
              style="width: 80px"
              :value="store.settings.connections"
              @change="updateSetting({ connections: Number(($event.target as HTMLInputElement).value) })"
            />
          </div>
          <div class="setting-row">
            <div>
              <div class="setting-title">代理地址</div>
              <div class="setting-desc">YouTube、X、Telegram、Mega、PikPak 等国外站点需要代理（如 http://127.0.0.1:7897）</div>
            </div>
            <input
              class="input"
              style="width: 220px"
              placeholder="留空直连"
              :value="store.settings.proxy || ''"
              @change="updateSetting({ proxy: ($event.target as HTMLInputElement).value.trim() })"
            />
          </div>
          <div class="setting-row">
            <div>
              <div class="setting-title">默认清晰度</div>
              <div class="setting-desc">优先选择不超过设定值的最高画质，没有时选最低可用画质</div>
            </div>
            <select class="select" :value="store.settings.default_quality || 0" @change="updateSetting({default_quality:Number(($event.target as HTMLSelectElement).value)})">
              <option :value="0">自动</option>
              <option v-for="h in [360,480,720,1080,1440,2160,4320]" :key="h" :value="h">{{ h }}p</option>
            </select>
          </div>
          <div class="setting-row">
            <div>
              <div class="setting-title">编码偏好</div>
              <div class="setting-desc">优先 H.264 兼容性或 AV1/H.265 更小体积</div>
            </div>
            <select
              class="select"
              :value="store.settings.codec_preference"
              @change="updateSetting({ codec_preference: ($event.target as HTMLSelectElement).value })"
            >
              <option v-for="(label, key) in store.settingsMeta.codec_preferences || {}" :key="key" :value="key">{{ label }}</option>
            </select>
          </div>
          <div class="setting-row">
            <div>
              <div class="setting-title">下载字幕</div>
              <div class="setting-desc">自动保存 B站 CC / YouTube 字幕</div>
            </div>
            <button class="toggle" :class="{ on: store.settings.save_subs }" @click="updateSetting({ save_subs: !store.settings.save_subs })"></button>
          </div>
          <div class="setting-row">
            <div>
              <div class="setting-title">B站弹幕与封面</div>
              <div class="setting-desc">下载 B站视频时保存弹幕</div>
            </div>
            <button
              class="toggle"
              :class="{ on: store.settings.save_danmaku }"
              @click="updateSetting({ save_danmaku: !store.settings.save_danmaku })"
            ></button>
          </div>
        </div>

        <!-- 按平台代理、Linux 多网卡源 IP 绑定与并发网络诊断（Phase 2） -->
        <div v-else-if="store.settingsTab === 'network'">
          <p class="hint" style="margin-top: 0">
            所有代理凭据经 AES-256-GCM 加密存盘，保存时自动保留已有脱敏账密（绝不覆写）。
            <span v-if="netInterfaces.length">
              当前可绑定出口 IP：
              <span v-for="iface in netInterfaces" :key="iface.ip" class="tag mono" style="margin-right: 4px">
                {{ iface.iface }}: {{ iface.ip }}
              </span>
            </span>
          </p>

          <div v-for="p in netPlatforms" :key="p" class="setting-row" style="flex-direction: column; align-items: stretch; gap: 6px; padding: 10px 0">
            <div class="row spread">
              <span style="font-weight: 600; font-size: 13.5px">{{ p }}</span>
              <span v-if="netPolicy[p]?.has_auth" class="tag ok">已加密保存账密</span>
            </div>
            <div class="row" v-if="netPolicy[p]">
              <input
                v-model="netPolicy[p].proxy"
                class="input"
                style="flex: 2; min-width: 160px"
                placeholder="代理（留空跟随全局/直连，如 socks5h://...）"
              />
              <input
                v-model="netPolicy[p].source_ip"
                class="input"
                style="flex: 1; min-width: 120px"
                placeholder="源 IP（可选）"
                list="umd-local-ips"
              />
            </div>
          </div>
          <datalist id="umd-local-ips">
            <option v-for="iface in netInterfaces" :key="iface.ip" :value="iface.ip">{{ iface.iface }}</option>
          </datalist>

          <div class="row" style="margin-top: 12px">
            <button class="btn primary" :disabled="netSaving" @click="saveNetworkPolicy">
              {{ netSaving ? '保存中…' : '保存出站策略' }}
            </button>
            <button class="btn" :disabled="diagBusy" @click="runDiagnose">
              {{ diagBusy ? '并发探测中…' : '并发连通性诊断（7 站点）' }}
            </button>
          </div>

          <div v-if="diagResults.length" style="margin-top: 14px">
            <div v-for="r in diagResults" :key="r.name" class="setting-row" style="padding: 8px 0">
              <div style="flex: 1; min-width: 0">
                <div class="row">
                  <span style="font-weight: 500">{{ r.name }}</span>
                  <span class="tag" :class="r.ok ? 'ok' : 'err'">{{ r.ok ? `可达 (${r.status})` : '不可达' }}</span>
                  <span class="hint">{{ r.ms }}ms</span>
                </div>
                <div class="hint mono" style="margin-top: 2px; word-break: break-all">策略：{{ r.policy }}</div>
                <div v-if="r.error" style="color: var(--err); font-size: 12px; margin-top: 2px; word-break: break-all">{{ r.error }}</div>
              </div>
            </div>
          </div>
        </div>

        <!-- SQLite 在线备份与恢复（Phase 2） -->
        <div v-else-if="store.settingsTab === 'backup'">
          <p class="hint" style="margin-top: 0">
            使用 SQLite 在线备份 API 对 <span class="mono">history.db</span> 与 <span class="mono">web_auth.db</span> 执行一致性热备，并打包配置、加密主密钥与凭据。
          </p>
          <div class="row" style="margin-bottom: 14px">
            <button class="btn primary" :disabled="backupBusy" @click="createBackup(false)">
              {{ backupBusy ? '备份中…' : '立即备份（配置 + 数据库）' }}
            </button>
            <button class="btn" :disabled="backupBusy" @click="createBackup(true)">
              含媒体完整备份
            </button>
          </div>

          <div v-if="!backups.length" class="hint" style="padding: 16px 0">暂无备份快照</div>
          <div v-for="b in backups" :key="b.filename" class="setting-row">
            <div style="flex: 1; min-width: 0">
              <div class="mono" style="font-weight: 500; word-break: break-all">{{ b.filename }}</div>
              <div class="hint">{{ fmtBytes(b.size) }} · {{ fmtTime(b.created_at) }}</div>
            </div>
            <div class="row">
              <a class="btn small" :href="`/api/backups/${encodeURIComponent(b.filename)}`">下载</a>
              <button class="btn small danger" @click="deleteBackup(b.filename)">删除</button>
            </div>
          </div>
          <p class="hint" style="margin-top: 12px">
            宿主机恢复命令：<span class="mono">./scripts/restore.sh &lt;数据目录&gt;/backups/&lt;文件名&gt;</span>
          </p>
        </div>

        <!-- 网盘账号（Go pan-engine 原生协议 + 能力矩阵 + AES-256-GCM 加密存储） -->
        <div v-else-if="store.settingsTab === 'pan'">
          <div class="row spread" style="margin-bottom: 10px">
            <p class="hint" style="margin: 0">
              使用对应网盘 App 扫码登录。选择「检查」刷新授权状态。
            </p>
            <button class="btn small" :disabled="panLoading || !store.panStatus.alive" @click="loadPanAccounts">刷新列表</button>
          </div>
          <div v-if="!store.panStatus.alive" class="hint" style="color: var(--err); padding: 12px 0">
            网盘引擎未运行：{{ store.panStatus.error || '请检查容器状态' }}
          </div>
          <form v-if="cookieFor" class="row" @submit.prevent="sendCookie(cookieFor)">
            <input class="input" type="password" autocomplete="off" v-model="cookieText" :placeholder="cookieFor+' 官网 Cookie'" />
            <button class="btn primary">验证并加密保存</button>
            <button type="button" class="btn" @click="closeXL">取消</button>
          </form>
          <div v-if="xl">
            <button class="btn" @click="closeXL">关闭迅雷登录</button>
            <p>点击下方官网中的登录入口，用迅雷 App 扫码。页面每隔几秒刷新，三分钟后失效。</p>
            <img v-if="xl.image" :src="xl.image" style="width:100%;cursor:pointer" alt="迅雷官网登录" @click="stepXL($event)" />
            <span v-else>正在加载官网…</span>
          </div>
          <div v-for="acc in panAccounts" :key="acc.provider" class="setting-row" style="align-items: flex-start; gap: 12px">
            <div style="flex: 1; min-width: 0">
              <div class="row" style="gap: 6px; margin-bottom: 2px">
                <span class="setting-title">{{ acc.providerName || acc.provider }}</span>
                <span v-if="!acc.canLogin" class="tag">无需登录</span>
                <span v-else-if="acc.loggedIn && !acc.expired" class="tag ok">已登录</span>
                <span v-else-if="acc.loggedIn && acc.expired" class="tag err">已过期</span>
                <span v-else class="tag">未登录</span>
                <span v-if="acc.isVip && acc.vip" class="tag accent">{{ acc.vip }}</span>
              </div>
              <div v-if="acc.loggedIn" class="setting-desc">
                账号：{{ acc.nickname || acc.uid || '已授权' }}
                <span v-if="acc.expired" style="color: var(--err)"> · 登录已失效，请重新扫码</span>
              </div>
              <div v-if="acc.note" class="hint" style="margin-top: 2px">{{ acc.note }}</div>
            </div>
            <div class="row" style="flex-shrink: 0">
              <button v-if="['uc','xunlei'].includes(acc.provider)" class="btn small" @click="closeXL(); cookieFor=acc.provider">Cookie 登录</button>
              <template v-if="acc.provider==='xunlei'">
                <button class="btn primary small" @click="stepXL()">官网扫码</button>
                <button v-if="acc.loggedIn" class="btn small danger" @click="logoutPan(acc.provider)">退出</button>
              </template>
              <template v-else-if="!acc.canLogin">
                <span class="hint">直连可用</span>
              </template>
              <template v-else-if="acc.loggedIn">
                <button class="btn small" @click="refreshPanAccount(acc.provider)">检查</button>
                <button class="btn primary small" @click="startPanQR(acc.provider, acc.providerName || acc.provider)">重新扫码</button>
                <button class="btn small danger" @click="logoutPan(acc.provider)">退出并移除授权</button>
              </template>
              <template v-else>
                <button class="btn primary small" :disabled="!store.panStatus.alive" @click="startPanQR(acc.provider, acc.providerName || acc.provider)">
                  扫码登录
                </button>
              </template>
            </div>
          </div>
        </div>

        <!-- Telegram（Go gotd/td 原版 MTProto 用户账号登录，非 Bot） -->
        <div v-else-if="store.settingsTab === 'telegram'">
          <TelegramView account />
          <details><summary>高级选项 · 管理旧版下载会话</summary>
          <div class="setting-row">
            <div>
              <div class="setting-title">Telegram 个人账号</div>
              <div class="setting-desc">
                <template v-if="tgStatus?.loggedIn && tgStatus?.user">
                  已登录：{{ tgStatus.user.name }}
                  <span v-if="tgStatus.user.username"> (@{{ tgStatus.user.username }})</span>
                  <span v-if="tgStatus.user.phone"> · {{ tgStatus.user.phone }}</span>
                  <span v-if="tgStatus.user.premium" class="tag accent" style="margin-left: 4px">Premium</span>
                </template>
                <template v-else-if="tgStatus?.error">
                  {{ tgStatus.error }}
                </template>
                <template v-else>
                  未登录（使用个人账号 MTProto 授权，支持公开/私有频道与群组）
                </template>
              </div>
            </div>
            <div class="row">
              <button v-if="tgStatus?.loggedIn" class="btn small danger" @click="logoutTg">退出登录</button>
              <template v-else>
                <button class="btn primary small" :disabled="!store.panStatus.alive || tgBusy || !tgStatus?.hasApi" @click="startTgQr">
                  QR 扫码登录
                </button>
                <button class="btn small" :disabled="!store.panStatus.alive || tgBusy || !tgStatus?.hasApi" @click="tgStep = 'phone'; tgError = ''">
                  手机号登录
                </button>
              </template>
            </div>
          </div>

          <!-- 无内置凭据时的诚实提示（源码编译不捆绑上游私有 api.txt） -->
          <div
            v-if="tgStatus && !tgStatus.loggedIn && !tgStatus.hasApi"
            style="margin: 10px 0; padding: 10px 12px; border-radius: 10px; border: 1px solid var(--border); background: var(--bg-soft); font-size: 13px"
          >
            <div style="font-weight: 600; margin-bottom: 4px">当前源码构建版本尚未配置 MTProto 客户端凭据</div>
            <div class="hint">
              上游 Git 源码仓库不含作者私有 <code>builtin/api.txt</code>（仅随官方安装包分发且作者要求不公开）。
              管理员可通过部署环境变量 <code>UMD_TG_API_ID</code> / <code>UMD_TG_API_HASH</code> 或下方「高级配置」一次性注入后，所有用户即可直接扫码或手机号登录，无需普通用户创建应用。
            </div>
          </div>

          <div v-if="tgError" style="margin: 8px 0; color: var(--err); font-size: 13px">{{ tgError }}</div>

          <!-- Telegram QR 扫码区 -->
          <div v-if="tgStep === 'qr'" style="text-align: center; padding: 14px; border: 1px solid var(--border); border-radius: 12px; margin-top: 10px">
            <img v-if="tgQrImage" :src="tgQrImage" style="width: 200px; height: 200px; background: #fff; padding: 10px; border-radius: 12px" />
            <div class="hint" style="margin-top: 8px">
              打开手机 Telegram → 设置 → 设备 → 关联桌面设备 扫描
              <span v-if="tgQrExpires > 0">（约 {{ tgQrExpires }} 秒后自动刷新）</span>
            </div>
            <div class="row" style="justify-content: center; margin-top: 10px; gap: 8px">
              <a v-if="tgQrImage" :href="tgQrImage" download="telegram-login-qr.png" class="btn small">保存二维码 (PNG)</a>
              <button class="btn small" @click="cancelTgLogin">取消</button>
            </div>
          </div>

          <!-- 手机号输入 -->
          <div v-if="tgStep === 'phone'" class="row" style="margin-top: 12px; gap: 8px">
            <input v-model="tgPhone" class="input" placeholder="国际区号 + 手机号（如 +8613800138000）" style="flex: 1" @keyup.enter="sendTgCode" />
            <button class="btn primary" :disabled="tgBusy" @click="sendTgCode">发送验证码</button>
            <button class="btn" @click="cancelTgLogin">取消</button>
          </div>

          <!-- 验证码输入 -->
          <div v-if="tgStep === 'code'" style="margin-top: 12px">
            <div class="hint" style="margin-bottom: 6px">
              验证码已通过 {{ tgCodeMeta.via === 'sms' ? '短信' : 'Telegram App 站内消息' }} 发送
              <span v-if="tgCodeMeta.len">（{{ tgCodeMeta.len }} 位数字）</span>
            </div>
            <div class="row" style="gap: 8px">
              <input v-model="tgCode" class="input" placeholder="输入 Telegram 验证码" style="flex: 1" @keyup.enter="verifyTgCode" />
              <button class="btn primary" :disabled="tgBusy" @click="verifyTgCode">确认登录</button>
              <button v-if="tgCodeMeta.nextVia" class="btn small" :disabled="tgBusy" @click="resendTgCode">重新发送</button>
              <button class="btn small" @click="cancelTgLogin">取消</button>
            </div>
          </div>

          <!-- 两步验证密码 -->
          <div v-if="tgStep === 'password'" style="margin-top: 12px">
            <div class="hint" style="margin-bottom: 6px">
              账号已开启两步验证，请输入云密码
              <span v-if="tgHint">（提示：{{ tgHint }}）</span>
            </div>
            <div class="row" style="gap: 8px">
              <input v-model="tgPass" type="password" class="input" placeholder="输入两步验证云密码" style="flex: 1" @keyup.enter="verifyTgPassword" />
              <button class="btn primary" :disabled="tgBusy" @click="verifyTgPassword">验证密码</button>
              <button class="btn small" @click="cancelTgLogin">取消</button>
            </div>
          </div>

          <!-- 底层 API 凭据高级配置（默认折叠，普通用户无需接触） -->
          <details style="margin-top: 16px; border: 1px solid var(--border); border-radius: 10px; padding: 10px 12px">
            <summary style="cursor: pointer; font-size: 13px; color: var(--text-muted)">
              高级配置（管理员底层 MTProto API 凭据，普通用户无需操作）
              <span v-if="tgStatus?.hasApi" class="tag ok" style="margin-left: 6px">
                {{ tgStatus.builtinApi && !tgStatus.customApi ? '已内置' : '已配置' }}
              </span>
            </summary>
            <div class="hint" style="margin: 8px 0">
              仅供部署管理员在无内置凭据时配置（加密存储于 pan-engine，亦支持环境变量 UMD_TG_API_ID / UMD_TG_API_HASH）。
            </div>
            <div class="row" style="gap: 8px">
              <input v-model="tgApiId" class="input" placeholder="api_id" style="width: 130px" />
              <input v-model="tgApiHash" type="password" class="input" placeholder="api_hash（不回显）" style="flex: 1" />
              <button class="btn small" :disabled="tgBusy" @click="saveTgApi">加密保存</button>
            </div>
          </details></details>
        </div>

        <!-- B站与网站 Cookie（电视端长效扫码 + 网页扫码双模式，服务端会话 + SSE） -->
        <div v-else-if="store.settingsTab === 'bilibili'">
          <div class="setting-row" style="align-items: flex-start; gap: 12px">
            <div style="flex: 1; min-width: 0">
              <div class="row" style="gap: 6px; margin-bottom: 2px">
                <span class="setting-title">哔哩哔哩账号</span>
                <span v-if="biliInfo?.logged_in" class="tag ok">已登录</span>
                <span v-else-if="biliInfo?.expired" class="tag err">已过期</span>
                <span v-else class="tag">{{ !biliInfo ? '核验中' : biliInfo.error ? '授权待核验' : '未登录' }}</span>
                <span v-if="biliInfo?.vip" class="tag accent">{{ biliInfo.vip_label || '大会员' }}</span>
              </div>
              <div class="setting-desc">
                <template v-if="biliInfo?.logged_in">
                  {{ biliInfo.name || '有效账号' }}
                  <span v-if="biliInfo.mid" class="mono"> (UID: {{ biliInfo.mid }})</span>
                  · {{ biliInfo.login_type === 'tv' ? '电视端长效登录' : '网页端登录' }}
                  <span v-if="biliInfo.has_refresh_token"> · 已存续期令牌</span>
                </template>
                <template v-else-if="biliInfo?.error">{{biliInfo.error}}</template>
                <template v-else-if="biliInfo?.expired">
                  {{ biliInfo.message || '登录已过期，请重新扫码' }}
                </template>
                <template v-else>
                  登录后可解锁 4K / 杜比 / 大会员画质与番剧，Cookie 经 AES-256-GCM 加密存盘
                </template>
              </div>
            </div>
            <div class="row" style="flex-wrap: wrap; gap: 6px; max-width: 100%">
              <button class="btn small" @click="loadBiliStatus">检查授权</button>
              <button v-if="biliInfo?.logged_in || biliInfo?.saved || biliInfo?.expired" class="btn small danger" @click="logoutBili">退出并移除授权</button>
              <div class="row">
                <button class="btn primary small" :disabled="biliBusy" @click="startBiliQr('tv')">电视端长效扫码（推荐）</button>
                <button class="btn small" :disabled="biliBusy" @click="startBiliQr('web')">网页扫码（备用）</button>
              </div>
            </div>
          </div>

          <div
            v-if="biliQr"
            style="text-align: center; padding: 16px; border: 1px solid var(--border); border-radius: 12px; margin: 10px 0; background: var(--bg-soft)"
          >
            <div class="row spread" style="margin-bottom: 8px">
              <span class="tag info">{{ biliQr.mode === 'tv' ? '电视端长效登录' : '网页端扫码登录' }}</span>
              <span
                class="tag"
                :class="{
                  ok: biliQr.status === 'success',
                  err: biliQr.status === 'error' || biliQr.status === 'expired',
                  accent: biliQr.status === 'scanned',
                }"
              >
                {{ biliQr.status === 'waiting' && !biliRendered ? '正在准备二维码' : BILI_STATE_LABEL[biliQr.status] || biliQr.status }}
              </span>
            </div>
            <img
              v-if="biliQr.image && ['waiting','scanned'].includes(biliQr.status)"
              @load="biliRendered=true" @error="biliQr.status='error'; biliQr.message='图片加载失败，请刷新二维码'"
              :src="biliQr.image"
              style="width: 196px; height: 196px; background: #fff; padding: 10px; border-radius: 12px"
            />
            <div style="font-weight: 500; margin-top: 8px">{{ biliQr.status === 'waiting' && !biliRendered ? '等待图片加载' : biliQr.message }}</div>
            <div v-if="biliRendered && biliQr.tip" class="hint" style="margin-top: 4px">{{ biliQr.tip }}</div>
            <div class="row" style="justify-content: center; margin-top: 10px; gap: 8px; flex-wrap: wrap">
              <a v-if="biliQr.image" :href="biliQr.image" :download="`bilibili-${biliQr.mode}-qr.png`" class="btn small">
                保存二维码到相册 (PNG)
              </a>
              <button class="btn small" :disabled="biliBusy" @click="startBiliQr(biliQr.mode)">刷新二维码</button>
              <button class="btn small" @click="cancelBiliQr">取消</button>
            </div>
          </div>

        </div>
        <div v-else-if="store.settingsTab === 'other'">
          <p class="hint">在浏览器登录本人账号，用可信的本地导出工具仅导出当前网站的 cookies.txt。选择对应网站和文件，上传后删除本地副本。已保存的文件未经在线验证。</p>
          <div class="setting-row" style="flex-direction: column; align-items: stretch; gap: 10px; margin-top: 8px">
            <div>
              <div class="setting-title">网站 Cookie（Netscape cookies.txt）</div>
              <div class="setting-desc">文件将加密保存在此服务器</div>
            </div>
            <div class="row">
              <select v-model="cookieName" class="select">
                <option value="douyin">抖音</option>
                <option value="xiaohongshu">小红书</option>
                <option value="instagram">Instagram</option>
                <option value="tiktok">TikTok</option>
                <option value="weibo">微博</option>
                <option value="other">其他站点</option>
              </select>
              <input ref="cookieFile" type="file" accept=".txt" style="max-width: 200px" />
              <button class="btn primary small" @click="uploadCookie">加密上传</button>
            </div>
            <div v-if="store.cookies.length" class="row">
              <span v-for="c in store.cookies.filter(name=>!['x','youtube'].includes(name))" :key="c" class="tag ok">
                {{ c }}
                <button class="btn icon-only" style="width: 16px; height: 16px; margin-left: 4px" @click="deleteCookie(c)">✕</button>
              </span>
            </div>
          </div>
        </div>

        <!-- 账号安全 -->
        <div v-else-if="store.settingsTab === 'security'">
          <div style="max-width: 360px">
            <div class="setting-title" style="margin-bottom: 12px">修改管理员密码</div>
            <div style="margin-bottom: 10px">
              <input v-model="oldPw" type="password" class="input" style="width: 100%" placeholder="当前密码" />
            </div>
            <div style="margin-bottom: 10px">
              <input v-model="newPw" type="password" class="input" style="width: 100%" placeholder="新密码（至少 8 位）" />
            </div>
            <div style="margin-bottom: 14px">
              <input v-model="newPw2" type="password" class="input" style="width: 100%" placeholder="确认新密码" />
            </div>
            <button class="btn primary" @click="submitChangePw">更新密码</button>
          </div>
        </div>
      </div>
    </div>

    <!-- 统一网盘扫码弹窗（真实 PNG 二维码 + 手机保存到相册 + 刷新 + 真实平台错误） -->
    <div v-if="qrModal" class="overlay-mask" style="z-index: 90" @click.self="cancelPanQR">
      <div class="modal-card" style="max-width: 360px; text-align: center">
        <div class="row spread" style="margin-bottom: 10px">
          <b>{{ qrModal.title }}</b>
          <button class="btn icon-only" @click="cancelPanQR">✕</button>
        </div>
        <div style="margin-bottom: 10px">
          <span
            class="tag"
            :class="{
              ok: qrModal.state === 'confirmed',
              err: ['expired', 'rejected', 'error'].includes(qrModal.state),
              accent: qrModal.state === 'scanned',
            }"
          >
            {{ qrModal.state === 'waiting' && !panRendered ? '等待授权' : PAN_STATE_LABEL[qrModal.state] || qrModal.state }}
          </span>
        </div>
        <div v-if="qrModal.busy" class="hint" style="padding: 40px 0">正在向平台获取二维码…</div>
        <img
          v-else-if="qrModal.image && ['waiting','scanned'].includes(qrModal.state)"
          @load="panRendered=true" @error="qrModal.error='图片加载失败，请刷新二维码'"
          :src="qrModal.image"
          style="width: 220px; height: 220px; background: #fff; padding: 12px; border-radius: 14px"
        />
        <div v-if="qrModal.error" style="color: var(--err); font-size: 13px; margin: 10px 0; word-break: break-word">
          {{ qrModal.error }}
        </div>
        <p v-else class="hint" style="margin: 10px 0">{{ qrModal.state==='waiting' && !panRendered ? (qrModal.link ? '打开授权页完成登录' : '正在准备二维码') : qrModal.message || qrModal.hint }}</p>
        <div v-if="qrModal.link" style="margin: 8px 0">
          <a :href="qrModal.link" target="_blank" rel="noopener noreferrer" class="btn primary small">在浏览器中打开授权页</a>
          <a
            v-if="qrModal.link2"
            :href="qrModal.link2"
            target="_blank"
            rel="noopener noreferrer"
            class="btn small"
            style="margin-left: 6px"
          >
            备用授权链接
          </a>
        </div>
        <div class="row" style="justify-content: center; gap: 8px; flex-wrap: wrap; margin-top: 10px">
          <a v-if="qrModal.image" :href="qrModal.image" :download="`${qrModal.provider}-qr.png`" class="btn small">
            保存二维码到相册 (PNG)
          </a>
          <button class="btn small" :disabled="qrModal.busy" @click="startPanQR(qrModal.provider, qrModal.title.replace(' 扫码登录', ''))">
            刷新二维码
          </button>
          <button class="btn small" @click="cancelPanQR">取消</button>
        </div>
      </div>
    </div>
  </div>
</template>
