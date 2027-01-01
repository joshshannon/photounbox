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
          class="app-brand-link d-flex align-center ga-2 ga-sm-3 text-decoration-none ml-0 ml-sm-1 flex-shrink-0"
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
          :size="xs ? 'x-small' : 'small'"
          :color="status.running ? 'warning' : 'success'"
          variant="tonal"
          :prepend-icon="status.running ? 'mdi-sync' : 'mdi-check-circle-outline'"
          class="ml-1 ml-sm-3 flex-shrink-0"
          data-testid="run-state-chip"
        >
          {{ runBadgeLabel }}
        </v-chip>

        <v-spacer />

        <div class="d-flex align-center ga-1 ga-sm-2 pr-2 pr-sm-3 flex-shrink-0">
          <!-- Light / Dark / System Theme Switcher -->
          <v-menu>
            <template #activator="{ props }">
              <v-btn
                v-bind="props"
                variant="tonal"
                size="small"
                :icon="xs"
                :density="xs ? 'comfortable' : 'default'"
                :prepend-icon="xs ? undefined : themeIcon"
                :append-icon="xs ? undefined : 'mdi-chevron-down'"
                aria-label="Switch color theme"
                data-testid="theme-switcher"
              >
                <v-icon v-if="xs" :icon="themeIcon" size="18" />
                <span v-else>{{ themeLabel }}</span>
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

          <!-- GitHub Repository Link (desktop/tablet top bar) -->
          <v-tooltip v-if="!xs" text="GitHub Repository" location="bottom">
            <template #activator="{ props }">
              <v-btn
                v-bind="props"
                icon="mdi-github"
                variant="text"
                size="small"
                :href="GITHUB_REPO_URL"
                target="_blank"
                rel="noopener noreferrer"
                aria-label="Open PhotoUnbox on GitHub"
                data-testid="header-github-link"
              />
            </template>
          </v-tooltip>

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
                <v-list-item
                  prepend-icon="mdi-logout-variant"
                  title="Sign out everywhere"
                  base-color="error"
                  rounded="pill"
                  data-testid="sign-out-all-btn"
                  @click="onSignOutAll"
                />
              </v-list>
            </v-card>
          </v-menu>
        </div>
      </v-app-bar>

      <!-- MD3 Navigation Drawer positioned below full-width Top App Bar -->
      <v-navigation-drawer
        v-model="drawerOpen"
        touchless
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
            <template v-if="xs">
              <v-divider class="mb-2" />
              <v-list nav density="compact" class="pa-0 mb-2">
                <v-list-item
                  :href="GITHUB_REPO_URL"
                  target="_blank"
                  rel="noopener noreferrer"
                  prepend-icon="mdi-github"
                  title="GitHub"
                  rounded="pill"
                  data-testid="drawer-github-link"
                >
                  <template #append>
                    <v-icon icon="mdi-open-in-new" size="14" class="text-medium-emphasis" />
                  </template>
                </v-list-item>
              </v-list>
            </template>
            <div class="sidebar-version text-center">
              PhotoUnbox{{ status?.version ? ` v${status.version}` : '' }}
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

const GITHUB_REPO_URL = 'https://github.com/joshshannon/photounbox'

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
  signOutAll,
} = useAuth()
const { status, accounts, refreshAll, startPolling, stopPolling } = useAppState()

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

async function onSignOutAll(): Promise<void> {
  stopPolling()
  await signOutAll()
}

const runBadgeLabel = computed(() => {
  if (!status.value || !status.value.running) return 'Idle'
  if (status.value.active_run?.cancelling) return xs.value ? 'Stopping' : 'Stopping...'
  if (status.value.active_run?.dry_run) return xs.value ? 'Dry-Run' : 'Dry-Run Running'
  return xs.value ? 'Syncing' : 'Sync Running'
})

const accountsAttentionCount = computed(
  () =>
    accounts.value.filter(
      (a) => a.status === 'needs_reauth' || a.status === 'error' || Boolean(a.stale_export),
    ).length,
)

const navItems = computed(() => [
  { name: 'dashboard', to: '/', label: 'Dashboard', icon: 'mdi-view-dashboard-outline', badge: 0, badgeColor: 'primary' },
  {
    name: 'library',
    to: '/library',
    label: 'Photo Library',
    icon: 'mdi-image-multiple-outline',
    badge: 0,
    badgeColor: 'primary',
  },
  {
    name: 'accounts',
    to: '/accounts',
    label: 'Google Accounts',
    icon: 'mdi-account-multiple-outline',
    badge: accountsAttentionCount.value,
    badgeColor: 'warning',
  },
  { name: 'runs', to: '/runs', label: 'Sync Runs', icon: 'mdi-history', badge: 0, badgeColor: 'primary' },
  {
    name: 'dupes',
    to: '/dupes',
    label: 'Dupes Review',
    icon: 'mdi-compare',
    badge: status.value?.library.quarantined ?? 0,
    badgeColor: 'warning',
  },
  {
    name: 'logs',
    to: '/logs',
    label: 'Logs',
    icon: 'mdi-console-line',
    badge: 0,
    badgeColor: 'primary',
  },
  {
    name: 'config',
    to: '/config',
    label: 'Config',
    icon: 'mdi-tune-variant',
    badge: 0,
    badgeColor: 'primary',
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
