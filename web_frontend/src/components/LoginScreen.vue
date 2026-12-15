<script setup lang="ts">
import { ref } from 'vue'
import { api } from '../api'
import { checkAuth, store } from '../store'
import SparkLogo from './SparkLogo.vue'

const username = ref('')
const password = ref('')
const password2 = ref('')
const err = ref('')
const busy = ref(false)

async function submit() {
  err.value = ''
  if (store.needsSetup && password.value !== password2.value) {
    err.value = '两次输入的密码不一致'
    return
  }
  busy.value = true
  try {
    if (store.needsSetup) {
      await api.post('/api/auth/setup', { username: username.value.trim(), password: password.value })
    }
    await api.post('/api/auth/login', { username: username.value.trim(), password: password.value })
    await checkAuth()
  } catch (e) {
    err.value = (e as Error).message
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <div class="login-page">
    <div class="login-card">
      <div class="row" style="justify-content: center; margin-bottom: 12px">
        <SparkLogo :size="36" />
      </div>
      <h2 class="serif" style="text-align: center; margin: 0 0 6px; font-size: 22px; font-weight: 500">
        {{ store.needsSetup ? '初始化管理员账号' : '链接解析下载器' }}
      </h2>
      <p class="hint" style="text-align: center; margin: 0 0 22px">
        {{ store.needsSetup ? '首次启动，请设置管理员用户名与密码（至少 8 位）' : 'UMD Docker Web 版 · 请登录后继续' }}
      </p>
      <form @submit.prevent="submit">
        <div style="margin-bottom: 14px">
          <label class="hint" style="display: block; margin-bottom: 5px">用户名</label>
          <input v-model="username" class="input" style="width: 100%" autocomplete="username" required />
        </div>
        <div style="margin-bottom: 14px">
          <label class="hint" style="display: block; margin-bottom: 5px">密码</label>
          <input v-model="password" type="password" class="input" style="width: 100%" autocomplete="current-password" required />
        </div>
        <div v-if="store.needsSetup" style="margin-bottom: 16px">
          <label class="hint" style="display: block; margin-bottom: 5px">确认密码</label>
          <input v-model="password2" type="password" class="input" style="width: 100%" autocomplete="new-password" required />
        </div>
        <button type="submit" class="btn primary" style="width: 100%; padding: 10px" :disabled="busy">
          {{ busy ? '处理中…' : store.needsSetup ? '创建并登录' : '登 录' }}
        </button>
        <p v-if="err" style="color: var(--err); font-size: 13px; margin: 10px 0 0; text-align: center">{{ err }}</p>
      </form>
    </div>
  </div>
</template>
