<template>
  <div>
    <div class="d-flex flex-wrap align-center justify-space-between ga-3 mb-5">
      <div>
        <h1 class="page-heading">Sync Runs History</h1>
        <div class="text-body-2 text-medium-emphasis">
          Trigger manual sync passes, inspect per-run metrics &amp; logs, and clean up past runs
        </div>
      </div>
      <div class="d-flex flex-wrap ga-2">
        <v-btn
          v-if="status?.running"
          variant="flat"
          color="error"
          prepend-icon="mdi-stop-circle-outline"
          :loading="Boolean(status?.active_run?.cancelling)"
          data-testid="runs-stop-btn"
          @click="cancelSync()"
        >
          {{ status?.active_run?.cancelling ? 'Stopping...' : 'Stop Active Run' }}
        </v-btn>
        <v-btn
          variant="tonal"
          color="secondary"
          prepend-icon="mdi-folder-zip-outline"
          :disabled="status?.running"
          data-testid="local-dry-run-btn"
          @click="triggerSync({ dryRun: true, localOnly: true })"
        >
          Local-Only Dry-Run
        </v-btn>
        <v-btn
          variant="tonal"
          color="primary"
          prepend-icon="mdi-flask-outline"
          :disabled="status?.running"
          @click="triggerSync({ dryRun: true })"
        >
          Drive Dry-Run
        </v-btn>
        <v-btn
          variant="flat"
          color="primary"
          prepend-icon="mdi-play"
          :disabled="status?.running"
          @click="triggerSync({ dryRun: false })"
        >
          Run Live Sync
        </v-btn>
      </div>
    </div>

    <!-- Live Active Run Progress -->
    <ActiveRunProgressCard
      v-if="status?.running && status.active_run"
      :active-run="status.active_run"
    />

    <!-- Filter Bar -->
    <v-card class="md3-card pa-3 pa-sm-4 mb-4" data-testid="runs-filters-card">
      <v-row dense align="center">
        <v-col cols="12" :md="hasActiveFilters ? 5 : 6">
          <v-select
            v-model="selectedStatuses"
            :items="RUN_STATUS_OPTIONS"
            item-title="title"
            item-value="value"
            label="Statuses"
            placeholder="All statuses"
            multiple
            chips
            closable-chips
            clearable
            density="compact"
            variant="outlined"
            hide-details
            prepend-inner-icon="mdi-filter-variant"
            data-testid="runs-status-filter"
          >
            <template #chip="{ props, item }">
              <v-chip
                v-bind="props"
                size="x-small"
                variant="tonal"
                :color="runStatusColor(String(item.value))"
              >
                {{ item.title }}
              </v-chip>
            </template>
            <template #item="{ props, item }">
              <v-list-item v-bind="props" :title="undefined">
                <template #title>
                  <v-chip
                    size="x-small"
                    variant="tonal"
                    :color="runStatusColor(String(item.value))"
                  >
                    {{ item.title }}
                  </v-chip>
                </template>
              </v-list-item>
            </template>
          </v-select>
        </v-col>

        <v-col cols="12" sm="6" md="3">
          <v-text-field
            v-model="dateFrom"
            type="date"
            label="From"
            density="compact"
            variant="outlined"
            hide-details
            clearable
            :max="dateTo || undefined"
            data-testid="runs-date-from"
          />
        </v-col>

        <v-col cols="12" sm="6" :md="hasActiveFilters ? 4 : 3">
          <div class="d-flex align-center ga-2">
            <v-text-field
              v-model="dateTo"
              type="date"
              label="To"
              density="compact"
              variant="outlined"
              hide-details
              clearable
              :min="dateFrom || undefined"
              class="flex-grow-1"
              data-testid="runs-date-to"
            />
            <v-btn
              v-if="hasActiveFilters"
              variant="text"
              size="small"
              prepend-icon="mdi-filter-remove-outline"
              class="flex-shrink-0"
              data-testid="runs-clear-filters-btn"
              @click="clearFilters"
            >
              Clear
            </v-btn>
          </div>
        </v-col>
      </v-row>
    </v-card>

    <!-- Run History -->
    <v-card class="md3-card mb-6">
      <v-card-item class="py-4 px-5">
        <v-card-title class="text-subtitle-1 font-weight-bold d-flex align-center flex-wrap ga-2">
          <span>Recent Runs</span>
          <v-chip
            v-if="hasActiveFilters || pageRunsTotal > 0"
            size="x-small"
            variant="tonal"
            data-testid="runs-count-chip"
          >
            {{
              pageRunsTotal > displayedRuns.length
                ? `${displayedRuns.length} of ${pageRunsTotal}`
                : `${pageRunsTotal} ${pageRunsTotal === 1 ? 'run' : 'runs'}`
            }}
          </v-chip>
        </v-card-title>
        <template #append>
          <v-btn
            variant="text"
            size="small"
            prepend-icon="mdi-refresh"
            :loading="pageRunsLoading"
            @click="refreshRuns"
          >
            Refresh
          </v-btn>
        </template>
      </v-card-item>
      <v-divider />

      <v-data-table
        :headers="headers"
        :items="displayedRuns"
        :loading="pageRunsLoading && displayedRuns.length === 0"
        item-key="id"
        :items-per-page="10"
        :no-data-text="
          hasActiveFilters
            ? 'No sync runs match the selected filters.'
            : 'No sync runs recorded yet.'
        "
        data-testid="runs-table"
      >
        <template #item.started_at="{ item }">
          <div class="py-2">
            <div class="font-weight-medium text-no-wrap">{{ formatDateTime(item.started_at) }}</div>
            <div class="d-flex align-center flex-wrap ga-1 mt-1">
              <v-chip size="x-small" variant="tonal">{{ item.trigger }}</v-chip>
              <v-chip v-if="item.dry_run" size="x-small" color="info" variant="tonal">DRY-RUN</v-chip>
              <v-chip v-if="item.local_only" size="x-small" color="secondary" variant="tonal">LOCAL</v-chip>
              <v-chip v-if="item.account_filter" size="x-small" color="accent" variant="tonal">
                {{ item.account_filter }}
              </v-chip>
            </div>
          </div>
        </template>

        <template #item.status="{ item }">
          <div class="py-2">
            <div class="d-flex align-center ga-2">
              <v-chip
                size="small"
                variant="tonal"
                :color="runStatusColor(item.status)"
              >
                {{ item.status }}
                <v-tooltip v-if="runStatusTooltip(item)" activator="parent" location="top">
                  {{ runStatusTooltip(item) }}
                </v-tooltip>
              </v-chip>
              <v-btn
                v-if="item.status === 'running'"
                size="x-small"
                variant="tonal"
                color="error"
                prepend-icon="mdi-stop"
                :disabled="
                  status?.active_run?.run_id === item.id && Boolean(status?.active_run?.cancelling)
                "
                :data-testid="`stop-run-btn-${item.id}`"
                @click="cancelSync(item.id)"
              >
                Stop
              </v-btn>
            </div>
            <div
              class="text-caption text-medium-emphasis d-flex align-center flex-wrap ga-1 mt-1"
              :data-testid="`run-duration-${item.id}`"
            >
              <v-icon icon="mdi-timer-outline" size="13" />
              <span>{{ runDurationLabel(item) }}</span>
              <span v-if="item.status === 'running' && runProgressInlineLabel(item)">
                · {{ runProgressInlineLabel(item) }}
              </span>
            </div>
          </div>
        </template>

        <template #item.imported="{ item }">
          <div class="py-2 text-right">
            <strong>{{ item.summary?.new_imported ?? '—' }}</strong>
            <div
              v-if="(item.summary?.restored_missing ?? 0) > 0"
              class="text-caption text-success text-no-wrap"
            >
              +{{ item.summary?.restored_missing }} restored
            </div>
          </div>
        </template>

        <template #item.duplicates="{ item }">
          <div class="py-2 text-right">
            <div class="font-weight-medium text-no-wrap">
              {{ exactDupesCount(item) }} exact
            </div>
            <div class="text-caption text-medium-emphasis text-no-wrap">
              {{ formatVisualDupesSummary(item.summary) }}
            </div>
            <v-tooltip activator="parent" location="top">
              Exact skipped: {{ exactDupesCount(item) }} · Visual quarantined for review:
              {{ item.summary?.phash_dupes_quarantined ?? 0 }} · Higher-res upgrades:
              {{ item.summary?.phash_upgrades_replaced ?? 0 }}
            </v-tooltip>
          </div>
        </template>

        <template #item.errors="{ item }">
          <div class="py-2 text-right">
            <span :class="(item.summary?.errors ?? 0) > 0 ? 'text-error font-weight-bold' : ''">
              {{ item.summary?.errors ?? 0 }}
            </span>
            <div
              v-if="(item.summary?.metadata_warnings ?? 0) > 0"
              class="text-caption text-warning text-no-wrap"
            >
              {{ item.summary?.metadata_warnings }}
              {{ item.summary?.metadata_warnings === 1 ? 'warning' : 'warnings' }}
              <v-tooltip activator="parent" location="top">
                Non-fatal ExifTool write warnings (e.g. misnamed file extensions or read-only
                formats). Files still imported with filesystem timestamps preserved.
              </v-tooltip>
            </div>
          </div>
        </template>

        <template #item.actions="{ item }">
          <div class="d-flex align-center justify-end ga-1">
            <v-btn
              v-if="item.has_log"
              size="x-small"
              variant="tonal"
              color="primary"
              prepend-icon="mdi-text-box-outline"
              :data-testid="`view-run-logs-btn-${item.id}`"
              @click="openRunLogs(item)"
            >
              Logs
              <v-tooltip v-if="item.log_size_bytes != null" activator="parent" location="top">
                View run #{{ item.id }} log ({{ formatBytes(item.log_size_bytes) }})
              </v-tooltip>
            </v-btn>
            <v-btn
              icon="mdi-delete-outline"
              size="x-small"
              variant="text"
              color="error"
              :disabled="item.status === 'running' || deletingRun"
              :aria-label="`Delete run #${item.id}`"
              :data-testid="`delete-run-btn-${item.id}`"
              @click="openDeleteRun(item)"
            >
              <v-icon icon="mdi-delete-outline" size="18" />
              <v-tooltip activator="parent" location="top">
                {{ item.status === 'running' ? 'Cannot delete an active run' : `Delete run #${item.id}` }}
              </v-tooltip>
            </v-btn>
          </div>
        </template>
      </v-data-table>
    </v-card>

    <!-- Confirm Delete Run Dialog -->
    <AppDialog
      v-model="deleteRunDialogOpen"
      :title="`Delete sync run #${runPendingDelete?.id ?? ''}?`"
      :max-width="460"
      close-label="Cancel"
      close-aria-label="Close delete run dialog"
      test-id="delete-run-dialog"
      close-icon-test-id="close-delete-run-icon-btn"
      body-class="text-body-2 text-medium-emphasis"
    >
      Remove run <strong>#{{ runPendingDelete?.id }}</strong>
      ({{ runPendingDelete ? formatDateTime(runPendingDelete.started_at) : '' }}) and its saved log
      file from history? Your imported photos and deduplication records will not be affected.
      <template #actions>
        <v-btn
          variant="flat"
          color="error"
          :loading="deletingRun"
          data-testid="confirm-delete-run-btn"
          @click="confirmDeleteRun"
        >
          Delete Run
        </v-btn>
      </template>
    </AppDialog>

    <!-- Per-Run Log Viewer Dialog -->
    <AppDialog
      v-model="runLogsDialogOpen"
      :title="`Run #${selectedRun?.id ?? ''} Logs`"
      :max-width="1040"
      scrollable
      fullscreen-on-mobile
      close-label="Close"
      close-aria-label="Close run logs"
      test-id="run-logs-dialog"
      header-test-id="run-logs-dialog-header"
      header-meta-test-id="run-logs-header-meta"
      header-actions-test-id="run-logs-header-actions"
      close-icon-test-id="close-run-logs-btn"
      close-button-test-id="close-run-logs-footer-btn"
      body-class="d-flex flex-column"
    >
      <template #header-meta>
        <v-chip
          v-if="selectedRun"
          size="x-small"
          variant="tonal"
          :color="runStatusColor(selectedRun.status)"
        >
          {{ selectedRun.status }}
        </v-chip>
        <v-chip v-if="selectedRun" size="x-small" variant="tonal" prepend-icon="mdi-timer-outline">
          {{ runDurationLabel(selectedRun) }}
        </v-chip>
        <v-chip v-if="runLogsData" size="x-small" variant="tonal">
          {{ formatBytes(runLogsData.size_bytes) }}
        </v-chip>
        <span v-if="selectedRun" class="text-caption text-medium-emphasis">
          {{ formatDateTime(selectedRun.started_at) }}
        </span>
      </template>

      <template #header-actions>
        <v-btn
          variant="text"
          size="small"
          prepend-icon="mdi-refresh"
          :loading="runLogsLoading"
          @click="refreshSelectedRunLogs"
        >
          Refresh
        </v-btn>
        <v-btn
          variant="text"
          size="small"
          prepend-icon="mdi-content-copy"
          :disabled="!filteredRunLogText"
          @click="copySelectedRunLogs"
        >
          Copy
        </v-btn>
        <v-btn
          v-if="selectedRun"
          variant="tonal"
          color="primary"
          size="small"
          prepend-icon="mdi-download-outline"
          :href="`/api/runs/${selectedRun.id}/logs?download=true`"
          data-testid="download-run-log-btn"
        >
          Download
        </v-btn>
      </template>

      <div class="d-flex flex-wrap align-center ga-3 mb-3 flex-shrink-0">
        <v-text-field
          v-model="runLogSearch"
          density="compact"
          variant="outlined"
          hide-details
          clearable
          prepend-inner-icon="mdi-magnify"
          placeholder="Filter log lines (filename, account, error...)"
          class="run-logs-search-field flex-grow-1"
          data-testid="run-log-search"
        />
        <v-btn-toggle
          v-model="runLogLevel"
          mandatory
          density="compact"
          rounded="pill"
          variant="outlined"
          color="primary"
          class="run-logs-level-toggle flex-shrink-0"
        >
          <v-btn value="all" size="small" data-testid="run-log-level-all">All</v-btn>
          <v-btn value="warn" size="small" data-testid="run-log-level-warn">
            Warn &amp; Error
          </v-btn>
          <v-btn value="error" size="small" data-testid="run-log-level-error">Errors</v-btn>
        </v-btn-toggle>
      </div>

      <v-alert
        v-if="runLogsData?.truncated"
        type="info"
        variant="tonal"
        density="compact"
        rounded="lg"
        class="mb-3 flex-shrink-0"
      >
        Showing the trailing 512 KB of this run log. Click <strong>Download</strong> for the
        complete file.
      </v-alert>

      <v-progress-linear
        v-if="runLogsLoading && !runLogsData"
        indeterminate
        color="primary"
        rounded
        class="mb-3 flex-shrink-0"
      />

      <div
        ref="runLogsEl"
        :class="['logs-terminal', 'logs-terminal-dialog', { 'logs-terminal-dialog-fullscreen': xs }]"
        data-testid="run-logs-terminal"
        @scroll="onRunLogsScroll"
      >
        {{ filteredRunLogText || (runLogsLoading ? 'Loading run log...' : 'No matching log lines.') }}
      </div>

      <div class="d-flex flex-wrap align-center justify-space-between ga-2 mt-2 text-caption text-medium-emphasis flex-shrink-0">
        <span data-testid="run-log-line-count">
          Showing {{ filteredRunLogLines.length.toLocaleString() }} of
          {{ allRunLogLines.length.toLocaleString() }} lines
        </span>
        <v-btn
          v-if="!runLogsAutoFollow"
          variant="tonal"
          color="primary"
          size="x-small"
          prepend-icon="mdi-arrow-down"
          data-testid="run-logs-jump-bottom-btn"
          @click="jumpRunLogsToBottom"
        >
          Jump to bottom
        </v-btn>
        <span v-else-if="status?.config.run_log_retention_days">
          Per-run logs are retained in /data/logs/ for {{ status.config.run_log_retention_days }} days
        </span>
      </div>
    </AppDialog>
  </div>
</template>

<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import { useDisplay } from 'vuetify'
import ActiveRunProgressCard from '../components/ActiveRunProgressCard.vue'
import AppDialog from '../components/AppDialog.vue'
import {
  api,
  formatBytes,
  formatDateTime,
  formatDuration,
  formatVisualDupesSummary,
  RUN_STATUS_OPTIONS,
  runStatusColor,
  runStatusTooltip,
  type RunLogsResponse,
  type SyncRunItem,
} from '../api/client'
import { useAppState } from '../composables/useAppState'
import { useNotifications } from '../composables/useNotifications'

const { xs } = useDisplay()
const { status, runs, loadRuns, triggerSync, cancelSync } = useAppState()
const { notify } = useNotifications()
const SCROLL_BOTTOM_THRESHOLD_PX = 40
const RUNS_PAGE_LIMIT = 200

const selectedStatuses = ref<string[]>([])
const dateFrom = ref<string | null>(null)
const dateTo = ref<string | null>(null)
const pageRuns = ref<SyncRunItem[]>([])
const pageRunsTotal = ref(0)
const pageRunsLoading = ref(false)
let runsRequestSeq = 0

const hasActiveFilters = computed(
  () =>
    selectedStatuses.value.length > 0 ||
    Boolean((dateFrom.value || '').trim()) ||
    Boolean((dateTo.value || '').trim()),
)

function localDateStartIso(dateStr: string | null | undefined): string | null {
  const cleaned = (dateStr || '').trim()
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(cleaned)
  if (!m) return null
  return new Date(Number(m[1]), Number(m[2]) - 1, Number(m[3]), 0, 0, 0, 0).toISOString()
}

function localDateEndIso(dateStr: string | null | undefined): string | null {
  const cleaned = (dateStr || '').trim()
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(cleaned)
  if (!m) return null
  return new Date(Number(m[1]), Number(m[2]) - 1, Number(m[3]), 23, 59, 59, 999).toISOString()
}

async function loadFilteredRuns(): Promise<void> {
  const seq = ++runsRequestSeq
  pageRunsLoading.value = true
  try {
    const res = await api.getRuns({
      limit: RUNS_PAGE_LIMIT,
      statuses: selectedStatuses.value,
      started_after: localDateStartIso(dateFrom.value),
      started_before: localDateEndIso(dateTo.value),
    })
    if (seq !== runsRequestSeq) return
    pageRuns.value = res.runs
    pageRunsTotal.value = res.total ?? res.runs.length
  } catch (err) {
    if (seq !== runsRequestSeq) return
    notify(err instanceof Error ? err.message : 'Failed to load sync runs', 'error')
  } finally {
    if (seq === runsRequestSeq) {
      pageRunsLoading.value = false
    }
  }
}

async function refreshRuns(): Promise<void> {
  await Promise.all([loadRuns(), loadFilteredRuns()])
}

function clearFilters(): void {
  selectedStatuses.value = []
  dateFrom.value = null
  dateTo.value = null
}

const displayedRuns = computed<SyncRunItem[]>(() => {
  const active = status.value?.active_run
  const source = pageRuns.value.length > 0 || hasActiveFilters.value ? pageRuns.value : runs.value
  if (!active || active.run_id == null) return source
  return source.map((r) => {
    if (r.id === active.run_id && r.status === 'running') {
      return {
        ...r,
        progress: active.progress ?? r.progress,
        summary: active.summary ?? r.summary,
      }
    }
    return r
  })
})

watch([selectedStatuses, dateFrom, dateTo], () => {
  loadFilteredRuns()
})

watch(
  () => runs.value.map((r) => `${r.id}:${r.status}`).join(','),
  () => {
    loadFilteredRuns()
  },
)

onMounted(() => {
  loadFilteredRuns()
})

const runLogsEl = ref<HTMLElement | null>(null)
const runLogsAutoFollow = ref(true)
const deleteRunDialogOpen = ref(false)
const runPendingDelete = ref<SyncRunItem | null>(null)
const deletingRun = ref(false)

function isNearBottom(el: HTMLElement | null): boolean {
  if (!el) return true
  return el.scrollHeight - el.scrollTop - el.clientHeight <= SCROLL_BOTTOM_THRESHOLD_PX
}

function onRunLogsScroll(): void {
  runLogsAutoFollow.value = isNearBottom(runLogsEl.value)
}

function jumpRunLogsToBottom(): void {
  runLogsAutoFollow.value = true
  if (runLogsEl.value) {
    runLogsEl.value.scrollTop = runLogsEl.value.scrollHeight
  }
}

const nowTick = ref(Date.now())
let durationTickTimer: number | null = null

const runLogsDialogOpen = ref(false)
const selectedRun = ref<SyncRunItem | null>(null)
const runLogsData = ref<RunLogsResponse | null>(null)
const runLogsLoading = ref(false)
const runLogSearch = ref('')
const runLogLevel = ref<'all' | 'warn' | 'error'>('all')
let runLogPollTimer: number | null = null

const hasRunningItem = computed(
  () => Boolean(status.value?.running) || displayedRuns.value.some((r) => r.status === 'running'),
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

function exactDupesCount(run: SyncRunItem): number {
  return (
    (run.summary?.exact_dupes_skipped_same_account ?? 0) +
    (run.summary?.exact_dupes_skipped_cross_account ?? 0)
  )
}

function runDurationLabel(run: SyncRunItem): string {
  return formatDuration(
    run.started_at,
    run.finished_at,
    run.status === 'running' ? nowTick.value : undefined,
  )
}

function runProgressInlineLabel(run: SyncRunItem): string {
  const p = run.progress ?? (status.value?.active_run?.run_id === run.id ? status.value.active_run.progress : null)
  if (!p) return ''
  const phaseNames: Record<string, string> = {
    downloading_and_extracting: 'Downloading & Extracting',
    downloading: 'Downloading',
    extracting: 'Extracting',
    processing: 'Processing',
    discovering: 'Discovering',
    cleaning_up: 'Finalizing',
    starting: 'Starting',
  }
  const label = phaseNames[p.phase] || p.phase
  return p.percent != null ? `${label} ${Math.round(p.percent)}%` : label
}

const allRunLogLines = computed(() => {
  const content = runLogsData.value?.content ?? ''
  if (!content) return []
  return content.replace(/\n$/, '').split('\n')
})

const filteredRunLogLines = computed(() => {
  const query = (runLogSearch.value || '').trim().toLowerCase()
  const level = runLogLevel.value
  return allRunLogLines.value.filter((line) => {
    if (level === 'error' && !/\b(ERROR|CRITICAL)\b/.test(line)) {
      return false
    }
    if (level === 'warn' && !/\b(WARNING|ERROR|CRITICAL)\b/.test(line)) {
      return false
    }
    if (query && !line.toLowerCase().includes(query)) {
      return false
    }
    return true
  })
})

const filteredRunLogText = computed(() => filteredRunLogLines.value.join('\n'))

function stopRunLogPolling(): void {
  if (runLogPollTimer !== null) {
    window.clearInterval(runLogPollTimer)
    runLogPollTimer = null
  }
}

watch(runLogsDialogOpen, (isOpen) => {
  if (!isOpen) {
    stopRunLogPolling()
  }
})

onUnmounted(() => {
  stopRunLogPolling()
  if (durationTickTimer !== null) {
    window.clearInterval(durationTickTimer)
    durationTickTimer = null
  }
})

const headers = [
  { title: 'Run', key: 'started_at', sortable: true },
  { title: 'Status', key: 'status', sortable: true },
  { title: 'Imported', key: 'imported', align: 'end' as const, sortable: false },
  { title: 'Duplicates', key: 'duplicates', align: 'end' as const, sortable: false },
  { title: 'Errors', key: 'errors', align: 'end' as const, sortable: false },
  { title: 'Actions', key: 'actions', align: 'end' as const, sortable: false },
]

function openDeleteRun(run: SyncRunItem): void {
  runPendingDelete.value = run
  deleteRunDialogOpen.value = true
}

async function confirmDeleteRun(): Promise<void> {
  const target = runPendingDelete.value
  if (!target) return
  deletingRun.value = true
  try {
    await api.deleteRun(target.id)
    deleteRunDialogOpen.value = false
    runPendingDelete.value = null
    if (selectedRun.value?.id === target.id) {
      runLogsDialogOpen.value = false
      selectedRun.value = null
    }
    notify(`Deleted sync run #${target.id}`, 'success')
    await refreshRuns()
  } catch (err) {
    notify(err instanceof Error ? err.message : 'Failed to delete sync run', 'error')
  } finally {
    deletingRun.value = false
  }
}

async function fetchSelectedRunLogs(forceScroll = false): Promise<RunLogsResponse | null> {
  if (!selectedRun.value) return null
  const runId = selectedRun.value.id
  runLogsLoading.value = true
  try {
    const res = await api.getRunLogs(runId)
    if (selectedRun.value?.id !== runId) return null
    const shouldScroll = forceScroll || runLogsAutoFollow.value
    runLogsData.value = res
    if (shouldScroll) {
      await nextTick()
      if (runLogsEl.value && (forceScroll || runLogsAutoFollow.value)) {
        runLogsEl.value.scrollTop = runLogsEl.value.scrollHeight
      }
    }
    if (!res.running) {
      stopRunLogPolling()
    }
    return res
  } catch (err) {
    if (selectedRun.value?.id === runId) {
      notify(err instanceof Error ? err.message : 'Failed to load run logs', 'error')
      stopRunLogPolling()
    }
    return null
  } finally {
    runLogsLoading.value = false
  }
}

async function openRunLogs(run: SyncRunItem): Promise<void> {
  stopRunLogPolling()
  selectedRun.value = run
  runLogsData.value = null
  runLogSearch.value = ''
  runLogLevel.value = 'all'
  runLogsAutoFollow.value = true
  runLogsDialogOpen.value = true
  const loaded = await fetchSelectedRunLogs(true)
  if (runLogsDialogOpen.value && loaded?.running) {
    runLogPollTimer = window.setInterval(() => {
      if (!document.hidden && runLogsDialogOpen.value) {
        fetchSelectedRunLogs(false)
      }
    }, 3000)
  }
}

async function refreshSelectedRunLogs(): Promise<void> {
  await fetchSelectedRunLogs(false)
}

async function copySelectedRunLogs(): Promise<void> {
  try {
    await navigator.clipboard.writeText(filteredRunLogText.value)
    notify('Run logs copied to clipboard', 'success')
  } catch {
    notify('Unable to access clipboard', 'warning')
  }
}
</script>
