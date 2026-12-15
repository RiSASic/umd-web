<script setup lang="ts">
import { computed, ref } from 'vue'
import { api, fmtBytes, fmtEta, fmtSpeed, type PanTask, type TgHubTask, type VideoTask } from '../api'
import { showToast, store } from '../store'

const filter = ref<'all' | 'active' | 'done' | 'failed'>('all')

const STATUS_MAP: Record<string, { label: string; cls: string }> = {
  queued: { label: '排队中', cls: '' },
  running: { label: '下载中', cls: 'accent' },
  merging: { label: '合并中', cls: 'info' },
  done: { label: '已完成', cls: 'ok' },
  exists: { label: '已存在', cls: 'ok' },
  completed: { label: '已完成', cls: 'ok' },
  paused: { label: '已暂停', cls: '' },
  failed: { label: '失败', cls: 'err' },
  canceled: { label: '已取消', cls: '' },
}

function statusInfo(s: string) {
  return STATUS_MAP[s] || { label: s, cls: '' }
}

const filteredVideo = computed(() =>
  store.videoTasks.slice().sort((a,b)=>(b.priority||0)-(a.priority||0)).filter((t) => {
    if (filter.value === 'active') return ['queued', 'running', 'merging', 'paused'].includes(t.status)
    if (filter.value === 'done') return ['done', 'exists'].includes(t.status)
    if (filter.value === 'failed') return ['failed', 'canceled'].includes(t.status)
    return true
  })
)

const filteredPan = computed(() =>
  store.panTasks.slice().sort((a,b)=>(b.priority||0)-(a.priority||0)).filter((t) => {
    if (filter.value === 'active') return ['queued', 'running', 'paused'].includes(t.status)
    if (filter.value === 'done') return t.status === 'completed'
    if (filter.value === 'failed') return t.status === 'failed'
    return true
  })
)

const filteredTgHub = computed(() =>
  store.tgHubTasks.slice().sort((a,b)=>(b.priority||0)-(a.priority||0)).filter((t) => {
    if (filter.value === 'active') return ['queued', 'running', 'paused'].includes(t.status)
    if (filter.value === 'done') return t.status === 'done'
    if (filter.value === 'failed') return ['failed', 'canceled'].includes(t.status)
    return true
  })
)

async function actTgHub(t: TgHubTask, action: 'pause' | 'resume' | 'cancel' | 'remove') {
  try {
    await api.post(`/api/tg/tasks/${encodeURIComponent(t.id)}/${action}`)
  } catch (e) {
    showToast((e as Error).message)
  }
}

async function actVideo(t: VideoTask, action: 'pause' | 'resume' | 'cancel' | 'remove') {
  try {
    await api.post(`/api/tasks/${t.id}/${action}`)
  } catch (e) {
    showToast((e as Error).message)
  }
}

async function actPan(t: PanTask, action: 'pause' | 'resume' | 'remove') {
  try {
    if (action === 'remove') await api.panRpc('removeMany', { ids: [t.id] })
    else await api.panRpc(action, { id: t.id })
  } catch (e) {
    showToast((e as Error).message)
  }
}

async function panBatch(method: string) {
  try {
    await api.panRpc(method)
    showToast('已执行')
  } catch (e) {
    showToast((e as Error).message)
  }
}

function panPct(t: PanTask): number {
  if (!t.size || t.size <= 0) return t.status === 'completed' ? 100 : 0
  return Math.min(100, Math.round((t.downloaded / t.size) * 1000) / 10)
}
async function priority(engine:string,t:VideoTask|PanTask|TgHubTask,event:Event){
  const value=Number((event.target as HTMLSelectElement).value)
  try{await api.post('/api/traffic/priority/'+engine+'/'+t.id+'?value='+value); t.priority=value}
  catch(e){showToast((e as Error).message)}
}
</script>

<template>
  <div class="page-wrap">
    <div class="page-header">
      <h1 class="page-h1 serif">下载</h1>
      <div class="row">
        <button class="chip" :class="{ on: filter === 'all' }" @click="filter = 'all'">全部</button>
        <button class="chip" :class="{ on: filter === 'active' }" @click="filter = 'active'">进行中</button>
        <button class="chip" :class="{ on: filter === 'done' }" @click="filter = 'done'">已完成</button>
        <button class="chip" :class="{ on: filter === 'failed' }" @click="filter = 'failed'">失败/取消</button>
      </div>
    </div>

    <div v-if="!filteredVideo.length && !filteredPan.length && !filteredTgHub.length" class="empty-box">
      当前没有下载任务
    </div>

    <!-- 视频/图文任务 -->
    <div v-for="t in filteredVideo" :key="'v-' + t.id" class="card">
      <div class="row spread task-head" style="margin-bottom: 8px; align-items: flex-start">
        <div style="flex: 1; min-width: 0">
          <div style="font-weight: 600; word-break: break-word">{{ t.title || t.url }}</div>
          <div class="row hint" style="margin-top: 4px">
            <span class="tag">{{ t.platform }}</span>
            <span>{{ t.quality }}</span>
            <span class="tag" :class="statusInfo(t.status).cls">{{ statusInfo(t.status).label }}</span>
            <span v-if="t.stage">· {{ t.stage }}</span>
          </div>
        </div>
        <div class="row" style="flex-wrap:wrap">
          <select v-if="['queued','paused','running'].includes(t.status)" class="select" aria-label="任务优先级" :value="t.priority||0" @change="priority('video',t,$event)">
              <option value="1">优先</option><option value="0">普通</option><option value="-1">靠后</option>
            </select>
            <button v-if="['running', 'queued'].includes(t.status)" class="btn small" @click="actVideo(t, 'pause')">暂停</button>
          <button v-if="['paused', 'failed', 'canceled'].includes(t.status)" class="btn primary small" @click="actVideo(t, 'resume')">
            {{ t.status === 'paused' ? '继续' : '重试' }}
          </button>
          <button v-if="['running', 'queued', 'paused', 'merging'].includes(t.status)" class="btn small danger" @click="actVideo(t, 'cancel')">取消</button>
          <button v-if="['done', 'exists', 'failed', 'canceled'].includes(t.status)" class="btn small" @click="actVideo(t, 'remove')">移除</button>
        </div>
      </div>

      <div v-if="['running', 'merging', 'paused'].includes(t.status)">
        <div class="progress-track" style="margin-bottom: 6px">
          <div class="progress-fill" :style="{ width: t.progress + '%' }"></div>
        </div>
        <div class="row spread hint">
          <span>{{ t.progress }}% · {{ fmtBytes(t.downloaded) }} / {{ fmtBytes(t.total) }}</span>
          <span>{{ fmtSpeed(t.speed) }} {{ fmtEta(t.eta) ? '· 剩余 ' + fmtEta(t.eta) : '' }}</span>
        </div>
      </div>

      <div v-if="t.error" style="color: var(--err); font-size: 12.5px; margin-top: 6px">{{ t.error }}</div>
      <div v-if="t.filepath && ['done', 'exists'].includes(t.status)" class="hint mono" style="margin-top: 6px; word-break: break-all">
        {{ t.filepath }}
      </div>
    </div>

    <!-- 网盘 / BT / Telegram 引擎任务 -->
    <template v-if="filteredPan.length">
      <div class="row spread" style="margin: 18px 0 10px">
        <span class="hint" style="font-weight: 600">网盘 / BT / Telegram 队列（{{ filteredPan.length }}）</span>
        <div class="row">
          <button class="btn small" @click="panBatch('pauseAll')">全部暂停</button>
          <button class="btn small" @click="panBatch('resumeAll')">全部继续</button>
          <button class="btn small" @click="panBatch('clearCompleted')">清理已完成</button>
        </div>
      </div>

      <div v-for="t in filteredPan" :key="'p-' + t.id" class="card">
        <div class="row spread task-head" style="margin-bottom: 8px; align-items: flex-start">
          <div style="flex: 1; min-width: 0">
            <div style="font-weight: 600; word-break: break-word">{{ t.name }}</div>
            <div class="row hint" style="margin-top: 4px">
              <span class="tag info">{{ t.provider }}</span>
              <span class="tag" :class="statusInfo(t.status).cls">{{ statusInfo(t.status).label }}</span>
            </div>
          </div>
          <div class="row">
            <select v-if="['queued','paused','running'].includes(t.status)" class="select" aria-label="任务优先级" :value="t.priority||0" @change="priority('pan',t,$event)">
              <option value="1">优先</option><option value="0">普通</option><option value="-1">靠后</option>
            </select>
            <button v-if="['running', 'queued'].includes(t.status)" class="btn small" @click="actPan(t, 'pause')">暂停</button>
            <button v-if="['paused', 'failed'].includes(t.status)" class="btn primary small" @click="actPan(t, 'resume')">继续</button>
            <button class="btn small danger" @click="actPan(t, 'remove')">移除</button>
          </div>
        </div>
        <div class="progress-track" style="margin-bottom: 6px">
          <div class="progress-fill" :class="{ done: t.status === 'completed', err: t.status === 'failed' }" :style="{ width: panPct(t) + '%' }"></div>
        </div>
        <div class="row spread hint">
          <span>{{ panPct(t) }}% · {{ fmtBytes(t.downloaded) }} / {{ fmtBytes(t.size) }}</span>
          <span>{{ fmtSpeed(t.speed) }} {{ fmtEta(t.eta) ? '· 剩余 ' + fmtEta(t.eta) : '' }}</span>
        </div>
        <div v-if="t.error" style="color: var(--err); font-size: 12.5px; margin-top: 6px">{{ t.error }}</div>
      </div>
    </template>

    <!-- Telegram Hub 任务（Telethon MTProto / 公开频道直链） -->
    <template v-if="filteredTgHub.length">
      <div class="row spread" style="margin: 18px 0 10px">
        <span class="hint" style="font-weight: 600">Telegram 下载（{{ filteredTgHub.length }}）</span>
      </div>
      <div v-for="t in filteredTgHub" :key="'tgh-' + t.id" class="card">
        <div class="row spread task-head" style="margin-bottom: 8px; align-items: flex-start">
          <div style="flex: 1; min-width: 0">
            <div style="font-weight: 600; word-break: break-word">{{ t.title || t.filename }}</div>
            <div class="row hint" style="margin-top: 4px">
              <span class="tag info">{{ t.source === 'public' ? 'TG 公开频道' : '我的频道与群组' }}</span>
              <span>{{ t.channel }}</span>
              <span class="tag" :class="statusInfo(t.status).cls">{{ statusInfo(t.status).label }}</span>
            </div>
          </div>
          <div class="row">
            <select v-if="['queued','paused','running'].includes(t.status)" class="select" aria-label="任务优先级" :value="t.priority||0" @change="priority('telegram',t,$event)">
              <option value="1">优先</option><option value="0">普通</option><option value="-1">靠后</option>
            </select>
            <button v-if="['running', 'queued'].includes(t.status)" class="btn small" @click="actTgHub(t, 'pause')">暂停</button>
            <button v-if="['paused', 'failed', 'canceled'].includes(t.status)" class="btn primary small" @click="actTgHub(t, 'resume')">继续</button>
            <button v-if="['running', 'queued', 'paused'].includes(t.status)" class="btn small danger" @click="actTgHub(t, 'cancel')">取消</button>
            <button v-if="['done', 'failed', 'canceled'].includes(t.status)" class="btn small" @click="actTgHub(t, 'remove')">移除</button>
          </div>
        </div>
        <div class="progress-track" style="margin-bottom: 6px">
          <div class="progress-fill" :class="{ done: t.status === 'done', err: t.status === 'failed' }" :style="{ width: t.progress + '%' }"></div>
        </div>
        <div class="row spread hint">
          <span>{{ t.progress }}% · {{ fmtBytes(t.downloaded) }} / {{ fmtBytes(t.total) }}</span>
          <span>{{ fmtSpeed(t.speed) }}</span>
        </div>
        <div v-if="t.error" style="color: var(--err); font-size: 12.5px; margin-top: 6px">{{ t.error }}</div>
        <div v-if="t.filepath && t.status === 'done'" class="hint mono" style="margin-top: 6px; word-break: break-all">
          {{ t.filepath }}<span v-if="t.sha256"> · SHA-256: {{ t.sha256.slice(0, 16) }}…</span>
        </div>
      </div>
    </template>
  </div>
</template>

<style scoped>
@media(max-width:650px){.task-head{flex-direction:column}.task-head>.row{flex-wrap:wrap}}
</style>
