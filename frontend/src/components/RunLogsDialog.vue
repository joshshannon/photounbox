<template>
  <AppDialog
    :model-value="modelValue"
    :title="`Run #${effectiveRun?.id ?? ''} Logs`"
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
    @update:model-value="emit('update:modelValue', $event)"
  >
    <template #header-meta>
      <v-chip
        v-if="effectiveRun"
        size="x-small"
        variant="tonal"
        :color="runStatusColor(effectiveRun.status)"
      >
        {{ effectiveRun.status }}
      </v-chip>
      <v-chip v-if="effectiveRun" size="x-small" variant="tonal" prepend-icon="mdi-timer-outline">
        {{ runDurationLabel(effectiveRun) }}
      </v-chip>
      <v-chip v-if="runLogsData" size="x-small" variant="tonal">
        {{ formatBytes(runLogsData.size_bytes) }}
      </v-chip>
      <span v-if="effectiveRun" class="text-caption text-medium-emphasis">
        {{ formatDateTime(effectiveRun.started_at) }}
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
        v-if="effectiveRun"
        variant="tonal"
        color="primary"
        size="small"
        prepend-icon="mdi-download-outline"
        :href="`/api/runs/${effectiveRun.id}/logs?download=true`"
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
</template>

<script setup lang="ts">
import { computed, nextTick, onUnmounted, ref, watch } from 'vue'
import { useDisplay } from 'vuetify'
import AppDialog from './AppDialog.vue'
import {
  api,
  formatBytes,
  formatDateTime,
  formatDuration,
  runStatusColor,
  type RunLogsResponse,
} from '../api/client'
import { useAppState } from '../composables/useAppState'
import { useNotifications } from '../composables/useNotifications'

export interface RunLogTarget {
  id: number
  status: string
  started_at: string
  finished_at?: string | null
}

const props = defineProps<{
  modelValue: boolean
  run: RunLogTarget | null
}>()

const emit = defineEmits<{
  'update:modelValue': [value: boolean]
}>()

const SCROLL_BOTTOM_THRESHOLD_PX = 40

const { xs } = useDisplay()
const { status, runs } = useAppState()
const { notify } = useNotifications()

const runLogsEl = ref<HTMLElement | null>(null)
const runLogsAutoFollow = ref(true)
const runLogsData = ref<RunLogsResponse | null>(null)
const runLogsLoading = ref(false)
const runLogSearch = ref('')
const runLogLevel = ref<'all' | 'warn' | 'error'>('all')
const nowTick = ref(Date.now())

let runLogPollTimer: number | null = null
let durationTickTimer: number | null = null

const effectiveRun = computed<RunLogTarget | null>(() => {
  if (!props.run) return null
  const latest = runs.value.find((r) => r.id === props.run?.id)
  return latest ?? props.run
})

const shouldTickDuration = computed(
  () => props.modelValue && effectiveRun.value?.status === 'running',
)

watch(
  shouldTickDuration,
  (isTicking) => {
    if (isTicking && durationTickTimer === null) {
      nowTick.value = Date.now()
      durationTickTimer = window.setInterval(() => {
        if (!document.hidden) {
          nowTick.value = Date.now()
        }
      }, 1000)
    } else if (!isTicking && durationTickTimer !== null) {
      window.clearInterval(durationTickTimer)
      durationTickTimer = null
    }
  },
  { immediate: true },
)

function runDurationLabel(run: RunLogTarget): string {
  return formatDuration(
    run.started_at,
    run.finished_at ?? null,
    run.status === 'running' ? nowTick.value : undefined,
  )
}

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

async function fetchSelectedRunLogs(forceScroll = false): Promise<RunLogsResponse | null> {
  const runId = props.run?.id
  if (runId == null) return null
  runLogsLoading.value = true
  try {
    const res = await api.getRunLogs(runId)
    if (props.run?.id !== runId || !props.modelValue) return null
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
    if (props.run?.id === runId && props.modelValue) {
      notify(err instanceof Error ? err.message : 'Failed to load run logs', 'error')
      stopRunLogPolling()
    }
    return null
  } finally {
    runLogsLoading.value = false
  }
}

async function initializeLogs(): Promise<void> {
  stopRunLogPolling()
  runLogsData.value = null
  runLogSearch.value = ''
  runLogLevel.value = 'all'
  runLogsAutoFollow.value = true
  const loaded = await fetchSelectedRunLogs(true)
  if (props.modelValue && loaded?.running) {
    runLogPollTimer = window.setInterval(() => {
      if (!document.hidden && props.modelValue) {
        fetchSelectedRunLogs(false)
      }
    }, 3000)
  }
}

watch(
  [() => props.modelValue, () => props.run?.id],
  ([isOpen, runId]) => {
    if (!isOpen || runId == null) {
      stopRunLogPolling()
      return
    }
    void initializeLogs()
  },
  { immediate: true },
)

onUnmounted(() => {
  stopRunLogPolling()
  if (durationTickTimer !== null) {
    window.clearInterval(durationTickTimer)
    durationTickTimer = null
  }
})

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
