<template>
  <div>
    <!-- Page Header -->
    <div class="mb-5">
      <h1 class="page-heading">System Config</h1>
      <div class="text-body-2 text-medium-emphasis">
        Read-only view of all effective container environment variables and their defaults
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

    <!-- Database Backups Card -->
    <v-card class="md3-card mb-5" data-testid="config-backups-card">
      <div class="d-flex flex-wrap align-center justify-space-between ga-3 py-4 px-5">
        <div class="d-flex align-center ga-3 min-w-0">
          <v-avatar color="primary" variant="tonal" size="36" rounded="lg" class="flex-shrink-0">
            <v-icon icon="mdi-database-export-outline" size="20" />
          </v-avatar>
          <div class="min-w-0">
            <div class="text-subtitle-1 font-weight-bold">Database Backups</div>
            <div class="text-caption text-medium-emphasis">
              Online SQLite snapshots of accounts, sync history, and duplicate decisions
            </div>
          </div>
        </div>
        <div class="d-flex flex-wrap align-center ga-2">
          <v-btn
            variant="text"
            size="small"
            prepend-icon="mdi-refresh"
            :loading="backupsLoading"
            data-testid="backups-refresh-btn"
            @click="loadBackups"
          >
            Refresh
          </v-btn>
          <v-btn
            variant="tonal"
            color="secondary"
            size="small"
            prepend-icon="mdi-download-outline"
            href="/api/backup/db"
            data-testid="download-db-backup-btn"
          >
            Download Live DB
          </v-btn>
          <v-btn
            variant="flat"
            color="primary"
            size="small"
            prepend-icon="mdi-database-plus-outline"
            :loading="creatingBackup"
            data-testid="backup-now-btn"
            @click="triggerBackup"
          >
            Back Up Now
          </v-btn>
        </div>
      </div>
      <v-divider />

      <div class="px-5 py-4">
        <v-row dense class="mb-3">
          <v-col cols="12" sm="4">
            <div class="text-overline text-medium-emphasis">Backup Directory</div>
            <div class="mono-code text-body-2 font-weight-medium text-break" data-testid="backups-dir">
              {{ backupsData?.backup_dir ?? '/backups' }}
            </div>
          </v-col>
          <v-col cols="12" sm="4">
            <div class="text-overline text-medium-emphasis">Schedule &amp; Retention</div>
            <div class="text-body-2 font-weight-medium d-flex flex-wrap align-center ga-2" data-testid="backups-schedule">
              <span class="mono-code">{{ backupsData?.backup_cron || 'disabled' }}</span>
              <v-chip size="x-small" variant="tonal" color="primary">
                {{ retentionLabel }}
              </v-chip>
            </div>
          </v-col>
          <v-col cols="12" sm="4">
            <div class="text-overline text-medium-emphasis">Next Scheduled Backup</div>
            <div class="text-body-2 font-weight-medium" data-testid="backups-next-run">
              {{
                backupsData?.next_scheduled_backup
                  ? formatDateTime(backupsData.next_scheduled_backup)
                  : backupsData?.backup_cron
                    ? 'Managed by daemon'
                    : 'Disabled'
              }}
            </div>
          </v-col>
        </v-row>

        <v-progress-linear
          v-if="backupsLoading && !backupsData"
          indeterminate
          color="primary"
          rounded
          class="mb-3"
        />

        <div
          v-if="backupsData && backupsData.backups.length > 0"
          class="border rounded-lg px-3 py-1 mb-3"
          data-testid="backups-list"
        >
          <div
            v-for="(item, idx) in backupsData.backups"
            :key="item.filename"
            :class="[
              'd-flex flex-wrap align-center justify-space-between ga-2 py-2',
              { 'border-t': idx > 0 },
            ]"
            :data-testid="`backup-row-${item.filename}`"
          >
            <div class="min-w-0">
              <div class="mono-code text-body-2 font-weight-medium text-break">
                {{ item.filename }}
              </div>
              <div class="text-caption text-medium-emphasis">
                {{ formatDateTime(item.created_at) }} · {{ formatBytes(item.size_bytes) }}
              </div>
            </div>
            <div class="d-flex align-center ga-2 flex-shrink-0">
              <v-btn
                variant="tonal"
                color="primary"
                size="x-small"
                prepend-icon="mdi-download-outline"
                :href="`/api/backups/${encodeURIComponent(item.filename)}`"
                :data-testid="`download-backup-${item.filename}`"
              >
                Download
              </v-btn>
              <v-btn
                variant="tonal"
                color="error"
                size="x-small"
                prepend-icon="mdi-delete-outline"
                :data-testid="`delete-backup-${item.filename}`"
                @click="openDeleteBackupDialog(item)"
              >
                Delete
              </v-btn>
            </div>
          </div>
        </div>

        <div
          v-else-if="backupsData"
          class="text-body-2 text-medium-emphasis border rounded-lg pa-3 mb-3"
          data-testid="backups-list"
        >
          No backups stored in <code class="mono-code">{{ backupsData.backup_dir }}</code> yet.
          Click <strong>Back Up Now</strong> to create a snapshot immediately.
        </div>

        <div class="text-caption text-medium-emphasis">
          <strong>Restore tip:</strong> Stop PhotoUnbox and run
          <code class="mono-code">photounbox restore-db --latest</code> (or replace
          <code class="mono-code">/data/sync.db</code> with a snapshot and clear
          <code class="mono-code">-wal</code>/<code class="mono-code">-shm</code>). Running a sync
          against Takeout archives automatically restores missing library photos while keeping all
          previously purged or superseded duplicates skipped.
        </div>
      </div>
    </v-card>

    <!-- Search & Scope Filter Bar -->
    <div class="d-flex flex-column flex-sm-row align-stretch align-sm-center ga-3 mb-5">
      <v-text-field
        v-model="searchQuery"
        density="compact"
        variant="outlined"
        hide-details
        clearable
        prepend-inner-icon="mdi-magnify"
        placeholder="Filter settings by ENV_VAR, name, or value..."
        class="flex-grow-1"
        data-testid="config-search-input"
      />
      <v-btn-toggle
        v-model="scopeFilter"
        mandatory
        density="compact"
        rounded="pill"
        variant="outlined"
        color="primary"
        class="flex-shrink-0 align-self-start align-self-sm-center"
        data-testid="config-scope-toggle"
      >
        <v-btn value="all" size="small" data-testid="config-filter-all">
          All ({{ totalCount }})
        </v-btn>
        <v-btn value="custom" size="small" data-testid="config-filter-custom">
          Custom ({{ customCount }})
        </v-btn>
      </v-btn-toggle>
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
              <div class="d-flex align-center ga-2">
                <v-btn
                  v-if="section.id === 'notifications'"
                  variant="tonal"
                  color="primary"
                  size="x-small"
                  prepend-icon="mdi-bell-ring-outline"
                  :disabled="!(configData?.notifications_enabled || configData?.ntfy_enabled)"
                  :loading="sendingTestNotification"
                  data-testid="ntfy-test-btn"
                  @click="sendTestNotification"
                >
                  Send Test
                </v-btn>
                <v-chip size="x-small" variant="tonal" class="font-weight-medium">
                  {{ section.items.length }}
                </v-chip>
              </div>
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

    <!-- Delete Stored Backup Confirmation Dialog -->
    <v-dialog v-model="deleteBackupDialogOpen" max-width="460">
      <v-card v-if="pendingDeleteBackup" class="md3-card" data-testid="delete-backup-dialog">
        <v-card-item class="py-4 px-5">
          <template #prepend>
            <v-avatar color="error" variant="tonal" size="36" rounded="lg">
              <v-icon icon="mdi-delete-alert-outline" size="20" />
            </v-avatar>
          </template>
          <v-card-title class="text-subtitle-1 font-weight-bold">Delete Backup</v-card-title>
          <template #append>
            <v-btn
              icon="mdi-close"
              variant="text"
              size="small"
              aria-label="Close delete backup dialog"
              :disabled="deletingBackup"
              data-testid="close-delete-backup-icon-btn"
              @click="closeDeleteBackupDialog"
            />
          </template>
        </v-card-item>
        <v-divider />
        <v-card-text class="px-5 py-4 text-body-2">
          Permanently delete
          <code class="mono-code font-weight-medium">{{ pendingDeleteBackup.filename }}</code>
          ({{ formatBytes(pendingDeleteBackup.size_bytes) }}) from
          <code class="mono-code">{{ backupsData?.backup_dir ?? '/backups' }}</code>?
          This cannot be undone.
        </v-card-text>
        <v-divider />
        <v-card-actions class="px-5 py-3">
          <v-spacer />
          <v-btn variant="text" :disabled="deletingBackup" @click="closeDeleteBackupDialog">
            Cancel
          </v-btn>
          <v-btn
            variant="flat"
            color="error"
            prepend-icon="mdi-delete-outline"
            :loading="deletingBackup"
            data-testid="confirm-delete-backup-btn"
            @click="confirmDeleteBackup"
          >
            Delete Backup
          </v-btn>
        </v-card-actions>
      </v-card>
    </v-dialog>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import {
  api,
  formatBytes,
  formatDateTime,
  type BackupFileItem,
  type BackupsListResponse,
  type ConfigSection,
  type PublicConfigResponse,
} from '../api/client'
import { useNotifications } from '../composables/useNotifications'

const { notify } = useNotifications()

const configData = ref<PublicConfigResponse | null>(null)
const backupsData = ref<BackupsListResponse | null>(null)
const loading = ref(false)
const backupsLoading = ref(false)
const creatingBackup = ref(false)
const deletingBackup = ref(false)
const deleteBackupDialogOpen = ref(false)
const pendingDeleteBackup = ref<BackupFileItem | null>(null)
const sendingTestNotification = ref(false)
const scopeFilter = ref<'all' | 'custom'>('all')
const searchQuery = ref('')

const retentionLabel = computed(() => {
  const count = backupsData.value?.retention_count
  if (count === undefined || count === null) return 'Keep last 7'
  return count > 0 ? `Keep last ${count}` : 'Keep all'
})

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

async function loadBackups(): Promise<void> {
  backupsLoading.value = true
  try {
    backupsData.value = await api.getBackups()
  } catch (err) {
    notify(err instanceof Error ? err.message : 'Failed to load database backups', 'error')
  } finally {
    backupsLoading.value = false
  }
}

async function refreshAll(): Promise<void> {
  await Promise.all([loadConfig(), loadBackups()])
}

async function triggerBackup(): Promise<void> {
  creatingBackup.value = true
  try {
    const res = await api.createDbBackup()
    if (backupsData.value) {
      backupsData.value = {
        ...backupsData.value,
        backups: res.backups,
      }
    } else {
      await loadBackups()
    }
    const prunedNote = res.pruned_count > 0 ? ` (${res.pruned_count} old pruned)` : ''
    notify(
      `Created backup ${res.backup.filename} (${formatBytes(res.backup.size_bytes)})${prunedNote}`,
      'success',
    )
  } catch (err) {
    notify(err instanceof Error ? err.message : 'Database backup failed', 'error')
  } finally {
    creatingBackup.value = false
  }
}

function openDeleteBackupDialog(item: BackupFileItem): void {
  pendingDeleteBackup.value = item
  deleteBackupDialogOpen.value = true
}

function closeDeleteBackupDialog(): void {
  if (deletingBackup.value) return
  deleteBackupDialogOpen.value = false
  pendingDeleteBackup.value = null
}

async function confirmDeleteBackup(): Promise<void> {
  const target = pendingDeleteBackup.value
  if (!target) return
  deletingBackup.value = true
  try {
    const res = await api.deleteDbBackup(target.filename)
    if (backupsData.value) {
      backupsData.value = {
        ...backupsData.value,
        backups: res.backups,
      }
    } else {
      await loadBackups()
    }
    deleteBackupDialogOpen.value = false
    pendingDeleteBackup.value = null
    notify(`Deleted backup ${res.deleted}`, 'success')
  } catch (err) {
    notify(err instanceof Error ? err.message : 'Failed to delete backup', 'error')
  } finally {
    deletingBackup.value = false
  }
}

async function sendTestNotification(): Promise<void> {
  sendingTestNotification.value = true
  try {
    const res = await api.sendTestNotification()
    notify(res.message || 'Test notification sent', 'success')
  } catch (err) {
    notify(err instanceof Error ? err.message : 'Failed to send test notification', 'error')
  } finally {
    sendingTestNotification.value = false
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
  refreshAll()
})
</script>
