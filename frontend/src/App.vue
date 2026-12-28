<template>
  <v-app>
    <!-- Auth bootstrap loader -->
    <div
      v-if="authLoading"
      class="d-flex align-center justify-center"
      style="min-height: 100vh"
    >
      <v-progress-circular indeterminate color="primary" size="36" />
    </div>

    <!-- Google OIDC Sign-In Gate when auth is enabled and user is not signed in -->
    <LoginGate v-else-if="authEnabled && !authenticated" :auth-error="authError" />

    <!-- Authenticated (or auth-disabled) Pattern 1 App Shell -->
    <template v-else>
      <!-- MD3 Full-Width Top App Bar (brand persists when drawer is collapsed) -->
      <v-app-bar flat border="b" color="surface" order="-1">
        <v-app-bar-nav-icon
          aria-label="Toggle navigation drawer"
          data-testid="nav-drawer-toggle"
          @click="drawerOpen = !drawerOpen"
        />

        <router-link
          to="/"
          class="app-brand-link d-flex align-center ga-2 ga-sm-3 text-decoration-none ml-1 flex-shrink-0"
        >
          <img
            src="/favicon.png"
            alt="PhotoUnbox logo"
            width="32"
            height="32"
            class="flex-shrink-0"
            data-testid="brand-logo"
          />
          <span class="app-brand-title text-high-emphasis" data-testid="brand-name">
            PhotoUnbox
          </span>
        </router-link>

        <v-chip
          v-if="status"
          size="small"
          :color="status.running ? 'warning' : 'success'"
          variant="tonal"
          :prepend-icon="status.running ? 'mdi-sync' : 'mdi-check-circle-outline'"
          class="ml-3 flex-shrink-0"
          data-testid="run-state-chip"
        >
          {{ runBadgeLabel }}
        </v-chip>

        <v-spacer />

        <div class="d-flex align-center ga-2 pr-3 flex-shrink-0">
          <v-btn
            v-if="status?.running"
            variant="tonal"
            color="error"
            size="small"
            prepend-icon="mdi-stop-circle-outline"
            :loading="Boolean(status?.active_run?.cancelling)"
            data-testid="header-stop-run-btn"
            @click="cancelSync()"
          >
            {{ status?.active_run?.cancelling ? 'Stopping...' : 'Stop Run' }}
          </v-btn>

          <!-- Light / Dark / System Theme Switcher -->
          <v-menu>
            <template #activator="{ props }">
              <v-btn
                v-bind="props"
                variant="tonal"
                size="small"
                :prepend-icon="themeIcon"
                append-icon="mdi-chevron-down"
                aria-label="Switch color theme"
                data-testid="theme-switcher"
              >
                <span class="d-none d-sm-inline">{{ themeLabel }}</span>
              </v-btn>
            </template>
            <v-list density="compact" nav rounded="lg" min-width="156">
              <v-list-item
                prepend-icon="mdi-white-balance-sunny"
                title="Light"
                rounded="pill"
                :active="themeMode === 'light'"
                color="primary"
                data-testid="theme-option-light"
                @click="setTheme('light')"
              />
              <v-list-item
                prepend-icon="mdi-weather-night"
                title="Dark"
                rounded="pill"
                :active="themeMode === 'dark'"
                color="primary"
                data-testid="theme-option-dark"
                @click="setTheme('dark')"
              />
              <v-list-item
                prepend-icon="mdi-theme-light-dark"
                title="System"
                rounded="pill"
                :active="themeMode === 'auto'"
                color="primary"
                data-testid="theme-option-auto"
                @click="setTheme('auto')"
              />
            </v-list>
          </v-menu>

          <!-- Google OIDC User Profile Avatar & Account Menu -->
          <v-menu v-if="authEnabled && authUser" location="bottom end" offset="6">
            <template #activator="{ props }">
              <v-btn
                v-bind="props"
                icon
                variant="text"
                size="small"
                class="user-avatar-btn"
                :aria-label="`Account menu for ${authUser.name}`"
                data-testid="user-menu-btn"
              >
                <v-avatar size="32" color="primary">
                  <img
                    v-if="authUser.picture && !avatarImgError"
                    :src="authUser.picture"
                    :alt="authUser.name"
                    referrerpolicy="no-referrer"
                    class="user-avatar-img"
                    @error="avatarImgError = true"
                  />
                  <span v-else class="text-caption font-weight-bold">
                    {{ userInitials }}
                  </span>
                </v-avatar>
              </v-btn>
            </template>
            <v-card min-width="268" rounded="xl" class="pa-3 md3-card" data-testid="user-menu-card">
              <div class="d-flex align-center ga-3 px-2 py-1">
                <v-avatar size="42" color="primary" class="flex-shrink-0">
                  <img
                    v-if="authUser.picture && !avatarImgError"
                    :src="authUser.picture"
                    :alt="authUser.name"
                    referrerpolicy="no-referrer"
                    class="user-avatar-img"
                    @error="avatarImgError = true"
                  />
                  <span v-else class="text-body-2 font-weight-bold">
                    {{ userInitials }}
                  </span>
                </v-avatar>
                <div class="min-w-0">
                  <div class="text-subtitle-2 font-weight-bold text-truncate" data-testid="user-menu-name">
                    {{ authUser.name }}
                  </div>
                  <div class="text-caption text-medium-emphasis text-truncate" data-testid="user-menu-email">
                    {{ authUser.email }}
                  </div>
                </div>
              </div>
              <v-divider class="my-2" />
              <v-list density="compact" nav class="pa-0">
                <v-list-item
                  prepend-icon="mdi-logout"
                  title="Sign out"
                  rounded="pill"
                  data-testid="sign-out-btn"
                  @click="onSignOut"
                />
              </v-list>
            </v-card>
          </v-menu>
        </div>
      </v-app-bar>

      <!-- MD3 Navigation Drawer positioned below full-width Top App Bar -->
      <v-navigation-drawer
        v-model="drawerOpen"
        width="264"
        border="end"
        data-testid="nav-drawer"
      >
        <v-list nav density="comfortable" class="px-3 pt-3">
          <v-list-item
            v-for="item in navItems"
            :key="item.to"
            :to="item.to"
            :exact="item.to === '/'"
            :prepend-icon="item.icon"
            :title="item.label"
            rounded="pill"
            color="primary"
            :data-testid="`nav-${item.name}`"
          >
            <template v-if="item.badge > 0" #append>
              <v-chip
                size="x-small"
                :color="item.badgeColor"
                variant="tonal"
                class="font-weight-bold"
              >
                {{ item.badge }}
              </v-chip>
            </template>
          </v-list-item>
        </v-list>

        <template #append>
          <div class="px-3 pt-2 pb-4">
            <v-card variant="tonal" rounded="lg" class="pa-3">
              <div class="d-flex align-center ga-2 sys-config-header mb-2">
                <v-icon icon="mdi-tune-variant" size="14" />
                <span>System Config</span>
              </div>
              <v-divider class="mb-2" />

              <div class="sys-config-row">
                <span class="sys-config-label">Schedule</span>
                <span class="sys-config-value mono-code">{{ status?.config.schedule_cron || '—' }}</span>
              </div>
              <div class="sys-config-row">
                <span class="sys-config-label">Timezone</span>
                <span class="sys-config-value">{{ status?.config.tz || 'UTC' }}</span>
              </div>
              <div class="sys-config-row">
                <span class="sys-config-label">Drive Cleanup</span>
                <v-chip
                  size="x-small"
                  :color="status?.config.delete_from_drive ? 'warning' : 'primary'"
                  variant="tonal"
                  class="font-weight-medium"
                >
                  {{ status?.config.delete_from_drive ? 'Delete On' : 'Keep' }}
                </v-chip>
              </div>
              <div class="sys-config-row">
                <span class="sys-config-label">pHash</span>
                <span class="sys-config-value">
                  {{
                    status?.config.enable_phash_dedupe
                      ? `≤ ${status.config.phash_threshold} (±${status.config.phash_window_hours}h)`
                      : 'Off'
                  }}
                </span>
              </div>
            </v-card>
            <div class="sidebar-version text-center mt-3">
              PhotoUnbox v{{ status?.version || '0.2.0' }}
            </div>
          </div>
        </template>
      </v-navigation-drawer>

      <v-main>
        <v-container fluid class="pa-5 pa-md-6" style="max-width: 1280px">
          <router-view />
        </v-container>
      </v-main>

      <!-- Global Toast Snackbar -->
      <v-snackbar
        v-model="snackbarOpen"
        :color="snackbarColor"
        :location="xs ? 'top' : 'top right'"
        rounded="lg"
        :timeout="4000"
        class="app-snackbar"
        data-testid="app-snackbar"
      >
        <div class="d-flex align-start ga-2">
          <v-icon :icon="snackbarIcon" size="18" class="flex-shrink-0 app-snackbar-icon" />
          <span class="app-snackbar-text">{{ activeToast?.text }}</span>
        </div>
        <template #actions>
          <v-btn
            variant="text"
            size="small"
            color="currentColor"
            rounded="lg"
            class="app-snackbar-dismiss"
            data-testid="app-snackbar-dismiss"
            @click="snackbarOpen = false"
          >
            Dismiss
          </v-btn>
        </template>
      </v-snackbar>
    </template>
  </v-app>
</template>

<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { useDisplay } from 'vuetify'
import LoginGate from './components/LoginGate.vue'
import { useAppState } from './composables/useAppState'
import { useAuth } from './composables/useAuth'
import { useNotifications } from './composables/useNotifications'
import { useThemeMode } from './composables/useTheme'

const route = useRoute()
const { mobile, xs } = useDisplay()
const drawerOpen = ref(!mobile.value)

watch(mobile, (isMobile) => {
  drawerOpen.value = !isMobile
})

watch(
  () => route.fullPath,
  () => {
    if (mobile.value) {
      drawerOpen.value = false
    }
  },
)
const avatarImgError = ref(false)
const { themeMode, themeIcon, themeLabel, setTheme } = useThemeMode()
const { activeToast, snackbarOpen, notify } = useNotifications()
const {
  authLoading,
  authEnabled,
  authenticated,
  authUser,
  authError,
  userInitials,
  setAuthError,
  checkAuth,
  signOut,
} = useAuth()
const { status, accounts, refreshAll, cancelSync, startPolling, stopPolling } = useAppState()

watch(
  () => authUser.value?.picture,
  () => {
    avatarImgError.value = false
  },
)

watch(authenticated, (isAuthed) => {
  if (!isAuthed) {
    stopPolling()
  }
})

watch(
  [authLoading, authEnabled, authenticated, () => route.meta.title],
  ([isLoading, isAuthEnabled, isAuthed, metaTitle]) => {
    if (!isLoading && isAuthEnabled && !isAuthed) {
      document.title = 'PhotoUnbox - Sign In'
      return
    }
    const pageTitle = typeof metaTitle === 'string' ? metaTitle : ''
    document.title = pageTitle ? `PhotoUnbox - ${pageTitle}` : 'PhotoUnbox'
  },
  { immediate: true },
)

async function onSignOut(): Promise<void> {
  stopPolling()
  await signOut()
}

const runBadgeLabel = computed(() => {
  if (!status.value || !status.value.running) return 'Idle'
  if (status.value.active_run?.cancelling) return 'Stopping...'
  return status.value.active_run?.dry_run ? 'Dry-Run Running' : 'Sync Running'
})

const needsReauthCount = computed(
  () => accounts.value.filter((a) => a.status === 'needs_reauth' || a.status === 'error').length,
)

const navItems = computed(() => [
  { name: 'dashboard', to: '/', label: 'Dashboard', icon: 'mdi-view-dashboard-outline', badge: 0, badgeColor: 'primary' },
  {
    name: 'accounts',
    to: '/accounts',
    label: 'Google Accounts',
    icon: 'mdi-account-multiple-outline',
    badge: needsReauthCount.value,
    badgeColor: 'warning',
  },
  { name: 'runs', to: '/runs', label: 'Runs & Logs', icon: 'mdi-history', badge: 0, badgeColor: 'primary' },
  {
    name: 'dupes',
    to: '/dupes',
    label: 'Dupes Review',
    icon: 'mdi-compare',
    badge: status.value?.library.quarantined ?? 0,
    badgeColor: 'warning',
  },
])

const snackbarColor = computed(() => {
  switch (activeToast.value?.level) {
    case 'success':
      return 'success'
    case 'error':
      return 'error'
    case 'warning':
      return 'warning'
    default:
      return 'info'
  }
})

const snackbarIcon = computed(() => {
  switch (activeToast.value?.level) {
    case 'success':
      return 'mdi-check-circle-outline'
    case 'error':
      return 'mdi-alert-circle-outline'
    case 'warning':
      return 'mdi-alert-outline'
    default:
      return 'mdi-information-outline'
  }
})

onMounted(async () => {
  const params = new URLSearchParams(window.location.search)
  const notice = params.get('notice')
  const err = params.get('error')
  const authErr = params.get('auth_error')
  if (authErr) {
    setAuthError(authErr)
    window.history.replaceState({}, '', window.location.pathname)
  } else if (notice) {
    notify(notice, 'success')
    window.history.replaceState({}, '', window.location.pathname)
  } else if (err) {
    notify(err, 'error')
    window.history.replaceState({}, '', window.location.pathname)
  }

  await checkAuth()
  if (!authEnabled.value || authenticated.value) {
    await refreshAll()
    startPolling(5000)
  }
})

onUnmounted(() => {
  stopPolling()
})
</script>
