<script setup lang="ts">
import PrivateAttachments from "./PrivateAttachments.vue"
import { computed, onMounted, ref, watch } from 'vue'
import { api, fmtBytes, fmtTime } from '../api'
import { showToast, store } from '../store'

const props = defineProps<{account?: boolean}>()
const ready = ref(false)
const checking = ref(false)
const network = ref('尚未检测')
const rendered = ref(false)
const validApi = computed(() => (!customApiId.value && !customApiHash.value) ||
  (/^[1-9]\d*$/.test(customApiId.value) && /^[a-f0-9]{32}$/i.test(customApiHash.value)))
async function checkNetwork() {
  ready.value = false
  checking.value = true
  network.value = '正在连接 Telegram…'
  try {
    const result = await api.post<any>('/api/tg/hub/preflight')
    ready.value = result.ready
    network.value = result.message
  } catch(e) { network.value = (e as Error).message }
  finally { checking.value = false }
}
const hubTab = ref<'session' | 'mtproto' | 'desktop' | 'public' | 'private'> (props.account ? 'session' : store.tgBrowse ? 'mtproto' : 'public')

// 公共状态
const hubStatus = ref<any>(null)
const statusBusy = ref(false)
const riskChecked = ref(false)
const riskSaving = ref(false)

// Route A: tdata 导入
const tdataFile = ref<HTMLInputElement | null>(null)
const tdataPasscode = ref('')
const tdataBusy = ref(false)
const tdataPreview = ref<any>(null)
const tdataSelectedIdx = ref(0)
const tdataMode = ref<'create_new' | 'use_current'>('create_new')
const tdata2fa = ref('')
const backupRestoreFile = ref<HTMLInputElement | null>(null)

// Route B: 原生 MTProto 登录 + 聊天/消息浏览
const loginStage = ref<string>('idle')
const loginQrImg = ref('')
const loginMsg = ref('')
const loginErr = ref('')
const loginPhone = ref('')
const loginCode = ref('')
const login2fa = ref('')
const loginBusy = ref(false)
const customApiId = ref('')
const customApiHash = ref('')

const privateOnly = ref(false)
let dialogRevision = 0
const dialogs = ref<any[]>([])
const dialogsBusy = ref(false)
const activeDialog = ref<any>(null)
const messages = ref<any[]>([])
const msgBusy = ref(false)
const msgNextOffset = ref(0)
const msgMediaOnly = ref(true)
const msgMediaType = ref('all')
const selectedMsgIds = ref<Set<number>>(new Set())
const hubOutDir = ref('')

// Route C: 官方 Telegram Desktop 接力
const desktopStatus = ref<any>(null)
const desktopBusy = ref(false)
const desktopShowIframe = ref(false)

// Route D: 公开频道免登录解析
const publicUrl = ref('')
const publicBusy = ref(false)
const publicData = ref<any>(null)
const publicSelected = ref<Set<string>>(new Set())
const publicOutDir = ref('')

const isLoggedIn = computed(() => Boolean(hubStatus.value?.logged_in))

async function loadStatus(verify = false) {
  statusBusy.value = true
  try {
    const r = await api.get<any>(`/api/tg/hub/status?verify=${verify ? 1 : 0}`)
    hubStatus.value = r
    riskChecked.value = !!r?.risk_accepted
    if (props.account && ['qr','password','code','expired','error'].includes(r?.login_state?.stage)) {
      applyLoginEvent(r.login_state)
    }
  } catch (e) {
    showToast((e as Error).message)
  } finally {
    statusBusy.value = false
  }
}

async function acceptRisk() {
  riskSaving.value = true
  try {
    await api.post('/api/tg/hub/risk-accept')
    if (hubStatus.value) hubStatus.value.risk_accepted = true
    riskChecked.value = true
    showToast('已确认风险说明，可开始导入 Session')
  } catch (e) {
    showToast((e as Error).message)
  } finally {
    riskSaving.value = false
  }
}

// ---- Route A: tdata 导入 ----
const importStage = ref('')
let activeJob = ''
let uploading: XMLHttpRequest | undefined
let polling = 0
function trackImport(key: string, initial: string) {
  activeJob = key
  importStage.value = initial
  polling = window.setInterval(async () => {
    const r = await api.get<any>('/api/tg/hub/tdata/progress/' + key).catch(() => null)
    if (activeJob === key && r?.stage) importStage.value = r.stage
  }, 300)
}
function stopTracking() {
  clearInterval(polling)
  activeJob = ''
  uploading = undefined
  importStage.value = ''
}
async function inspectTdata() {
  const f = tdataFile.value?.files?.[0]
  if (!f) { showToast('请选择包含 tdata 的 ZIP 压缩包'); return }
  if (f.size > 150 * 1024 ** 2) { showToast('ZIP 上限 150 MiB'); return }
  if (tdataPreview.value) await cancelTdata()
  tdataBusy.value = true
  const key = Array.from(crypto.getRandomValues(new Uint8Array(16)), n => n.toString(16).padStart(2, '0')).join('')
  trackImport(key, '上传 0%')
  try {
    const fd = new FormData()
    fd.append('file', f)
    fd.append('passcode', tdataPasscode.value)
    const r = await new Promise<any>((resolve, reject) => {
      const x = uploading = new XMLHttpRequest()
      x.open('POST', '/api/tg/hub/tdata/inspect?job=' + key)
      x.setRequestHeader('X-UMD-API', '1')
      x.responseType = 'json'
      x.upload.onprogress = e => {
        if (e.lengthComputable) importStage.value = '上传 ' + Math.floor(e.loaded * 100 / e.total) + '%'
      }
      x.onload = () => x.status === 200 ? resolve(x.response) : reject(new Error(x.response?.detail || '上传失败 ' + x.status))
      x.onerror = () => reject(new Error('上传连接中断'))
      x.onabort = () => reject(new Error('已取消上传'))
      x.send(fd)
    })
    tdataPreview.value = r
    tdataSelectedIdx.value = 0
    tdataMode.value = 'create_new'
    showToast(`检测到 ${r.accounts_count} 个账号，请选择后确认导入`)
  } catch (e) {
    tdataPreview.value = null
    showToast((e as Error).message)
  } finally {
    stopTracking()
    tdataBusy.value = false
  }
}

async function confirmTdata() {
  if (!tdataPreview.value?.import_id || tdataBusy.value) return
  trackImport(tdataPreview.value.import_id, '正在检查账号')
  tdataBusy.value = true
  try {
    const r = await api.post<any>('/api/tg/hub/tdata/confirm', {
      import_id: tdataPreview.value.import_id,
      account_index: tdataSelectedIdx.value,
      mode: tdataMode.value,
      password_2fa: tdata2fa.value,
    })
    tdataPreview.value = null
    tdataPasscode.value = ''
    tdata2fa.value = ''
    showToast(`tdata 导入成功：${r.user?.name || '已授权'}`)
    await loadStatus(true)
  } catch (e) {
    tdataPreview.value = null
    showToast((e as Error).message)
  } finally {
    stopTracking()
    tdataBusy.value = false
  }
}

async function cancelTdata() {
  const id = activeJob || tdataPreview.value?.import_id
  uploading?.abort()
  tdataPreview.value = null
  if (id) api.post(`/api/tg/hub/tdata/cancel/${encodeURIComponent(id)}`).catch(() => {})
}

async function restoreSessionBackup() {
  const f = backupRestoreFile.value?.files?.[0]
  if (!f) { showToast('请选择加密 Session 备份文件 (.bin)'); return }
  tdataBusy.value = true
  try {
    const fd = new FormData()
    fd.append('file', f)
    await api.uploadForm('/api/tg/hub/session/restore', fd)
    showToast('Session 备份已恢复并验证连接成功')
    await loadStatus(true)
  } catch (e) {
    showToast((e as Error).message)
  } finally {
    tdataBusy.value = false
  }
}

async function logoutHub(revoke: boolean) {
  const msg = revoke
    ? '确定退出登录并向 Telegram 服务器撤销本机授权？'
    : '确定仅删除本地加密 Session（不撤销远端设备授权）？'
  if (!confirm(msg)) return
  try {
    await api.post(`/api/tg/hub/logout?revoke=${revoke ? 1 : 0}`)
    dialogs.value = []
    activeDialog.value = null
    messages.value = []
    await loadStatus(false)
    showToast(revoke ? '已退出并撤销远端授权' : '已删除本地 Session')
  } catch (e) {
    showToast((e as Error).message)
  }
}

// ---- Route B: 原生 MTProto 登录与消息浏览 ----
function applyLoginEvent(ev: any) {
  if (!ev) return
  loginStage.value = ev.stage || 'idle'
  if (loginQrImg.value !== ev.qr_image) rendered.value = false
  loginQrImg.value = ev.qr_image || ''
  loginMsg.value = ev.message || ''
  loginErr.value = ev.error || ''
  if (ev.stage === 'done') {
    showToast(ev.message || 'Telegram 登录成功')
    loadStatus(true)
  }
}

async function startQrLogin() {
  loginBusy.value = true
  loginErr.value = ''
  try {
    const r = await api.post<any>('/api/tg/hub/login/qr/start', {
      custom_api_id: Number(customApiId.value.trim() || 0),
      custom_api_hash: customApiHash.value.trim(),
    })
    applyLoginEvent(r)
  } catch (e) {
    loginErr.value = (e as Error).message
    showToast((e as Error).message)
  } finally {
    loginBusy.value = false
  }
}

async function sendPhoneCode() {
  if (!ready.value || !validApi.value) return
  loginBusy.value = true
  loginErr.value = ''
  try {
    const r = await api.post<any>('/api/tg/hub/login/phone/send', {
      phone: loginPhone.value.trim(),
      custom_api_id: Number(customApiId.value.trim() || 0),
      custom_api_hash: customApiHash.value.trim(),
    })
    applyLoginEvent(r)
  } catch (e) {
    loginErr.value = (e as Error).message
    showToast((e as Error).message)
  } finally {
    loginBusy.value = false
  }
}

async function verifyPhoneCode() {
  loginBusy.value = true
  loginErr.value = ''
  try {
    const r = await api.post<any>('/api/tg/hub/login/phone/verify', { code: loginCode.value.trim() })
    loginCode.value = ''
    applyLoginEvent(r)
  } catch (e) {
    loginErr.value = (e as Error).message
    showToast((e as Error).message)
  } finally {
    loginBusy.value = false
  }
}

async function verify2fa() {
  loginBusy.value = true
  loginErr.value = ''
  try {
    const r = await api.post<any>('/api/tg/hub/login/2fa', { password: login2fa.value })
    login2fa.value = ''
    applyLoginEvent(r)
  } catch (e) {
    loginErr.value = (e as Error).message
    showToast((e as Error).message)
  } finally {
    loginBusy.value = false
  }
}

async function cancelLogin() {
  await api.post('/api/tg/hub/login/cancel').catch(() => {})
  loginStage.value = 'idle'
  loginQrImg.value = ''
  loginErr.value = ''
}

async function loadDialogs() {
  dialogsBusy.value = true
  try {
    const r = await api.get<{ dialogs: any[] }>('/api/tg/hub/dialogs?limit=100')
    dialogs.value = r.dialogs || []
  } catch (e) {
    showToast((e as Error).message)
  } finally {
    dialogsBusy.value = false
  }
}

async function openDialog(d: any, append = false) {
  const revision = ++dialogRevision
  if (!append) {
    messages.value = []
    selectedMsgIds.value.clear()
    msgNextOffset.value = 0
  }
  activeDialog.value = d
  msgBusy.value = true
  try {
    const offset = append ? msgNextOffset.value : 0
    const q = new URLSearchParams({
      dialog_id: String(d.id),
      limit: '40',
      offset_id: String(offset),
      media_only: msgMediaOnly.value ? '1' : '0',
      media_type: msgMediaType.value,
    })
    const r = await api.get<any>(`/api/tg/hub/messages?${q.toString()}`)
    if (revision !== dialogRevision) return
    if (append) messages.value = [...messages.value, ...(r.items || [])]
    else {
      messages.value = r.items || []
      selectedMsgIds.value = new Set()
    }
    msgNextOffset.value = r.next_offset_id || 0
  } catch (e) {
    showToast((e as Error).message)
  } finally {
    if (revision === dialogRevision) msgBusy.value = false
  }
}

function toggleMsg(id: number) {
  const s = new Set(selectedMsgIds.value)
  if (s.has(id)) s.delete(id)
  else s.add(id)
  selectedMsgIds.value = s
}

async function downloadSelectedMsgs() {
  if (!activeDialog.value || !selectedMsgIds.value.size) {
    showToast('请先勾选至少一条包含媒体的消息')
    return
  }
  const chosen = messages.value.filter((m) => m.has_media && selectedMsgIds.value.has(m.id))
  if (!chosen.length) { showToast('所选消息中无可下载媒体'); return }
  try {
    const r = await api.post<any>('/api/tg/hub/download', {
      channel: activeDialog.value.title || activeDialog.value.username || String(activeDialog.value.id),
      out_dir: hubOutDir.value.trim() || undefined,
      items: chosen.map((m) => ({
        dialog_id: activeDialog.value.id,
        msg_id: m.id,
        filename: m.filename || `tg_${m.id}`,
        title: (m.text || m.filename || `消息 #${m.id}`).slice(0, 80),
        size: m.size || 0,
      })),
    })
    showToast(`已加入统一下载队列（${r.tasks.length} 项${r.dedup_count ? `，跳过重复 ${r.dedup_count} 项` : ''}）`)
  } catch (e) {
    showToast((e as Error).message)
  }
}

// ---- Route C: 官方 Desktop 接力 ----
async function loadDesktopStatus() {
  desktopBusy.value = true
  try {
    desktopStatus.value = await api.get<any>('/api/tg/desktop/status')
  } catch (e) {
    showToast((e as Error).message)
  } finally {
    desktopBusy.value = false
  }
}

async function syncDesktopNow() {
  desktopBusy.value = true
  try {
    const r = await api.post<any>('/api/tg/desktop/sync')
    showToast(`扫描完成：新增入库 ${r.added_count} 个文件（共 ${r.total_files} 个文件）`)
    await loadDesktopStatus()
  } catch (e) {
    showToast((e as Error).message)
  } finally {
    desktopBusy.value = false
  }
}

// ---- Route D: 公开频道免登录解析 ----
async function parsePublic(before?: number) {
  if (!publicUrl.value.trim()) { showToast('请输入公开频道链接，如 https://t.me/s/telegram'); return }
  publicBusy.value = true
  try {
    const r = await api.post<any>('/api/tg/public/parse', {
      url: publicUrl.value.trim(),
      before: before || undefined,
    })
    if (before && publicData.value) {
      publicData.value = {
        ...r,
        posts: [...publicData.value.posts, ...(r.posts || [])],
      }
    } else {
      publicData.value = r
      publicSelected.value = new Set()
    }
  } catch (e) {
    showToast((e as Error).message)
  } finally {
    publicBusy.value = false
  }
}

function togglePublicMedia(url: string) {
  const s = new Set(publicSelected.value)
  if (s.has(url)) s.delete(url)
  else s.add(url)
  publicSelected.value = s
}

async function downloadPublicSelected() {
  if (!publicData.value || !publicSelected.value.size) {
    showToast('请先勾选至少一个可访问的公开媒体')
    return
  }
  const items: any[] = []
  for (const post of publicData.value.posts || []) {
    for (const m of post.media || []) {
      if (m.accessible && m.url && publicSelected.value.has(m.url)) {
        items.push({
          url: m.url,
          filename: m.filename,
          title: (post.text || m.filename || `帖子 #${post.post_id}`).slice(0, 80),
          post_id: post.post_id,
        })
      }
    }
  }
  if (!items.length) { showToast('未找到可下载的媒体'); return }
  try {
    const r = await api.post<any>('/api/tg/public/download', {
      channel: publicData.value.channel?.username || 'TelegramPublic',
      out_dir: publicOutDir.value.trim() || undefined,
      items,
    })
    showToast(`已加入统一下载队列（${r.tasks.length} 项${r.dedup_count ? `，去重 ${r.dedup_count} 项` : ''}）`)
  } catch (e) {
    showToast((e as Error).message)
  }
}

watch(() => store.tgHubLoginEvent, (ev) => { if (ev && props.account) applyLoginEvent(ev) })
watch(hubTab, (t) => {
  if (t === 'desktop') loadDesktopStatus()
  if (t === 'mtproto') {
    if (props.account) checkNetwork()
    else loadStatus(true).then(() => { if (isLoggedIn.value) loadDialogs() })
  }
})

watch(() => store.tgBrowse, b => { if (b && !props.account) hubTab.value = 'mtproto' })
onMounted(async () => {
  if (props.account || hubTab.value === 'mtproto') await loadStatus(true)
  if (!props.account && isLoggedIn.value) loadDialogs()
})
</script>

<template>
  <div class="tg-view" :class="{ 'page-wrap': !account }">
    <template v-if="account">
      <div v-if="hubTab !== 'desktop'" class="row spread">
        <span class="tag" :class="{ok:isLoggedIn}">
          {{ statusBusy ? '正在验证…' : isLoggedIn ? '授权有效 · ' + hubStatus.user.name : hubStatus?.session_exists ? '已保存 · 未能验证' : hubStatus ? '未登录' : '状态未知' }}
        </span>
        <button class="btn small" :disabled="statusBusy" @click="loadStatus(true)">验证授权</button>
      </div>
      <p v-if="hubTab !== 'desktop' && hubStatus?.error" class="hint">{{ hubStatus.error }}</p>
      <div class="row tg-tabs">
        <button class="chip" :class="{on:hubTab==='session'}" @click="hubTab='session'">导入已有账号</button>
        <button class="chip" :class="{on:hubTab==='mtproto'}" @click="hubTab='mtproto'">扫码或手机号</button>
        <button class="chip" :class="{on:hubTab==='desktop'}" @click="hubTab='desktop'">官方客户端</button>
      </div>
    </template>
    <template v-else>
      <h1 class="page-h1 serif">Telegram</h1>
      <div class="row tg-tabs">
        <button class="chip" :class="{on:hubTab==='public'}" @click="store.tgBrowse=false; hubTab='public'">公开频道 · 免登录</button>
        <button class="chip" :class="{on:hubTab==='mtproto'}" @click="hubTab='mtproto'">私聊、群组与频道</button>
        <button class="chip" :class="{on:hubTab==='private'}" @click="hubTab='private'">引擎私聊附件</button>
        <button class="btn small" @click="store.settingsTab='telegram'; store.settingsOpen=true">Telegram 账号设置</button>
      </div>
      <p v-if="hubTab==='mtproto' && !isLoggedIn" class="hint">{{statusBusy ? '正在验证授权…' : hubStatus?.error || '请在 Telegram 账号设置中登录或导入账号。官方客户端中的聊天请在客户端内查看。'}}</p>
    </template>

    <PrivateAttachments v-if="!account && hubTab === 'private'" />
    <!-- ================= TAB 1: Session 导入 (Route A) ================= -->
    <div v-if="hubTab === 'session'">
      <!-- 当前已导入账号卡片 -->
      <div v-if="hubStatus?.session_exists && hubStatus?.user" class="card">
        <div class="row spread" style="align-items: flex-start; gap: 12px">
          <div>
            <div style="font-weight: 600; font-size: 15px">
              {{ hubStatus.user.name }}
              <span v-if="hubStatus.user.username" class="hint">@{{ hubStatus.user.username }}</span>
              <span v-if="hubStatus.user.premium" class="tag accent" style="margin-left: 6px">Premium</span>
            </div>
            <div class="hint" style="margin-top: 4px">
              登录方式 · {{ hubStatus.mode?.startsWith('tdata') ? '桌面账号导入' : hubStatus.mode?.includes('qr') ? '扫码' : '手机授权' }}
              <span v-if="hubStatus.imported_at"> · 导入于 {{ fmtTime(hubStatus.imported_at) }}</span>
            </div>
            <div v-if="hubStatus.mode === 'tdata_use_current'" class="hint" style="color: var(--err); margin-top: 4px">
              ⚠ 当前为复用原有 Auth Key 模式：请勿同时运行原 Windows Telegram Desktop，以免触发会话冲突或强制登出。
            </div>
          </div>
          <div class="row" style="flex-wrap: wrap; gap: 6px">
            <button class="btn primary small" @click="store.settingsOpen=false; store.tab='telegram'; store.tgBrowse=true">浏览频道与下载</button>
            <a class="btn small" href="/api/tg/hub/session/backup">备份加密 Session</a>
            <button class="btn small danger" @click="logoutHub(true)">退出并撤销授权</button>
            <button class="btn small" @click="logoutHub(false)">仅删本地 Session</button>
          </div>
        </div>
      </div>

      <!-- 风险说明（用户勾选确认一次后持久化，不再反复弹窗） -->
      <div class="card">
        <div style="font-weight: 600; margin-bottom: 6px">安全与风险说明</div>
        <ul class="hint" style="margin: 0 0 10px 18px; padding: 0; line-height: 1.7">
          <li>Session 等同于完整账号登录凭据，获得 Session 的人可以该账号身份访问聊天和频道。</li>
          <li>导入后的 Session 经 <b>AES-256-GCM</b> 加密保存在您自己的服务器上；原始 tdata ZIP 仅在隔离临时目录处理，转换完成后自动彻底删除。</li>
          <li>如发生泄露，随时可在手机 Telegram →「设置 → 设备」中一键撤销对应授权。</li>
          <li>导出的 Session 备份同样具备完整账号授权能力，请妥善保管，切勿上传至公开仓库。</li>
        </ul>
        <div v-if="!hubStatus?.risk_accepted" class="row" style="gap: 10px">
          <label class="row" style="cursor: pointer; font-size: 13px">
            <input v-model="riskChecked" type="checkbox" />
            <span>我已知晓上述风险，同意将测试账号授权给本私有 UMD 服务器使用</span>
          </label>
          <button class="btn primary small" :disabled="!riskChecked || riskSaving" @click="acceptRisk">确认并继续</button>
        </div>
        <div v-else class="tag ok">已确认风险说明</div>
      </div>

      <!-- 上传 Windows/Linux Telegram Desktop tdata ZIP -->
      <div class="card" :style="{ opacity: hubStatus?.risk_accepted ? 1 : 0.55 }">
        <div style="font-weight: 600; margin-bottom: 6px">从 Windows 复制登录资料</div>
        <div class="hint" style="margin-bottom: 10px">
          <ol>
            <li>从系统托盘完全退出 Telegram Desktop。按 Win + R，输入 <code>%APPDATA%\Telegram Desktop</code> 并回车。</li>
            <li>将整个 tdata 文件夹复制到临时目录，保留原件。副本可去掉 user_data 缓存。</li>
            <li>右键副本 → 压缩为 ZIP 文件。选择 ZIP，如设置过本地锁屏密码请一并填写。</li>
            <li>检查版本和账号，选择本人账号确认。完成后删除临时副本及 ZIP。</li>
          </ol>
        </div>
        <div class="row" style="gap: 8px; flex-wrap: wrap">
          <input ref="tdataFile" type="file" accept=".zip" :disabled="!hubStatus?.risk_accepted || tdataBusy" />
          <input
            v-model="tdataPasscode"
            type="password"
            class="input"
            style="width: 200px"
            placeholder="本地锁屏密码（未设置可留空）"
            :disabled="!hubStatus?.risk_accepted || tdataBusy"
          />
          <button class="btn primary small" :disabled="!hubStatus?.risk_accepted || tdataBusy" @click="inspectTdata">
            {{ tdataBusy ? '解析中…' : '上传并检查 tdata' }}
          </button>
        </div>

        <div v-if="importStage" class="row" role="status">
          {{ importStage }}
          <button v-if="!tdataPreview" class="btn small" @click="cancelTdata">取消</button>
        </div>
        <!-- 多账号与授权模式选择 -->
        <div v-if="tdataPreview" style="margin-top: 14px; padding: 12px; border: 1px solid var(--border); border-radius: 10px; background: var(--bg-soft)">
          <div class="row spread" style="margin-bottom: 8px">
            <b>识别结果：共 {{ tdataPreview.accounts_count }} 个账号（{{ tdataPreview.version_compatible ? '版本兼容' : '版本尚未确认' }}）</b>
            <button class="btn small" @click="cancelTdata">取消</button>
          </div>
          <div class="row" style="gap: 8px; margin-bottom: 10px; flex-wrap: wrap">
            <label v-for="acc in tdataPreview.accounts" :key="acc.index" class="chip" :class="{ on: tdataSelectedIdx === acc.index }">
              <input v-model="tdataSelectedIdx" type="radio" :value="acc.index" style="display: none" />
              账号 {{ acc.index + 1 }} · {{ acc.user_id || '未提供编号' }}
            </label>
          </div>

          <div style="margin-bottom: 10px; font-size: 13px">
            <label class="row" style="margin-bottom: 6px; cursor: pointer">
              <input v-model="tdataMode" type="radio" value="create_new" />
              <span><b>创建独立授权（需部署自有 API 凭据）</b>：通过现有 tdata 派生全新授权，与电脑端互不冲突</span>
            </label>
            <label class="row" style="cursor: pointer">
              <input v-model="tdataMode" type="radio" value="use_current" />
              <span><b>沿用电脑登录（独占使用）</b>：直接沿用原密钥，使用期间请关闭原电脑客户端</span>
            </label>
          </div>

          <div v-if="tdataMode === 'create_new'" class="row" style="margin-bottom: 10px; gap: 8px">
            <input
              v-model="tdata2fa"
              type="password"
              class="input"
              style="width: 260px"
              placeholder="两步验证云密码（未开启 2FA 可留空）"
            />
          </div>

          <button class="btn primary" :disabled="tdataBusy || !tdataPreview.version_compatible" @click="confirmTdata">
            {{ tdataBusy ? '正在转换并验证连接…' : '确认转换并加密保存 Session' }}
          </button>
        </div>
      </div>

      <!-- 恢复加密 Session 备份 -->
      <div class="card">
        <div style="font-weight: 600; margin-bottom: 6px">从加密备份恢复 Session</div>
        <div class="row" style="gap: 8px; flex-wrap: wrap">
          <input ref="backupRestoreFile" type="file" accept=".bin" :disabled="tdataBusy" />
          <button class="btn small" :disabled="tdataBusy" @click="restoreSessionBackup">恢复并验证</button>
        </div>
      </div>
    </div>

    <!-- ================= TAB 2: 原生 MTProto (Route B) ================= -->
    <div v-else-if="hubTab === 'mtproto'">
      <div v-if="account" class="card">
        <div class="row spread"><span class="hint">{{ network }}</span><button class="btn small" :disabled="checking" @click="checkNetwork">重新检测</button></div>
        <p v-if="!validApi" class="hint">请填写数字 ID 和 32 位十六进制 Hash，或同时留空。</p>
        <div class="row spread" style="margin-bottom: 10px">
          <div>
            <div style="font-weight: 600">登录 Telegram</div>
            <div class="hint">使用手机扫码或接收验证码。如果开启了两步验证，还需输入云密码。授权会加密保存。</div>
          </div>
          <div class="row" style="gap: 6px">
            <button class="btn primary small" :disabled="loginBusy || !ready || !validApi" @click="startQrLogin">{{ loginStage === "qr" || loginStage === "expired" ? "刷新二维码" : "获取二维码" }}</button>
            <button class="btn small" :disabled="loginBusy || !ready || !validApi" @click="loginStage = 'phone'; loginErr = ''">手机号登录</button>
          </div>
        </div>

        <p v-if="loginStage === 'expired'" class="hint">二维码已过期，请刷新。</p>
        <div v-if="loginErr" style="color: var(--err); font-size: 13px; margin-bottom: 8px">{{ loginErr }}</div>

        <div v-if="loginStage === 'qr'" style="text-align: center; padding: 14px; border: 1px solid var(--border); border-radius: 10px">
          <img v-if="loginQrImg" :key="loginQrImg" @load="rendered=true" @error="loginErr='图片加载失败，请刷新二维码'" :src="loginQrImg" style="width: 200px; height: 200px; background: #fff; padding: 10px; border-radius: 12px" />
          <div class="hint" style="margin-top: 8px">{{ rendered ? loginMsg : "正在加载…" }}</div>
          <div class="row" style="justify-content: center; gap: 8px; margin-top: 10px">
            <a v-if="loginQrImg" :href="loginQrImg" download="telegram-hub-qr.png" class="btn small">保存二维码 (PNG)</a>
            <button class="btn small" @click="cancelLogin">取消</button>
          </div>
        </div>

        <div v-if="loginStage === 'phone'" class="row" style="gap: 8px; margin-top: 8px">
          <input v-model="loginPhone" class="input" style="flex: 1" placeholder="国际区号 + 手机号（如 +8613800138000）" @keyup.enter="sendPhoneCode" />
          <button class="btn primary small" :disabled="loginBusy" @click="sendPhoneCode">发送验证码</button>
          <button class="btn small" @click="cancelLogin">取消</button>
        </div>

        <div v-if="loginStage === 'code'" class="row" style="gap: 8px; margin-top: 8px">
          <input v-model="loginCode" class="input" style="flex: 1" placeholder="输入 Telegram 验证码" @keyup.enter="verifyPhoneCode" />
          <button class="btn primary small" :disabled="loginBusy" @click="verifyPhoneCode">确认登录</button>
          <button class="btn small" @click="cancelLogin">取消</button>
        </div>

        <div v-if="loginStage === 'password'" class="row" style="gap: 8px; margin-top: 8px">
          <input v-model="login2fa" type="password" class="input" style="flex: 1" placeholder="输入两步验证云密码" @keyup.enter="verify2fa" />
          <button class="btn primary small" :disabled="loginBusy" @click="verify2fa">验证密码</button>
          <button class="btn small" @click="cancelLogin">取消</button>
        </div>

        <details style="margin-top: 12px">
          <summary class="hint" style="cursor: pointer">自有 API ID / API Hash（服务端未配置时必填）</summary>
          <div class="row" style="gap: 8px; margin-top: 8px">
            <input v-model="customApiId" class="input" style="width: 130px" placeholder="api_id（可选）" />
            <input v-model="customApiHash" type="password" class="input" style="flex: 1" placeholder="api_hash（可选）" />
          </div>
        </details>
      </div>

      <!-- 聊天 / 群组 / 频道列表 + 历史消息浏览器 -->
      <button v-if="!account && isLoggedIn" class="btn small" :disabled="dialogsBusy" @click="loadDialogs">刷新频道</button>
      <div v-if="!account && isLoggedIn" class="tg-dialogs" style="display: grid; grid-template-columns: minmax(220px, 280px) 1fr; gap: 14px; align-items: start">
        <div class="card" style="max-height: 620px; overflow-y: auto; padding: 10px">
          <div class="row spread" style="margin-bottom: 8px">
            <label><input type="checkbox" v-model="privateOnly" /> 仅私聊</label>
            <b>对话与频道（{{ dialogs.length }}）</b>
            <button class="btn small" :disabled="dialogsBusy" @click="loadDialogs">刷新</button>
          </div>
          <div v-if="!dialogs.length" class="hint" style="padding: 16px 0">点击「刷新」加载聊天、群组与频道</div>
          <button
            v-for="d in dialogs.filter(d=>!privateOnly || d.kind==='user')"
            :key="d.id"
            class="nav-item"
            :class="{ active: activeDialog?.id === d.id }"
            style="width: 100%; justify-content: space-between; margin-bottom: 2px"
            @click="openDialog(d, false)"
          >
            <span style="overflow: hidden; text-overflow: ellipsis; white-space: nowrap">
              {{ d.kind === 'channel' ? '📢' : d.kind === 'group' ? '👥' : '💬' }} {{ d.title }}
            </span>
          </button>
        </div>

        <div class="card">
          <div v-if="!activeDialog" class="hint" style="padding: 32px 0; text-align: center">
            请从左侧选择一个个人聊天、群组或频道以浏览历史消息和媒体
          </div>
          <template v-else>
            <div class="row spread" style="margin-bottom: 10px; flex-wrap: wrap; gap: 8px">
              <div>
                <b>{{ activeDialog.title }}</b>
                <span v-if="activeDialog.username" class="hint" style="margin-left: 6px">@{{ activeDialog.username }}</span>
              </div>
              <div class="row" style="gap: 6px; flex-wrap: wrap">
                <select v-model="msgMediaType" class="select" @change="openDialog(activeDialog, false)">
                  <option value="all">全部媒体</option>
                  <option value="video">视频</option>
                  <option value="photo">图片</option>
                  <option value="audio">音频</option>
                  <option value="document">文件</option>
                </select>
                <label class="row hint" style="cursor: pointer">
                  <input v-model="msgMediaOnly" type="checkbox" @change="openDialog(activeDialog, false)" /> 仅看媒体
                </label>
                <button class="btn small" @click="selectedMsgIds = new Set(messages.filter(m=>m.has_media).map(m=>m.id))">全选附件</button>
                <button class="btn small" @click="selectedMsgIds.clear()">清空选择</button>
                <button class="btn primary small" :disabled="!selectedMsgIds.size" @click="downloadSelectedMsgs">
                  下载所选 ({{ selectedMsgIds.size }})
                </button>
              </div>
            </div>

            <div class="row" style="gap: 6px; margin-bottom: 10px">
              <span class="hint">保存到</span>
              <input v-model="hubOutDir" class="input mono" style="flex: 1; font-size: 12px" :placeholder="`默认：${store.settings.download_dir || '/downloads'}`" />
            </div>

            <div v-if="msgBusy && !messages.length" class="hint" style="padding: 20px 0">正在读取历史消息…</div>
            <div v-else-if="!messages.length" class="hint" style="padding: 20px 0">暂无符合条件的消息</div>
            <div v-else style="display: flex; flex-direction: column; gap: 8px; max-height: 480px; overflow-y: auto">
              <label
                v-for="m in messages"
                :key="m.id"
                style="display: flex; gap: 10px; align-items: flex-start; padding: 8px; border: 1px solid var(--border); border-radius: 8px; cursor: pointer"
              >
                <input v-if="m.has_media" type="checkbox" :checked="selectedMsgIds.has(m.id)" @change="toggleMsg(m.id)" />
                <div style="flex: 1; min-width: 0">
                  <div class="row spread">
                    <span style="font-weight: 500; word-break: break-all">{{ m.filename || `消息 #${m.id}` }}</span>
                    <span class="hint">{{ fmtTime(m.date) }}</span>
                  </div>
                  <div class="row hint" style="gap: 6px; margin-top: 2px">
                    <span class="tag">{{ m.media_type }}</span>
                    <span v-if="m.size">{{ fmtBytes(m.size) }}</span>
                    <span v-if="m.duration">{{ m.duration }}s</span>
                  </div>
                  <div v-if="m.text" class="hint" style="margin-top: 4px; white-space: pre-wrap; word-break: break-word">{{ m.text }}</div>
                </div>
              </label>
            </div>
            <div v-if="msgNextOffset" style="text-align: center; margin-top: 10px">
              <button class="btn small" :disabled="msgBusy" @click="openDialog(activeDialog, true)">加载更早消息</button>
            </div>
          </template>
        </div>
      </div>
    </div>

    <!-- ================= TAB 3: 官方 Desktop 接力 (Route C) ================= -->
    <div v-else-if="hubTab === 'desktop'">
      <div class="card">
        <div class="row spread" style="flex-wrap: wrap; gap: 10px">
          <div>
            <div class="row" style="gap: 8px">
              <b>官方 Telegram Desktop</b>
              <span class="tag" :class="desktopStatus?.reachable ? 'ok' : 'err'">
                {{ !desktopStatus ? '正在检查服务' : desktopStatus.reachable ? '画面服务可用' : '画面服务不可用' }}
              </span>
            </div>
            <div class="hint" style="margin-top: 4px">
              此客户端单独登录。初次打开请点击 Start Messaging。账号、网络和二维码以客户端画面为准。若图标持续转动，请点击客户端连接设置检查代理。二维码过期后在客户端重新打开登录页。
              下载时保存到 Downloads，系统会自动扫描共享目录。退出请在客户端设置中操作。
            </div>
            <div v-if="desktopStatus?.sync" class="hint" style="margin-top: 4px">
              自动入库 · {{desktopStatus.sync.last_scan ? "上次扫描 " + fmtTime(desktopStatus.sync.last_scan) : "等待首次扫描"}}<br/>共享目录：<code>{{ desktopStatus.sync.dir }}</code> · 已自动入库 {{ desktopStatus.sync.total_imported }} 个文件
            </div>
          </div>
          <div class="row" style="gap: 6px; flex-wrap: wrap">
            <button class="btn primary small" :disabled="!desktopStatus?.reachable" @click="desktopShowIframe = !desktopShowIframe">
              {{ desktopShowIframe ? '收起内嵌画面' : '网页内打开官方客户端' }}
            </button>
            <a v-if="desktopStatus?.reachable" href="/tg-desktop/" target="_blank" class="btn small">新窗口全屏打开</a>
            <button class="btn small" :disabled="desktopBusy" @click="syncDesktopNow">立即扫描入库</button>
            <button class="btn small" :disabled="desktopBusy" @click="loadDesktopStatus">刷新状态</button>
          </div>
        </div>
        <div v-if="desktopStatus?.error" style="color: var(--err); font-size: 12.5px; margin-top: 8px">{{ desktopStatus.error }}</div>
      </div>

      <div v-if="desktopShowIframe && desktopStatus?.reachable" class="card" style="padding: 0; overflow: hidden">
        <iframe
          src="/tg-desktop/"
          style="width: 100%; height: 680px; border: none; display: block; background: #111"
          allow="clipboard-read; clipboard-write; fullscreen"
        ></iframe>
      </div>
    </div>

    <!-- ================= TAB 4: 公开频道免登录解析 (Route D) ================= -->
    <div v-else-if="hubTab === 'public'">
      <div class="card">
        <div style="font-weight: 600; margin-bottom: 6px">解析公开频道</div>
        <div class="hint" style="margin-bottom: 10px">
          支持 <code>https://t.me/channel</code>、<code>https://t.me/s/channel</code>、单条帖子 <code>t.me/channel/123</code> 或 <code>@channel</code>。仅处理公开可访问内容。
        </div>
        <div class="row" style="gap: 8px; flex-wrap: wrap">
          <input
            v-model="publicUrl"
            class="input"
            style="flex: 1; min-width: 240px"
            placeholder="输入公开频道或帖子链接（如 https://t.me/s/telegram）"
            @keyup.enter="parsePublic()"
          />
          <button class="btn primary" :disabled="publicBusy" @click="parsePublic()">
            {{ publicBusy ? '解析中…' : '解析公开频道' }}
          </button>
        </div>
      </div>

      <div v-if="publicData" class="card">
        <div class="row spread" style="margin-bottom: 10px; flex-wrap: wrap; gap: 8px">
          <div>
            <b style="font-size: 15px">{{ publicData.channel?.title }}</b>
            <span class="hint" style="margin-left: 6px">@{{ publicData.channel?.username }}</span>
            <span v-if="publicData.channel?.subscribers" class="tag" style="margin-left: 6px">{{ publicData.channel.subscribers }} 订阅</span>
          </div>
          <div class="row" style="gap: 6px">
            <button class="btn primary small" :disabled="!publicSelected.size" @click="downloadPublicSelected">
              下载所选媒体 ({{ publicSelected.size }})
            </button>
          </div>
        </div>

        <div class="row" style="gap: 6px; margin-bottom: 12px">
          <span class="hint">保存到</span>
          <input v-model="publicOutDir" class="input mono" style="flex: 1; font-size: 12px" :placeholder="`默认：${store.settings.download_dir || '/downloads'}`" />
        </div>

        <div style="display: flex; flex-direction: column; gap: 10px">
          <div v-for="post in publicData.posts" :key="post.post_id" style="padding: 10px; border: 1px solid var(--border); border-radius: 10px">
            <div class="row spread hint" style="margin-bottom: 6px">
              <span>帖子 #{{ post.post_id }} · {{ post.date }}</span>
              <span v-if="post.views">👁 {{ post.views }}</span>
            </div>
            <div v-if="post.text" style="font-size: 13.5px; white-space: pre-wrap; margin-bottom: 8px; word-break: break-word">{{ post.text }}</div>
            <div v-if="post.media?.length" style="display: flex; flex-direction: column; gap: 6px">
              <div v-for="m in post.media" :key="m.index" class="row spread" style="padding: 6px 8px; border-radius: 8px; background: var(--bg-soft); gap: 8px">
                <label v-if="m.accessible" class="row" style="cursor: pointer; flex: 1; min-width: 0">
                  <input type="checkbox" :checked="publicSelected.has(m.url)" @change="togglePublicMedia(m.url)" />
                  <span class="tag ok">{{ m.kind }}</span>
                  <span class="mono" style="overflow: hidden; text-overflow: ellipsis; white-space: nowrap">{{ m.filename }}</span>
                  <span v-if="m.duration" class="hint">{{ m.duration }}</span>
                </label>
                <div v-else style="flex: 1; min-width: 0">
                  <div class="row" style="gap: 6px">
                    <span class="tag err">{{ m.kind }} · 网页预览受限</span>
                    <span class="mono">{{ m.filename }}</span>
                  </div>
                  <div class="hint" style="color: var(--err); margin-top: 2px">{{ m.reason }}</div>
                </div>
              </div>
            </div>
          </div>
        </div>

        <div v-if="publicData.next_before" style="text-align: center; margin-top: 12px">
          <button class="btn small" :disabled="publicBusy" @click="parsePublic(publicData.next_before)">加载更早帖子</button>
        </div>
      </div>
    </div>
  </div>
</template>
