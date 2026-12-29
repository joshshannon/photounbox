<template>
  <div>
    <div class="mb-5">
      <h1 class="page-heading">Google Accounts</h1>
      <div class="text-body-2 text-medium-emphasis">
        Connect multiple Google Drive accounts via OAuth 2.0 refresh tokens stored in /data/sync.db
      </div>
    </div>

    <!-- Connect Account Card -->
    <v-card class="md3-card mb-6">
      <v-card-item class="py-4 px-5">
        <v-card-title class="text-subtitle-1 font-weight-bold">Connect a Google Account</v-card-title>
        <template v-if="status && !status.config.auth_enabled && accounts.length === 0" #append>
          <v-chip
            size="small"
            variant="tonal"
            append-icon="mdi-content-copy"
            class="mono-code cursor-pointer"
            data-testid="redirect-uri-chip"
            @click="copyRedirectUri"
          >
            {{ status.config.oauth_redirect_uri || '—' }}
            <v-tooltip activator="parent" location="bottom">Copy Authorized Redirect URI</v-tooltip>
          </v-chip>
        </template>
      </v-card-item>
      <v-divider />
      <v-card-text class="pa-5">
        <v-form @submit.prevent="onConnect">
          <v-row align="start">
            <v-col cols="12" sm="4">
              <v-text-field
                v-model="newName"
                label="Account Label"
                placeholder="alice"
                hint="e.g., alice, bob"
                persistent-hint
                required
                data-testid="account-name-input"
              />
            </v-col>
            <v-col cols="12" sm="5">
              <v-text-field
                v-model="newFolder"
                label="Google Drive Takeout Folder"
                hint="Default Google Takeout folder is Takeout"
                persistent-hint
                data-testid="account-folder-input"
              />
            </v-col>
            <v-col cols="12" sm="3" class="pt-sm-3">
              <v-btn
                type="submit"
                variant="flat"
                color="primary"
                block
                size="large"
                prepend-icon="mdi-plus-circle-outline"
                :loading="connecting"
                :disabled="!status?.config.oauth_configured || !newName.trim()"
                data-testid="connect-account-btn"
              >
                Connect Google
              </v-btn>
            </v-col>
          </v-row>
        </v-form>
      </v-card-text>
    </v-card>

    <!-- Stale Takeout Renewal Alert Banner -->
    <v-alert
      v-if="staleAccounts.length > 0"
      type="warning"
      variant="tonal"
      rounded="xl"
      class="mb-5"
      data-testid="stale-exports-banner"
    >
      <div class="d-flex flex-wrap align-center justify-space-between ga-3">
        <div>
          <div class="font-weight-medium mb-1">
            Google Takeout renewal needed for
            {{ staleAccounts.map((a) => a.name).join(', ') }}
          </div>
          <div class="text-body-2">
            No new Takeout export has been processed within the
            <strong>{{ staleThresholdDays }}-day</strong> alert window. Google Takeout schedules
            expire after 1 year — verify or restart scheduled exports for the flagged account(s).
          </div>
        </div>
        <v-btn
          variant="tonal"
          color="warning"
          size="small"
          prepend-icon="mdi-open-in-new"
          href="https://takeout.google.com/"
          target="_blank"
          rel="noopener noreferrer"
          data-testid="open-takeout-renewal-btn"
        >
          Open Google Takeout
        </v-btn>
      </div>
    </v-alert>

    <!-- Connected Accounts Table -->
    <v-card class="md3-card">
      <v-card-item class="py-4 px-5">
        <v-card-title class="text-subtitle-1 font-weight-bold">
          Connected Accounts ({{ accounts.length }})
        </v-card-title>
      </v-card-item>
      <v-divider />

      <v-data-table
        :headers="headers"
        :items="accounts"
        item-key="id"
        density="comfortable"
        :items-per-page="20"
        no-data-text="No Google accounts connected yet. Connect an account above or drop Takeout zips in /staging for local-only mode."
        data-testid="accounts-table"
      >
        <template #item.name="{ item }">
          <div class="py-2">
            <div class="font-weight-medium">{{ item.name }}</div>
            <div class="text-caption text-medium-emphasis">{{ item.email || '—' }}</div>
          </div>
        </template>

        <template #item.drive_folder="{ item }">
          <div class="d-flex align-center ga-1 py-1">
            <v-text-field
              v-model="folderDrafts[item.id]"
              density="compact"
              variant="outlined"
              hide-details
              class="mono-code"
              style="width: 120px"
              :aria-label="`Drive folder for ${item.name}`"
              :data-testid="`folder-input-${item.name}`"
            />
            <v-btn
              icon="mdi-content-save-outline"
              variant="text"
              color="primary"
              size="small"
              :disabled="folderDrafts[item.id] === item.drive_folder"
              :aria-label="`Save folder for ${item.name}`"
              :data-testid="`folder-save-${item.name}`"
              @click="saveFolder(item)"
            />
          </div>
        </template>

        <template #item.status="{ item }">
          <div class="py-2">
            <div class="d-flex flex-wrap align-center ga-1">
              <v-chip
                size="small"
                variant="tonal"
                :color="
                  item.status === 'healthy'
                    ? 'success'
                    : item.status === 'needs_reauth'
                      ? 'warning'
                      : 'error'
                "
                :prepend-icon="
                  item.status === 'healthy'
                    ? 'mdi-check-circle-outline'
                    : item.status === 'needs_reauth'
                      ? 'mdi-key-alert-outline'
                      : 'mdi-alert-circle-outline'
                "
              >
                {{
                  item.status === 'healthy'
                    ? 'Healthy'
                    : item.status === 'needs_reauth'
                      ? 'Needs Re-auth'
                      : 'Error'
                }}
              </v-chip>
              <v-chip
                v-if="item.stale_export"
                size="small"
                variant="tonal"
                color="warning"
                prepend-icon="mdi-calendar-alert"
                :data-testid="`stale-export-badge-${item.name}`"
              >
                Takeout Stale ({{ item.days_since_export }}d)
                <v-tooltip activator="parent" location="top">
                  {{ staleTooltip(item) }}
                </v-tooltip>
              </v-chip>
            </div>
            <div
              v-if="item.last_error"
              class="text-caption text-error mt-1"
              style="max-width: 175px; white-space: normal; line-height: 1.35"
            >
              {{ item.last_error }}
            </div>
          </div>
        </template>

        <template #item.enabled="{ item }">
          <v-switch
            :model-value="item.enabled"
            color="primary"
            hide-details
            density="compact"
            inset
            :aria-label="`Enable ${item.name}`"
            :data-testid="`toggle-enabled-${item.name}`"
            @update:model-value="(val) => toggleEnabled(item, Boolean(val))"
          />
        </template>

        <template #item.last_sync_at="{ item }">
          <div class="py-2">
            <div class="text-body-2 text-no-wrap">{{ formatDateTime(item.last_sync_at) }}</div>
            <div
              :class="[
                'text-caption text-no-wrap',
                item.stale_export ? 'text-warning font-weight-medium' : 'text-medium-emphasis',
              ]"
              :data-testid="`last-export-${item.name}`"
            >
              Export:
              {{ item.last_export_at ? formatShortDate(item.last_export_at) : 'Never' }}
              <v-tooltip v-if="item.last_export_at" activator="parent" location="top">
                Last completed Takeout export: {{ formatDateTime(item.last_export_at) }}
              </v-tooltip>
            </div>
          </div>
        </template>

        <template #item.actions="{ item }">
          <div class="d-flex align-center justify-end ga-1 text-no-wrap">
            <v-btn
              icon="mdi-link-variant"
              variant="text"
              color="primary"
              size="small"
              :disabled="!status?.config.oauth_configured"
              :aria-label="`Reconnect ${item.name}`"
              @click="onReconnect(item)"
            >
              <v-icon icon="mdi-link-variant" />
              <v-tooltip activator="parent" location="top">Reconnect Google OAuth</v-tooltip>
            </v-btn>
            <v-btn
              icon="mdi-flask-outline"
              variant="text"
              color="secondary"
              size="small"
              :disabled="status?.running"
              :aria-label="`Dry-run ${item.name}`"
              @click="triggerSync({ dryRun: true, account: item.name })"
            >
              <v-icon icon="mdi-flask-outline" />
              <v-tooltip activator="parent" location="top">Dry-run {{ item.name }}</v-tooltip>
            </v-btn>
            <v-btn
              icon="mdi-delete-outline"
              variant="text"
              color="error"
              size="small"
              :aria-label="`Remove ${item.name}`"
              :data-testid="`delete-account-${item.name}`"
              @click="openDeleteDialog(item)"
            >
              <v-icon icon="mdi-delete-outline" />
              <v-tooltip activator="parent" location="top">Remove account</v-tooltip>
            </v-btn>
          </div>
        </template>
      </v-data-table>
    </v-card>

    <!-- Google Drive Quota & Pending Exports -->
    <v-card v-if="accounts.length > 0" class="md3-card mt-6" data-testid="drive-status-card">
      <div class="d-flex flex-wrap align-center justify-space-between ga-3 py-4 px-5">
        <div class="d-flex align-center ga-3 min-w-0">
          <v-avatar color="primary" variant="tonal" size="36" rounded="lg" class="flex-shrink-0">
            <v-icon icon="mdi-google-drive" size="20" />
          </v-avatar>
          <div class="min-w-0">
            <div class="text-subtitle-1 font-weight-bold">
              Google Drive Quota &amp; Pending Exports
            </div>
            <div class="text-caption text-medium-emphasis">
              Inspect live Drive storage usage, registered Takeout folder size, and pending export batches per account
            </div>
          </div>
        </div>
        <v-btn
          variant="tonal"
          color="primary"
          size="small"
          prepend-icon="mdi-cloud-refresh-outline"
          :loading="checkingAllDrive"
          :disabled="!status?.config.oauth_configured || enabledAccountsCount === 0"
          data-testid="check-all-drive-btn"
          @click="checkAllDrive"
        >
          Check All Drive
        </v-btn>
      </div>
      <v-divider />

      <v-card-text class="pa-5">
        <v-row>
          <v-col
            v-for="acc in accounts"
            :key="`drive-${acc.id}`"
            cols="12"
            md="6"
          >
            <div
              class="border rounded-xl pa-4 h-100 d-flex flex-column justify-space-between"
              :data-testid="`drive-account-card-${acc.name}`"
            >
              <div>
                <!-- Account Card Header -->
                <div class="d-flex align-start justify-space-between ga-2 mb-3">
                  <div class="min-w-0">
                    <div class="d-flex flex-wrap align-center ga-2">
                      <span class="text-subtitle-2 font-weight-bold">{{ acc.name }}</span>
                      <v-chip v-if="!acc.enabled" size="x-small" variant="tonal">Disabled</v-chip>
                    </div>
                    <div class="text-caption text-medium-emphasis text-truncate">
                      {{ acc.email || '—' }}
                    </div>
                  </div>
                  <v-btn
                    variant="tonal"
                    size="x-small"
                    color="primary"
                    prepend-icon="mdi-refresh"
                    :loading="Boolean(checkingAccountDrive[acc.id])"
                    :disabled="!status?.config.oauth_configured || checkingAllDrive"
                    :data-testid="`check-drive-btn-${acc.name}`"
                    @click="checkSingleDrive(acc)"
                  >
                    Check
                  </v-btn>
                </div>

                <!-- Not checked yet -->
                <div
                  v-if="!driveStatuses[acc.id]"
                  class="text-caption text-medium-emphasis py-3"
                  :data-testid="`drive-unchecked-${acc.name}`"
                >
                  Not checked yet — click <strong>Check</strong> to query Google Drive storage quota
                  and inspect <code class="mono-code">/{{ acc.drive_folder }}</code>.
                </div>

                <!-- Error / Needs Re-auth -->
                <v-alert
                  v-else-if="!driveStatuses[acc.id].ok"
                  :type="driveStatuses[acc.id].error_kind === 'needs_reauth' ? 'warning' : 'error'"
                  variant="tonal"
                  density="compact"
                  rounded="lg"
                  class="mb-2"
                  :data-testid="`drive-error-${acc.name}`"
                >
                  <div class="text-caption">
                    {{ driveStatuses[acc.id].error || 'Failed to inspect Google Drive' }}
                  </div>
                </v-alert>

                <!-- Loaded Drive Telemetry -->
                <template v-else>
                  <!-- Drive Storage Quota -->
                  <div
                    v-if="driveStatuses[acc.id].quota"
                    class="mb-3"
                    :data-testid="`drive-quota-${acc.name}`"
                  >
                    <div class="d-flex flex-wrap align-center justify-space-between ga-2 mb-1">
                      <span class="text-caption font-weight-medium text-medium-emphasis">
                        Google Drive Quota
                      </span>
                      <v-chip
                        size="x-small"
                        variant="tonal"
                        :color="quotaColor(driveStatuses[acc.id].quota!.status)"
                        class="font-weight-medium"
                      >
                        <template v-if="driveStatuses[acc.id].quota!.used_percent != null">
                          {{ driveStatuses[acc.id].quota!.used_percent }}% used
                        </template>
                        <template v-else-if="driveStatuses[acc.id].quota!.status === 'unlimited'">
                          Unlimited
                        </template>
                        <template v-else>Unknown</template>
                      </v-chip>
                    </div>

                    <v-progress-linear
                      v-if="driveStatuses[acc.id].quota!.used_percent != null"
                      :model-value="driveStatuses[acc.id].quota!.used_percent!"
                      :color="quotaColor(driveStatuses[acc.id].quota!.status)"
                      height="7"
                      rounded
                      class="mb-1"
                    />

                    <div class="d-flex flex-wrap align-center justify-space-between ga-2 text-caption text-medium-emphasis">
                      <span v-if="driveStatuses[acc.id].quota!.limit_bytes != null">
                        <strong class="text-high-emphasis">
                          {{ formatBytes(driveStatuses[acc.id].quota!.free_bytes) }} free
                        </strong>
                        of {{ formatBytes(driveStatuses[acc.id].quota!.limit_bytes) }}
                      </span>
                      <span v-else-if="driveStatuses[acc.id].quota!.usage_bytes != null">
                        {{ formatBytes(driveStatuses[acc.id].quota!.usage_bytes) }} used
                      </span>
                      <span v-if="(driveStatuses[acc.id].quota!.trash_bytes ?? 0) > 0">
                        Trash: {{ formatBytes(driveStatuses[acc.id].quota!.trash_bytes) }}
                      </span>
                    </div>
                  </div>

                  <!-- Registered Folder (/Takeout) Size & File Count -->
                  <div
                    v-if="driveStatuses[acc.id].folder"
                    class="border rounded-lg pa-2.5 mb-3"
                    :data-testid="`drive-folder-summary-${acc.name}`"
                  >
                    <div class="d-flex flex-wrap align-center justify-space-between ga-2">
                      <div class="d-flex align-center ga-1.5 min-w-0">
                        <v-icon icon="mdi-folder-zip-outline" size="16" color="primary" />
                        <code class="mono-code text-caption font-weight-medium text-truncate">
                          /{{ driveStatuses[acc.id].folder!.path }}
                        </code>
                      </div>
                      <span
                        v-if="driveStatuses[acc.id].folder!.found"
                        class="text-caption font-weight-bold text-high-emphasis"
                        :data-testid="`drive-folder-bytes-${acc.name}`"
                      >
                        {{ formatBytes(driveStatuses[acc.id].folder!.total_bytes) }}
                      </span>
                      <v-chip v-else size="x-small" variant="tonal" color="secondary">
                        Folder not found
                      </v-chip>
                    </div>
                    <div
                      v-if="driveStatuses[acc.id].folder!.found"
                      class="text-caption text-medium-emphasis mt-1"
                    >
                      {{ driveStatuses[acc.id].folder!.total_files.toLocaleString() }}
                      {{ driveStatuses[acc.id].folder!.total_files === 1 ? 'file' : 'files' }}
                      <span v-if="driveStatuses[acc.id].folder!.zip_count > 0">
                        · {{ driveStatuses[acc.id].folder!.zip_count }}
                        {{ driveStatuses[acc.id].folder!.zip_count === 1 ? 'zip' : 'zips' }}
                        ({{ formatBytes(driveStatuses[acc.id].folder!.zip_bytes) }})
                      </span>
                    </div>
                  </div>

                  <!-- Pending & Detected Takeout Batches -->
                  <div :data-testid="`drive-batches-${acc.name}`">
                    <div class="d-flex align-center justify-space-between mb-1">
                      <span class="text-caption font-weight-medium text-medium-emphasis">
                        Takeout Batches
                      </span>
                      <span
                        v-if="(driveStatuses[acc.id].summary?.pending_batches ?? 0) > 0"
                        class="text-caption text-primary font-weight-medium"
                      >
                        {{ driveStatuses[acc.id].summary!.pending_batches }} pending
                        ({{ formatBytes(driveStatuses[acc.id].summary!.pending_bytes) }})
                      </span>
                    </div>

                    <div
                      v-if="driveStatuses[acc.id].batches.length > 0"
                      class="d-flex flex-column ga-1.5"
                    >
                      <div
                        v-for="batch in driveStatuses[acc.id].batches"
                        :key="batch.batch_id"
                        class="d-flex flex-wrap align-center justify-space-between ga-2 py-1 border-t text-caption"
                        :data-testid="`drive-batch-${acc.name}-${batch.batch_id}`"
                      >
                        <div class="min-w-0">
                          <div class="mono-code font-weight-medium text-truncate">
                            {{ batch.batch_id }}
                          </div>
                          <div class="text-medium-emphasis">
                            {{ batch.parts_count }} {{ batch.parts_count === 1 ? 'part' : 'parts' }}
                            · {{ formatBytes(batch.total_bytes) }}
                          </div>
                        </div>
                        <v-chip
                          size="x-small"
                          variant="tonal"
                          :color="batchStateColor(batch.state)"
                          :prepend-icon="batchStateIcon(batch.state)"
                        >
                          {{ batchStateLabel(batch) }}
                          <v-tooltip
                            v-if="batch.state === 'incomplete' && batch.part_numbers.length"
                            activator="parent"
                            location="top"
                          >
                            Found parts: {{ batch.part_numbers.join(', ') }} (waiting for missing parts)
                          </v-tooltip>
                        </v-chip>
                      </div>
                    </div>
                    <div v-else class="text-caption text-medium-emphasis">
                      No Takeout zip batches found in <code class="mono-code">/{{ acc.drive_folder }}</code>.
                    </div>
                  </div>
                </template>
              </div>

              <div
                v-if="driveStatuses[acc.id]"
                class="text-caption text-medium-emphasis mt-3 pt-2 border-t"
              >
                Checked {{ formatDateTime(driveStatuses[acc.id].checked_at) }}
              </div>
            </div>
          </v-col>
        </v-row>
      </v-card-text>
    </v-card>

    <!-- Confirm Delete Account Dialog -->
    <AppDialog
      v-model="deleteDialogOpen"
      :title="`Remove '${pendingDelete?.name ?? ''}'?`"
      :max-width="440"
      close-label="Cancel"
      close-aria-label="Close remove account dialog"
      test-id="delete-account-dialog"
      close-icon-test-id="close-delete-account-icon-btn"
      body-class="text-body-2 text-medium-emphasis"
    >
      This removes the OAuth credentials from <code class="mono-code">/data/sync.db</code>.
      All previously imported photos in <code class="mono-code">/photos</code> and deduplication
      records remain untouched.
      <template #actions>
        <v-btn variant="flat" color="error" @click="confirmDelete">Remove</v-btn>
      </template>
    </AppDialog>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, reactive, ref, watch } from 'vue'
import AppDialog from '../components/AppDialog.vue'
import {
  api,
  formatBytes,
  formatDateTime,
  type AccountDriveStatus,
  type AccountItem,
  type DriveBatchInfo,
} from '../api/client'
import { useAppState } from '../composables/useAppState'
import { useNotifications } from '../composables/useNotifications'

const { status, accounts, loadAccounts, refreshAll, triggerSync } = useAppState()
const { notify } = useNotifications()

const newName = ref('')
const newFolder = ref('Takeout')
const connecting = ref(false)
const folderDrafts = reactive<Record<number, string>>({})

const deleteDialogOpen = ref(false)
const pendingDelete = ref<AccountItem | null>(null)
const driveStatuses = reactive<Record<number, AccountDriveStatus>>({})
const checkingAllDrive = ref(false)
const checkingAccountDrive = reactive<Record<number, boolean>>({})

const enabledAccountsCount = computed(() => accounts.value.filter((a) => a.enabled).length)
const staleThresholdDays = computed(() => status.value?.config.stale_export_alert_days ?? 40)
const staleAccounts = computed(() => accounts.value.filter((a) => Boolean(a.stale_export)))

function formatShortDate(iso: string | null | undefined): string {
  if (!iso) return '—'
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return iso
  return d.toLocaleDateString(undefined, {
    year: 'numeric',
    month: 'short',
    day: 'numeric',
  })
}

function staleTooltip(acc: AccountItem): string {
  const days = acc.days_since_export ?? staleThresholdDays.value
  if (acc.last_export_at) {
    return `No new Takeout export processed in ${days} days (threshold: ${staleThresholdDays.value} days). Check or renew your Google Takeout schedule.`
  }
  return `No Takeout export has been processed since connecting ${days} days ago (threshold: ${staleThresholdDays.value} days).`
}

function quotaColor(quotaStatus: string): string {
  if (quotaStatus === 'critical') return 'error'
  if (quotaStatus === 'warning') return 'warning'
  if (quotaStatus === 'ok') return 'success'
  if (quotaStatus === 'unlimited') return 'info'
  return 'secondary'
}

function batchStateColor(state: string): string {
  if (state === 'ready') return 'primary'
  if (state === 'settling') return 'info'
  if (state === 'incomplete') return 'warning'
  if (state === 'completed') return 'success'
  return 'secondary'
}

function batchStateIcon(state: string): string {
  if (state === 'ready') return 'mdi-cloud-download-outline'
  if (state === 'settling') return 'mdi-timer-sand'
  if (state === 'incomplete') return 'mdi-alert-outline'
  if (state === 'completed') return 'mdi-check-circle-outline'
  return 'mdi-help-circle-outline'
}

function batchStateLabel(batch: DriveBatchInfo): string {
  if (batch.state === 'ready') return 'Ready'
  if (batch.state === 'settling') {
    const secs = batch.settle_remaining_seconds
    if (secs != null && secs > 0) {
      const mins = Math.ceil(secs / 60)
      return secs >= 60 ? `Settling (${mins}m left)` : `Settling (${secs}s left)`
    }
    return 'Settling'
  }
  if (batch.state === 'incomplete') return 'Incomplete'
  if (batch.state === 'completed') return 'Synced'
  return batch.state
}

function applyDriveStatusMap(statuses: Record<string, AccountDriveStatus>): void {
  for (const key of Object.keys(driveStatuses)) {
    delete driveStatuses[Number(key)]
  }
  for (const [idStr, item] of Object.entries(statuses)) {
    const numId = Number(idStr)
    if (!Number.isNaN(numId)) {
      driveStatuses[numId] = item
    }
  }
}

async function loadCachedDriveStatuses(): Promise<void> {
  try {
    const res = await api.getAccountsDriveStatus()
    applyDriveStatusMap(res.statuses)
  } catch {
    // non-fatal on initial load
  }
}

async function checkAllDrive(): Promise<void> {
  checkingAllDrive.value = true
  try {
    const res = await api.refreshAllAccountsDriveStatus(false)
    applyDriveStatusMap(res.statuses)
    await loadAccounts()
    notify('Updated Google Drive quota & pending exports', 'success')
  } catch (err) {
    notify(err instanceof Error ? err.message : 'Failed to check Google Drive', 'error')
  } finally {
    checkingAllDrive.value = false
  }
}

async function checkSingleDrive(acc: AccountItem): Promise<void> {
  checkingAccountDrive[acc.id] = true
  try {
    const res = await api.refreshAccountDriveStatus(acc.id)
    driveStatuses[acc.id] = res.status
    await loadAccounts()
    if (res.status.ok) {
      notify(`Updated Google Drive status for '${acc.name}'`, 'success')
    } else {
      notify(res.status.error || `Drive check failed for '${acc.name}'`, 'warning')
    }
  } catch (err) {
    notify(err instanceof Error ? err.message : `Failed to check Drive for '${acc.name}'`, 'error')
  } finally {
    checkingAccountDrive[acc.id] = false
  }
}

onMounted(() => {
  void loadCachedDriveStatuses()
})

watch(
  accounts,
  (list) => {
    for (const acc of list) {
      folderDrafts[acc.id] = acc.drive_folder
    }
  },
  { immediate: true },
)

const headers = [
  { title: 'Account', key: 'name', sortable: true },
  { title: 'Drive Folder', key: 'drive_folder', sortable: false },
  { title: 'Status', key: 'status', sortable: true },
  { title: 'Enabled', key: 'enabled', sortable: false },
  { title: 'Last Sync', key: 'last_sync_at', sortable: true },
  { title: 'Actions', key: 'actions', align: 'end' as const, sortable: false },
]

async function copyRedirectUri(): Promise<void> {
  const uri = status.value?.config.oauth_redirect_uri
  if (!uri) return
  try {
    await navigator.clipboard.writeText(uri)
    notify('Copied Authorized Redirect URI to clipboard', 'success')
  } catch {
    notify(uri, 'info')
  }
}

async function onConnect(): Promise<void> {
  if (!newName.value.trim()) return
  connecting.value = true
  try {
    const res = await api.startOAuth({
      name: newName.value.trim(),
      drive_folder: newFolder.value.trim() || 'Takeout',
    })
    window.location.href = res.auth_url
  } catch (err) {
    notify(err instanceof Error ? err.message : 'Failed to start Google OAuth', 'error')
  } finally {
    connecting.value = false
  }
}

async function onReconnect(acc: AccountItem): Promise<void> {
  try {
    const res = await api.startOAuth({
      name: acc.name,
      drive_folder: acc.drive_folder,
      reconnect_account_id: acc.id,
    })
    window.location.href = res.auth_url
  } catch (err) {
    notify(err instanceof Error ? err.message : 'Failed to start reconnect flow', 'error')
  }
}

async function saveFolder(acc: AccountItem): Promise<void> {
  const draft = (folderDrafts[acc.id] || '').trim() || 'Takeout'
  try {
    await api.patchAccount(acc.id, { drive_folder: draft })
    delete driveStatuses[acc.id]
    notify(`Updated Drive folder for '${acc.name}'`, 'success')
    await loadAccounts()
  } catch (err) {
    notify(err instanceof Error ? err.message : 'Failed to update folder', 'error')
  }
}

async function toggleEnabled(acc: AccountItem, enabled: boolean): Promise<void> {
  try {
    await api.patchAccount(acc.id, { enabled })
    await loadAccounts()
  } catch (err) {
    notify(err instanceof Error ? err.message : 'Failed to update account state', 'error')
  }
}

function openDeleteDialog(acc: AccountItem): void {
  pendingDelete.value = acc
  deleteDialogOpen.value = true
}

async function confirmDelete(): Promise<void> {
  const acc = pendingDelete.value
  if (!acc) return
  deleteDialogOpen.value = false
  try {
    await api.deleteAccount(acc.id)
    notify(`Removed account '${acc.name}'`, 'success')
    await refreshAll()
  } catch (err) {
    notify(err instanceof Error ? err.message : 'Failed to remove account', 'error')
  }
}
</script>
