<script setup lang="ts">
import Toolbox from './integrations/Toolbox.vue'
import ArchiveBadge from './integrations/ArchiveBadge.vue'
import { onMounted, onUnmounted, ref, watch } from 'vue'
import { api, fmtBytes, fmtDur, fmtTime, type HistoryItem } from '../api'
import { showToast, store, updateSetting } from '../store'

const subTab = ref<'downloads' | 'parses'>('downloads')
const viewMode = ref<'grid' | 'list'>((store.settings.library_view as 'grid' | 'list') || 'grid')
const search = ref('')
const items = ref<HistoryItem[]>([])
const loading = ref(false)
const previewItem = ref<HistoryItem | null>(null)
const previewMeta = ref<any>(null)
const metaLoading = ref(false)
const thumbFailed = ref<Record<number, boolean>>({})

const tools = ref<InstanceType<typeof Toolbox>>()
const player = ref<HTMLVideoElement>()
const selected = ref<number[]>([])
const destination = ref<number|null>(null)
const jobs = ref<any[]>([])
async function archives() {
  if(subTab.value!=='downloads'||!items.value.length) return
  jobs.value=await api.post('/api/integrations/history',{ids:items.value.map(i=>i.id)})
}
watch(items,archives)
const ticker=window.setInterval(archives,6000)
onUnmounted(()=>clearInterval(ticker))
async function retryArchives(){
  const ids=jobs.value.filter(j=>selected.value.includes(j.history_id)&&j.status==='ARCHIVE_FAILED').map(j=>j.id)
  if(!ids.length)return showToast('未选中失败归档')
  await api.post('/api/integrations/retry',{ids})
  await archives()
}
let revision = 0
async function batch(action: 'move'|'delete') {
  if (!selected.value.length || (action === 'delete' && !confirm('删除所选历史记录？磁盘文件将保留。'))) return
  try {
    const r = await api.post<{affected:number}>('/api/history/batch', {
      tab:subTab.value, ids:selected.value, action, section_id:destination.value
    })
    showToast('已处理 ' + r.affected + ' 条记录')
    await load()
  } catch(e) { showToast((e as Error).message) }
}

async function load() {
  const current = ++revision
  selected.value = []
  loading.value = true
  try {
    const p = new URLSearchParams({ tab: subTab.value, limit: '200' })
    if (search.value.trim()) p.set('search', search.value.trim())
    if (store.sectionFilter) p.set('section', String(store.sectionFilter))
    const r = await api.get<{ items: HistoryItem[] }>(`/api/history?${p.toString()}`)
    if (current !== revision) return
    items.value = r.items || []
  } catch (e) {
    showToast((e as Error).message)
  } finally {
    if (current === revision) loading.value = false
  }
}

function toggleView() {
  viewMode.value = viewMode.value === 'grid' ? 'list' : 'grid'
  updateSetting({ library_view: viewMode.value })
}

async function openPreview(it: HistoryItem) {
  previewItem.value = it
  previewMeta.value = null
  metaLoading.value = true
  try {
    previewMeta.value = await api.get(`/api/files/${it.id}/meta`)
  } catch {
    previewMeta.value = null
  } finally {
    metaLoading.value = false
  }
}

async function reparse(url: string) {
  store.tab = 'home'
  try {
    await api.post('/api/parse', { text: url })
  } catch (e) {
    showToast((e as Error).message)
  }
}

async function delItem(it: HistoryItem, withFile = false) {
  if (withFile && !confirm(`确定永久删除磁盘文件「${it.title}」吗？此操作不可恢复。`)) return
  try {
    await api.del(`/api/history/${it.id}?tab=${subTab.value}&with_file=${withFile ? 1 : 0}`)
    previewItem.value = null
    await load()
    showToast('已删除')
  } catch (e) {
    showToast((e as Error).message)
  }
}

function fileExt(path?: string): string {
  if (!path) return ''
  const idx = path.lastIndexOf('.')
  return idx >= 0 ? path.slice(idx + 1).toLowerCase() : ''
}

watch([subTab, () => store.sectionFilter], load)
onMounted(load)
</script>

<template>
  <div class="page-wrap media-library">
    <div class="page-header">
      <div class="row">
        <h1 class="page-h1 serif">媒体库</h1>
        <span v-if="store.sectionFilter" class="tag accent">
          {{ store.sections.find((s) => s.id === store.sectionFilter)?.name || '分区' }}
          <button class="btn icon-only" style="width: 18px; height: 18px; margin-left: 4px" @click="store.sectionFilter = null">✕</button>
        </span>
      </div>
      <div class="row">
        <button class="chip" :class="{ on: subTab === 'downloads' }" @click="subTab = 'downloads'">已下载的文件</button>
        <button class="chip" :class="{ on: subTab === 'parses' }" @click="subTab = 'parses'">解析记录</button>
        <button v-if="subTab === 'downloads'" class="btn small" @click="toggleView">
          {{ viewMode === 'grid' ? '列表视图' : '大封面视图' }}
        </button>
      </div>
    </div>

    <div class="row" style="margin-bottom: 14px">
      <input
        v-model="search"
        class="input"
        style="flex: 1"
        placeholder="搜索标题、作者或链接…"
        @keyup.enter="load"
      />
      <button class="btn" @click="load">搜索</button>
    </div>

    <div class="batch-bar row">
    <template v-if="items.length && !loading">
      <button class="btn small" @click="selected = selected.length === items.length ? [] : items.map(it=>it.id)">
        {{ selected.length === items.length ? '取消全选' : '全选本页' }} ({{ selected.length }})
      </button>
      <template v-if="selected.length"><select v-model="destination" class="select">
        <option :value="null">移出分区</option>
        <option v-for="s in store.sections" :key="s.id" :value="s.id">{{ s.name }}</option>
      </select>
      <button class="btn small" :disabled="!selected.length" @click="batch('move')">批量移动</button>
      <button v-if="subTab==='downloads'" class="btn small" :disabled="!selected.length" @click="retryArchives">仅重试归档</button>
      <button class="btn small danger" :disabled="!selected.length" @click="batch('delete')">批量删记录</button>
      </template></template>
      <Toolbox v-if="subTab==='downloads'" ref="tools" :selection="selected.map(id=>items.find(it=>it.id===id)!).filter(Boolean)" @refresh="load" />
    </div>
    <div v-if="loading" class="empty-box">加载中…</div>
    <div v-else-if="!items.length" class="empty-box">暂无记录</div>

    <!-- 大封面缩略图网格视图 -->
    <div v-else-if="subTab === 'downloads' && viewMode === 'grid'" class="lib-grid">
      <div
        v-for="it in items"
        :key="it.id"
        class="card tile"
        :class="{picked:selected.includes(it.id)}"
        style="padding: 0; overflow: hidden; margin-bottom: 0; cursor: pointer"
        @click="it.exists ? openPreview(it) : null"
      >
        <input type="checkbox" v-model="selected" :value="it.id" :aria-label="'选择 '+it.title" @click.stop />
        <div style="width: 100%; aspect-ratio: 16 / 9; background: var(--subtle); display: flex; align-items: center; justify-content: center; overflow: hidden">
          <img
            v-if="it.exists && !thumbFailed[it.id]"
            :src="`/api/files/${it.id}/thumb`"
            loading="lazy"
            style="width: 100%; height: 100%; object-fit: cover; display: block"
            @error="thumbFailed[it.id] = true"
          />
          <span v-else class="hint" style="font-weight: 600">{{ it.platform }}</span>
        </div>
        <div style="padding: 12px">
          <div style="font-weight: 600; font-size: 13.5px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap">
            {{ it.title || it.url }}
          </div>

          <div class="row hint" style="margin-top: 5px; font-size: 12px">
            <span class="tag">{{ it.platform }}</span>
            <span v-if="it.size">{{ fmtBytes(it.size) }}</span>
            <span>{{ fmtTime(it.ts) }}</span>
            <ArchiveBadge v-if="subTab==='downloads'" :hid="it.id" :title="it.title || it.url" :exists="!!it.exists" :video="/\.(mp4|mkv|webm|mov|avi|ts|flv|m4v|mpeg|mpg)$/i.test(it.filepath || '')" @process="tools?.open($event,[it])" :jobs="jobs.filter(j=>j.history_id===it.id)" @refresh="archives" />
          </div>
        </div>
      </div>
    </div>

    <!-- 列表视图（与解析记录共用） -->
    <div v-else>
      <div v-for="it in items" :key="it.id" class="card">
        <div class="row spread" style="align-items: flex-start">
          <input type="checkbox" v-model="selected" :value="it.id" :aria-label="'选择 '+it.title" />
          <div style="flex: 1; min-width: 0">
            <div style="font-weight: 600; word-break: break-word">{{ it.title || it.url }}</div>

            <div class="row hint" style="margin-top: 5px">
              <span class="tag">{{ it.platform }}</span>
              <span v-if="it.uploader">{{ it.uploader }}</span>
              <span v-if="it.quality">{{ it.quality }}</span>
              <span v-if="it.size">{{ fmtBytes(it.size) }}</span>
              <span>{{ fmtTime(it.ts) }}</span>
            <ArchiveBadge v-if="subTab==='downloads'" :hid="it.id" :title="it.title || it.url" :exists="!!it.exists" :video="/\.(mp4|mkv|webm|mov|avi|ts|flv|m4v|mpeg|mpg)$/i.test(it.filepath || '')" @process="tools?.open($event,[it])" :jobs="jobs.filter(j=>j.history_id===it.id)" @refresh="archives" />
            </div>
          </div>
          <div class="row" style="flex-shrink: 0">
            <button v-if="subTab === 'downloads' && it.exists" class="btn primary small" @click="openPreview(it)">预览 / 下载</button>
            <button v-if="subTab === 'parses'" class="btn primary small" @click="reparse(it.url)">重新解析</button>
            <button class="btn small danger" @click="delItem(it, false)">删记录</button>
          </div>
        </div>
      </div>
    </div>

    <!-- 媒体在线播放（HTTP 206 Range）+ ffprobe 元数据 + SHA-256 弹窗 -->
    <div v-if="previewItem" class="overlay-mask" @click.self="previewItem = null">
      <div class="modal-card">
        <div class="row spread" style="margin-bottom: 12px">
          <div style="font-weight: 600; overflow: hidden; text-overflow: ellipsis; white-space: nowrap">{{ previewItem.title }}</div>
          <button class="btn icon-only" @click="previewItem = null">✕</button>
        </div>
        <video ref="player"
          v-if="['mp4', 'webm', 'mkv', 'mov'].includes(fileExt(previewItem.filepath))"
          controls
          playsinline
          preload="metadata"
          style="width: 100%; max-height: 55vh; border-radius: 10px; background: var(--subtle)"
          :src="`/api/files/${previewItem.id}`"
        ></video>
        <audio
          v-else-if="['m4a', 'mp3', 'opus', 'ogg', 'flac'].includes(fileExt(previewItem.filepath))"
          controls
          style="width: 100%"
          :src="`/api/files/${previewItem.id}`"
        ></audio>
        <img
          v-else-if="['jpg', 'jpeg', 'png', 'webp', 'gif'].includes(fileExt(previewItem.filepath))"
          :src="`/api/files/${previewItem.id}`"
          style="width: 100%; max-height: 60vh; object-fit: contain; border-radius: 10px"
        />
        <div v-else class="hint" style="padding: 16px 0">该文件格式不支持浏览器直接预览，可点击下方下载到本机。</div>

        <div v-if="metaLoading" class="hint" style="margin-top: 10px">正在读取媒体元数据与 SHA-256…</div>
        <div v-else-if="previewMeta" style="margin-top: 12px; padding: 10px 12px; background: var(--subtle); border-radius: 10px; font-size: 12.5px">
          <div class="row" style="margin-bottom: 4px">
            <span v-if="previewMeta.width">{{ previewMeta.width }}×{{ previewMeta.height }}</span>
            <span v-if="previewMeta.vcodec">· {{ previewMeta.vcodec }}/{{ previewMeta.acodec || '-' }}</span>
            <span v-if="previewMeta.duration">· {{ fmtDur(previewMeta.duration) }}</span>
            <span>· {{ fmtBytes(previewMeta.size) }}</span>
          </div>
          <div class="hint mono" style="word-break: break-all">SHA-256: {{ previewMeta.sha256 }}</div>
        </div>

        <div class="hint mono" style="margin-top: 8px; word-break: break-all">{{ previewItem.filepath }}</div>
        <div class="row" style="margin-top: 14px">
          <button class="btn" v-if="player" @click="tools?.open('trim',[previewItem],Number(player.currentTime.toFixed(3))); previewItem=null">快速裁剪</button>
          <a class="btn primary" :href="`/api/files/${previewItem.id}?download=1`">下载到本机</a>
          <button class="btn danger" @click="delItem(previewItem, true)">删除磁盘文件</button>
        </div>
      </div>
    </div>
  </div>
</template>
<style scoped>
.tile {position:relative}
.tile.picked {border-color:var(--accent)}
.tile > input[type=checkbox] {position:absolute;top:10px;left:10px;box-shadow:var(--shadow);outline:3px solid var(--surface)}
.tile > input[type=checkbox]:focus-visible {outline-color:var(--accent)}
.tile .row {gap:6px}
.tile :deep(.btn.icon-only) {margin-left:auto}
.batch-bar {padding:10px 0;margin-bottom:12px;border-block:1px solid var(--border);gap:6px}
.batch-bar :deep(.btn),.batch-bar .select {min-height:36px}
.batch-bar .select {max-width:180px}
@media(max-width:760px){
.batch-bar {display:grid;grid-template-columns:repeat(2,minmax(0,1fr))}
.batch-bar :deep(.btn),.batch-bar .select {min-height:44px;max-width:100%;padding-inline:4px}
}
</style>
