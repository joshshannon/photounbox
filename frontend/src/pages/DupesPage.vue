<template>
  <div>
    <div class="d-flex flex-wrap align-center justify-space-between ga-3 mb-5">
      <div>
        <h1 class="page-heading">Dupes Review</h1>
        <div class="text-body-2 text-medium-emphasis">
          Compare lower-resolution perceptual duplicates in /dupes_review/ side-by-side against kept winners in /photos/
        </div>
      </div>
      <div class="d-flex flex-wrap ga-2">
        <v-btn
          variant="text"
          prepend-icon="mdi-refresh"
          :loading="dupesLoading"
          @click="refreshDupes"
        >
          Refresh
        </v-btn>
        <v-btn
          variant="tonal"
          color="error"
          prepend-icon="mdi-delete-variant"
          :disabled="dupes.length === 0 || purging"
          data-testid="purge-page-btn"
          @click="purgePageDialogOpen = true"
        >
          Purge Page ({{ dupes.length }})
        </v-btn>
        <v-btn
          variant="flat"
          color="error"
          prepend-icon="mdi-delete-sweep-outline"
          :disabled="totalQuarantined === 0 || purging"
          data-testid="purge-all-btn"
          @click="purgeAllDialogOpen = true"
        >
          Purge All ({{ totalQuarantined.toLocaleString() }})
        </v-btn>
      </div>
    </div>

    <v-alert type="info" variant="tonal" rounded="xl" class="mb-5">
      Purging permanently deletes the quarantined copy from
      <code class="mono-code">/dupes_review/</code> while keeping its
      <code class="mono-code">raw_sha256</code> in <code class="mono-code">/data/sync.db</code>
      so future yearly full exports automatically skip it. Winning files in
      <code class="mono-code">/photos/</code> are never deleted.
    </v-alert>

    <!-- Filter, Sort & Page Size Toolbar -->
    <v-card class="md3-card pa-4 mb-5" data-testid="dupes-toolbar">
      <v-row density="comfortable" align="center">
        <v-col cols="12" sm="6" md="3">
          <v-select
            v-model="dupesSort"
            :items="sortOptions"
            item-title="title"
            item-value="value"
            label="Sort by"
            variant="outlined"
            density="compact"
            hide-details
            prepend-inner-icon="mdi-sort"
            data-testid="dupes-sort-select"
          />
        </v-col>
        <v-col cols="12" sm="6" md="3">
          <v-select
            v-model="dupesAccountFilter"
            :items="accountFilterOptions"
            item-title="title"
            item-value="value"
            label="Account"
            variant="outlined"
            density="compact"
            hide-details
            prepend-inner-icon="mdi-account-outline"
            data-testid="dupes-account-select"
          />
        </v-col>
        <v-col cols="12" sm="6" md="3">
          <v-select
            v-model="dupesMaxDistance"
            :items="distanceOptions"
            item-title="title"
            item-value="value"
            label="Max pHash Distance"
            variant="outlined"
            density="compact"
            hide-details
            prepend-inner-icon="mdi-fingerprint"
            data-testid="dupes-distance-select"
          />
        </v-col>
        <v-col cols="12" sm="6" md="3">
          <v-select
            v-model="dupesPageSize"
            :items="pageSizeOptions"
            item-title="title"
            item-value="value"
            label="Per page"
            variant="outlined"
            density="compact"
            hide-details
            prepend-inner-icon="mdi-view-grid-outline"
            data-testid="dupes-pagesize-select"
          />
        </v-col>
      </v-row>

      <div class="d-flex flex-wrap align-center justify-space-between ga-3 mt-4 pt-3 border-t">
        <div class="text-body-2 text-medium-emphasis" data-testid="dupes-range-summary">
          <template v-if="dupesTotal > 0">
            Showing <strong>{{ rangeStart.toLocaleString() }}–{{ rangeEnd.toLocaleString() }}</strong>
            of <strong>{{ dupesTotal.toLocaleString() }}</strong> quarantined
            {{ dupesTotal === 1 ? 'duplicate' : 'duplicates' }}
            <span v-if="hasActiveFilters"> (filtered)</span>
          </template>
          <template v-else-if="hasActiveFilters">
            No quarantined duplicates match the current filters.
          </template>
          <template v-else>
            0 quarantined duplicates waiting for review.
          </template>
        </div>

        <div class="d-flex align-center ga-2">
          <v-btn
            v-if="hasActiveFilters"
            variant="text"
            size="small"
            prepend-icon="mdi-filter-off-outline"
            @click="resetFilters"
          >
            Clear Filters
          </v-btn>
          <v-pagination
            v-if="dupesTotalPages > 1"
            :model-value="dupesPage"
            :length="dupesTotalPages"
            :total-visible="5"
            density="comfortable"
            rounded="circle"
            data-testid="dupes-pagination-top"
            @update:model-value="onPageChange"
          />
        </div>
      </div>
    </v-card>

    <v-progress-linear
      v-if="dupesLoading"
      indeterminate
      color="primary"
      rounded
      class="mb-4"
    />

    <div v-if="dupes.length" class="d-flex flex-column ga-5">
      <v-card
        v-for="pair in dupes"
        :key="pair.loser.id"
        class="md3-card"
        :data-testid="`dupe-card-${pair.loser.id}`"
      >
        <v-card-text class="pa-5">
          <v-row>
            <!-- Quarantined Loser -->
            <v-col cols="12" md="6">
              <div class="d-flex align-center justify-space-between mb-3">
                <v-chip
                  size="small"
                  color="warning"
                  variant="tonal"
                  prepend-icon="mdi-alert-outline"
                  class="font-weight-medium"
                >
                  Quarantined Loser (/dupes_review)
                </v-chip>
                <v-chip size="x-small" variant="tonal">
                  Account: {{ pair.loser.source_account }}
                </v-chip>
              </div>

              <div
                class="position-relative rounded-lg overflow-hidden bg-black cursor-pointer"
                :data-testid="`dupe-loser-img-${pair.loser.id}`"
                @click="openPreview(pair.loser)"
              >
                <v-img
                  v-if="pair.loser.exists && pair.loser.thumb_url"
                  :src="`${pair.loser.thumb_url}?size=480`"
                  :aspect-ratio="16 / 10"
                  cover
                >
                  <template #placeholder>
                    <div class="d-flex align-center justify-center fill-height">
                      <v-progress-circular indeterminate color="primary" size="28" width="3" />
                    </div>
                  </template>
                </v-img>
                <div
                  v-else
                  class="d-flex align-center justify-center text-medium-emphasis"
                  style="height: 220px"
                >
                  File missing on disk
                </div>
                <v-chip
                  v-if="pair.loser.exists"
                  size="x-small"
                  color="black"
                  variant="flat"
                  prepend-icon="mdi-magnify-plus-outline"
                  class="position-absolute"
                  style="bottom: 10px; right: 10px; opacity: 0.85"
                >
                  Zoom
                </v-chip>
              </div>

              <div class="text-subtitle-2 font-weight-bold mt-3">
                {{ pair.loser.original_filename }}
              </div>
              <div class="d-flex flex-wrap align-center ga-2 mt-2">
                <v-chip size="small" variant="tonal" prepend-icon="mdi-aspect-ratio">
                  {{ pair.loser.width || '?' }} × {{ pair.loser.height || '?' }}
                </v-chip>
                <v-chip size="small" variant="tonal" prepend-icon="mdi-harddisk">
                  {{ formatBytes(pair.loser.file_size) }}
                </v-chip>
                <v-chip
                  v-if="pair.loser.has_gps"
                  size="small"
                  color="success"
                  variant="tonal"
                  prepend-icon="mdi-map-marker-outline"
                >
                  GPS
                </v-chip>
                <v-chip
                  v-if="pair.loser.has_description"
                  size="small"
                  color="info"
                  variant="tonal"
                  prepend-icon="mdi-text-short"
                >
                  Caption
                </v-chip>
              </div>
              <div class="text-caption text-medium-emphasis mono-code text-truncate mt-2">
                {{ pair.loser.dest_path }}
              </div>
            </v-col>

            <!-- Kept Winner -->
            <v-col cols="12" md="6">
              <div class="d-flex align-center justify-space-between mb-3">
                <v-chip
                  size="small"
                  color="success"
                  variant="tonal"
                  prepend-icon="mdi-check-decagram-outline"
                  class="font-weight-medium"
                >
                  Kept Winner (/photos)
                </v-chip>
                <v-chip v-if="pair.winner" size="x-small" variant="tonal">
                  Account: {{ pair.winner.source_account }}
                </v-chip>
              </div>

              <div
                class="position-relative rounded-lg overflow-hidden bg-black cursor-pointer"
                :data-testid="`dupe-winner-img-${pair.loser.id}`"
                @click="pair.winner && openPreview(pair.winner)"
              >
                <v-img
                  v-if="pair.winner && pair.winner.exists && pair.winner.thumb_url"
                  :src="`${pair.winner.thumb_url}?size=480`"
                  :aspect-ratio="16 / 10"
                  cover
                >
                  <template #placeholder>
                    <div class="d-flex align-center justify-center fill-height">
                      <v-progress-circular indeterminate color="primary" size="28" width="3" />
                    </div>
                  </template>
                </v-img>
                <div
                  v-else
                  class="d-flex align-center justify-center text-medium-emphasis"
                  style="height: 220px"
                >
                  Winner preview unavailable
                </div>
                <v-chip
                  v-if="pair.winner?.exists"
                  size="x-small"
                  color="black"
                  variant="flat"
                  prepend-icon="mdi-magnify-plus-outline"
                  class="position-absolute"
                  style="bottom: 10px; right: 10px; opacity: 0.85"
                >
                  Zoom
                </v-chip>
              </div>

              <div class="text-subtitle-2 font-weight-bold mt-3">
                {{ pair.winner?.filename || '—' }}
              </div>
              <div v-if="pair.winner" class="d-flex flex-wrap align-center ga-2 mt-2">
                <v-chip size="small" color="success" variant="tonal" prepend-icon="mdi-aspect-ratio">
                  {{ pair.winner.width || '?' }} × {{ pair.winner.height || '?' }}
                </v-chip>
                <v-chip size="small" color="success" variant="tonal" prepend-icon="mdi-harddisk">
                  {{ formatBytes(pair.winner.file_size) }}
                </v-chip>
                <v-chip
                  v-if="pair.winner.has_gps"
                  size="small"
                  color="success"
                  variant="tonal"
                  prepend-icon="mdi-map-marker-outline"
                >
                  GPS
                </v-chip>
                <v-chip
                  v-if="pair.winner.has_description"
                  size="small"
                  color="info"
                  variant="tonal"
                  prepend-icon="mdi-text-short"
                >
                  Caption
                </v-chip>
              </div>
              <div class="text-caption text-medium-emphasis mono-code text-truncate mt-2">
                {{ pair.winner?.dest_path || '—' }}
              </div>
            </v-col>
          </v-row>
        </v-card-text>

        <v-divider />

        <v-card-actions class="px-5 py-3 d-flex flex-wrap justify-space-between ga-2">
          <div class="d-flex align-center flex-wrap ga-3 text-caption text-medium-emphasis">
            <v-chip
              size="small"
              color="warning"
              variant="tonal"
              prepend-icon="mdi-fingerprint"
            >
              Hamming Distance: {{ pair.hamming_distance ?? '—' }} / 64
            </v-chip>
            <span>Captured: {{ formatDateTime(pair.loser.capture_date) }}</span>
          </div>
          <v-btn
            variant="tonal"
            color="error"
            prepend-icon="mdi-delete-outline"
            :disabled="purging"
            :data-testid="`purge-dupe-btn-${pair.loser.id}`"
            @click="openPurgeOne(pair)"
          >
            Purge Quarantined Copy
          </v-btn>
        </v-card-actions>
      </v-card>

      <!-- Bottom Pagination -->
      <div v-if="dupesTotalPages > 1" class="d-flex justify-center pt-2 pb-4">
        <v-pagination
          :model-value="dupesPage"
          :length="dupesTotalPages"
          :total-visible="7"
          rounded="circle"
          data-testid="dupes-pagination-bottom"
          @update:model-value="onPageChange"
        />
      </div>
    </div>

    <v-card v-else-if="!dupesLoading" class="md3-card pa-12 text-center">
      <v-icon
        :icon="hasActiveFilters ? 'mdi-filter-off-outline' : 'mdi-check-circle-outline'"
        :color="hasActiveFilters ? 'primary' : 'success'"
        size="52"
      />
      <div class="text-h6 mt-3">
        {{ hasActiveFilters ? 'No matching duplicates' : 'All clean!' }}
      </div>
      <div class="text-body-2 text-medium-emphasis mt-1">
        {{
          hasActiveFilters
            ? 'Try relaxing or clearing the active filters above.'
            : 'No quarantined perceptual duplicates waiting in /dupes_review/.'
        }}
      </div>
      <v-btn
        v-if="hasActiveFilters"
        variant="tonal"
        color="primary"
        class="mt-4"
        @click="resetFilters"
      >
        Clear Filters
      </v-btn>
    </v-card>

    <!-- Full-size Lightbox Preview Dialog -->
    <v-dialog v-model="previewOpen" fullscreen>
      <v-card color="black" rounded="0">
        <v-toolbar color="black" density="compact">
          <v-toolbar-title class="text-subtitle-2 text-white">
            {{ previewItem?.filename }}
            ({{ previewItem?.width || '?' }} × {{ previewItem?.height || '?' }} ·
            {{ formatBytes(previewItem?.file_size) }})
          </v-toolbar-title>
          <v-btn
            icon="mdi-close"
            color="white"
            aria-label="Close preview"
            data-testid="close-lightbox-btn"
            @click="previewOpen = false"
          />
        </v-toolbar>
        <div
          class="d-flex align-center justify-center pa-4"
          style="height: calc(100vh - 48px)"
        >
          <img
            v-if="previewItem?.thumb_url"
            :src="`${previewItem.thumb_url}?size=1200`"
            :alt="previewItem.filename"
            style="max-width: 100%; max-height: 100%; object-fit: contain"
          />
        </div>
      </v-card>
    </v-dialog>

    <!-- Confirm Purge Single Dialog -->
    <v-dialog v-model="purgeOneDialogOpen" max-width="460">
      <v-card class="pa-2">
        <v-card-title class="text-h6">Purge quarantined duplicate?</v-card-title>
        <v-card-text class="text-body-2 text-medium-emphasis">
          Permanently delete <strong>{{ pendingPurgePair?.loser.original_filename }}</strong> from
          <code class="mono-code">/dupes_review/</code>? The winning higher-resolution copy in
          <code class="mono-code">/photos/</code> will not be touched.
        </v-card-text>
        <v-card-actions>
          <v-spacer />
          <v-btn variant="text" @click="purgeOneDialogOpen = false">Cancel</v-btn>
          <v-btn variant="flat" color="error" :loading="purging" @click="confirmPurgeOne">
            Purge File
          </v-btn>
        </v-card-actions>
      </v-card>
    </v-dialog>

    <!-- Confirm Purge Current Page Dialog -->
    <v-dialog v-model="purgePageDialogOpen" max-width="460">
      <v-card class="pa-2">
        <v-card-title class="text-h6">
          Purge {{ dupes.length }} file(s) on this page?
        </v-card-title>
        <v-card-text class="text-body-2 text-medium-emphasis">
          Only the <strong>{{ dupes.length }}</strong> quarantined duplicates currently shown on page
          {{ dupesPage }} will be deleted from <code class="mono-code">/dupes_review/</code>.
          Winning files in <code class="mono-code">/photos/</code> will not be touched.
        </v-card-text>
        <v-card-actions>
          <v-spacer />
          <v-btn variant="text" @click="purgePageDialogOpen = false">Cancel</v-btn>
          <v-btn variant="flat" color="error" :loading="purging" @click="confirmPurgePage">
            Purge This Page
          </v-btn>
        </v-card-actions>
      </v-card>
    </v-dialog>

    <!-- Confirm Purge All Dialog -->
    <v-dialog v-model="purgeAllDialogOpen" max-width="460">
      <v-card class="pa-2">
        <v-card-title class="text-h6">
          Purge all {{ totalQuarantined.toLocaleString() }} quarantined file(s)?
        </v-card-title>
        <v-card-text class="text-body-2 text-medium-emphasis">
          All files in <code class="mono-code">/dupes_review/</code> will be permanently deleted
          while preserving their hashes in <code class="mono-code">/data/sync.db</code>. Winning
          files in <code class="mono-code">/photos/</code> will not be touched.
        </v-card-text>
        <v-card-actions>
          <v-spacer />
          <v-btn variant="text" @click="purgeAllDialogOpen = false">Cancel</v-btn>
          <v-btn variant="flat" color="error" :loading="purging" @click="confirmPurgeAll">
            Purge All
          </v-btn>
        </v-card-actions>
      </v-card>
    </v-dialog>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import {
  api,
  formatBytes,
  formatDateTime,
  type DupePairItem,
  type DupeSortOption,
  type MediaSummaryItem,
} from '../api/client'
import { useAppState } from '../composables/useAppState'
import { useNotifications } from '../composables/useNotifications'

const {
  status,
  accounts,
  dupes,
  dupesTotal,
  dupesPage,
  dupesPageSize,
  dupesTotalPages,
  dupesSort,
  dupesAccountFilter,
  dupesMaxDistance,
  dupesLoading,
  loadStatus,
  loadDupes,
} = useAppState()
const { notify } = useNotifications()

const previewOpen = ref(false)
const previewItem = ref<MediaSummaryItem | null>(null)
const purgeOneDialogOpen = ref(false)
const pendingPurgePair = ref<DupePairItem | null>(null)
const purgePageDialogOpen = ref(false)
const purgeAllDialogOpen = ref(false)
const purging = ref(false)

const sortOptions: { title: string; value: DupeSortOption }[] = [
  { title: 'Closest match', value: 'closest' },
  { title: 'Newest', value: 'newest' },
  { title: 'Largest file', value: 'largest' },
]

const distanceOptions: { title: string; value: number | null }[] = [
  { title: 'Any distance', value: null },
  { title: 'Exact match (0)', value: 0 },
  { title: 'Very close (≤ 1)', value: 1 },
  { title: 'Close (≤ 2)', value: 2 },
  { title: 'Threshold (≤ 4)', value: 4 },
]

const pageSizeOptions = [
  { title: '12 per page', value: 12 },
  { title: '24 per page', value: 24 },
  { title: '48 per page', value: 48 },
]

const accountFilterOptions = computed(() => {
  const names = new Set<string>()
  for (const acc of accounts.value) {
    names.add(acc.name)
  }
  for (const pair of dupes.value) {
    if (pair.loser.source_account) {
      names.add(pair.loser.source_account)
    }
  }
  return [
    { title: 'All accounts', value: null as string | null },
    ...Array.from(names)
      .sort()
      .map((name) => ({ title: name, value: name })),
  ]
})

const totalQuarantined = computed(
  () => status.value?.library.quarantined ?? dupesTotal.value,
)

const hasActiveFilters = computed(
  () => dupesAccountFilter.value !== null || dupesMaxDistance.value !== null,
)

const rangeStart = computed(() =>
  dupesTotal.value === 0 ? 0 : (dupesPage.value - 1) * dupesPageSize.value + 1,
)

const rangeEnd = computed(() =>
  Math.min(dupesTotal.value, (dupesPage.value - 1) * dupesPageSize.value + dupes.value.length),
)

function resetFilters(): void {
  dupesAccountFilter.value = null
  dupesMaxDistance.value = null
}

async function refreshDupes(): Promise<void> {
  await Promise.all([loadStatus(), loadDupes()])
}

function openPreview(item: MediaSummaryItem): void {
  previewItem.value = item
  previewOpen.value = true
}

function openPurgeOne(pair: DupePairItem): void {
  pendingPurgePair.value = pair
  purgeOneDialogOpen.value = true
}

async function confirmPurgeOne(): Promise<void> {
  const pair = pendingPurgePair.value
  if (!pair) return
  purgeOneDialogOpen.value = false
  purging.value = true
  try {
    await api.purgeDupe(pair.loser.id)
    notify(`Purged '${pair.loser.original_filename}'`, 'success')
    await refreshDupes()
  } catch (err) {
    notify(err instanceof Error ? err.message : 'Failed to purge file', 'error')
  } finally {
    purging.value = false
  }
}

async function confirmPurgePage(): Promise<void> {
  const ids = dupes.value.map((pair) => pair.loser.id)
  if (!ids.length) return
  purgePageDialogOpen.value = false
  purging.value = true
  try {
    const res = await api.purgeDupeBatch(ids)
    notify(`Purged ${res.purged_count} quarantined duplicate(s) from this page`, 'success')
    await refreshDupes()
  } catch (err) {
    notify(err instanceof Error ? err.message : 'Failed to purge page', 'error')
  } finally {
    purging.value = false
  }
}

async function confirmPurgeAll(): Promise<void> {
  purgeAllDialogOpen.value = false
  purging.value = true
  try {
    const res = await api.purgeAllDupes()
    notify(`Purged ${res.purged_count.toLocaleString()} quarantined duplicate(s)`, 'success')
    dupesPage.value = 1
    await refreshDupes()
  } catch (err) {
    notify(err instanceof Error ? err.message : 'Failed to purge duplicates', 'error')
  } finally {
    purging.value = false
  }
}

function onPageChange(newPage: number): void {
  if (newPage === dupesPage.value) return
  dupesPage.value = newPage
  loadDupes()
  window.scrollTo({ top: 0, behavior: 'smooth' })
}

// Reset to page 1 when sort/filter/pageSize changes
watch([dupesSort, dupesAccountFilter, dupesMaxDistance, dupesPageSize], () => {
  dupesPage.value = 1
  loadDupes()
})

onMounted(() => {
  loadDupes()
})
</script>
