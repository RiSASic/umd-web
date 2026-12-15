import { createApp } from 'vue'
import App from './App.vue'
import { applyTheme, checkAuth } from './store'
import './style.css'

applyTheme()
window.matchMedia('(prefers-color-scheme: dark)').addEventListener('change', applyTheme)
checkAuth()

createApp(App).mount('#app')
