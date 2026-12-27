import { createApp } from 'vue'
import './styles/app.css'
import App from './App.vue'
import { router } from './router'
import { vuetify } from './plugins/vuetify'
import { initTheme } from './composables/useTheme'

initTheme()

createApp(App).use(vuetify).use(router).mount('#app')
