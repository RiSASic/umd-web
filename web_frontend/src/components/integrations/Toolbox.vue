<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { api, fmtDur, fmtBytes, type HistoryItem } from '../../api'
import { showToast, store } from '../../store'

const props = defineProps<{ selection: HistoryItem[] }>()
const emit = defineEmits<{ refresh: [] }>()
const root = '/api/integrations/media/'
const labels: Record<string, string> = {
  merge: '合并视频',
  trim: '快速裁剪',
  sidecar_nfo: '生成 NFO',
  sidecar_cbz: '打包 CBZ',
  sidecar_text: '导出文本',
  external_worker: '发送到外部处理器',
  jobs: '后处理任务',
}
const states: Record<string, string> = {
  queued: '排队中',
  running: '处理中',
  cancelling: '取消中',
  publishing: '登记中',
  completed: '已完成',
  cancelled: '已取消',
  failed: '失败',
}
const mode = ref(''),
  busy = ref(false),
  items = ref<HistoryItem[]>([])
const form = ref<any>({}),
  compatible = ref<boolean>(),
  drag = ref(-1)
const processors = ref<any[]>([]),
  jobs = ref<any[]>([])
const video = ref<HTMLVideoElement>()
const processor = computed(() => processors.value.find((p) => p.id === form.value.processor_id))
const isVideo = (it: HistoryItem) => /\.(mp4|webm|mkv|mov|m4v|avi|ts|flv|mpeg|mpg)$/i.test(it.filepath || '')
const active = (job: any) => ['queued', 'running', 'publishing', 'cancelling'].includes(job.status)
const pending = computed(() => jobs.value.filter(active).length)
async function refresh() {
  const next: any[] = await api.get(root + 'jobs')
  if (
    next.some((j) => j.status === 'completed' && jobs.value.some((prev) => prev.id === j.id && active(prev)))
  )
    emit('refresh')
  jobs.value = next
}
async function run(fn: () => Promise<void>) {
  busy.value = true
  try {
    await fn()
  } catch (e) {
    showToast((e as Error).message)
  } finally {
    busy.value = false
  }
}
let timer: number
onMounted(() => {
  refresh().catch(() => {})
  timer = window.setInterval(() => {
    if (!busy.value && (mode.value === 'jobs' || pending.value)) refresh().catch(() => {})
  }, 1400)
})
onUnmounted(() => clearInterval(timer))
function open(kind: string, source = props.selection, at = 0) {
  if (busy.value) return
  if (!['jobs', 'sidecar_cbz'].includes(kind) && source.some((it) => !it.exists))
    return showToast('请仅选择本地存在的媒体')
  items.value = [...source]
  mode.value = kind
  const title = (source[0]?.filepath || 'video')
    .split('/')
    .pop()!
    .replace(/\.[^.]+$/, '')
  form.value = {
    filename: title + (kind === 'merge' ? '-merged' : '-trim') + '.mp4',
    partition_id: source[0]?.section_id || null,
    auto_archive: true,
    delete_sources: false,
    reencode: false,
    precise: false,
    crf: 23,
    preset: 'veryfast',
    start_sec: at,
    end_sec: null,
    comic_info: true,
    text_format: 'md',
    processor_id: null,
  }
  compatible.value = undefined
  if (kind === 'merge') checkClips()
  if (kind === 'external_worker')
    run(async () => {
      const result: any = await api.get('/api/integrations/nodes')
      processors.value = result.processors.filter((p: any) => p.enabled)
      form.value.processor_id = processors.value[0]?.id
      pickPreset()
    })
  if (kind === 'jobs') run(refresh)
}
function pickPreset() {
  form.value.preset = processor.value?.presets_json?.[0] || ''
}
const metadata = ref<Record<number, string>>({})
function readClip(id: number, event: Event) {
  const clip = event.target as HTMLVideoElement
  metadata.value[id] = [
    clip.videoWidth && clip.videoWidth + '×' + clip.videoHeight,
    Number.isFinite(clip.duration) && fmtDur(clip.duration),
  ]
    .filter(Boolean)
    .join(' · ')
}
function checkClips() {
  compatible.value = undefined
  form.value.reencode = false
  run(async () => {
    const result: any = await api.post(root + 'check', { input_ids: items.value.map((i) => i.id) })
    compatible.value = result.compatible
  })
}
function removeClip(i: number) {
  if (busy.value || items.value.length <= 2) return
  items.value.splice(i, 1)
  checkClips()
}
function move(from: number, to: number) {
  if (from >= 0 && to >= 0 && from < items.value.length && to < items.value.length)
    items.value.splice(to, 0, ...items.value.splice(from, 1))
}
function trimReady() {
  if (!video.value) return
  form.value.end_sec = Number(video.value.duration.toFixed(3))
  video.value.currentTime = form.value.start_sec
}
function point(field: string) {
  if (video.value) form.value[field] = Number(video.value.currentTime.toFixed(3))
}
function submit() {
  run(async () => {
    const f = form.value
    const input_ids = items.value.map((it) => it.id)
    if (
      mode.value === 'merge' &&
      f.delete_sources &&
      !confirm('完成校验并登记新文件后，将永久删除所选原分段。继续？')
    )
      return
    if (mode.value === 'trim' && f.end_sec <= f.start_sec) return showToast('结束时间必须晚于开始时间')
    const data: any = { input_ids }
    if (['merge', 'trim'].includes(mode.value)) {
      const keys = [
        'filename',
        'partition_id',
        'crf',
        'preset',
        'auto_archive',
        ...(mode.value === 'merge' ? ['delete_sources', 'reencode'] : ['start_sec', 'end_sec', 'precise']),
      ]
      for (const key of keys) if (f[key] != null) data[key] = f[key]
      await api.post(root + mode.value, data)
    } else {
      data.job_type = mode.value
      if (mode.value === 'external_worker')
        Object.assign(data, { processor_id: f.processor_id, preset: f.preset })
      if (mode.value === 'sidecar_text') data.text_format = f.text_format
      if (mode.value === 'sidecar_cbz') data.comic_info = f.comic_info
      await api.post(root + input_ids[0] + '/postprocess', data)
    }
    mode.value = 'jobs'
    showToast('已加入后处理队列')
    await refresh()
    if (!pending.value) emit('refresh')
  })
}
async function cancel(id: string) {
  await api.post(root + 'jobs/' + id + '/cancel', {})
  await refresh()
}
defineExpose({ open })
</script>
<template>
  <button
    v-if="selection.length >= 2 && selection.every(isVideo)"
    class="btn primary small"
    @click="open('merge')"
  >
    合并视频
  </button>
  <button v-if="selection.length === 1 && isVideo(selection[0])" class="btn small" @click="open('trim')">
    快速裁剪
  </button>
  <template v-if="selection.length">
    <button v-if="selection.length === 1" class="btn small" @click="open('sidecar_nfo')">生成 NFO</button>
    <button v-if="selection.length === 1" class="btn small" @click="open('sidecar_text')">导出文本</button>
    <button class="btn small" @click="open('sidecar_cbz')">打包 CBZ</button>
    <button class="btn small" @click="open('external_worker')">发送到外部处理器</button>
  </template>
  <button class="btn small" @click="open('jobs')">后处理任务{{ pending ? ' · ' + pending : '' }}</button>
  <Teleport to="body">
    <div
      v-if="mode"
      class="overlay-mask"
      @click.self="!busy && (mode = '')"
      @keydown.esc="!busy && (mode = '')"
    >
      <form
        class="modal-card media-dialog tool"
        role="dialog"
        aria-modal="true"
        :aria-label="labels[mode]"
        @submit.prevent="submit"
      >
        <div class="row spread dialog-head">
          <b>{{ labels[mode] }}</b
          ><button class="btn icon-only" type="button" aria-label="关闭" :disabled="busy" @click="mode = ''">
            ✕
          </button>
        </div>
        <div class="dialog-body">
          <template v-if="mode === 'jobs'">
            <div v-if="!jobs.length" class="empty-box">暂无后处理任务</div>
            <div v-for="j in jobs" :key="j.id" class="hub-entry">
              <div class="row">
                <strong>{{ labels[j.job_type] }}</strong
                ><span
                  class="tag"
                  :class="{ ok: j.status === 'completed', err: j.status === 'failed', accent: active(j) }"
                  >{{ states[j.status] || j.status }}</span
                >
                <span class="hint">{{ Math.round(j.progress || 0) }}%</span>
                <button
                  v-if="['queued', 'running'].includes(j.status)"
                  type="button"
                  class="btn small"
                  :disabled="busy"
                  @click="run(() => cancel(j.id))"
                >
                  取消任务
                </button>
              </div>
              <div
                class="progress-track"
                role="progressbar"
                :aria-valuenow="j.progress"
                :aria-label="labels[j.job_type]"
              >
                <div
                  class="progress-fill"
                  :class="{ done: j.status === 'completed', err: j.status === 'failed' }"
                  :style="{ width: j.progress + '%' }"
                ></div>
              </div>
              <div class="hint">#{{ j.id }}</div>
              <div v-if="j.error_msg" style="color: var(--err)">{{ j.error_msg }}</div>
              <div class="hint" v-if="j.status === 'completed'">
                {{ JSON.parse(j.output_files_json || '[]').join(' · ') }}
              </div>
            </div>
          </template>
          <template v-else>
            <template v-if="mode === 'merge'">
              <div class="hint">拖动分段或使用箭头排序，第一段排在最前。</div>
              <div
                v-for="(it, i) in items"
                :key="it.id"
                class="clip row"
                draggable="true"
                @dragstart="drag = i"
                @dragend="drag = -1"
                @dragover.prevent
                @drop.prevent="move(drag, i)"
              >
                <svg width="12" height="18" viewBox="0 0 12 18" aria-hidden="true" fill="currentColor">
                  <circle
                    v-for="n in 6"
                    :key="n"
                    :cx="n % 2 ? 3 : 9"
                    :cy="3 + Math.floor((n - 1) / 2) * 6"
                    r="1.4"
                  />
                </svg>
                <span class="tag">{{ i + 1 }}</span>
                <div class="clip-name">
                  <div :title="it.filepath">{{ it.filepath?.split('/').pop() }}</div>
                  <div class="hint">{{ metadata[it.id] || it.quality || fmtBytes(it.size) }}</div>
                  <video
                    v-if="
                      !metadata[it.id] &&
                      items
                        .filter((item) => !metadata[item.id])
                        .slice(0, 2)
                        .includes(it)
                    "
                    hidden
                    @error="metadata[it.id] = it.quality || fmtBytes(it.size)"
                    preload="metadata"
                    :src="'/api/files/' + it.id"
                    @loadedmetadata="readClip(it.id, $event)"
                  />
                </div>
                <button
                  type="button"
                  class="btn icon-only"
                  aria-label="上移"
                  :disabled="!i"
                  @click="move(i, i - 1)"
                >
                  ↑
                </button>
                <button
                  type="button"
                  class="btn icon-only"
                  aria-label="下移"
                  :disabled="i === items.length - 1"
                  @click="move(i, i + 1)"
                >
                  ↓
                </button>
                <button
                  type="button"
                  class="btn icon-only danger"
                  aria-label="移除分段"
                  title="至少保留两个分段"
                  :disabled="busy || items.length <= 2"
                  @click="removeClip(i)"
                >
                  ×
                </button>
              </div>
              <div v-if="compatible === undefined" class="hint">
                {{ busy ? '正在检查音视频规格…' : '检测失败，请关闭后重试' }}
              </div>
              <div v-else-if="compatible" class="media-notice">规格一致，将无损拼接。</div>
              <label v-else class="media-notice"
                ><input type="checkbox" class="toggle" v-model="form.reencode" required />
                规格不一致，同意统一分辨率、帧率及音频规格后重编码</label
              >
              <label
                ><input type="checkbox" class="toggle" v-model="form.delete_sources" />
                合并校验通过后删除原分段</label
              >
            </template>
            <template v-else-if="mode === 'trim'">
              <video
                ref="video"
                controls
                playsinline
                preload="metadata"
                :src="'/api/files/' + items[0].id"
                @loadedmetadata="trimReady"
              />
              <div v-for="field in ['start_sec', 'end_sec']" :key="field" class="row cut-point">
                <label
                  >{{ field === 'start_sec' ? '开始' : '结束' }}（秒）
                  <input
                    required
                    type="number"
                    min="0"
                    step="0.001"
                    class="input"
                    style="width: 108px"
                    v-model.number="form[field]"
                  />
                </label>
                <button type="button" class="btn small" @click="point(field)">取当前时间</button>
              </div>
              <div class="row" role="group" aria-label="裁剪方式">
                <button
                  v-for="(label, i) in ['无损快速裁剪', '精准帧裁剪']"
                  :key="i"
                  type="button"
                  class="chip"
                  :class="{ on: form.precise === !!i }"
                  :aria-pressed="form.precise === !!i"
                  @click="form.precise = !!i"
                >
                  {{ label }}
                </button>
              </div>
              <div class="hint">
                {{ form.precise ? '重新编码以精确定位切点' : '直接复制音视频流，起点对齐关键帧' }}
              </div>
            </template>
            <template v-if="mode === 'merge' || mode === 'trim'">
              <div v-if="form.reencode || form.precise" class="field-pair">
                <label
                  >CRF <input type="number" min="0" max="51" class="input" v-model.number="form.crf" required
                /></label>
                <label
                  >编码速度
                  <select class="select" v-model="form.preset">
                    <option v-for="p in ['ultrafast', 'veryfast', 'fast', 'medium', 'slow']" :key="p">
                      {{ p }}
                    </option>
                  </select></label
                >
              </div>
              <label>输出文件名<input class="input block" required v-model.trim="form.filename" /></label>
              <label
                >目标分区<select class="select block" v-model="form.partition_id">
                  <option :value="null">沿用首条分区</option>
                  <option v-for="s in store.sections" :key="s.id" :value="s.id">{{ s.name }}</option>
                </select></label
              >
              <label
                ><input type="checkbox" class="toggle" v-model="form.auto_archive" />
                {{ mode === 'trim' ? '裁剪' : '合并' }}后自动触发归档规则</label
              >
            </template>
            <template v-else>
              <div class="hint">已选择 {{ items.length }} 个文件</div>
              <label v-if="mode === 'sidecar_cbz'"
                ><input type="checkbox" class="toggle" v-model="form.comic_info" /> 内嵌 ComicInfo.xml</label
              >
              <select v-if="mode === 'sidecar_text'" class="select" v-model="form.text_format">
                <option value="md">Markdown</option>
                <option value="txt">纯文本</option>
              </select>
              <template v-if="mode === 'external_worker'">
                <div v-if="!processors.length" class="hint">请先在设置 → 开放联动中启用外部处理器。</div>
                <select v-else class="select" v-model="form.processor_id" @change="pickPreset">
                  <option v-for="p in processors" :value="p.id" :key="p.id">{{ p.name }}</option>
                </select>
                <label v-if="processor?.presets_json.length"
                  >预设
                  <select class="select" v-model="form.preset">
                    <option v-for="p in processor.presets_json" :key="p">{{ p }}</option>
                  </select>
                </label>
              </template>
            </template>
          </template>
        </div>
        <div class="dialog-footer" v-if="mode !== 'jobs'">
          <button class="btn ghost" type="button" :disabled="busy" @click="mode = ''">取消</button>
          <button
            class="btn primary"
            :disabled="
              busy ||
              (mode === 'merge' && compatible === undefined) ||
              (mode === 'external_worker' && !processor)
            "
          >
            开始处理
          </button>
        </div>
      </form>
    </div>
  </Teleport>
</template>
<style scoped>
.clip {
  flex-wrap: nowrap;
  gap: 4px;
  background: var(--subtle);
  border-radius: 10px;
  padding: 8px;
  cursor: grab;
}
.clip svg {
  color: var(--text3);
  flex: none;
}
.clip .tag {
  background: var(--surface);
}
.clip-name {
  flex: 1;
  min-width: 0;
  font-size: 13px;
}
.clip-name > div {
  overflow: hidden;
  white-space: nowrap;
  text-overflow: ellipsis;
}
.clip .btn {
  flex: none;
}
video:not([hidden]) {
  width: 100%;
  max-height: 40dvh;
  border-radius: 10px;
  background: var(--subtle);
}
.cut-point {
  justify-content: space-between;
  flex-wrap: nowrap;
}
.cut-point label {
  display: flex;
  align-items: center;
  gap: 8px;
}
.cut-point label .input {
  margin: 0;
}
.cut-point .btn {
  min-height: 36px;
}
.hub-entry .row .btn {
  margin-left: auto;
}
@media (max-width: 760px) {
  .cut-point .btn {
    min-height: 44px;
  }
  .clip .tag {
    padding-inline: 5px;
  }
}
</style>
