<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { api, fmtTime } from '../../api'
import { showToast, store } from '../../store'

const { section } = defineProps<{ section: string }>()
const root = '/api/integrations/'
const config = ref<any>({})
const editId = ref<number>()
const form = ref<any>({})
const authName = ref('Authorization'),
  authValue = ref('')
const ext = ref(''),
  presets = ref('')
const busy = ref(false),
  categories = ref<string[]>([])
const isRule = section === 'postprocess'
const worker = section === 'processors'
const path = isRule ? 'postprocess/rules' : section
const processor = computed(() => config.value.processors?.find((p: any) => p.id === form.value.processor_id))
function edit(item?: any) {
  authName.value = 'Authorization'
  authValue.value = ''
  ext.value = item?.allowed_exts_json?.join(', ') || ''
  presets.value = item?.presets_json?.join(', ') || ''
  editId.value = item?.id
  const defaults = isRule
    ? {
        priority: 100,
        match_partition_id: null,
        match_site: '',
        match_ext: '',
        enable_nfo: false,
        enable_cbz: false,
        enable_text_export: false,
        include_sidecars_in_archive: false,
        processor_id: null,
        processor_preset: '',
      }
    : worker
      ? {
          base_url: '',
          timeout_sec: 600,
          callback_mode: 'polling',
          output_subdir: 'processed',
          allow_private_net: false,
        }
      : {
          type: 'qbittorrent',
          base_url: '',
          default_category: '',
          default_save_path: '',
          default_tags: '',
          is_default_bt: false,
          allow_private_net: false,
        }
  form.value = { name: '', enabled: true, ...defaults }
  if (item)
    for (const k in form.value) {
      form.value[k] = typeof form.value[k] === 'boolean' ? Boolean(item[k]) : item[k]
    }
  if (!worker && !isRule) form.value.credentials = {}
}
async function load() {
  const nodes: any = await api.get(root + 'nodes')
  config.value = isRule ? { ...nodes, ...(await api.get<any>(root + 'postprocess')) } : nodes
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
function split(value: string) {
  return value
    .split(/[,，]/)
    .map((v) => v.trim())
    .filter(Boolean)
}
function save() {
  run(async () => {
    const data = { ...form.value }
    if (worker)
      Object.assign(data, {
        allowed_exts_json: split(ext.value),
        presets_json: split(presets.value),
        auth_header: authValue.value ? { [authName.value.trim()]: authValue.value } : {},
      })
    if (data.credentials)
      data.credentials = Object.fromEntries(Object.entries(data.credentials).filter(([, v]) => v))
    await api.post(root + path + (editId.value ? '?id=' + editId.value : ''), data)
    edit()
    await load()
    showToast('已保存')
  })
}
function test(id: number) {
  run(async () => {
    categories.value = []
    const result: any = await api.post(root + path + '/' + id + '/test', {})
    categories.value = Array.isArray(result.categories) ? result.categories : []
    showToast('连接成功')
  })
}
function remove(item: any) {
  if (confirm('删除节点「' + item.name + '」？'))
    run(async () => {
      await api.del(root + path + '/' + item.id)
      edit()
      await load()
    })
}
function limits() {
  run(async () => {
    await api.post(root + 'postprocess/limits', { max_concurrency: config.value.max_concurrency })
    showToast('并发上限已保存')
  })
}
edit()
onMounted(() => run(load))
</script>
<template>
  <div class="hub-group">
    <div v-if="isRule" class="hub-limits">
      <label
        >FFmpeg 并发上限
        <select class="select" v-model="config.max_concurrency">
          <option v-for="i in 4" :value="i" :key="i">{{ i }}</option>
        </select>
      </label>
      <button class="btn" :disabled="busy" @click="limits">保存并发上限</button>
    </div>
    <div class="empty-box" v-if="!config[isRule ? 'rules' : section]?.length">
      尚未添加{{ isRule ? '后处理规则' : worker ? '处理器' : '下载器' }}
    </div>
    <div v-for="item in config[isRule ? 'rules' : section]" :key="item.id" class="hub-entry">
      <div class="row">
        <b>{{ item.name }}</b>
        <span class="tag" :class="{ ok: item.enabled }">{{ item.enabled ? '已启用' : '已停用' }}</span>
        <span class="tag info" v-if="item.is_default_bt">BT 默认节点</span>
        <button class="btn small" @click="edit(item)">编辑</button>
        <button class="btn small" v-if="!isRule" :disabled="busy" @click="test(item.id)">测试连接</button>
        <button class="btn small danger" v-if="!isRule" :disabled="busy" @click="remove(item)">删除</button>
      </div>
      <div class="hint">
        {{
          isRule
            ? '优先级 ' +
              item.priority +
              ' · ' +
              (item.match_site || '全部站点') +
              ' · ' +
              (item.match_ext || '全部格式')
            : item.base_url
        }}
      </div>
    </div>
    <div v-if="categories.length" class="hint">服务端分类 · {{ categories.join(' / ') }}</div>
    <form class="hub-fields node" @submit.prevent="save">
      <b class="wide setting-title"
        >{{ editId ? '编辑' : '新增' }}{{ isRule ? '后处理规则' : worker ? '外部处理器' : '外部下载器' }}</b
      >
      <label>名称<input required class="input" v-model.trim="form.name" /></label>
      <label><input class="toggle" type="checkbox" v-model="form.enabled" /> 启用</label>
      <template v-if="isRule">
        <label>优先级<input class="input" type="number" v-model.number="form.priority" /></label>
        <label
          >分区<select class="select" v-model="form.match_partition_id">
            <option :value="null">全部分区</option>
            <option v-for="s in store.sections" :key="s.id" :value="s.id">{{ s.name }}</option>
          </select></label
        >
        <label>站点<input class="input" v-model.trim="form.match_site" placeholder="留空匹配全部" /></label>
        <label>扩展名<input class="input" v-model.trim="form.match_ext" placeholder="mp4" /></label>
        <div class="wide setting-title">处理内容</div>
        <label><input class="toggle" type="checkbox" v-model="form.enable_nfo" /> NFO 与封面</label>
        <label><input class="toggle" type="checkbox" v-model="form.enable_cbz" /> 图片打包 CBZ</label>
        <label><input class="toggle" type="checkbox" v-model="form.enable_text_export" /> 导出文本</label>
        <label
          ><input class="toggle" type="checkbox" v-model="form.include_sidecars_in_archive" /> 连同 Sidecar
          一起归档</label
        >
        <label
          >外部处理器<select
            class="select"
            v-model="form.processor_id"
            @change="form.processor_preset = processor?.presets_json[0] || ''"
          >
            <option :value="null">不使用</option>
            <option v-for="p in config.processors" :key="p.id" :value="p.id">{{ p.name }}</option>
          </select></label
        >
        <label v-if="processor"
          >预设<select class="select" v-model="form.processor_preset">
            <option v-if="!processor.presets_json.length" value="">默认</option>
            <option v-for="p in processor.presets_json" :key="p">{{ p }}</option>
          </select></label
        >
      </template>
      <template v-else>
        <label class="wide"
          >服务地址<input
            required
            type="url"
            class="input"
            v-model.trim="form.base_url"
            placeholder="https://…"
        /></label>
        <label class="wide"
          ><input class="toggle" type="checkbox" v-model="form.allow_private_net" />
          允许访问内网（仅限可信服务）</label
        >
        <div class="wide setting-title">连接与认证</div>
        <p class="hint wide">凭据加密保存。编辑时留空保留已有凭据。</p>
        <template v-if="worker">
          <label>鉴权头名称<input class="input" v-model="authName" /></label>
          <label
            >鉴权头值<input
              type="password"
              autocomplete="new-password"
              class="input"
              v-model="authValue"
              placeholder="Bearer …"
          /></label>
          <div class="wide setting-title">任务与回收</div>
          <label>支持的扩展名<input class="input" v-model="ext" placeholder="mp4,mkv" /></label>
          <label>预设列表<input class="input" v-model="presets" placeholder="用逗号分隔" /></label>
          <label
            >结果回收<select class="select" v-model="form.callback_mode">
              <option value="polling">轮询</option>
              <option value="webhook_callback">Webhook 回调</option>
            </select></label
          >
          <label
            >超时（秒）<input type="number" min="1" required class="input" v-model.number="form.timeout_sec"
          /></label>
          <label class="wide"
            >输出子目录<input required class="input" v-model.trim="form.output_subdir"
          /></label>
        </template>
        <template v-else>
          <label
            >类型<select class="select" v-model="form.type" @change="form.credentials = {}">
              <option value="qbittorrent">qBittorrent</option>
              <option value="aria2">Aria2</option>
            </select></label
          >
          <label
            ><input class="toggle" type="checkbox" v-model="form.is_default_bt" />
            磁力与种子默认委托到此节点</label
          >
          <template v-if="form.type === 'qbittorrent'">
            <label
              >用户名<input class="input" autocomplete="off" v-model="form.credentials.username"
            /></label>
            <label
              >密码<input
                type="password"
                autocomplete="new-password"
                class="input"
                v-model="form.credentials.password"
            /></label>
            <div class="wide setting-title">委托默认值</div>
            <label>默认分类<input class="input" v-model.trim="form.default_category" /></label>
            <label>默认标签<input class="input" v-model.trim="form.default_tags" /></label>
          </template>
          <label v-else
            >RPC Secret<input
              type="password"
              class="input"
              autocomplete="new-password"
              v-model="form.credentials.token"
          /></label>
          <label class="wide"
            >默认保存路径<input
              class="input"
              v-model.trim="form.default_save_path"
              placeholder="下载器内可见的路径"
          /></label>
        </template>
      </template>
      <div class="hub-footer">
        <button class="btn primary" :disabled="busy">保存</button>
        <button v-if="editId" type="button" class="btn" @click="edit()">取消编辑</button>
      </div>
    </form>
    <template v-if="section === 'downloaders'">
      <div class="row spread"><b>委托历史</b><button class="btn small" @click="run(load)">刷新</button></div>
      <div v-if="!config.delegated_tasks?.length" class="empty-box">暂无委托记录</div>
      <div v-for="d in config.delegated_tasks" :key="d.id" class="hub-entry">
        <div class="row">
          <span class="tag" :class="d.status === 'submitted' ? 'ok' : 'err'">{{ d.status }}</span>
          {{ d.title || '任务 #' + d.id }} · 节点 #{{ d.downloader_id }}
        </div>
        <div class="hint">{{ fmtTime(d.created_at) }} {{ d.error_msg || d.remote_ref }}</div>
      </div>
    </template>
  </div>
</template>
