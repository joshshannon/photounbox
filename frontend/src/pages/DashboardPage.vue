<template>
  <div>
    <!-- Page Header -->
    <div class="d-flex flex-wrap align-center justify-space-between ga-3 mb-5">
      <div>
        <h1 class="page-heading">PhotoUnbox</h1>
        <div class="text-body-2 text-medium-emphasis" data-testid="app-tagline">
          Unbox, merge &amp; deduplicate Google Photos Takeout archives
        </div>
      </div>
      <div class="d-flex flex-wrap ga-2">
        <v-btn
          v-if="status?.running"
          variant="tonal"
          color="error"
          prepend-icon="mdi-stop-circle-outline"
          :loading="Boolean(status?.active_run?.cancelling)"
          @click="cancelSync()"
        >
          {{ status?.active_run?.cancelling ? 'Stopping...' : 'Stop Run' }}
        </v-btn>
        <v-btn
          variant="tonal"
          color="primary"
          prepend-icon="mdi-flask-outline"
          :disabled="status?.running"
          @click="triggerSync({ dryRun: true })"
        >
          Run Dry-Run
        </v-btn>
        <v-btn
          variant="flat"
          color="primary"
          prepend-icon="mdi-play"
          :disabled="status?.running"
          @click="triggerSync({ dryRun: false })"
        >
          Run Sync Now
        </v-btn>
      </div>
    </div>

    <v-alert
      v-if="status && !status.config.oauth_configured"
      type="warning"
      variant="tonal"
      rounded="xl"
      class="mb-5"
      data-testid="oauth-setup-banner"
    >
      <div class="font-weight-medium mb-1">Google OAuth is not configured yet</div>
      <div class="text-body-2">
        Set <code class="mono-code">GOOGLE_CLIENT_ID</code>,
        <code class="mono-code">GOOGLE_CLIENT_SECRET</code>, and
        <code class="mono-code">BASE_URL</code> in your container environment, and add
        <code class="mono-code">{{ status.config.oauth_redirect_uri }}</code> as an Authorized
        Redirect URI in Google Cloud Console.
      </div>
    </v-alert>

    <!-- Live Active Run Progress -->
    <ActiveRunProgressCard
      v-if="status?.running && status.active_run"
      :active-run="status.active_run"
      @open-logs="openActiveRunLogs"
    />

    <!-- MD3 KPI Row -->
    <v-row class="mb-4">
      <v-col cols="12" sm="6" lg="3">
        <v-card
          class="md3-card md3-card-interactive pa-5 h-100 cursor-pointer"
          data-testid="kpi-library-card"
          @click="router.push('/library')"
        >
          <div class="d-flex align-center justify-space-between mb-3">
            <span class="text-overline text-medium-emphasis">Library Photos</span>
            <v-avatar color="primary" variant="tonal" size="36" rounded="lg">
              <v-icon icon="mdi-image-multiple-outline" size="20" />
            </v-avatar>
          </div>
          <div class="kpi-value" data-testid="kpi-active-photos">
            {{ status?.library.active ?? '—' }}
          </div>
          <div class="text-caption text-medium-emphasis mt-1" data-testid="kpi-library-subtitle">
            Active unique files in /photos
            <span v-if="(status?.library.active_bytes ?? 0) > 0">
              · {{ formatBytes(status?.library.active_bytes) }}
            </span>
          </div>
        </v-card>
      </v-col>

      <v-col cols="12" sm="6" lg="3">
        <v-card
          class="md3-card md3-card-interactive pa-5 h-100 cursor-pointer"
          @click="router.push('/accounts')"
        >
          <div class="d-flex align-center justify-space-between mb-3">
            <span class="text-overline text-medium-emphasis">Connected Accounts</span>
            <v-avatar color="secondary" variant="tonal" size="36" rounded="lg">
              <v-icon icon="mdi-account-multiple-outline" size="20" />
            </v-avatar>
          </div>
          <div class="kpi-value" data-testid="kpi-accounts-count">
            {{ status?.accounts_count ?? '—' }}
          </div>
          <div class="text-caption text-medium-emphasis mt-1">
            {{ healthyAccountsCount }} healthy · {{ attentionAccountsCount }} need attention
          </div>
        </v-card>
      </v-col>

      <v-col cols="12" sm="6" lg="3">
        <v-card
          class="md3-card md3-card-interactive pa-5 h-100 cursor-pointer"
          @click="router.push('/dupes')"
        >
          <div class="d-flex align-center justify-space-between mb-3">
            <span class="text-overline text-medium-emphasis">Dupes to Review</span>
            <v-avatar color="warning" variant="tonal" size="36" rounded="lg">
              <v-icon icon="mdi-compare" size="20" />
            </v-avatar>
          </div>
          <div class="kpi-value" data-testid="kpi-quarantined">
            {{ status?.library.quarantined ?? '—' }}
          </div>
          <div class="text-caption text-medium-emphasis mt-1">
            Purged historically: {{ status?.library.purged ?? 0 }}
            <span v-if="(status?.library.superseded ?? 0) > 0">
              · Superseded edits: {{ status?.library.superseded }}
            </span>
            <span v-if="(status?.library.reclaimed_bytes ?? 0) > 0">
              · {{ formatBytes(status?.library.reclaimed_bytes) }} reclaimed
            </span>
          </div>
        </v-card>
      </v-col>

      <v-col cols="12" sm="6" lg="3">
        <v-card
          class="md3-card md3-card-interactive pa-5 h-100 cursor-pointer"
          @click="router.push('/runs')"
        >
          <div class="d-flex align-center justify-space-between mb-3">
            <span class="text-overline text-medium-emphasis">Next Scheduled Run</span>
            <v-avatar color="info" variant="tonal" size="36" rounded="lg">
              <v-icon icon="mdi-clock-outline" size="20" />
            </v-avatar>
          </div>
          <div class="text-subtitle-1 font-weight-bold mt-2">
            {{ formatDateTime(status?.next_scheduled_run) }}
          </div>
          <div class="text-caption text-medium-emphasis mono-code mt-1">
            {{ status?.config.schedule_cron || 'manual' }} ({{ status?.config.tz || 'UTC' }})
          </div>
        </v-card>
      </v-col>
    </v-row>

    <!-- Overview Cards -->
    <v-row>
      <v-col cols="12" lg="6">
        <v-card class="md3-card h-100">
          <v-card-item class="py-4 px-5">
            <v-card-title class="text-subtitle-1 font-weight-bold">Account Health</v-card-title>
            <template #append>
              <v-btn variant="text" color="primary" size="small" to="/accounts">
                Manage Accounts
              </v-btn>
            </template>
          </v-card-item>
          <v-divider />

          <v-list v-if="accounts.length" lines="two" class="py-1">
            <v-list-item v-for="acc in accounts" :key="acc.id" class="px-5">
              <template #prepend>
                <v-avatar
                  :color="
                    acc.status === 'healthy'
                      ? acc.stale_export
                        ? 'warning'
                        : 'success'
                      : acc.status === 'needs_reauth'
                        ? 'warning'
                        : 'error'
                  "
                  variant="tonal"
                  size="40"
                >
                  <v-icon
                    :icon="
                      acc.status === 'healthy'
                        ? acc.stale_export
                          ? 'mdi-calendar-alert'
                          : 'mdi-cloud-check-outline'
                        : 'mdi-account-alert-outline'
                    "
                  />
                </v-avatar>
              </template>

              <v-list-item-title class="font-weight-medium d-flex flex-wrap align-center ga-2">
                <span>{{ acc.name }}</span>
                <v-chip v-if="!acc.enabled" size="x-small" variant="tonal">Disabled</v-chip>
                <v-chip
                  v-if="acc.stale_export"
                  size="x-small"
                  variant="tonal"
                  color="warning"
                  prepend-icon="mdi-calendar-alert"
                  :data-testid="`dashboard-stale-badge-${acc.name}`"
                >
                  Takeout Stale ({{ acc.days_since_export }}d)
                  <v-tooltip activator="parent" location="top">
                    No Takeout export processed in {{ acc.days_since_export }} days (threshold:
                    {{ status?.config.stale_export_alert_days ?? 40 }} days)
                  </v-tooltip>
                </v-chip>
              </v-list-item-title>
              <v-list-item-subtitle>
                {{ acc.email || '—' }} · Folder: <span class="mono-code">{{ acc.drive_folder }}</span>
              </v-list-item-subtitle>

              <template #append>
                <v-chip
                  size="small"
                  variant="tonal"
                  :color="
                    acc.status === 'healthy'
                      ? 'success'
                      : acc.status === 'needs_reauth'
                        ? 'warning'
                        : 'error'
                  "
                >
                  {{
                    acc.status === 'healthy'
                      ? 'Healthy'
                      : acc.status === 'needs_reauth'
                        ? 'Needs Re-auth'
                        : 'Error'
                  }}
                </v-chip>
              </template>
            </v-list-item>
          </v-list>

          <v-card-text v-else class="text-center text-medium-emphasis py-10">
            <v-icon icon="mdi-cloud-off-outline" size="40" class="mb-2" />
            <div>No Google accounts connected yet.</div>
            <v-btn variant="tonal" color="primary" size="small" to="/accounts" class="mt-3">
              Connect Google Account
            </v-btn>
          </v-card-text>
        </v-card>
      </v-col>

      <v-col cols="12" lg="6">
        <v-card class="md3-card h-100">
          <v-card-item class="py-4 px-5">
            <v-card-title class="text-subtitle-1 font-weight-bold">Recent Sync Runs</v-card-title>
            <template #append>
              <v-btn variant="text" color="primary" size="small" to="/runs">
                View All Runs
              </v-btn>
            </template>
          </v-card-item>
          <v-divider />

          <v-list v-if="recentRuns.length" lines="two" class="py-1">
            <v-list-item v-for="run in recentRuns" :key="run.id" class="px-5">
              <v-list-item-title class="d-flex align-center flex-wrap ga-2">
                <span class="font-weight-medium">{{ formatDateTime(run.started_at) }}</span>
                <v-chip size="x-small" variant="tonal">{{ run.trigger }}</v-chip>
                <v-chip v-if="run.dry_run" size="x-small" color="info" variant="tonal">DRY-RUN</v-chip>
                <v-chip v-if="run.local_only" size="x-small" color="secondary" variant="tonal">LOCAL</v-chip>
              </v-list-item-title>
              <v-list-item-subtitle>
                <span>{{ runDurationLabel(run) }}</span>
                <template v-if="run.status === 'up_to_date'">
                  ·
                  {{
                    (run.summary.batches_skipped ?? 0) > 0
                      ? `${run.summary.batches_skipped} ${run.summary.batches_skipped === 1 ? 'batch' : 'batches'} already processed`
                      : 'All batches already processed'
                  }}
                </template>
                <template v-else-if="run.status === 'skipped'">
                  · No ready batches found
                </template>
                <template v-else>
                  · Imported: <strong>{{ run.summary.new_imported ?? 0 }}</strong> · Exact:
                  {{
                    (run.summary.exact_dupes_skipped_same_account ?? 0) +
                    (run.summary.exact_dupes_skipped_cross_account ?? 0)
                  }}
                  · {{ formatVisualDupesSummary(run.summary) }}
                </template>
              </v-list-item-subtitle>

              <template #append>
                <v-chip
                  size="small"
                  variant="tonal"
                  :color="runStatusColor(run.status)"
                >
                  {{ run.status }}
                  <v-tooltip v-if="runStatusTooltip(run)" activator="parent" location="top">
                    {{ runStatusTooltip(run) }}
                  </v-tooltip>
                </v-chip>
              </template>
            </v-list-item>
          </v-list>

          <v-card-text v-else class="text-center text-medium-emphasis py-10">
            <v-icon icon="mdi-history" size="40" class="mb-2" />
            <div>No sync runs recorded yet.</div>
          </v-card-text>
        </v-card>
      </v-col>
    </v-row>

    <!-- Storage & Disk Space Telemetry -->
    <v-card
      v-if="status?.storage"
      class="md3-card mt-5"
      data-testid="storage-telemetry-card"
    >
      <div class="d-flex flex-wrap align-center justify-space-between ga-3 py-4 px-5">
        <div class="d-flex align-center ga-3 min-w-0">
          <v-avatar color="primary" variant="tonal" size="36" rounded="lg" class="flex-shrink-0">
            <v-icon icon="mdi-harddisk" size="20" />
          </v-avatar>
          <div class="min-w-0">
            <div class="text-subtitle-1 font-weight-bold">Storage &amp; Disk Space</div>
            <div class="text-caption text-medium-emphasis">
              Library footprint, space reclaimed by deduplication, and mounted volume headroom
            </div>
          </div>
        </div>
        <v-chip
          size="small"
          variant="tonal"
          prepend-icon="mdi-database-outline"
          class="mono-code flex-shrink-0"
          data-testid="storage-db-size"
        >
          sync.db: {{ formatBytes(status.storage.db_size_bytes) }}
        </v-chip>
      </div>
      <v-divider />

      <v-card-text class="pa-5">
        <v-row>
          <!-- Library Storage Breakdown -->
          <v-col cols="12" lg="6" data-testid="storage-library-breakdown">
            <div class="text-overline text-medium-emphasis mb-3">Library Breakdown</div>

            <v-row dense class="mb-4">
              <v-col cols="12" sm="4">
                <div class="border rounded-lg pa-3 h-100">
                  <div class="text-caption text-medium-emphasis">Active Library</div>
                  <div class="text-subtitle-1 font-weight-bold mt-1" data-testid="storage-active-bytes">
                    {{ formatBytes(status.library.active_bytes ?? 0) }}
                  </div>
                  <div class="text-caption text-medium-emphasis">
                    {{ (status.library.active ?? 0).toLocaleString() }} in <span class="mono-code">/photos</span>
                  </div>
                </div>
              </v-col>
              <v-col cols="12" sm="4">
                <div class="border rounded-lg pa-3 h-100">
                  <div class="text-caption text-medium-emphasis">In Review</div>
                  <div class="text-subtitle-1 font-weight-bold mt-1" data-testid="storage-quarantined-bytes">
                    {{ formatBytes(status.library.quarantined_bytes ?? 0) }}
                  </div>
                  <div class="text-caption text-medium-emphasis">
                    {{ (status.library.quarantined ?? 0).toLocaleString() }} in <span class="mono-code">/dupes_review</span>
                  </div>
                </div>
              </v-col>
              <v-col cols="12" sm="4">
                <div class="border rounded-lg pa-3 h-100">
                  <div class="text-caption text-medium-emphasis">Reclaimed</div>
                  <div class="text-subtitle-1 font-weight-bold text-success mt-1" data-testid="storage-reclaimed-bytes">
                    {{ formatBytes(status.library.reclaimed_bytes ?? 0) }}
                  </div>
                  <div class="text-caption text-medium-emphasis">
                    {{ ((status.library.purged ?? 0) + (status.library.superseded ?? 0)).toLocaleString() }} purged / superseded
                  </div>
                </div>
              </v-col>
            </v-row>

            <div v-if="accountStorageRows.length > 0" data-testid="storage-by-account">
              <div class="text-caption font-weight-medium text-medium-emphasis mb-2">
                Active Library by Account
              </div>
              <div class="d-flex flex-column ga-2">
                <div
                  v-for="row in accountStorageRows"
                  :key="row.account"
                  :data-testid="`storage-account-row-${row.account}`"
                >
                  <div class="d-flex align-center justify-space-between text-caption mb-1">
                    <span class="font-weight-medium">
                      {{ row.account }}
                      <span class="text-medium-emphasis font-weight-regular">
                        ({{ row.count.toLocaleString() }} {{ row.count === 1 ? 'file' : 'files' }})
                      </span>
                    </span>
                    <span class="mono-code text-medium-emphasis">
                      {{ formatBytes(row.bytes) }} · {{ row.percent }}%
                    </span>
                  </div>
                  <v-progress-linear
                    :model-value="row.percent"
                    color="primary"
                    height="6"
                    rounded
                  />
                </div>
              </div>
            </div>
            <div v-else class="text-caption text-medium-emphasis">
              No synced media recorded yet.
            </div>
          </v-col>

          <!-- Mounted Volume Disk Usage -->
          <v-col cols="12" lg="6" data-testid="storage-volumes-panel">
            <div class="text-overline text-medium-emphasis mb-3">
              Mounted Volumes ({{ groupedVolumes.length === 1 ? 'Shared Disk' : `${groupedVolumes.length} Filesystems` }})
            </div>

            <div class="d-flex flex-column ga-4">
              <div
                v-for="grp in groupedVolumes"
                :key="grp.key"
                class="border rounded-lg pa-3"
                :data-testid="`storage-volume-group-${grp.key}`"
              >
                <div class="d-flex flex-wrap align-center justify-space-between ga-2 mb-2">
                  <div class="d-flex flex-wrap align-center ga-1">
                    <v-chip
                      v-for="vol in grp.volumes"
                      :key="vol.id"
                      size="x-small"
                      variant="tonal"
                      class="mono-code"
                      :data-testid="`storage-volume-chip-${vol.id}`"
                    >
                      {{ vol.path }}
                      <v-tooltip activator="parent" location="top">{{ vol.label }}</v-tooltip>
                    </v-chip>
                  </div>
                  <v-chip
                    size="x-small"
                    variant="tonal"
                    :color="volumeColor(grp.status)"
                    class="font-weight-medium"
                  >
                    {{ grp.used_percent != null ? `${grp.used_percent}% used` : 'Unavailable' }}
                  </v-chip>
                </div>

                <v-progress-linear
                  v-if="grp.used_percent != null"
                  :model-value="grp.used_percent"
                  :color="volumeColor(grp.status)"
                  height="8"
                  rounded
                  class="mb-2"
                />

                <div class="d-flex flex-wrap align-center justify-space-between ga-2 text-caption text-medium-emphasis">
                  <span v-if="grp.free_bytes != null && grp.total_bytes != null">
                    <strong class="text-high-emphasis">{{ formatBytes(grp.free_bytes) }} free</strong>
                    of {{ formatBytes(grp.total_bytes) }}
                  </span>
                  <span v-else>Disk usage unavailable</span>
                  <span v-if="grp.used_bytes != null">
                    {{ formatBytes(grp.used_bytes) }} used
                  </span>
                </div>

                <div
                  v-if="grp.hasStaging && status.storage.staging_max_archive_bytes != null"
                  class="d-flex align-center ga-1 text-caption text-medium-emphasis mt-2 pt-2 border-t"
                  data-testid="storage-staging-headroom"
                >
                  <v-icon icon="mdi-folder-zip-outline" size="14" class="flex-shrink-0" />
                  <span>
                    Staging headroom: up to ~<strong class="text-high-emphasis">{{
                      formatBytes(status.storage.staging_max_archive_bytes)
                    }}</strong>
                    Takeout batch ({{ status.storage.disk_space_multiplier }}× safety factor)
                  </span>
                </div>
              </div>
            </div>
          </v-col>
        </v-row>
      </v-card-text>
    </v-card>

    <!-- Per-Run Log Viewer Dialog -->
    <RunLogsDialog v-model="runLogsDialogOpen" :run="selectedLogRun" />
  </div>
</template>

<script setup lang="ts">
import { computed, onUnmounted, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import ActiveRunProgressCard from '../components/ActiveRunProgressCard.vue'
import RunLogsDialog, { type RunLogTarget } from '../components/RunLogsDialog.vue'
import {
  formatBytes,
  formatDateTime,
  formatDuration,
  formatVisualDupesSummary,
  runStatusColor,
  runStatusTooltip,
  type ActiveRunInfo,
  type SyncRunItem,
  type VolumeDiskUsage,
} from '../api/client'
import { useAppState } from '../composables/useAppState'

const router = useRouter()
const { status, accounts, runs, triggerSync, cancelSync } = useAppState()

const runLogsDialogOpen = ref(false)
const selectedLogRun = ref<RunLogTarget | null>(null)

function openActiveRunLogs(activeRun: ActiveRunInfo): void {
  if (activeRun.run_id == null) return
  const matchingRun = runs.value.find((r) => r.id === activeRun.run_id)
  selectedLogRun.value = matchingRun ?? {
    id: activeRun.run_id,
    status: 'running',
    started_at: activeRun.started_at,
    finished_at: null,
  }
  runLogsDialogOpen.value = true
}

const nowTick = ref(Date.now())
let durationTickTimer: number | null = null

const hasRunningItem = computed(
  () => Boolean(status.value?.running) || runs.value.some((r) => r.status === 'running'),
)

watch(
  hasRunningItem,
  (isRunning) => {
    if (isRunning && durationTickTimer === null) {
      nowTick.value = Date.now()
      durationTickTimer = window.setInterval(() => {
        if (!document.hidden) {
          nowTick.value = Date.now()
        }
      }, 1000)
    } else if (!isRunning && durationTickTimer !== null) {
      window.clearInterval(durationTickTimer)
      durationTickTimer = null
    }
  },
  { immediate: true },
)

onUnmounted(() => {
  if (durationTickTimer !== null) {
    window.clearInterval(durationTickTimer)
    durationTickTimer = null
  }
})

function runDurationLabel(run: SyncRunItem): string {
  return formatDuration(
    run.started_at,
    run.finished_at,
    run.status === 'running' ? nowTick.value : undefined,
  )
}

const healthyAccountsCount = computed(
  () => accounts.value.filter((a) => a.status === 'healthy' && !a.stale_export).length,
)
const attentionAccountsCount = computed(
  () => accounts.value.filter((a) => a.status !== 'healthy' || Boolean(a.stale_export)).length,
)
const recentRuns = computed(() => runs.value.slice(0, 5))

const accountStorageRows = computed(() => {
  const rows = status.value?.storage?.by_account ?? []
  const totalBytes = rows.reduce((sum, r) => sum + (r.bytes || 0), 0)
  return rows.map((r) => ({
    ...r,
    percent: totalBytes > 0 ? Math.max(1, Math.round((r.bytes / totalBytes) * 100)) : 0,
  }))
})

interface GroupedVolume {
  key: string
  volumes: VolumeDiskUsage[]
  total_bytes: number | null
  used_bytes: number | null
  free_bytes: number | null
  used_percent: number | null
  status: string
  hasStaging: boolean
}

const groupedVolumes = computed<GroupedVolume[]>(() => {
  const vols = status.value?.storage?.volumes ?? []
  const groups = new Map<string, GroupedVolume>()
  for (const vol of vols) {
    const key = vol.fs_group != null ? `fs-${vol.fs_group}` : `vol-${vol.id}`
    const existing = groups.get(key)
    if (existing) {
      existing.volumes.push(vol)
      if (vol.id === 'staging') existing.hasStaging = true
    } else {
      groups.set(key, {
        key,
        volumes: [vol],
        total_bytes: vol.total_bytes,
        used_bytes: vol.used_bytes,
        free_bytes: vol.free_bytes,
        used_percent: vol.used_percent,
        status: vol.status,
        hasStaging: vol.id === 'staging',
      })
    }
  }
  return Array.from(groups.values())
})

function volumeColor(volStatus: string): string {
  if (volStatus === 'critical') return 'error'
  if (volStatus === 'warning') return 'warning'
  if (volStatus === 'ok') return 'success'
  return 'secondary'
}
</script>
