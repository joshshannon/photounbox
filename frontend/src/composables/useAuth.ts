import { computed, ref } from 'vue'
import { api, setUnauthorizedHandler, type AuthUser } from '../api/client'

const authLoading = ref(true)
const authEnabled = ref(false)
const authenticated = ref(false)
const authUser = ref<AuthUser | null>(null)
const authError = ref<string | null>(null)

export function computeUserInitials(user: AuthUser | null): string {
  if (!user) return '?'
  const source = (user.name || user.email || '').trim()
  if (!source) return '?'
  const parts = source.split(/\s+/).filter(Boolean)
  if (parts.length >= 2) {
    return (parts[0][0] + parts[parts.length - 1][0]).toUpperCase()
  }
  return source.slice(0, 2).toUpperCase()
}

export function useAuth() {
  const userInitials = computed(() => computeUserInitials(authUser.value))

  function setAuthError(msg: string | null): void {
    authError.value = msg
  }

  function handleUnauthorized(): void {
    if (!authEnabled.value) return
    authenticated.value = false
    authUser.value = null
    if (!authError.value) {
      authError.value = 'Your session has expired. Please sign in again.'
    }
  }

  setUnauthorizedHandler(handleUnauthorized)

  async function checkAuth(): Promise<void> {
    authLoading.value = true
    try {
      const res = await api.getAuthMe()
      authEnabled.value = res.auth_enabled
      authenticated.value = res.authenticated
      authUser.value = res.user
      if (res.authenticated) {
        authError.value = null
      }
    } catch {
      authEnabled.value = true
      authenticated.value = false
      authUser.value = null
      authError.value = 'Unable to verify authentication status. Please reload the page.'
    } finally {
      authLoading.value = false
    }
  }

  async function signOut(): Promise<void> {
    try {
      await api.logout()
    } finally {
      authenticated.value = false
      authUser.value = null
      authError.value = null
    }
  }

  async function signOutAll(): Promise<void> {
    try {
      await api.logoutAll()
    } finally {
      authenticated.value = false
      authUser.value = null
      authError.value = null
    }
  }

  return {
    authLoading,
    authEnabled,
    authenticated,
    authUser,
    authError,
    userInitials,
    setAuthError,
    checkAuth,
    signOut,
    signOutAll,
  }
}
