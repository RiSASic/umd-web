<script setup lang="ts">
import { api } from '../../api'
import { showToast } from '../../store'
defineProps<{ jobs: any[]; hid: number }>()
const emit = defineEmits(['refresh'])
async function archive(path: string, body: any) {
  try {
    await api.post('/api/integrations/' + path, body)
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
  <div @click.stop style="padding-top: 6px">
    <button v-if="!jobs.length" class="btn small" @click="archive('history/' + hid + '/archive', {})">
      按规则归档
    </button>
    <div v-for="j in jobs" :key="j.id" class="row" style="flex-wrap: wrap; gap: 5px">
      <span class="tag" :title="j.error_msg"
        >{{ j.status === 'COMPLETED' ? '已归档' : j.status === 'ARCHIVE_FAILED' ? '归档失败' : j.status }} ·
        {{ j.target }}</span
      >
      <template v-if="j.status === 'COMPLETED'">
        <a v-if="j.public_url" :href="j.public_url" target="_blank" rel="noopener noreferrer">在目标站打开</a>
        <button class="btn small" @click="copy(j.remote_path)">复制路径</button>
        <button v-if="j.public_url" class="btn small" @click="copy(j.public_url)">复制链接</button>
      </template>
      <button
        v-if="j.status === 'ARCHIVE_FAILED'"
        class="btn small"
        @click="archive('retry', { ids: [j.id] })"
      >
        仅重试归档
      </button>
    </div>
  </div>
</template>
