<template>
  <div class="login-gate-shell d-flex flex-column align-center justify-center pa-4">
    <div class="login-gate-theme-toggle">
      <v-menu>
        <template #activator="{ props }">
          <v-btn
            v-bind="props"
            variant="tonal"
            size="small"
            :prepend-icon="themeIcon"
            append-icon="mdi-chevron-down"
            aria-label="Switch color theme"
            data-testid="login-theme-switcher"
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
            @click="setTheme('light')"
          />
          <v-list-item
            prepend-icon="mdi-weather-night"
            title="Dark"
            rounded="pill"
            :active="themeMode === 'dark'"
            color="primary"
            @click="setTheme('dark')"
          />
          <v-list-item
            prepend-icon="mdi-theme-light-dark"
            title="System"
            rounded="pill"
            :active="themeMode === 'auto'"
            color="primary"
            @click="setTheme('auto')"
          />
        </v-list>
      </v-menu>
    </div>

    <v-card
      class="md3-card pa-7 pa-sm-8 text-center"
      max-width="420"
      width="100%"
      rounded="xl"
      data-testid="login-card"
    >
      <div class="d-flex justify-center mb-4">
        <img
          src="/favicon.png"
          alt="PhotoUnbox logo"
          width="68"
          height="68"
          data-testid="login-brand-logo"
        />
      </div>

      <h1 class="text-h5 font-weight-bold mb-1">PhotoUnbox</h1>
      <p class="text-body-2 text-medium-emphasis mb-6">
        Unbox, merge &amp; deduplicate Google Photos Takeout archives
      </p>

      <v-alert
        v-if="authError"
        type="error"
        variant="tonal"
        rounded="lg"
        density="comfortable"
        class="text-left mb-5"
        data-testid="login-error-alert"
      >
        {{ authError }}
      </v-alert>

      <v-btn
        :href="loginUrl"
        color="primary"
        variant="flat"
        size="large"
        block
        rounded="pill"
        prepend-icon="mdi-google"
        class="text-none font-weight-medium"
        data-testid="google-signin-btn"
      >
        Sign in with Google
      </v-btn>

      <div class="text-caption text-medium-emphasis mt-5">
        Access is restricted to authorized Google accounts.
      </div>
    </v-card>
  </div>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { useThemeMode } from '../composables/useTheme'

defineProps<{
  authError: string | null
}>()

const { themeMode, themeIcon, themeLabel, setTheme } = useThemeMode()

const loginUrl = computed(() => {
  const path = `${window.location.pathname}${window.location.search}`
  if (!path || path === '/' || path.startsWith('/?auth_error=')) {
    return '/auth/login'
  }
  return `/auth/login?next=${encodeURIComponent(path)}`
})
</script>
