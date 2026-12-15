<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { api } from '../api'
import { showToast,store } from '../store'

const props=defineProps<{ compact?:boolean }>()
const status=ref<any>(), draft=ref<any>(), platform=ref('default'), unit=ref(1)
const fields=[['down','普通下载'],['up','普通上传'],['altDown','备用下载'],['altUp','备用上传'],['perTask','单任务下载']]
const counts=[['parses','同时解析',1,6],['retries','自动重试次数',0,20],['delay','重试等待（秒）',1,3600],['reserve','磁盘预留（MiB）',0,1000000000]] as const
const modes:any={auto:'自动',normal:'普通',alternate:'备用'}
const route=computed(()=>draft.value?.routes[platform.value])
const addresses=computed(()=>Object.entries<any>(status.value.interfaces).filter(([k])=>!route.value?.device||k===route.value.device).flatMap(([,v])=>v.ips))
const speed=(b:number)=>b>=1048576?+(b/1048576).toFixed(2)+' MiB/s':b?Math.round(b/1024)+' KiB/s':'不限'
let timer:number
async function load(){
  try {
    const r=await api.get<any>('/api/traffic')
    status.value=r
    if(!draft.value) draft.value=structuredClone(r.config)
  }catch(e){ if(!props.compact)showToast((e as Error).message) }
}
onMounted(()=>{ load(); timer=window.setInterval(load,3000) })
onUnmounted(()=>clearInterval(timer))
async function apply(mode?:string){
  try {
    const r=await api.post<any>(mode?'/api/traffic/mode/'+mode:'/api/traffic',mode?undefined:draft.value)
    status.value=r
    draft.value=structuredClone(r.config)
    showToast(r.error||'已应用 · '+modes[r.config.mode]+'模式')
  }catch(e){showToast((e as Error).message)}
}
function settings(){store.settingsTab='download'; store.settingsOpen=true}
</script>

<template>
  <footer v-if="compact && status" class="traffic-bar row">
    <button class="btn small" aria-label="切换备用限速" :aria-pressed="status.alternate" :class="{primary:status.alternate}" @click="apply(status.alternate?'normal':'alternate')">🐢 {{ modes[status.config.mode] }}</button>
    <button class="btn small" @click="settings" title="下载与网络">↓ {{ speed(status.active.down) }}　↑ {{ speed(status.active.up) }}</button>
    <button v-if="status.config.mode!=='auto'" class="btn small" @click="apply('auto')">自动</button>
    <span v-if="status.active.blocked||status.error" class="tag err">{{status.error?'调度异常':'磁盘保护'}}</span>
  </footer>
  <form v-else-if="!compact && draft" class="traffic-panel" @submit.prevent="apply()">
    <div class="row spread"><strong>速度与队列</strong><span class="tag">{{status.alternate?'备用':'普通'}} · {{status.clock}} 上海</span></div>
    <div class="row">
      <label v-for="(name,k) in modes" :key="k" class="chip" :class="{on:draft.mode===k}"><input type="radio" v-model="draft.mode" :value="k">{{ name }}</label>
      <select v-model="unit" class="select" aria-label="速度单位"><option :value="1">KiB/s</option><option :value="1024">MiB/s</option></select>
    </div>
    <div class="grid">
      <label v-for="[k,name] in fields" :key="k">{{name}}<input class="input" type="number" :aria-label="name" min="0" step="any" required :value="draft[k]/unit" @input="draft[k]=Math.ceil(Number(($event.target as HTMLInputElement).value)*unit)"></label>
    </div>
    <div class="hint">0 不限。下载共享总预算，上传仅 BT 数据。单任务上限适用于 HTTP 和 Telegram Hub。BT 完成后不做种（0），FFmpeg 直播与截取不计入限速。</div>
    <div class="row"><span>备用时段</span><input aria-label="开始时间" class="input" type="time" required v-model="draft.start"> 至 <input aria-label="结束时间" class="input" type="time" required v-model="draft.end"></div>
    <div class="row"><label v-for="(d,i) in '一二三四五六日'" :key="i"><input type="checkbox" v-model="draft.days" :value="i">周{{d}}</label></div>
    <div class="hint">自动模式按开始日生效，可跨午夜。起止相同或未选日期时不切换。</div>
    <div class="grid">
      <label v-for="[k,name,min,max] in counts" :key="k">{{name}}<input class="input" type="number" required :min="min" :max="max" v-model.number="draft[k]"></label>
    </div>
    <label>未完成目录<input class="input" style="width:100%" placeholder="留空跟随完成目录，如 /downloads/.parts" v-model.trim="draft.stage"></label>
    <div class="hint">视频、Go HTTP 和 Telegram Hub 新任务使用同盘暂存。完成目录、并发和连接数在下方设置。剩余 {{ status.free }} MiB。低于预留值暂停，恢复后手动继续。</div>
    <strong>下载网络接口</strong>
    <div class="hint">{{status.namespace}} · 仅显示当前网络命名空间。Bridge 下的 eth0 是容器接口。</div>
    <div class="row"><select class="select" aria-label="平台策略" v-model="platform"><option value="default">全局默认</option><option v-for="p in status.platforms" :key="p" :value="p">{{p}} {{draft.routes[p]?'· 独立':''}}</option></select>
      <button v-if="!route" type="button" class="btn small" @click="draft.routes[platform]={...draft.routes.default}">独立设置</button>
      <button v-else-if="platform!=='default'" type="button" class="btn small" @click="delete draft.routes[platform]">恢复继承</button>
    </div>
    <div v-if="route" class="grid">
      <label>网络接口<select class="select" v-model="route.device" @change="route.address=''"><option value="">任意网络接口</option><option v-for="(n,k) in status.interfaces" :key="k" :value="k">{{k}} {{n.up?'':'（断开）'}}</option><option v-if="route.device&&!status.interfaces[route.device]" :value="route.device">{{route.device}}（不可用）</option></select></label>
      <label>绑定 IP<select class="select" v-model="route.address"><option value="">所有地址</option><option>IPv4</option><option>IPv6</option><option v-for="ip in addresses" :key="ip">{{ip}}</option><option v-if="route.address&&!['IPv4','IPv6',...addresses].includes(route.address)">{{route.address}}</option></select></label>
    </div>
    <div class="hint">绑定下载数据连接，不约束系统 DNS、登录或解析。代理只控制第一跳。BT、原生 Telegram、直播与截取不支持指定出口，绑定后阻止此类下载。变更出口会暂停相关任务。</div>
    <div v-if="status.active.routes[platform]?.invalid" class="tag err">指定接口或地址不可用</div>
    <details><summary>实际连接诊断</summary>
      <div v-for="(ip,k) in status.last" :key="k">{{k}} · {{ip}}</div>
      <div class="hint">仅显示观察到的下载套接字本地地址。Go 仅记录指定出口的 HTTP 连接。没有样本表示尚未验证。</div>
    </details>
    <div class="row"><button class="btn primary small">应用下载策略</button><span v-if="status.active.blocked" class="tag err">磁盘保护中</span><span v-if="status.error">{{status.error}}</span></div>
  </form>
</template>
<style scoped>
.traffic-bar{padding:5px 16px;border-top:1px solid var(--border);justify-content:flex-end;gap:5px;flex-wrap:wrap}
.traffic-panel{display:grid;gap:13px;border-bottom:1px solid var(--border);padding:8px 0 18px;font-size:13px;overflow-wrap:anywhere}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(135px,1fr));gap:12px}
.grid label{display:grid;gap:5px;min-width:0}
.grid input,.grid select{width:100%;min-width:0}
.traffic-panel input[type=time]{width:115px}
.traffic-panel .hint{line-height:1.6}
@media(max-width:800px){.traffic-bar{padding:4px;justify-content:center}.traffic-bar .btn{font-size:12px;padding:5px 7px}}
</style>
