<script setup lang="ts">
import { onUnmounted, ref } from 'vue'
import { api, fmtBytes } from '../api'
import { showToast, store } from '../store'

const dialogs = ref<any[]>([])
const session = ref('')
const kind = ref('file')
const files = ref<any[]>([])
const picked = ref<string[]>([])
const busy = ref(false)
const done = ref(false)
let closed = false

function release() {
  if (session.value) api.panRpc('tgClose', {sessionId:session.value}).catch(()=>{})
  session.value = ''
  files.value = []
  picked.value = []
  done.value = false
}
onUnmounted(() => { closed = true; release() })

async function run(action:string, token='') {
  if (busy.value) return
  busy.value = true
  try {
    if (action === 'dialogs') {
      release()
      dialogs.value = await api.panRpc('tgDialogs', {kind:'private'}) || []
      if (!dialogs.value.length) showToast('没有可用的私聊')
      return
    }
    if (action === 'open') {
      release()
      if (!token) return
      session.value = (await api.panRpc('tgOpen', {token})).sessionId
      if (closed) return release()
    }
    const sessionId = session.value
    if (action === 'download') {
      const r = await api.panRpc('tgDownload', {sessionId, ids:picked.value, saveDir:store.settings.download_dir, platform:'Telegram'})
      showToast(r.duplicate ? '该批次已在队列中' : r.errors?.join(' · ') || '已添加 ' + r.added.length + ' 个附件')
      if (!r.errors?.length) picked.value = []
      return
    }
    if (action === 'kind') {
      files.value = []
      picked.value = []
      done.value = false
    }
    const r = await api.panRpc('tgScan', {sessionId, kind:kind.value, limit:30})
    files.value.push(...(r.items || []))
    done.value = r.done
  } catch(e) { showToast((e as Error).message) }
  finally { busy.value = false }
}
</script>
<template>
  <div class="card">
    <div class="row" style="flex-wrap:wrap">
      <button class="btn" :disabled="busy" @click="run('dialogs')">加载引擎账号私聊</button>
      <select v-if="dialogs.length" class="select" :disabled="busy" @change="run('open', ($event.target as HTMLSelectElement).value)">
        <option value="">选择私聊</option>
        <option v-for="d in dialogs" :key="d.token" :value="d.token">{{d.title}}</option>
      </select>
      <select v-model="kind" class="select" :disabled="busy" @change="session && run('kind')">
        <option v-for="(label,id) in {file:'文件',photo:'照片',video:'视频',audio:'音乐',voice:'语音',round:'视频消息',gif:'动图'}" :key="id" :value="id">{{label}}</option>
      </select>
    </div>
    <template v-if="session">
      <div class="file-tree">
        <label v-for="f in files" :key="f.id" class="file-row">
          <input type="checkbox" v-model="picked" :value="f.id" />{{f.name}} · {{fmtBytes(f.size)}}
        </label>
      </div>
      <div class="row" style="flex-wrap:wrap">
        <button v-if="!done" class="btn" :disabled="busy" @click="run('more')">加载更多</button>
        <button class="btn" @click="picked = picked.length===files.length ? [] : files.map(f=>f.id)">全选 / 清空</button>
        <button class="btn primary" :disabled="busy || !picked.length" @click="run('download')">下载所选 ({{picked.length}})</button>
      </div>
    </template>
  </div>
</template>
