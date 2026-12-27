<script setup lang="ts">
import { reactive, ref } from 'vue'
import { api, fmtBytes, fmtDur, type ParseCard } from '../api'
import { showToast, store } from '../store'
import { badges, diagnosis } from './integrations/quality'
import SparkLogo from './SparkLogo.vue'

const selectedOpt = reactive<Record<string, number>>({})
const selectedPanEntries = reactive<Record<string, Set<string>>>({})
const passcodeInputs = reactive<Record<string, string>>({})
const tgItems = reactive<Record<string, any[]>>({})
const tgSelected = reactive<Record<string, Set<string>>>({})
const customDirs = reactive<Record<string, string>>({})
const busyCard = ref<Record<string, boolean>>({})

function effectiveDir(cardId: string): string {
  return (customDirs[cardId] || '').trim() || store.settings.download_dir || ''
}

function getOptIndex(card: ParseCard): number {
  if (selectedOpt[card.id] !== undefined) return selectedOpt[card.id]
  const cap = Number(store.settings.default_quality)
  if (!cap) return 0
  const video = (card.video?.options || []).filter(o => o.height > 0 && o.kind === 'video')
  const below = video.filter(o => o.height <= cap).sort((a,b) => b.height-a.height)
  return (below[0] || video.sort((a,b) => a.height-b.height)[0])?.index ?? 0
}

const directories = reactive<Record<string, any[][]>>({})
async function browse(card: ParseCard, dir?: string) {
  const stack = directories[card.id] ||= []
  try {
    if (dir) stack.push(await api.panRpc('listDir', {sessionId:card.share?.sessionId, dirId:dir}) || [])
    else stack.pop()
    delete selectedPanEntries[card.id]
  } catch(e) { showToast((e as Error).message) }
}

function panEntries(card: ParseCard): any[] {
  const stack = directories[card.id]
  if (stack?.length) return stack[stack.length - 1]
  return (card.share?.entries || []) as any[]
}

function initPanSelection(card: ParseCard): Set<string> {
  if (!selectedPanEntries[card.id]) {
    selectedPanEntries[card.id] = new Set(panEntries(card).map((e) => String(e.id || e.path || e.name)))
  }
  return selectedPanEntries[card.id]
}

function togglePanEntry(card: ParseCard, key: string) {
  const s = initPanSelection(card)
  if (s.has(key)) s.delete(key)
  else s.add(key)
}

async function downloadVideo(card: ParseCard) {
  busyCard.value[card.id] = true
  try {
    await api.post(`/api/parse/${card.id}/download`, {
      option_index: getOptIndex(card),
      save_cover: Boolean(store.settings.save_cover),
      save_subs: Boolean(store.settings.save_subs),
      save_danmaku: Boolean(store.settings.save_danmaku),
      out_dir: effectiveDir(card.id) || undefined,
    })
    showToast('已加入下载队列')
  } catch (e) {
    showToast((e as Error).message)
  } finally {
    busyCard.value[card.id] = false
  }
}

async function downloadPan(card: ParseCard) {
  const sid = card.share?.sessionId
  if (!sid) return
  const entries = panEntries(card)
  const sel = initPanSelection(card)
  const chosen = entries.filter((e) => sel.has(String(e.id || e.path || e.name)))
  if (!chosen.length) {
    showToast('请至少勾选一个文件')
    return
  }
  busyCard.value[card.id] = true
  try {
    const note = await api.panRpc('stageNote', {
      sessionId: sid, sizes: chosen.filter(e => !e.isDir).map(e => e.size ?? -1),
      folders: chosen.filter(e => e.isDir).length
    })
    if (note?.text && !confirm(note.text + '\n继续下载？')) return
    const result = await api.panRpc('addShareTasks', {
      sessionId: sid,
      entries: chosen,
      saveDir: effectiveDir(card.id),
      platform: card.provider_name || card.provider || '网盘',
      owner: card.share?.title || '',
    })
    if (result.duplicate) return showToast('该批次已在队列中')
    if (result.errors?.length) return showToast(result.errors.join(' · '))
    showToast(`已添加 ${result.added?.length || 0} 项到网盘/BT下载队列`)
  } catch (e) {
    showToast((e as Error).message)
  } finally {
    busyCard.value[card.id] = false
  }
}

async function submitPasscode(card: ParseCard) {
  try {
    await api.post(`/api/parse/${card.id}/passcode`, { passcode: passcodeInputs[card.id] || '' })
  } catch (e) {
    showToast((e as Error).message)
  }
}

const kinds = reactive<Record<string,string>>({})
async function scanTg(card: ParseCard) {
  const sid = card.tg_open?.sessionId
  if (!sid) return
  busyCard.value[card.id] = true
  try {
    const res = await api.panRpc('tgScan', { sessionId: sid, kind: kinds[card.id] || 'video', limit: 30 })
    const items = (res?.items || res || []) as any[]
    tgItems[card.id] = items
    tgSelected[card.id] = new Set(items.map((x: any) => String(x.id)))
    if (!items.length) showToast('该分类没有更多附件')
  } catch (e) {
    showToast((e as Error).message)
  } finally {
    busyCard.value[card.id] = false
  }
}

async function downloadTg(card: ParseCard) {
  const sid = card.tg_open?.sessionId
  if (!sid) return
  const items = tgItems[card.id] || card.tg_open?.items || []
  const sel = tgSelected[card.id]
  const chosen = sel ? items.filter((x: any) => sel.has(String(x.id))) : items
  if (!chosen.length) {
    showToast('请先扫描或勾选媒体')
    return
  }
  busyCard.value[card.id] = true
  try {
    const result = await api.panRpc('tgDownload', {
      sessionId: sid,
      ids: chosen.map((x: any) => String(x.id)),
      saveDir: effectiveDir(card.id),
      platform: 'Telegram',
      owner: card.tg_open?.title || card.tg_open?.username || '',
    })
    if (result.duplicate) return showToast('该批次已在队列中')
    if (result.errors?.length) return showToast(result.errors.join(' · '))
    showToast(`已添加 ${result.added?.length || 0} 个 Telegram 媒体到下载队列`)
  } catch (e) {
    showToast((e as Error).message)
  } finally {
    busyCard.value[card.id] = false
  }
}

function accountFor(url: string) {
  try {
    const host = new URL(url).hostname
    if (/(^|\.)(x\.com|twitter\.com|t\.co)$/i.test(host)) return 'x'
    if (/(^|\.)(youtube\.com|youtu\.be)$/i.test(host)) return 'youtube'
    if (/(^|\.)(bilibili\.com|b23\.tv)$/i.test(host)) return 'bilibili'
  } catch {}
  return 'other'
}
async function retry(card: ParseCard) {
  await api.post(`/api/parse/${card.id}/retry`).catch((e) => showToast((e as Error).message))
}

async function removeCard(card: ParseCard) {
  await api.del(`/api/parse/${card.id}`).catch(() => {})
}

function relatedTask(card: ParseCard) {
  return store.videoTasks.find((t) => t.url === card.url)
}
</script>

<template>
  <div>
    <div v-for="card in store.cards" :key="card.id" class="card">
      <!-- 加载中 -->
      <div v-if="card.status === 'loading'" class="row spread">
        <div class="row">
          <SparkLogo :size="20" :thinking="true" />
          <div>
            <div style="font-weight: 500">{{ card.stage || '正在解析…' }}</div>
            <div class="hint mono" style="word-break: break-all">{{ card.url }}</div>
          </div>
        </div>
        <button class="btn small" @click="removeCard(card)">移除</button>
      </div>

      <!-- 解析失败 -->
      <div v-else-if="card.status === 'error'">
        <div class="row spread" style="margin-bottom: 6px">
          <div class="row">
            <span class="tag err">解析失败</span>
            <span class="tag">{{ card.provider_name || (card.kind === 'telegram' ? 'Telegram' : '视频') }}</span>
          </div>
          <div class="row">
            <button class="btn small" @click="retry(card)">重试</button>
            <button class="btn small" @click="removeCard(card)">关闭</button>
          </div>
        </div>
        <div style="color: var(--err); font-weight: 500; margin-bottom: 4px">{{ card.error }}</div>
        <div v-if="card.why?.hint" class="hint" style="margin-bottom: 8px">{{ card.why.hint }}</div>
        <div class="hint mono" style="word-break: break-all; margin-bottom: 8px">{{ card.url }}</div>
        <div v-if="card.need_passcode" class="row" style="margin-top: 8px">
          <input v-model="passcodeInputs[card.id]" class="input" placeholder="输入提取码" style="width: 160px" @keyup.enter="submitPasscode(card)" />
          <button class="btn primary small" @click="submitPasscode(card)">提交提取码</button>
        </div>
        <button v-if="accountFor(card.url) === 'x'" class="btn primary small"
          @click="store.pendingX = card.id; store.settingsTab = 'x'; store.settingsOpen = true">前往 X 账号设置</button>
        <div v-else-if="card.need_login" class="row" style="margin-top: 8px">
          <button
            class="btn primary small"
            @click="store.settingsOpen = true; store.settingsTab = card.kind === 'telegram' ? 'telegram' : card.kind === 'pan' ? 'pan' : accountFor(card.url)"
          >
            前往登录
          </button>
        </div>
      </div>

      <!-- 视频/图文卡片 -->
      <div v-else-if="card.kind === 'video' && card.video">
        <div class="parse-card-body">
          <img v-if="card.video.thumbnail" :src="card.video.thumbnail" class="parse-cover" referrerpolicy="no-referrer" />
          <div v-else class="parse-cover">{{ card.video.platform || '视频' }}</div>
          <div class="parse-info">
            <div class="row spread" style="align-items: flex-start">
              <div class="parse-title">{{ card.video.title }}</div>
              <button class="btn icon-only" title="关闭卡片" @click="removeCard(card)">✕</button>
            </div>
            <div class="row" style="margin-bottom: 10px">
              <span class="tag">{{ card.video.platform }}</span>
              <span v-if="card.video.uploader" class="hint">{{ card.video.uploader }}</span>
              <span v-if="card.video.duration" class="hint">{{ fmtDur(card.video.duration) }}</span>
              <span v-if="card.video.is_gallery" class="tag info">{{ card.video.gallery_summary }}</span>
              <span v-if="card.video.downloaded_before" class="tag ok">已下载过</span>
              <span v-if="card.video.locked" class="tag accent">{{ card.video.locked }}</span>
            </div>
            <div class="row">
              <select
                v-if="card.video.options.length"
                class="select"
                style="flex: 1; min-width: 0; max-width:100%"
                :value="getOptIndex(card)"
                @change="selectedOpt[card.id] = Number(($event.target as HTMLSelectElement).value)"
              >
                <option v-for="o in card.video.options" :key="o.index" :value="o.index">
                  {{ [o.label, ...badges(o).filter(b => !o.label.includes(b))].join(' · ') }}
                </option>
              </select>
              <button class="btn primary" :disabled="busyCard[card.id]" @click="downloadVideo(card)">
                {{ busyCard[card.id] ? '提交中…' : '下载' }}
              </button>
            </div>
            <div class="row" style="margin-top:8px">
              <span class="tag format-detail" v-for="badge in badges(card.video.options[getOptIndex(card)])" :key="badge">{{ badge }}</span>
              <details v-if="card.video.gallery_items?.length">
                <summary class="hint" style="cursor:pointer">图片规格 · {{ card.video.gallery_count }} 张</summary>
                <div v-for="im in card.video.gallery_items" :key="im.index" class="hint">
                  #{{ im.index+1 }} · {{ im.width && im.height ? im.width+'×'+im.height : '尺寸未知' }} · {{ im.original ? '原图链接' : '原图未确认' }}
                </div>
              </details>
            </div>
            <div v-if="diagnosis(card.video, accountFor(card.url))" class="media-notice quality-note">
              <span aria-hidden="true">ⓘ</span> {{ diagnosis(card.video, accountFor(card.url)) }}
              <button class="btn small ghost" @click="store.settingsTab=accountFor(card.url); store.settingsOpen=true">前往账号设置</button>
            </div>
            <div class="row" style="margin-top: 8px; gap: 6px">
              <span class="hint" style="white-space: nowrap">保存到</span>
              <input
                v-model="customDirs[card.id]"
                class="input mono"
                style="flex: 1; font-size: 12px; padding: 4px 8px"
                :placeholder="`默认：${store.settings.download_dir || '/downloads'}`"
                list="umd-allowed-roots"
              />
            </div>
          </div>
        </div>
        <!-- 内嵌实时进度（对齐上游视频卡片底部进度条） -->
        <div v-if="relatedTask(card)" style="margin-top: 12px; padding-top: 10px; border-top: 1px solid var(--border)">
          <div class="row spread hint" style="margin-bottom: 5px">
            <span>{{ relatedTask(card)!.stage || relatedTask(card)!.status }} · {{ relatedTask(card)!.progress }}%</span>
            <span>{{ fmtBytes(relatedTask(card)!.downloaded) }} / {{ fmtBytes(relatedTask(card)!.total) }}</span>
          </div>
          <div class="progress-track">
            <div
              class="progress-fill"
              :class="{ done: relatedTask(card)!.status === 'done', err: relatedTask(card)!.status === 'failed' }"
              :style="{ width: relatedTask(card)!.progress + '%' }"
            ></div>
          </div>
        </div>
      </div>

      <!-- 网盘 / BT 种子卡片 -->
      <div v-else-if="card.kind === 'pan' && card.share">
        <div class="parse-card-body">
          <div class="parse-cover">{{ card.provider_name }}</div>
          <div class="parse-info">
            <div class="row spread">
              <div class="parse-title">{{ card.share.title || card.url }}</div>
              <button class="btn icon-only" @click="removeCard(card)">✕</button>
            </div>
            <div class="row" style="margin-bottom: 10px">
              <span class="tag info">{{ card.provider_name }}</span>
              <span class="hint">共 {{ panEntries(card).length }} 项</span>
            </div>
            <div class="row">
              <button class="btn primary" :disabled="busyCard[card.id]" @click="downloadPan(card)">
                {{ busyCard[card.id] ? '添加中…' : '下载所选文件' }}
              </button>
            </div>
            <div class="row" style="margin-top: 8px; gap: 6px">
              <span class="hint" style="white-space: nowrap">保存到</span>
              <input
                v-model="customDirs[card.id]"
                class="input mono"
                style="flex: 1; font-size: 12px; padding: 4px 8px"
                :placeholder="`默认：${store.settings.download_dir || '/downloads'}`"
                list="umd-allowed-roots"
              />
            </div>
          </div>
        </div>
        <button v-if="directories[card.id]?.length" class="btn small" @click="browse(card)">返回上级</button>
        <div v-if="panEntries(card).length" class="file-tree">
          <label v-for="e in panEntries(card)" :key="String(e.id || e.path || e.name)" class="file-row" style="cursor: pointer">
            <input
              type="checkbox"
              :checked="initPanSelection(card).has(String(e.id || e.path || e.name))"
              @change="togglePanEntry(card, String(e.id || e.path || e.name))"
            />
            <span style="flex: 1; overflow: hidden; text-overflow: ellipsis; white-space: nowrap">
              <button v-if="e.isDir" class="btn small" @click.stop.prevent="browse(card, e.id)">📁 {{ e.name }}</button>
              <template v-else>{{ e.name }}</template>
            </span>
            <span class="hint">{{ e.size ? fmtBytes(e.size) : '' }}</span>
          </label>
        </div>
      </div>

      <!-- Telegram 卡片 -->
      <div v-else-if="card.kind === 'telegram' && card.tg_open">
        <div class="parse-card-body">
          <div class="parse-cover">Telegram</div>
          <div class="parse-info">
            <div class="row spread">
              <div class="parse-title">{{ card.tg_open.title || card.url }}</div>
              <button class="btn icon-only" @click="removeCard(card)">✕</button>
            </div>
            <div class="row" style="margin-bottom: 10px">
              <span class="tag info">Telegram</span>
              <span v-if="card.tg_open.username" class="hint">@{{ card.tg_open.username }}</span>
            </div>
            <div class="row">
              <select class="select" :value="kinds[card.id] || 'video'" @change="kinds[card.id]=($event.target as HTMLSelectElement).value; tgItems[card.id]=[]">
                <option v-for="(label,key) in {video:'视频',photo:'照片',audio:'音乐',voice:'语音',file:'附件',gif:'动图',round:'视频消息'}" :key="key" :value="key">{{label}}</option>
              </select>
              <button class="btn" :disabled="busyCard[card.id]" @click="scanTg(card)">扫描媒体</button>
              <button class="btn primary" :disabled="busyCard[card.id]" @click="downloadTg(card)">下载媒体</button>
            </div>
            <div class="row" style="margin-top: 8px; gap: 6px">
              <span class="hint" style="white-space: nowrap">保存到</span>
              <input
                v-model="customDirs[card.id]"
                class="input mono"
                style="flex: 1; font-size: 12px; padding: 4px 8px"
                :placeholder="`默认：${store.settings.download_dir || '/downloads'}`"
                list="umd-allowed-roots"
              />
            </div>
          </div>
        </div>
        <div v-if="(tgItems[card.id] || card.tg_open.items || []).length" class="file-tree">
          <label
            v-for="it in tgItems[card.id] || card.tg_open.items || []"
            :key="it.id"
            class="file-row"
            style="cursor: pointer"
          >
            <input
              type="checkbox"
              :checked="!tgSelected[card.id] || tgSelected[card.id].has(String(it.id))"
              @change="
                () => {
                  if (!tgSelected[card.id]) tgSelected[card.id] = new Set((tgItems[card.id] || card.tg_open.items || []).map((x: any) => String(x.id)))
                  const s = tgSelected[card.id]
                  if (s.has(String(it.id))) s.delete(String(it.id))
                  else s.add(String(it.id))
                }
              "
            />
            <span style="flex: 1; overflow: hidden; text-overflow: ellipsis; white-space: nowrap">
              {{ it.title || it.filename || '消息 #' + it.id }}
            </span>
            <span class="hint">{{ fmtBytes(it.size) }}</span>
          </label>
        </div>
      </div>
    </div>
    <datalist id="umd-allowed-roots">
      <option v-for="r in store.settingsMeta.allowed_download_roots || []" :key="r" :value="r" />
    </datalist>
  </div>
</template>

<style scoped>
.format-detail {font-variant-numeric:tabular-nums}
.quality-note {margin-top:8px;line-height:1.65}
.quality-note .btn {color:var(--text);padding:0 4px;text-decoration:underline;text-underline-offset:3px}
</style>
