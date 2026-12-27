import { ref } from 'vue'

export type ToastLevel = 'success' | 'error' | 'warning' | 'info'

export interface ToastMessage {
  id: number
  text: string
  level: ToastLevel
}

const activeToast = ref<ToastMessage | null>(null)
const snackbarOpen = ref(false)
let nextId = 1

export function useNotifications() {
  function notify(text: string, level: ToastLevel = 'info'): void {
    activeToast.value = { id: nextId++, text, level }
    snackbarOpen.value = true
  }

  return {
    activeToast,
    snackbarOpen,
    notify,
  }
}
