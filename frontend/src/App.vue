<template>
  <v-app>
    <!-- MD3 Navigation Drawer with pill active indicators -->
    <v-navigation-drawer v-model="drawerOpen" width="264" border="end">
      <div class="px-5 pt-5 pb-3 d-flex align-center ga-3">
        <img
          src="/favicon.png"
          alt="PhotoUnbox logo"
          width="38"
          height="38"
          class="flex-shrink-0"
          data-testid="brand-logo"
        />
        <div class="text-subtitle-1 font-weight-bold text-truncate" data-testid="brand-name">
          PhotoUnbox
        </div>
      </div>

      <v-list nav density="comfortable" class="px-3">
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

    <!-- MD3 Top App Bar (clean surface, tonal controls) -->
    <v-app-bar flat border="b" color="surface">
      <v-app-bar-nav-icon
        aria-label="Toggle navigation drawer"
        @click="drawerOpen = !drawerOpen"
      />

      <v-toolbar-title class="text-subtitle-1 font-weight-medium d-flex align-center">
        <span>{{ pageTitle }}</span>
        <v-chip
          v-if="status"
          size="small"
          :color="status.running ? 'warning' : 'success'"
          variant="tonal"
          :prepend-icon="status.running ? 'mdi-sync' : 'mdi-check-circle-outline'"
          class="ml-3"
          data-testid="run-state-chip"
        >
          {{ runBadgeLabel }}
        </v-chip>
      </v-toolbar-title>

      <div class="d-flex align-center ga-2 pr-3">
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
        <v-btn
          v-else
          variant="tonal"
          color="primary"
          size="small"
          prepend-icon="mdi-flask-outline"
          class="d-none d-md-inline-flex"
          data-testid="header-dry-run-btn"
          @click="triggerSync({ dryRun: true })"
        >
          Dry-Run
        </v-btn>
        <v-btn
          v-if="!status?.running"
          variant="flat"
          color="primary"
          size="small"
          prepend-icon="mdi-play"
          class="d-none d-md-inline-flex"
          data-testid="header-sync-now-btn"
          @click="triggerSync({ dryRun: false })"
        >
          Sync Now
        </v-btn>

        <v-btn
          icon="mdi-refresh"
          variant="text"
          size="small"
          :loading="loading"
          aria-label="Refresh data"
          @click="refreshAll"
        />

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
              {{ themeLabel }}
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
      </div>
    </v-app-bar>

    <v-main>
      <v-container fluid class="pa-5 pa-md-6" style="max-width: 1280px">
        <router-view />
      </v-container>
    </v-main>

    <!-- Global Toast Snackbar -->
    <v-snackbar
      v-model="snackbarOpen"
      :color="snackbarColor"
      location="top right"
      rounded="pill"
      :timeout="3500"
      data-testid="app-snackbar"
    >
      {{ activeToast?.text }}
      <template #actions>
        <v-btn variant="text" size="small" @click="snackbarOpen = false">Dismiss</v-btn>
      </template>
    </v-snackbar>
  </v-app>
</template>

<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { useRoute } from 'vue-router'
import { useAppState } from './composables/useAppState'
import { useNotifications } from './composables/useNotifications'
import { useThemeMode } from './composables/useTheme'

const route = useRoute()
const drawerOpen = ref(true)
const { themeMode, themeIcon, themeLabel, setTheme } = useThemeMode()
const { activeToast, snackbarOpen, notify } = useNotifications()
const { status, accounts, loading, refreshAll, triggerSync, cancelSync, startPolling, stopPolling } =
  useAppState()

const pageTitle = computed(() => {
  switch (route.name) {
    case 'accounts':
      return 'Google Accounts'
    case 'runs':
      return 'Sync Runs & Logs'
    case 'dupes':
      return 'Dupes Review'
    default:
      return 'Dashboard'
  }
})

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

onMounted(async () => {
  const params = new URLSearchParams(window.location.search)
  const notice = params.get('notice')
  const err = params.get('error')
  if (notice) {
    notify(notice, 'success')
    window.history.replaceState({}, '', window.location.pathname)
  } else if (err) {
    notify(err, 'error')
    window.history.replaceState({}, '', window.location.pathname)
  }

  await refreshAll()
  startPolling(5000)
})

onUnmounted(() => {
  stopPolling()
})
</script>
