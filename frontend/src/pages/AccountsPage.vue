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
import { computed, reactive, ref, watch } from 'vue'
import AppDialog from '../components/AppDialog.vue'
import { api, formatDateTime, type AccountItem } from '../api/client'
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
