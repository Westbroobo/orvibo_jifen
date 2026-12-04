import { createApp } from 'vue'
import '@fontsource/noto-serif-sc/700.css'
import '@fontsource/noto-sans-sc/400.css'
import '@fontsource/noto-sans-sc/700.css'
import '@fontsource/space-mono/400.css'
import '@fontsource/space-mono/700.css'
import App from './App.vue'
import './style.css'

import type { User } from './types'

export function mountWorkspace(initialUser: User, onReady: () => void, onSessionEnd: (error?: unknown) => void) {
  const app = createApp(App, {
    initialUser, onReady,
    onSessionEnd(error?: unknown) {
      app.unmount()
      onSessionEnd(error)
    },
  })
  app.mount('#app')
}
