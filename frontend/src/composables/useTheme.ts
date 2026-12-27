import { computed, ref } from 'vue'
import { vuetify } from '../plugins/vuetify'

export type ThemeMode = 'light' | 'dark' | 'auto'

const STORAGE_KEY = 'photounbox-theme'
const themeMode = ref<ThemeMode>('auto')
let mediaQuery: MediaQueryList | null = null

function readStoredMode(): ThemeMode {
  try {
    const raw = window.localStorage.getItem(STORAGE_KEY)
    if (raw === 'light' || raw === 'dark' || raw === 'auto') {
      return raw
    }
  } catch {
    // ignore storage errors
  }
  return 'auto'
}

function resolveThemeName(mode: ThemeMode): 'light' | 'dark' {
  if (mode === 'light' || mode === 'dark') {
    return mode
  }
  return window.matchMedia?.('(prefers-color-scheme: dark)').matches ? 'dark' : 'light'
}

function applyTheme(mode: ThemeMode): void {
  const target = resolveThemeName(mode)
  if (typeof vuetify.theme.change === 'function') {
    vuetify.theme.change(target)
  } else {
    vuetify.theme.global.name.value = target
  }
  document.documentElement.setAttribute('data-theme', target)
  document.documentElement.style.colorScheme = target
}

export function initTheme(): void {
  const initial = readStoredMode()
  themeMode.value = initial
  applyTheme(initial)

  if (!mediaQuery && typeof window !== 'undefined' && window.matchMedia) {
    mediaQuery = window.matchMedia('(prefers-color-scheme: dark)')
    mediaQuery.addEventListener('change', () => {
      if (themeMode.value === 'auto') {
        applyTheme('auto')
      }
    })
  }
}

export function useThemeMode() {
  function setTheme(mode: ThemeMode): void {
    themeMode.value = mode
    applyTheme(mode)
    try {
      window.localStorage.setItem(STORAGE_KEY, mode)
    } catch {
      // ignore storage errors
    }
  }

  const isDark = computed(() => vuetify.theme.global.current.value.dark)

  const themeIcon = computed(() => {
    if (themeMode.value === 'dark') return 'mdi-weather-night'
    if (themeMode.value === 'light') return 'mdi-white-balance-sunny'
    return 'mdi-theme-light-dark'
  })

  const themeLabel = computed(() => {
    if (themeMode.value === 'dark') return 'Dark'
    if (themeMode.value === 'light') return 'Light'
    return 'System'
  })

  return {
    themeMode,
    isDark,
    themeIcon,
    themeLabel,
    setTheme,
  }
}
