<template>
  <div>
    <div class="d-flex flex-wrap align-center justify-space-between ga-3 mb-5">
      <div>
        <h1 class="page-heading">Sync Runs &amp; Logs</h1>
        <div class="text-body-2 text-medium-emphasis">
          Trigger manual sync passes, inspect per-run metrics, and monitor live container logs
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

    <!-- Run History -->
    <v-card class="md3-card mb-6">
      <v-card-item class="py-4 px-5">
        <v-card-title class="text-subtitle-1 font-weight-bold">Recent Runs</v-card-title>
        <template #append>
          <v-btn variant="text" size="small" prepend-icon="mdi-refresh" @click="loadRuns">
            Refresh
          </v-btn>
        </template>
      </v-card-item>
      <v-divider />

      <v-data-table
        :headers="headers"
        :items="runs"
        item-key="id"
        :items-per-page="10"
        no-data-text="No sync runs recorded yet."
        data-testid="runs-table"
      >
        <template #item.started_at="{ item }">
          <span class="text-no-wrap">{{ formatDateTime(item.started_at) }}</span>
        </template>

        <template #item.mode="{ item }">
          <div class="d-flex align-center flex-wrap ga-1 py-1">
            <v-chip size="x-small" variant="tonal">{{ item.trigger }}</v-chip>
            <v-chip v-if="item.dry_run" size="x-small" color="info" variant="tonal">DRY-RUN</v-chip>
            <v-chip v-if="item.local_only" size="x-small" color="secondary" variant="tonal">LOCAL</v-chip>
            <v-chip v-if="item.account_filter" size="x-small" color="accent" variant="tonal">
              {{ item.account_filter }}
            </v-chip>
          </div>
        </template>

        <template #item.status="{ item }">
          <div class="d-flex align-center ga-2 py-1">
            <v-chip
              size="small"
              variant="tonal"
              :color="
                item.status === 'completed'
                  ? 'success'
                  : item.status === 'running'
                    ? 'warning'
                    : item.status === 'cancelled' || item.status === 'interrupted'
                      ? 'secondary'
                      : 'error'
              "
            >
              {{ item.status }}
              <v-tooltip v-if="item.error_message" activator="parent" location="top">
                {{ item.error_message }}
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
        </template>

        <template #item.imported="{ item }">
          <strong>{{ item.summary?.new_imported ?? '—' }}</strong>
        </template>

        <template #item.dupes="{ item }">
          {{
            (item.summary?.exact_dupes_skipped_same_account ?? 0) +
            (item.summary?.exact_dupes_skipped_cross_account ?? 0)
          }}
        </template>

        <template #item.phash="{ item }">
          {{ item.summary?.phash_dupes_quarantined ?? 0 }} /
          {{ item.summary?.phash_upgrades_replaced ?? 0 }}
        </template>

        <template #item.errors="{ item }">
          <span :class="(item.summary?.errors ?? 0) > 0 ? 'text-error font-weight-bold' : ''">
            {{ item.summary?.errors ?? 0 }}
          </span>
        </template>
      </v-data-table>
    </v-card>

    <!-- Live Logs Terminal -->
    <v-card class="md3-card">
      <v-card-item class="py-4 px-5">
        <v-card-title class="text-subtitle-1 font-weight-bold">Container Logs</v-card-title>
        <template #append>
          <div class="d-flex ga-1">
            <v-btn variant="text" size="small" prepend-icon="mdi-content-copy" @click="copyLogs">
              Copy
            </v-btn>
            <v-btn variant="text" size="small" prepend-icon="mdi-refresh" @click="loadStatus">
              Refresh
            </v-btn>
          </div>
        </template>
      </v-card-item>
      <v-divider />
      <v-card-text class="pa-5">
        <div ref="logsEl" class="logs-terminal" data-testid="logs-terminal">
          {{ logText }}
        </div>
      </v-card-text>
    </v-card>
  </div>
</template>

<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import { formatDateTime } from '../api/client'
import { useAppState } from '../composables/useAppState'
import { useNotifications } from '../composables/useNotifications'

const { status, runs, loadStatus, loadRuns, triggerSync, cancelSync } = useAppState()
const { notify } = useNotifications()
const logsEl = ref<HTMLElement | null>(null)

const logText = computed(() => {
  const lines = status.value?.logs ?? []
  return lines.length ? lines.join('\n') : 'No container logs captured yet.'
})

watch(logText, async () => {
  await nextTick()
  if (logsEl.value) {
    logsEl.value.scrollTop = logsEl.value.scrollHeight
  }
})

const headers = [
  { title: 'Started', key: 'started_at', sortable: true },
  { title: 'Mode', key: 'mode', sortable: false },
  { title: 'Status', key: 'status', sortable: true },
  { title: 'Imported', key: 'imported', align: 'end' as const, sortable: false },
  { title: 'Exact Dupes', key: 'dupes', align: 'end' as const, sortable: false },
  { title: 'pHash Q / Up', key: 'phash', align: 'end' as const, sortable: false },
  { title: 'Errors', key: 'errors', align: 'end' as const, sortable: false },
]

async function copyLogs(): Promise<void> {
  try {
    await navigator.clipboard.writeText(logText.value)
    notify('Logs copied to clipboard', 'success')
  } catch {
    notify('Unable to access clipboard', 'warning')
  }
}
</script>
