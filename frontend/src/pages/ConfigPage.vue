<template>
  <div>
    <!-- Page Header -->
    <div class="d-flex flex-wrap align-center justify-space-between ga-3 mb-5">
      <div>
        <h1 class="page-heading">System Config</h1>
        <div class="text-body-2 text-medium-emphasis">
          Read-only view of all effective container environment variables and their defaults
        </div>
      </div>
      <div class="d-flex flex-wrap align-center ga-2">
        <v-btn-toggle
          v-model="scopeFilter"
          mandatory
          density="compact"
          rounded="pill"
          variant="outlined"
          color="primary"
          data-testid="config-scope-toggle"
        >
          <v-btn value="all" size="small" data-testid="config-filter-all">
            All ({{ totalCount }})
          </v-btn>
          <v-btn value="custom" size="small" data-testid="config-filter-custom">
            Custom ({{ customCount }})
          </v-btn>
        </v-btn-toggle>
        <v-btn
          variant="text"
          size="small"
          prepend-icon="mdi-refresh"
          :loading="loading"
          @click="loadConfig"
        >
          Refresh
        </v-btn>
      </div>
    </div>

    <!-- Read-only notice + derived OAuth redirect URI -->
    <v-alert
      type="info"
      variant="tonal"
      rounded="xl"
      class="mb-5"
      data-testid="config-readonly-banner"
    >
      <div class="d-flex flex-wrap align-center justify-space-between ga-3">
        <div class="text-body-2">
          Configuration is <strong>read-only</strong> in the Web UI. Update values in your
          container environment variables and restart the container to apply changes. Secrets are
          never exposed over the API.
        </div>
        <div
          v-if="configData?.oauth_redirect_uri"
          class="d-flex flex-wrap align-center ga-2 min-w-0 w-100"
        >
          <span class="text-caption text-medium-emphasis">OAuth Redirect URI:</span>
          <code
            class="mono-code text-caption"
            style="overflow-wrap: anywhere; word-break: break-word"
            data-testid="config-redirect-uri"
          >
            {{ configData.oauth_redirect_uri }}
          </code>
          <v-btn
            variant="tonal"
            size="x-small"
            prepend-icon="mdi-content-copy"
            data-testid="config-copy-redirect-btn"
            @click="copyRedirectUri"
          >
            Copy
          </v-btn>
        </div>
      </div>
    </v-alert>

    <!-- Search Bar -->
    <div class="mb-5">
      <v-text-field
        v-model="searchQuery"
        density="compact"
        variant="outlined"
        hide-details
        clearable
        prepend-inner-icon="mdi-magnify"
        placeholder="Filter settings by ENV_VAR, name, or value..."
        data-testid="config-search-input"
      />
    </div>

    <v-progress-linear v-if="loading && !configData" indeterminate color="primary" rounded class="mb-5" />

    <!-- Grouped Config Cards -->
    <v-row v-if="filteredSections.length">
      <v-col
        v-for="section in filteredSections"
        :key="section.id"
        cols="12"
        lg="6"
      >
        <v-card class="md3-card h-100" :data-testid="`config-section-${section.id}`">
          <v-card-item class="py-4 px-5">
            <template #prepend>
              <v-avatar color="primary" variant="tonal" size="34" rounded="lg">
                <v-icon :icon="section.icon" size="18" />
              </v-avatar>
            </template>
            <v-card-title class="text-subtitle-1 font-weight-bold">
              {{ section.title }}
            </v-card-title>
            <template #append>
              <v-chip size="x-small" variant="tonal" class="font-weight-medium">
                {{ section.items.length }}
              </v-chip>
            </template>
          </v-card-item>
          <v-divider />

          <div class="px-4 px-sm-5 py-2">
            <div
              v-for="(item, idx) in section.items"
              :key="item.env"
              :class="['config-setting-row', 'py-3', { 'border-t': idx > 0 }]"
              :data-testid="`config-row-${item.env}`"
            >
              <div class="config-setting-meta min-w-0">
                <div class="d-flex flex-wrap align-center ga-2">
                  <span class="text-body-2 font-weight-medium text-high-emphasis">
                    {{ item.label }}
                  </span>
                  <v-chip
                    size="x-small"
                    :color="item.is_custom ? 'primary' : undefined"
                    variant="tonal"
                    class="font-weight-medium"
                    :data-testid="`config-badge-${item.env}`"
                  >
                    {{ item.is_custom ? 'Custom' : 'Default' }}
                  </v-chip>
                </div>
                <div class="mono-code text-caption text-primary mt-1 text-break">
                  {{ item.env }}
                </div>
                <div class="text-caption text-medium-emphasis mt-1">
                  {{ item.description }}
                </div>
              </div>

              <div class="config-setting-value">
                <v-chip
                  v-if="item.value_type === 'boolean'"
                  size="small"
                  variant="tonal"
                  :color="item.bool_value ? 'success' : 'secondary'"
                  class="font-weight-medium"
                  :data-testid="`config-value-${item.env}`"
                >
                  {{ item.bool_value ? 'Enabled (true)' : 'Disabled (false)' }}
                </v-chip>
                <v-chip
                  v-else-if="item.value_type === 'secret'"
                  size="small"
                  variant="tonal"
                  :color="item.bool_value ? 'success' : 'secondary'"
                  :prepend-icon="item.bool_value ? 'mdi-lock-check-outline' : 'mdi-lock-open-outline'"
                  class="font-weight-medium"
                  :data-testid="`config-value-${item.env}`"
                >
                  {{ item.value }}
                </v-chip>
                <span
                  v-else
                  :class="[
                    'text-body-2 font-weight-medium text-high-emphasis text-break',
                    { 'mono-code': item.value_type === 'code' },
                  ]"
                  :data-testid="`config-value-${item.env}`"
                >
                  {{ item.value }}
                </span>

                <div
                  v-if="item.is_custom"
                  class="text-caption text-medium-emphasis mt-1 text-break"
                  :data-testid="`config-default-${item.env}`"
                >
                  Default: <span class="mono-code">{{ item.default_value }}</span>
                </div>
              </div>
            </div>
          </div>
        </v-card>
      </v-col>
    </v-row>

    <v-card v-else-if="configData" class="md3-card pa-8 text-center">
      <v-icon icon="mdi-filter-off-outline" size="40" color="primary" class="mb-2" />
      <div class="text-subtitle-1 font-weight-bold mb-1">No matching settings</div>
      <div class="text-body-2 text-medium-emphasis mb-4">
        Try clearing the search query or switching back to All settings.
      </div>
      <v-btn variant="tonal" color="primary" size="small" @click="resetFilters">
        Show All Settings
      </v-btn>
    </v-card>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { api, type ConfigSection, type PublicConfigResponse } from '../api/client'
import { useNotifications } from '../composables/useNotifications'

const { notify } = useNotifications()

const configData = ref<PublicConfigResponse | null>(null)
const loading = ref(false)
const scopeFilter = ref<'all' | 'custom'>('all')
const searchQuery = ref('')

const allItems = computed(() =>
  (configData.value?.sections ?? []).flatMap((section) => section.items),
)

const totalCount = computed(() => allItems.value.length)
const customCount = computed(() => allItems.value.filter((item) => item.is_custom).length)

const filteredSections = computed<ConfigSection[]>(() => {
  const sections = configData.value?.sections ?? []
  const query = (searchQuery.value || '').trim().toLowerCase()
  const onlyCustom = scopeFilter.value === 'custom'

  return sections
    .map((section) => ({
      ...section,
      items: section.items.filter((item) => {
        if (onlyCustom && !item.is_custom) return false
        if (!query) return true
        return (
          item.env.toLowerCase().includes(query) ||
          item.label.toLowerCase().includes(query) ||
          item.value.toLowerCase().includes(query) ||
          item.description.toLowerCase().includes(query)
        )
      }),
    }))
    .filter((section) => section.items.length > 0)
})

async function loadConfig(): Promise<void> {
  loading.value = true
  try {
    configData.value = await api.getConfig()
  } catch (err) {
    notify(err instanceof Error ? err.message : 'Failed to load configuration', 'error')
  } finally {
    loading.value = false
  }
}

function resetFilters(): void {
  scopeFilter.value = 'all'
  searchQuery.value = ''
}

async function copyRedirectUri(): Promise<void> {
  const uri = configData.value?.oauth_redirect_uri
  if (!uri) return
  try {
    await navigator.clipboard.writeText(uri)
    notify('Copied OAuth Redirect URI to clipboard', 'success')
  } catch {
    notify(uri, 'info')
  }
}

onMounted(() => {
  loadConfig()
})
</script>
