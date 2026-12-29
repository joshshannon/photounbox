<template>
  <div>
    <div class="d-flex flex-wrap align-center justify-space-between ga-3 mb-5">
      <div>
        <h1 class="page-heading">Container Logs</h1>
        <div class="text-body-2 text-medium-emphasis">
          Live container stdout log stream with smart auto-scroll and line filtering
        </div>
      </div>
      <div class="d-flex flex-wrap ga-2">
        <v-btn
          variant="tonal"
          color="secondary"
          prepend-icon="mdi-content-copy"
          :disabled="!filteredLogLines.length"
          data-testid="copy-container-logs-btn"
          @click="copyLogs"
        >
          Copy
        </v-btn>
        <v-btn
          variant="tonal"
          color="primary"
          prepend-icon="mdi-refresh"
          data-testid="refresh-container-logs-btn"
          @click="loadStatus"
        >
          Refresh
        </v-btn>
      </div>
    </div>

    <v-card class="md3-card">
      <div class="pa-4 px-sm-5 border-b d-flex flex-wrap align-center ga-3">
        <v-text-field
          v-model="logSearch"
          density="compact"
          variant="outlined"
          hide-details
          clearable
          prepend-inner-icon="mdi-magnify"
          placeholder="Filter container logs (account, filename, error...)"
          class="flex-grow-1"
          style="min-width: 200px"
          data-testid="container-log-search"
        />
        <v-btn-toggle
          v-model="logLevel"
          mandatory
          density="compact"
          rounded="pill"
          variant="outlined"
          color="primary"
          class="flex-shrink-0"
        >
          <v-btn value="all" size="small" data-testid="container-log-level-all">All</v-btn>
          <v-btn value="warn" size="small" data-testid="container-log-level-warn">
            Warn &amp; Error
          </v-btn>
          <v-btn value="error" size="small" data-testid="container-log-level-error">Errors</v-btn>
        </v-btn-toggle>
      </div>

      <v-card-text class="pa-4 pa-sm-5">
        <div
          ref="logsEl"
          class="logs-terminal"
          style="height: min(65vh, 640px); max-height: none"
          data-testid="logs-terminal"
          @scroll="onContainerLogsScroll"
        >
          {{ logText }}
        </div>

        <div class="d-flex flex-wrap align-center justify-space-between ga-2 mt-3 text-caption text-medium-emphasis">
          <span data-testid="container-log-line-count">
            Showing {{ filteredLogLines.length.toLocaleString() }} of
            {{ allLogLines.length.toLocaleString() }} buffered lines
          </span>
          <v-btn
            v-if="!containerLogsAutoFollow"
            variant="tonal"
            color="primary"
            size="x-small"
            prepend-icon="mdi-arrow-down"
            data-testid="container-logs-jump-bottom-btn"
            @click="jumpToBottom"
          >
            Jump to bottom
          </v-btn>
          <span v-else>Auto-scrolling with new log output</span>
        </div>
      </v-card-text>
    </v-card>
  </div>
</template>

<script setup lang="ts">
import { computed, nextTick, onMounted, ref, watch } from 'vue'
import { useAppState } from '../composables/useAppState'
import { useNotifications } from '../composables/useNotifications'

const { status, loadStatus } = useAppState()
const { notify } = useNotifications()

const SCROLL_BOTTOM_THRESHOLD_PX = 40
const logsEl = ref<HTMLElement | null>(null)
const containerLogsAutoFollow = ref(true)
const logSearch = ref('')
const logLevel = ref<'all' | 'warn' | 'error'>('all')

const allLogLines = computed(() => status.value?.logs ?? [])

const filteredLogLines = computed(() => {
  const query = (logSearch.value || '').trim().toLowerCase()
  const level = logLevel.value
  return allLogLines.value.filter((line) => {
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

const logText = computed(() => {
  if (!allLogLines.value.length) return 'No container logs captured yet.'
  if (!filteredLogLines.value.length) return 'No matching log lines.'
  return filteredLogLines.value.join('\n')
})

function isNearBottom(el: HTMLElement | null): boolean {
  if (!el) return true
  return el.scrollHeight - el.scrollTop - el.clientHeight <= SCROLL_BOTTOM_THRESHOLD_PX
}

function onContainerLogsScroll(): void {
  containerLogsAutoFollow.value = isNearBottom(logsEl.value)
}

function jumpToBottom(): void {
  containerLogsAutoFollow.value = true
  if (logsEl.value) {
    logsEl.value.scrollTop = logsEl.value.scrollHeight
  }
}

watch(logText, async () => {
  if (!containerLogsAutoFollow.value) return
  await nextTick()
  if (logsEl.value && containerLogsAutoFollow.value) {
    logsEl.value.scrollTop = logsEl.value.scrollHeight
  }
})

async function copyLogs(): Promise<void> {
  try {
    await navigator.clipboard.writeText(filteredLogLines.value.join('\n'))
    notify('Container logs copied to clipboard', 'success')
  } catch {
    notify('Clipboard copy unavailable in this browser context', 'warning')
  }
}

onMounted(async () => {
  await loadStatus()
  await nextTick()
  jumpToBottom()
})
</script>
