<template>
  <v-card
    v-if="activeRun"
    class="md3-card mb-5 pa-4 pa-sm-5"
    data-testid="active-run-progress-card"
  >
    <div class="d-flex flex-column flex-sm-row flex-wrap align-stretch align-sm-center justify-space-between ga-2 mb-3">
      <div class="d-flex flex-wrap align-center ga-2 min-w-0">
        <v-chip
          size="small"
          variant="tonal"
          :color="activeRun.cancelling ? 'error' : phaseColor"
          :prepend-icon="activeRun.cancelling ? 'mdi-stop-circle-outline' : phaseIcon"
          class="font-weight-medium"
          data-testid="active-run-phase-chip"
        >
          {{ activeRun.cancelling ? 'Stopping...' : phaseLabel }}
        </v-chip>

        <v-chip v-if="activeRun.dry_run" size="x-small" color="info" variant="tonal">
          DRY-RUN
        </v-chip>
        <v-chip v-if="activeRun.local_only" size="x-small" color="secondary" variant="tonal">
          LOCAL
        </v-chip>

        <span
          v-if="scopeLabel"
          class="text-body-2 font-weight-medium text-high-emphasis"
          data-testid="active-run-scope"
        >
          {{ scopeLabel }}
        </span>
      </div>

      <div class="d-flex align-center justify-space-between justify-sm-end ga-3 flex-shrink-0">
        <div class="d-flex align-center ga-3">
          <span
            class="text-caption text-medium-emphasis d-inline-flex align-center ga-1"
            data-testid="active-run-elapsed"
          >
            <v-icon icon="mdi-timer-outline" size="14" />
            {{ elapsedLabel }}
          </span>
          <span
            v-if="percentDisplay !== null && stageRows.length === 0"
            class="text-subtitle-2 font-weight-bold text-primary"
            data-testid="active-run-percent"
          >
            {{ percentDisplay }}
          </span>
        </div>
        <v-btn
          v-if="activeRun.run_id != null"
          variant="tonal"
          color="primary"
          size="small"
          prepend-icon="mdi-text-box-outline"
          data-testid="active-run-logs-btn"
          @click="emit('open-logs', activeRun)"
        >
          View Logs
        </v-btn>
      </div>
    </div>

    <div
      v-if="stageRows.length > 0"
      class="d-flex flex-column ga-3 mb-3"
      data-testid="active-run-stages"
    >
      <div
        v-for="stage in stageRows"
        :key="stage.key"
        :data-testid="`active-run-stage-${stage.key}`"
      >
        <div class="d-flex flex-wrap align-center justify-space-between ga-2 text-caption mb-1">
          <div class="d-flex align-center ga-2 min-w-0">
            <v-icon
              :icon="stage.status === 'completed' ? 'mdi-check-circle-outline' : stage.icon"
              size="15"
              :color="activeRun.cancelling ? 'error' : stage.color"
            />
            <span class="font-weight-medium text-high-emphasis">{{ stage.label }}</span>
            <span class="text-medium-emphasis">{{ stage.statusText }}</span>
          </div>
          <div class="d-flex align-center ga-2 mono-code flex-shrink-0">
            <span
              v-if="stage.speedLabel"
              class="font-weight-medium"
              :class="`text-${stage.color}`"
            >
              {{ stage.speedLabel }}
            </span>
            <span v-if="stage.bytesLabel" class="text-medium-emphasis">
              {{ stage.bytesLabel }}
            </span>
            <span v-if="stage.percentLabel" class="font-weight-bold text-high-emphasis">
              {{ stage.percentLabel }}
            </span>
          </div>
        </div>

        <v-progress-linear
          :indeterminate="stage.indeterminate"
          :model-value="stage.percentValue"
          :color="activeRun.cancelling ? 'error' : stage.color"
          height="6"
          rounded
          :data-testid="`active-run-stage-bar-${stage.key}`"
        />

        <div
          v-if="stage.activeItemsLabel"
          class="text-caption text-medium-emphasis text-truncate mt-1"
          style="max-width: 100%"
        >
          {{ stage.activeItemsLabel }}
        </div>
      </div>
    </div>

    <template v-else>
      <v-progress-linear
        :indeterminate="isIndeterminate"
        :model-value="progressValue"
        :color="activeRun.cancelling ? 'error' : phaseColor"
        height="8"
        rounded
        class="mb-2"
        data-testid="active-run-progress-bar"
      />

      <div
        class="d-flex flex-wrap align-center justify-space-between ga-2 text-caption text-medium-emphasis mb-3"
        data-testid="active-run-detail"
      >
        <span class="text-truncate" style="max-width: 100%">{{ primaryDetail }}</span>
        <span v-if="secondaryDetail" class="mono-code flex-shrink-0">{{ secondaryDetail }}</span>
      </div>
    </template>

    <v-row dense class="pt-2 border-t" data-testid="active-run-metrics">
      <v-col cols="6" sm="3">
        <div class="text-overline text-medium-emphasis">Imported</div>
        <div class="text-subtitle-1 font-weight-bold" data-testid="active-run-imported">
          {{ importedCount.toLocaleString() }}
        </div>
        <div
          v-if="restoredCount > 0"
          class="text-caption text-success"
          data-testid="active-run-restored"
        >
          +{{ restoredCount.toLocaleString() }} restored
        </div>
      </v-col>
      <v-col cols="6" sm="3">
        <div class="text-overline text-medium-emphasis">Exact Dupes</div>
        <div class="text-subtitle-1 font-weight-bold" data-testid="active-run-exact-dupes">
          {{ exactDupesCount.toLocaleString() }}
        </div>
      </v-col>
      <v-col cols="6" sm="3">
        <div class="text-overline text-medium-emphasis">Visual Dupes</div>
        <div class="text-body-2 font-weight-bold mt-1" data-testid="active-run-visual-dupes">
          {{ visualDupesLabel }}
        </div>
      </v-col>
      <v-col cols="6" sm="3">
        <div class="text-overline text-medium-emphasis">Errors</div>
        <div
          class="text-subtitle-1 font-weight-bold"
          :class="errorsCount > 0 ? 'text-error' : ''"
          data-testid="active-run-errors"
        >
          {{ errorsCount.toLocaleString() }}
        </div>
        <div
          v-if="metadataWarningsCount > 0"
          class="text-caption text-warning"
          data-testid="active-run-metadata-warnings"
        >
          {{ metadataWarningsCount.toLocaleString() }} metadata
          {{ metadataWarningsCount === 1 ? 'warning' : 'warnings' }}
        </div>
      </v-col>
    </v-row>
  </v-card>
</template>

<script setup lang="ts">
import { computed, onUnmounted, ref, watch } from 'vue'
import {
  formatBytes,
  formatDuration,
  formatSpeed,
  formatVisualDupesSummary,
  type ActiveRunInfo,
  type TransferStageProgress,
} from '../api/client'

const props = defineProps<{
  activeRun: ActiveRunInfo | null
}>()

const emit = defineEmits<{
  'open-logs': [activeRun: ActiveRunInfo]
}>()

const nowTick = ref(Date.now())
let tickTimer: number | null = null

watch(
  () => Boolean(props.activeRun),
  (isActive) => {
    if (isActive && tickTimer === null) {
      nowTick.value = Date.now()
      tickTimer = window.setInterval(() => {
        if (!document.hidden) {
          nowTick.value = Date.now()
        }
      }, 1000)
    } else if (!isActive && tickTimer !== null) {
      window.clearInterval(tickTimer)
      tickTimer = null
    }
  },
  { immediate: true },
)

onUnmounted(() => {
  if (tickTimer !== null) {
    window.clearInterval(tickTimer)
    tickTimer = null
  }
})

const progress = computed(() => props.activeRun?.progress ?? null)
const summary = computed(() => props.activeRun?.summary ?? null)

const phaseLabel = computed(() => {
  switch (progress.value?.phase) {
    case 'downloading_and_extracting':
      return 'Downloading & Extracting'
    case 'downloading':
      return 'Downloading'
    case 'extracting':
      return 'Extracting'
    case 'processing':
      return 'Processing'
    case 'discovering':
      return 'Discovering'
    case 'cleaning_up':
      return 'Finalizing'
    default:
      return 'Starting'
  }
})

const phaseIcon = computed(() => {
  switch (progress.value?.phase) {
    case 'downloading_and_extracting':
      return 'mdi-cloud-sync-outline'
    case 'downloading':
      return 'mdi-cloud-download-outline'
    case 'extracting':
      return 'mdi-folder-zip-outline'
    case 'processing':
      return 'mdi-image-sync-outline'
    case 'discovering':
      return 'mdi-magnify'
    case 'cleaning_up':
      return 'mdi-check-all'
    default:
      return 'mdi-sync'
  }
})

const phaseColor = computed(() => {
  switch (progress.value?.phase) {
    case 'downloading_and_extracting':
    case 'downloading':
      return 'info'
    case 'extracting':
      return 'secondary'
    case 'processing':
      return 'primary'
    default:
      return 'warning'
  }
})

interface StageRowView {
  key: 'downloading' | 'extracting'
  label: string
  icon: string
  color: string
  status: string
  statusText: string
  speedLabel: string
  bytesLabel: string
  percentLabel: string
  percentValue: number
  indeterminate: boolean
  activeItemsLabel: string
}

function buildStageRow(
  key: 'downloading' | 'extracting',
  stage: TransferStageProgress,
): StageRowView {
  const isDownload = key === 'downloading'
  const baseColor = isDownload ? 'info' : 'secondary'
  const color = stage.status === 'completed' ? 'success' : baseColor
  const partsText =
    stage.items_total > 0 ? `${stage.items_done}/${stage.items_total} parts` : ''
  let statusText = partsText
  if (stage.status === 'completed') {
    statusText = partsText ? `Done · ${partsText}` : 'Done'
  } else if (stage.status === 'waiting') {
    statusText = stage.detail || (isDownload ? 'Queued...' : 'Waiting for archive...')
  } else if (stage.active_count > 0) {
    const activePrefix = `${stage.active_count} active`
    statusText = partsText ? `${activePrefix} · ${partsText}` : activePrefix
  }

  const speedLabel = stage.status === 'active' ? formatSpeed(stage.speed_bps) : ''
  const bytesLabel =
    stage.bytes_total > 0
      ? `${formatBytes(stage.bytes_done)} / ${formatBytes(stage.bytes_total)}`
      : ''
  const percentLabel =
    stage.percent != null && !Number.isNaN(stage.percent)
      ? `${Math.round(stage.percent)}%`
      : ''
  const activeItemsLabel =
    stage.status === 'active' && stage.active_items.length > 0
      ? stage.active_items.join(', ')
      : ''

  return {
    key,
    label: isDownload ? 'Download' : 'Extract',
    icon: isDownload ? 'mdi-cloud-download-outline' : 'mdi-folder-zip-outline',
    color,
    status: stage.status,
    statusText,
    speedLabel,
    bytesLabel,
    percentLabel,
    percentValue: stage.percent ?? 0,
    indeterminate: stage.status === 'active' && stage.percent == null,
    activeItemsLabel,
  }
}

const stageRows = computed<StageRowView[]>(() => {
  const stages = progress.value?.stages
  if (!stages) return []
  const rows: StageRowView[] = []
  if (stages.downloading && stages.downloading.status !== 'waiting') {
    rows.push(buildStageRow('downloading', stages.downloading))
  }
  if (stages.extracting && stages.extracting.status !== 'waiting') {
    rows.push(buildStageRow('extracting', stages.extracting))
  }
  return rows
})

const isIndeterminate = computed(() => progress.value?.percent == null)
const progressValue = computed(() => progress.value?.percent ?? 0)
const percentDisplay = computed(() => {
  const pct = progress.value?.percent
  if (pct == null || Number.isNaN(pct)) return null
  return `${Math.round(pct)}%`
})

const elapsedLabel = computed(() => {
  if (!props.activeRun) return '—'
  return formatDuration(props.activeRun.started_at, null, nowTick.value)
})

const scopeLabel = computed(() => {
  const p = progress.value
  const parts: string[] = []
  if (p?.account) {
    parts.push(p.account)
  } else if (props.activeRun?.account_filter) {
    parts.push(props.activeRun.account_filter)
  }
  if (p && p.total_batches > 0 && p.batch_index > 0) {
    parts.push(`Batch ${p.batch_index} of ${p.total_batches}`)
  }
  return parts.join(' · ')
})

const primaryDetail = computed(() => {
  const p = progress.value
  if (!p) return 'Preparing sync run...'
  if (p.phase === 'downloading' || p.phase === 'extracting') {
    const partNote =
      p.items_total > 1 && p.items_done > 0 ? ` (Part ${p.items_done} of ${p.items_total})` : ''
    if (p.current_item) {
      return `${p.current_item}${partNote}`
    }
    return p.detail || (p.phase === 'downloading' ? 'Downloading archives...' : 'Extracting archives...')
  }
  if (p.phase === 'processing') {
    const counts =
      p.items_total > 0
        ? `${p.items_done.toLocaleString()} / ${p.items_total.toLocaleString()} files`
        : 'Processing media files'
    return p.current_item ? `${counts} · ${p.current_item}` : counts
  }
  return p.detail || 'Working...'
})

const secondaryDetail = computed(() => {
  const p = progress.value
  if (!p) return ''
  if ((p.phase === 'downloading' || p.phase === 'extracting') && p.bytes_total > 0) {
    return `${formatBytes(p.bytes_done)} / ${formatBytes(p.bytes_total)}`
  }
  return ''
})

const importedCount = computed(() => summary.value?.new_imported ?? 0)
const restoredCount = computed(() => summary.value?.restored_missing ?? 0)
const exactDupesCount = computed(
  () =>
    (summary.value?.exact_dupes_skipped_same_account ?? 0) +
    (summary.value?.exact_dupes_skipped_cross_account ?? 0),
)
const visualDupesLabel = computed(() => formatVisualDupesSummary(summary.value))
const errorsCount = computed(() => summary.value?.errors ?? 0)
const metadataWarningsCount = computed(() => summary.value?.metadata_warnings ?? 0)
</script>
