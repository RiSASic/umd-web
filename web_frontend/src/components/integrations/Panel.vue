<script setup lang="ts">
import Nodes from './Nodes.vue'
import { onMounted, onUnmounted, ref } from 'vue'
import { api, fmtBytes, fmtTime } from '../../api'
import { showToast, store } from '../../store'
const root = '/api/integrations/'
const scopes = ['stats:read', 'tasks:read', 'tasks:write', 'archive:write']
const events = [
  'download.completed',
  'download.failed',
  'archive.completed',
  'archive.failed',
  'postprocess.completed',
  'postprocess.failed',
  'delegation.submitted',
]
const cfg = ref<any>(),
  jobs = ref<any[]>([]),
  selected = ref<number[]>([])
const section = ref('keys'),
  key = ref(''),
  name = ref(''),
  perms = ref(['stats:read'])
const target = ref<any>({
  name: '',
  type: 'openlist',
  auth_mode: 'token',
  base_url: '',
  public_url: '',
  default_path: '/',
  credentials: {},
  allow_lan: false,
  max_concurrency: 1,
  speed_limit_kbps: 0,
  mode: 'copy',
  as_task: true,
})
const rule = ref<any>({
  name: '',
  target_id: null,
  priority: 100,
  match_partition_id: null,
  match_site: '',
  match_ext: '',
  path_template: '{partition}/{YYYY-MM}',
  local_policy: 'keep',
  conflict_policy: 'skip',
})
const act = ref<any>({})
const headers = ref(''),
  body = ref('')
const browser = ref<any>(),
  folderName = ref('')
const editing = ref<number | null>(null)
function edit(item: any) {
  const { id, enabled, options_json, ...fields } = item
  editing.value = id
  if (section.value === 'targets') target.value = { ...fields, ...JSON.parse(options_json), credentials: {} }
  if (section.value === 'rules') rule.value = fields
}
const tabs: Record<string, string> = {
  keys: 'API 密钥',
  targets: '存储节点',
  rules: '路由规则',
  postprocess: '后处理规则',
  processors: '外部处理器',
  downloaders: '外部下载器',
  actions: '事件动作',
  jobs: '归档与投递',
}
function preset(kind: string) {
  let url = 'https://example.org/webhook',
    h: Record<string, string> = {},
    b: any = Object.fromEntries(
      ['event', 'task_id', 'title', 'file_path', 'remote_path', 'public_url', 'partition', 'site'].map(
        (k) => [k, '{{' + k + '}}'],
      ),
    )
  if (kind === 'Jellyfin') {
    url = 'http://jellyfin:8096/Library/Refresh'
    h = { 'X-Emby-Token': 'YOUR_TOKEN' }
    b = null
  }
  if (kind === 'Komga') {
    url = 'http://komga:25600/api/v1/libraries/{library_id}/scan'
    h = { Authorization: 'Basic YOUR_BASE64' }
    b = null
  }
  if (kind === 'Bark') {
    url = 'https://api.day.app/push'
    b = { device_key: 'YOUR_KEY', title: '{{event}}', body: '{{title}} {{remote_path}}' }
  }
  act.value = {
    name: kind,
    url,
    method: 'POST',
    events: ['archive.completed'],
    match_partition_id: null,
    allow_lan: false,
    timeout_sec: 10,
  }
  headers.value = JSON.stringify(h, null, 2)
  body.value = JSON.stringify(b, null, 2)
}
preset('Webhook / n8n')
async function run(fn: () => Promise<any>) {
  try {
    await fn()
  } catch (e) {
    showToast((e as Error).message)
  }
}
async function load() {
  cfg.value = await api.get(root + 'config')
  jobs.value = await api.get(root + 'jobs')
}
async function save(path: string, data: any) {
  const replace = (path === 'targets' || path === 'rules') && editing.value
  if (
    path === 'rules' &&
    (data.local_policy === 'delete_after_verify' || data.conflict_policy === 'overwrite') &&
    !confirm('此规则允许删除源文件或覆盖目标文件。确认启用？')
  )
    return
  const r: any = await api.post(root + path + (replace ? '?id=' + editing.value : ''), data)
  if (replace) editing.value = null
  if (path === 'keys') key.value = r.key
  if (path === 'targets') target.value.credentials = {}
  if (path === 'actions') preset('Webhook / n8n')
  await load()
  showToast('已保存')
}
function browse(id: number, path = '/', op = 'browse') {
  run(async () => {
    const r: any = await api.post(root + 'targets/' + id + '/' + op, { path })
    browser.value = { id, ...r }
    folderName.value = ''
    if (op === 'test') showToast('连接成功')
  })
}
let timer: number
onMounted(() => {
  run(load)
  timer = window.setInterval(() => {
    if (section.value === 'jobs') run(load)
  }, 4000)
})
onUnmounted(() => clearInterval(timer))
function openTab(id: string) {
  section.value = String(id)
  key.value = ''
  editing.value = null
  run(load)
}
function useFolder(item: any) {
  edit(item)
  target.value.default_path = browser.value.path
}
function changeType() {
  target.value.credentials = {}
  target.value.auth_mode =
    target.value.type === 'local' ? 'none' : target.value.type === 'webdav' ? 'basic' : 'token'
  target.value.base_url = ''
}
</script>
<template>
  <div class="hub" v-if="cfg">
    <div class="hub-nav" role="navigation" aria-label="联动设置">
      <button
        v-for="(label, id) in tabs"
        :key="id"
        class="nav-item"
        :aria-current="section === id ? 'page' : undefined"
        :class="{ active: section === id }"
        @click="openTab(String(id))"
      >
        {{ label }}
      </button>
    </div>
    <Nodes
      v-if="['processors', 'downloaders', 'postprocess'].includes(section)"
      :key="section"
      :section="section"
    />
    <div v-if="Array.isArray(cfg[section]) && !cfg[section].length && section !== 'jobs'" class="empty-box">
      暂无{{ tabs[section] }}，可在下方添加
    </div>
    <div v-for="item in cfg[section] || []" :key="item.id" class="hub-entry">
      <div class="row">
        <strong>{{ item.name }} · #{{ item.id }}</strong
        ><span class="tag" :class="{ ok: item.enabled }">{{ item.enabled ? '已启用' : '已停用' }}</span>
        <span class="hint"
          >{{ item.type || item.method || item.key_prefix || '节点 #' + item.target_id }}
        </span>
        <button
          v-if="section === 'keys' && item.enabled"
          class="btn small danger"
          @click="
            run(async () => {
              await api.del(root + 'keys/' + item.id)
              await load()
            })
          "
        >
          吊销
        </button>
        <button
          v-else-if="section !== 'keys'"
          class="btn small"
          @click="run(() => save('toggle/' + section + '/' + item.id, { enabled: !item.enabled }))"
        >
          {{ item.enabled ? '停用' : '启用' }}
        </button>
        <button v-if="['targets', 'rules'].includes(section)" class="btn small" @click="edit(item)">
          编辑
        </button>
      </div>
      <div class="hint" v-if="section === 'keys'">
        {{ JSON.parse(item.scopes_json).join(' · ') }} · 最近使用
        {{ item.last_used_at ? fmtTime(item.last_used_at) : '从未' }}
      </div>
      <div class="hint" v-if="section === 'rules'">
        优先级 {{ item.priority }} · {{ item.match_site || '全部站点' }} ·
        {{ item.match_ext || '全部扩展名' }} · {{ item.path_template }} · {{ item.local_policy }} /
        {{ item.conflict_policy }}
      </div>
      <div class="hint" v-if="section === 'actions'">
        {{ JSON.parse(item.events_json).join(' · ') }} {{ item.last_status }} {{ item.last_error }}
      </div>
      <template v-if="section === 'targets'">
        <div class="row">
          <span class="hint">{{ item.base_url }} · {{ item.default_path }}</span>
          <button class="btn small" @click="browse(item.id, '/', 'test')">测试连接</button>
          <button class="btn small" @click="browse(item.id, item.default_path)">浏览目录</button>
        </div>
        <div v-if="browser?.id === item.id">
          <div class="row">
            <button
              class="btn small"
              @click="browse(item.id, browser.path.split('/').slice(0, -1).join('/') || '/')"
            >
              上一级</button
            >{{ browser.path }}
            <button class="btn small" @click="useFolder(item)">设为默认目录并编辑节点</button>
            <button
              v-for="f in browser.folders"
              :key="f"
              class="btn small folder"
              @click="browse(item.id, browser.path + '/' + f)"
            >
              📁 {{ f }}
            </button>
          </div>
          <div class="row">
            <input class="input" v-model="folderName" placeholder="新目录名" /><button
              class="btn small"
              :disabled="!folderName"
              @click="browse(item.id, browser.path + '/' + folderName, 'mkdir')"
            >
              新建目录
            </button>
          </div>
        </div>
      </template>
    </div>
    <button class="btn small" v-if="editing" @click="editing = null">退出编辑 #{{ editing }}</button>
    <div v-if="section === 'keys'" class="hub-group">
      <div class="setting-title">签发 API 密钥</div>
      <div class="hint">密钥仅展示一次 · <a href="/api/v1/openapi.json" target="_blank">OpenAPI</a></div>
      <label>密钥名称<input class="input" placeholder="例如 Homepage" v-model="name" /></label>
      <div class="setting-title">访问权限</div>
      <div class="field-pair">
        <label v-for="s in scopes" :key="s"
          ><input type="checkbox" :value="s" v-model="perms" /> {{ s }}</label
        >
      </div>
      <div class="hub-footer">
        <button
          class="btn primary"
          :disabled="!name || !perms.length"
          @click="run(() => save('keys', { name, scopes: perms }))"
        >
          签发密钥
        </button>
      </div>
      <input
        v-if="key"
        class="input"
        readonly
        :value="key"
        @focus="($event.target as HTMLInputElement).select()"
      />
    </div>
    <div v-if="section === 'targets'" class="hub-group">
      <div class="setting-title">
        {{ editing ? '编辑 #' + editing + ' · 请重新填写凭据' : '新增存储节点' }}
      </div>
      <label>节点名称<input class="input" v-model="target.name" placeholder="节点名称" /></label>
      <div class="field-pair">
        <label
          >存储类型<select class="select" v-model="target.type" @change="changeType()">
            <option>openlist</option>
            <option>webdav</option>
            <option>local</option>
          </select></label
        >
        <label
          >{{ target.type === 'local' ? '存储模式' : '认证方式' }}
          <select
            v-if="target.type !== 'local'"
            class="select"
            v-model="target.auth_mode"
            @change="target.credentials = {}"
          >
            <option>token</option>
            <option v-if="target.type === 'openlist'">password</option>
            <template v-else
              ><option>basic</option>
              <option>none</option></template
            >
          </select>
          <select v-else class="select" v-model="target.mode">
            <option>copy</option>
            <option>hardlink</option>
            <option>move</option>
          </select></label
        >
      </div>
      <input
        class="input"
        v-model="target.base_url"
        :placeholder="target.type === 'local' ? '/downloads/library' : '服务地址（含 WebDAV 根路径）'"
      />
      <input
        v-if="target.auth_mode === 'token'"
        class="input"
        type="password"
        v-model="target.credentials.token"
        placeholder="Token"
      />
      <template v-if="['password', 'basic'].includes(target.auth_mode)"
        ><input class="input" v-model="target.credentials.username" placeholder="账号" /><input
          class="input"
          type="password"
          v-model="target.credentials.password"
          placeholder="密码"
      /></template>
      <label v-if="target.type !== 'local'"
        ><input class="toggle" type="checkbox" v-model="target.allow_lan" /> 允许访问内网（仅可信节点）</label
      >
      <label v-if="target.type === 'openlist'"
        ><input class="toggle" type="checkbox" v-model="target.as_task" /> As-Task 远端异步转存</label
      >
      <div v-if="target.type === 'local' && target.mode === 'move'" class="hint">
        移动须绑定「校验成功后删除本地」规则。
      </div>
      <div class="setting-title">目录与传输</div>
      <label>默认目录<input class="input" v-model="target.default_path" /></label>
      <input class="input" v-model="target.public_url" placeholder="公开访问前缀（可选，请勿包含密钥）" />
      <div class="field-pair">
        <label
          >节点并发<input
            class="input"
            type="number"
            min="1"
            max="8"
            v-model.number="target.max_concurrency" /></label
        ><label
          >限速 KB/s · 0 不限<input
            class="input"
            type="number"
            min="0"
            v-model.number="target.speed_limit_kbps"
        /></label>
      </div>
      <div class="hub-footer">
        <button class="btn primary" @click="run(() => save('targets', target))">
          {{ editing ? '更新节点' : '添加节点' }}
        </button>
      </div>
    </div>
    <div v-if="section === 'rules'" class="hub-group">
      <div class="hub-limits">
        <label
          >全局归档并发<input
            class="input"
            type="number"
            min="1"
            max="8"
            v-model.number="cfg.limits.concurrency" /></label
        ><label
          >总限速 KB/s<input
            class="input"
            type="number"
            min="0"
            v-model.number="cfg.limits.speed_limit_kbps" /></label
        ><button class="btn" @click="run(() => save('limits', cfg.limits))">保存限额</button>
      </div>
      <div class="setting-title">{{ editing ? '编辑规则' : '新增规则' }} · 优先级数字小的先匹配</div>
      <input class="input" v-model="rule.name" placeholder="规则名称" />
      <div class="field-pair">
        <label
          >归档节点<select class="select" v-model="rule.target_id">
            <option :value="null">选择归档节点</option>
            <option v-for="t in cfg.targets" :key="t.id" :value="t.id">{{ t.name }}</option>
          </select></label
        ><label>优先级<input class="input" type="number" v-model.number="rule.priority" /></label>
      </div>
      <div class="field-pair">
        <input class="input" v-model="rule.match_site" placeholder="站点（空为全部）" /><input
          class="input"
          v-model="rule.match_ext"
          placeholder="扩展名，如 mp4"
        />
      </div>
      <label>目录模板<input class="input" v-model="rule.path_template" /></label>
      <div class="hint">{partition} {site} {title} {artist} {album} {YYYY-MM}</div>
      <div class="field-pair">
        <label
          >本地策略<select class="select" v-model="rule.local_policy">
            <option value="keep">保留本地</option>
            <option value="staging_only">仅清临时副本</option>
            <option value="delete_after_verify">校验成功后删除本地</option>
          </select></label
        ><label
          >同名策略<select class="select" v-model="rule.conflict_policy">
            <option>skip</option>
            <option>rename_suffix</option>
            <option>overwrite</option>
          </select></label
        >
      </div>
    </div>
    <div v-if="section === 'actions'" class="hub-group">
      <div class="row">
        <button
          v-for="p in ['Jellyfin', 'Komga', 'Webhook / n8n', 'Bark']"
          :key="p"
          class="chip"
          @click="preset(p)"
        >
          {{ p }}
        </button>
      </div>
      <input class="input" v-model="act.name" placeholder="动作名称" />
      <div class="setting-title">触发事件</div>
      <div class="field-pair">
        <label v-for="e in events" :key="e"
          ><input type="checkbox" :value="e" v-model="act.events" /> {{ e }}</label
        >
      </div>
      <div class="setting-title">HTTP 请求</div>
      <select class="select" v-model="act.method">
        <option>POST</option>
        <option>GET</option>
        <option>PUT</option></select
      ><input class="input" v-model="act.url" placeholder="HTTP(S) URL" />
      <label
        ><input class="toggle" type="checkbox" v-model="act.allow_lan" /> 允许访问内网（仅可信服务）</label
      >
      <label>Headers · 加密保存<textarea class="input" v-model="headers" rows="3" /></label>
      <label>Body · JSON，无正文用 null<textarea class="input" v-model="body" rows="6" /></label>
      <label>超时（秒）<input class="input" type="number" v-model.number="act.timeout_sec" /></label>
    </div>
    <div class="hub-footer" v-if="['actions', 'rules'].includes(section)">
      <select class="select" v-model="(section === 'rules' ? rule : act).match_partition_id">
        <option :value="null">全部分区</option>
        <option v-for="s in store.sections" :key="s.id" :value="s.id">{{ s.name }}</option>
      </select>
      <button
        class="btn primary"
        @click="
          run(() =>
            save(
              section,
              section === 'rules'
                ? rule
                : { ...act, headers: JSON.parse(headers), body_template: JSON.parse(body) },
            ),
          )
        "
      >
        {{ editing ? '更新并启用' : '添加并启用' }}
      </button>
    </div>
    <template v-if="section === 'jobs'">
      <button
        class="btn small"
        :disabled="!selected.length"
        @click="
          run(async () => {
            await save('retry', { ids: selected })
            selected = []
          })
        "
      >
        仅重试归档 ({{ selected.length }})
      </button>
      <div v-for="j in jobs" :key="j.id" class="hub-entry">
        <div class="row">
          <input
            v-if="j.status === 'ARCHIVE_FAILED'"
            type="checkbox"
            :aria-label="'选择归档任务 ' + j.id"
            v-model="selected"
            :value="j.id"
          />
          #{{ j.id }} · {{ j.target }}
          <span class="tag" :class="{ ok: j.status === 'COMPLETED', err: j.status === 'ARCHIVE_FAILED' }">{{
            j.status
          }}</span>
        </div>
        <div class="hint mono">{{ j.remote_path }}</div>
        <div class="progress-track" v-if="j.file_size">
          <div
            class="progress-fill"
            :class="{ done: j.status === 'COMPLETED', err: j.status === 'ARCHIVE_FAILED' }"
            :style="{ width: Math.min(100, (100 * j.uploaded_bytes) / j.file_size) + '%' }"
          ></div>
        </div>
        <div class="hint">
          {{ fmtBytes(j.uploaded_bytes) }} / {{ fmtBytes(j.file_size) }} {{ j.error_msg }}
        </div>
      </div>
      <div class="empty-box" v-if="!jobs.length">暂无归档任务</div>
      <div class="setting-title">最近投递</div>
      <div v-if="!cfg.deliveries?.length" class="empty-box">暂无投递记录</div>
      <div class="hub-entry hint" v-for="l in cfg.deliveries" :key="l.id">
        <div class="row">
          <strong class="setting-title">{{ l.event }}</strong>
          <span class="tag" :class="{ ok: l.status === 'SENT', err: l.status === 'FAILED' }">{{
            l.status
          }}</span>
          {{ fmtTime(l.created_at) }} · #{{ l.action_id }} · {{ l.attempts }} 次
        </div>
        {{ l.error }}
      </div>
    </template>
  </div>
</template>
