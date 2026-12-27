<script setup lang="ts">
import { computed, ref } from 'vue'
import { api } from '../../api'
import { showToast, store } from '../../store'

const emit = defineEmits<{ local: [text: string]; submitted: [text: string] }>()
const root = '/api/integrations/'
const opened = ref(false),
  busy = ref(false),
  forward = ref(false)
const nodes = ref<any[]>([]),
  categories = ref<string[]>([])
const selected = ref<number>(),
  link = ref(''),
  torrent = ref<File>()
const category = ref(''),
  tags = ref(''),
  save_path = ref('')
const fileInput = ref<HTMLInputElement>()
const current = computed(() => nodes.value.find((n) => n.id === selected.value))
function reset() {
  categories.value = []
  category.value = tags.value = save_path.value = ''
}
async function open(text = '') {
  if (busy.value) return
  busy.value = true
  try {
    const data: any = await api.get(root + 'nodes')
    nodes.value = data.downloaders.filter((n: any) => n.enabled)
    const preferred = nodes.value.find((n) => n.is_default_bt)
    if (text && !nodes.value.length) return emit('local', text)
    link.value = text
    torrent.value = undefined
    reset()
    selected.value = (preferred || nodes.value[0])?.id
    forward.value = !text || Boolean(preferred)
    opened.value = true
  } catch (e) {
    showToast((e as Error).message)
  } finally {
    busy.value = false
  }
}
async function loadCategories() {
  busy.value = true
  try {
    const data: any = await api.post(root + 'downloaders/' + selected.value + '/test', {})
    categories.value = data.categories
    if (!categories.value.length) showToast('尚无分类')
  } catch (e) {
    showToast((e as Error).message)
  } finally {
    busy.value = false
  }
}
async function submit() {
  const text = link.value.trim()
  if (!forward.value) {
    opened.value = false
    return emit('local', text)
  }
  busy.value = true
  try {
    const file = torrent.value
    if (!text && !file) return showToast('请选择种子文件或输入链接')
    if (file && file.size > 12 * 1024 * 1024) return showToast('种子文件超过 12 MB')
    const payload: any = {
      downloader_id: selected.value,
      category: category.value,
      tags: tags.value,
      save_path: save_path.value,
    }
    if (file) {
      payload.title = file.name
      payload.torrent_base64 = await new Promise<string>((resolve, reject) => {
        const reader = new FileReader()
        reader.onload = () => resolve(String(reader.result).split(',')[1])
        reader.onerror = () => reject(new Error('无法读取文件'))
        reader.readAsDataURL(file)
      })
    } else payload.url = text
    await api.post(root + 'delegate', payload)
    opened.value = false
    emit('submitted', text)
    showToast('已委托至 ' + current.value?.name + '，可在外部下载器设置中查看历史')
  } catch (e) {
    showToast((e as Error).message)
  } finally {
    busy.value = false
  }
}
function clearFile() {
  torrent.value = undefined
  if (fileInput.value) fileInput.value.value = ''
}
function pickFile(event: Event) {
  torrent.value = (event.target as HTMLInputElement).files?.[0]
  forward.value = true
}
function settings() {
  opened.value = false
  store.settingsTab = 'integrations'
  store.settingsOpen = true
}
defineExpose({ open })
</script>
<template>
  <button class="chip" :disabled="busy" @click="open()">磁力 / 种子委托</button>
  <Teleport to="body">
    <div v-if="opened" class="overlay-mask" @click.self="!busy && (opened = false)">
      <form
        class="modal-card media-dialog"
        @keydown.esc="!busy && (opened = false)"
        role="dialog"
        aria-label="磁力 / 种子委托"
        @submit.prevent="submit"
      >
        <div class="row spread dialog-head">
          <b>磁力 / 种子委托</b>
          <button type="button" class="btn icon-only" :disabled="busy" @click="opened = false">✕</button>
        </div>
        <div class="dialog-body">
          <input v-if="!torrent" class="input" v-model="link" placeholder="magnet: 或 .torrent 链接" />
          <div v-if="!link" class="row">
            <input ref="fileInput" type="file" hidden accept=".torrent" @change="pickFile" />
            <button type="button" class="btn" @click="fileInput?.click()">
              {{ torrent ? '更换种子' : '选择种子文件' }}
            </button>
            <span class="hint">{{ torrent?.name || '.torrent · 最大 12 MB' }}</span>
            <button
              v-if="torrent"
              class="btn icon-only"
              type="button"
              aria-label="移除种子"
              @click="clearFile"
            >
              ×
            </button>
          </div>
          <label v-if="nodes.length"
            ><input type="checkbox" class="toggle" v-model="forward" :disabled="!!torrent" />
            转发至外部下载器</label
          >
          <button v-if="!nodes.length" type="button" class="btn" @click="settings">
            前往开放联动配置下载器
          </button>
          <template v-else-if="forward">
            <select class="select" v-model="selected" @change="reset" :disabled="busy">
              <option v-for="n in nodes" :value="n.id" :key="n.id">{{ n.name }} · {{ n.type }}</option>
            </select>
            <template v-if="current?.type === 'qbittorrent'">
              <div class="row">
                <input
                  class="input"
                  style="flex: 1"
                  v-model="category"
                  list="bt-category"
                  :placeholder="'分类 · ' + (current.default_category || '默认')"
                />
                <datalist id="bt-category"><option v-for="c in categories" :key="c" :value="c" /></datalist>
                <button type="button" class="btn small" :disabled="busy" @click="loadCategories">
                  读取分类
                </button>
              </div>
              <input
                class="input"
                v-model="tags"
                :placeholder="'标签 · ' + (current.default_tags || '默认')"
              />
            </template>
            <input
              class="input"
              v-model="save_path"
              :placeholder="'保存路径 · ' + (current?.default_save_path || '下载器默认')"
            />
          </template>
        </div>
        <div v-if="nodes.length" class="dialog-footer">
          <button type="button" class="btn ghost" :disabled="busy" @click="opened = false">取消</button>
          <button class="btn primary" :disabled="busy || (!torrent && !link.trim())">
            {{ forward ? '提交委托' : '在本地解析' }}
          </button>
        </div>
      </form>
    </div>
  </Teleport>
</template>
<style scoped>
form.media-dialog {
  max-width: 480px;
}
.dialog-body .row {
  flex-wrap: nowrap;
}
.dialog-body .row .btn {
  min-height: 36px;
}
</style>
