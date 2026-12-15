<script setup lang="ts">
import { ref, onMounted } from 'vue'
import { api } from '../api'
import { store, showToast } from '../store'

const props = defineProps<{site:'x'|'youtube'}>()
const site = props.site
const label = site === 'x' ? 'X' : 'YouTube'
const domain = site === 'x' ? 'x.com' : 'youtube.com'
const file = ref<HTMLInputElement>()
const browserOpen = ref(false)
const browserURL = '/x-browser/vnc.html?autoconnect=true&resize=scale&path=x-browser/websockify'
async function openBrowser() {
  error.value=''
  try {
    await api.get('/api/accounts/x/browser')
    browserOpen.value=true
  } catch(e) {error.value=(e as Error).message}
}
async function resetBrowser() {
  if (!confirm('清空 UMD 专用浏览器并重新打开？已验证的下载授权会保留。')) return
  try {
    await api.post('/api/accounts/x/reset-browser')
    browserOpen.value=false
    showToast('正在重启专用浏览器，请稍后重新打开')
  } catch(e) {error.value=(e as Error).message}
}
const busy = ref(false)
const error = ref('')
const status = ref<{saved:boolean,valid?:boolean,who?:string,network:string,message?:string,method?:string}>()

async function run(action:'check'|'upload'|'remove'|'browser') {
  if (busy.value) return
  const selected = file.value?.files?.[0]
  if (action==='upload' && !selected) { error.value='请选择 cookies.txt 文件'; return }
  if (action==='remove' && !confirm('移除此服务器上的授权？官网的登录会话将保留。')) return
  busy.value=true
  error.value=''
  const target = store.pendingX
  try {
    if (action==='remove') {
      await api.del('/api/cookies/'+site)
      browserOpen.value=false
      store.cookies=store.cookies.filter(c=>c!==site)
      status.value={saved:false,network:'未检测'}
    } else if (action==='browser' || (action==='upload' && selected)) {
      if (action==='upload' && selected && selected.size>1048576) throw new Error('文件上限为 1 MB，请仅导出当前网站。')
      const result=action==='browser'
        ? await api.post<{valid:boolean,who?:string}>('/api/accounts/x/authorize')
        : await api.uploadCookie(site,selected!)
      if (!result.valid) throw new Error('未收到授权确认，请检查服务器版本。')
      browserOpen.value=false
      status.value={saved:true,valid:true,method:action,who:result.who,network:'已连接'}
      if (!store.cookies.includes(site)) store.cookies.push(site)
      if (file.value) file.value.value=''
      showToast(label+' 已验证并保存')
      if (site==='x' && target && target===store.pendingX && store.settingsOpen && store.settingsTab==='x') {
        store.pendingX=''
        store.settingsOpen=false
        store.tab='home'
        try { await api.post('/api/parse/'+encodeURIComponent(target)+'/retry') }
        catch(e) { showToast('授权已保存，重试失败 · '+(e as Error).message) }
      }
    } else status.value=await api.get('/api/accounts/'+site)
  } catch(e) { error.value=(e as Error).message }
  finally { busy.value=false }
}
onMounted(()=>run('check'))
</script>
<template>
  <div class="web-account">
    <div class="row spread">
      <b>{{status?.who || (status?.valid ? '平台未返回账号名称' : label)}}</b>
      <span class="tag" :class="{ok:status?.valid}">{{!status ? '状态未知' : status.valid ? '已登录 · 授权有效' : status.saved ? '已保存 · 未验证通过' : '未登录'}}</span>
    </div>
    <p class="hint">平台网络 · {{status?.network || '未检测'}}　登录方式 · {{status?.method==='browser'?'专用浏览器':status?.saved?'Cookie 文件':'尚未授权'}}</p>
    <p v-if="status?.message">{{status.message}}</p>
    <div class="row">
      <button class="btn small" :disabled="busy" @click="run('check')">检查授权</button>
      <button v-if="status?.saved" class="btn small danger" :disabled="busy" @click="run('remove')">退出并删除本地授权</button>
    </div>
    <p v-if="site==='x' && store.pendingX">授权成功后将返回原链接并自动重试。</p>
    <p v-if="error" role="alert" style="color:var(--err)">{{error}}</p>
    <template v-if="site==='x'">
      <h3>网页登录</h3>
      <p>在 UMD 专用浏览器中登录 X 官网，然后点「确认授权」。仅使用此浏览器的 X 会话，验证通过后加密保存。请在本机或 HTTPS 环境操作。</p>
      <button v-if="!browserOpen" class="btn primary" @click="openBrowser">{{status?.saved?'重新登录 X':'打开 X 登录窗口'}}</button>
      <template v-else>
        <iframe title="X 专用浏览器" :src="browserURL" style="border:0;width:100%;height:min(55dvh,560px);background:#171717" allowfullscreen />
        <div class="row">
          <button class="btn primary" :disabled="busy" @click="run('browser')">{{busy?'正在验证…':'确认授权'}}</button>
          <button class="btn" :disabled="busy" @click="browserOpen=false">收起</button>
          <button class="btn" :disabled="busy" @click="resetBrowser">清空浏览器</button>
        </div>
      </template>
    </template>
    <details :open="site!=='x'">
    <summary>{{site==='x'?'备用方式 · ':''}}导入本人账号的 cookies.txt</summary>
    <a class="btn" :href="site==='x'?'https://x.com/i/flow/login':'https://www.youtube.com/'" target="_blank" rel="noopener noreferrer">在本地浏览器打开 {{label}} 官网 ↗</a>
    <ol>
      <li>在电脑浏览器中打开 {{domain}}，确认头像对应本人账号。</li>
      <li>使用可信、仅在本地运行的 Cookie 导出扩展，选择当前站点，格式选 Netscape。不要导出所有网站。</li>
      <li>将 cookies.txt 保存到本地，在下方选择文件。验证成功后删除下载的副本。</li>
    </ol>
    <p class="hint">文件相当于登录凭据。请仅通过 HTTPS 或可信本地连接传输，切勿分享。需要彻底撤销时，请在官网安全设置中结束对应会话。</p>
    <input ref="file" type="file" accept=".txt" aria-label="选择 cookies.txt"/>
    <button class="btn primary" :disabled="busy" @click="run('upload')">{{busy?'正在处理…':status?.saved?'重新登录并验证':'验证并登录'}}</button>
    </details>
  </div>
</template>
