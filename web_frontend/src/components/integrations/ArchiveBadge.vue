<script setup lang="ts">
import { api } from '../../api'
import { showToast } from '../../store'
import { computed, ref } from 'vue'
const props = defineProps<{ jobs: any[]; hid: number; title: string; video: boolean; exists: boolean }>()
const menu = ref<HTMLDialogElement>()
const failed = computed(() => props.jobs.some((j) => j.status === 'ARCHIVE_FAILED'))
const done = computed(() => props.jobs.every((j) => j.status === 'COMPLETED'))
function process(kind: string) {
  menu.value?.close()
  emit('process', kind)
}
const emit = defineEmits(['refresh', 'process'])
async function archive(path: string, body: any) {
  try {
    await api.post('/api/integrations/' + path, body)
    menu.value?.close()
    emit('refresh')
    showToast('已加入归档队列')
  } catch (e) {
    showToast((e as Error).message)
  }
}
async function copy(text: string) {
  try {
    await navigator.clipboard.writeText(text)
    showToast('已复制')
  } catch {
    window.prompt('复制远端路径或链接', text)
  }
}
</script>
<template>
  <span v-if="jobs.length" class="tag" :class="{ err: failed, ok: done }">{{
    failed ? '归档失败' : done ? '已归档' : '归档中'
  }}</span>
  <button
    class="btn icon-only"
    :aria-label="'更多操作 ' + title"
    aria-haspopup="dialog"
    @click.stop="menu?.showModal()"
  >
    •••
  </button>
  <dialog
    ref="menu"
    class="modal-card media-menu"
    :aria-label="title + ' 操作'"
    @click.stop="$event.target === menu && menu?.close()"
  >
    <div class="row spread">
      <strong>{{ title }}</strong>
      <button class="btn icon-only" aria-label="关闭操作" @click="menu?.close()">✕</button>
    </div>
    <template v-if="exists">
      <button v-if="video" class="nav-item" @click="process('trim')">快速裁剪</button>
      <button class="nav-item" @click="process('sidecar_nfo')">生成 NFO 与封面</button>
      <button class="nav-item" @click="process('sidecar_text')">导出文本</button>
      <button class="nav-item" @click="process('external_worker')">发送到外部处理器</button>
    </template>
    <button class="nav-item" @click="process('sidecar_cbz')">打包 CBZ</button>
    <div class="setting-row hint">归档与远端文件</div>
    <button v-if="!jobs.length" class="nav-item" @click="archive('history/' + hid + '/archive', {})">
      按规则归档
    </button>
    <div v-for="j in jobs" :key="j.id" class="hub-entry">
      <span class="setting-title"
        >{{ j.target }} ·
        {{
          j.status === 'COMPLETED' ? '已归档' : j.status === 'ARCHIVE_FAILED' ? '归档失败' : j.status
        }}</span
      >
      <span class="hint">{{ j.error_msg || j.remote_path }}</span>
      <template v-if="j.status === 'COMPLETED'">
        <a v-if="j.public_url" class="nav-item" :href="j.public_url" target="_blank" rel="noopener noreferrer"
          >在目标站打开 ↗</a
        >
        <button class="nav-item" @click="copy(j.remote_path)">复制路径</button>
        <button v-if="j.public_url" class="nav-item" @click="copy(j.public_url)">复制链接</button>
      </template>
      <button
        v-if="j.status === 'ARCHIVE_FAILED'"
        class="nav-item"
        @click="archive('retry', { ids: [j.id] })"
      >
        仅重试归档
      </button>
    </div>
  </dialog>
</template>
<style scoped>
.media-menu {
  width: min(360px, calc(100% - 32px));
  color: var(--text);
  box-shadow: var(--shadow);
  overflow-wrap: anywhere;
  padding: 16px;
}
.media-menu::backdrop {
  background: var(--scrim);
}
.media-menu strong {
  flex: 1;
  min-width: 0;
}
.nav-item {
  min-height: 40px;
  text-decoration: none;
}
</style>
