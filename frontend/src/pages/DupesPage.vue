<template>
  <div>
    <div class="d-flex flex-wrap align-center justify-space-between ga-3 mb-5">
      <div>
        <h1 class="page-heading">Dupes Review</h1>
        <div class="text-body-2 text-medium-emphasis">
          Compare lower-resolution perceptual duplicates in /dupes_review/ side-by-side against kept winners in /photos/
        </div>
      </div>
      <div class="d-flex ga-2">
        <v-btn
          variant="text"
          prepend-icon="mdi-refresh"
          :loading="dupesLoading"
          @click="loadDupes"
        >
          Refresh
        </v-btn>
        <v-btn
          variant="flat"
          color="error"
          prepend-icon="mdi-delete-sweep-outline"
          :disabled="dupes.length === 0"
          data-testid="purge-all-btn"
          @click="purgeAllDialogOpen = true"
        >
          Purge All Quarantined
        </v-btn>
      </div>
    </div>

    <v-alert type="info" variant="tonal" rounded="xl" class="mb-6">
      Purging permanently deletes the quarantined copy from
      <code class="mono-code">/dupes_review/</code> while keeping its
      <code class="mono-code">raw_sha256</code> in <code class="mono-code">/data/sync.db</code>
      so future yearly full exports automatically skip it. Winning files in
      <code class="mono-code">/photos/</code> are never deleted.
    </v-alert>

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
                  :src="pair.loser.thumb_url"
                  :aspect-ratio="16 / 10"
                  cover
                  eager
                />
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
                  :src="pair.winner.thumb_url"
                  :aspect-ratio="16 / 10"
                  cover
                  eager
                />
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
            :data-testid="`purge-dupe-btn-${pair.loser.id}`"
            @click="openPurgeOne(pair)"
          >
            Purge Quarantined Copy
          </v-btn>
        </v-card-actions>
      </v-card>
    </div>

    <v-card v-else class="md3-card pa-12 text-center">
      <v-icon icon="mdi-check-circle-outline" color="success" size="52" />
      <div class="text-h6 mt-3">All clean!</div>
      <div class="text-body-2 text-medium-emphasis mt-1">
        No quarantined perceptual duplicates waiting in /dupes_review/.
      </div>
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
          <v-btn variant="flat" color="error" @click="confirmPurgeOne">Purge File</v-btn>
        </v-card-actions>
      </v-card>
    </v-dialog>

    <!-- Confirm Purge All Dialog -->
    <v-dialog v-model="purgeAllDialogOpen" max-width="460">
      <v-card class="pa-2">
        <v-card-title class="text-h6">
          Purge all {{ dupes.length }} quarantined file(s)?
        </v-card-title>
        <v-card-text class="text-body-2 text-medium-emphasis">
          All files in <code class="mono-code">/dupes_review/</code> will be permanently deleted
          while preserving their hashes in <code class="mono-code">/data/sync.db</code>. Winning
          files in <code class="mono-code">/photos/</code> will not be touched.
        </v-card-text>
        <v-card-actions>
          <v-spacer />
          <v-btn variant="text" @click="purgeAllDialogOpen = false">Cancel</v-btn>
          <v-btn variant="flat" color="error" @click="confirmPurgeAll">Purge All</v-btn>
        </v-card-actions>
      </v-card>
    </v-dialog>
  </div>
</template>

<script setup lang="ts">
import { ref } from 'vue'
import {
  api,
  formatBytes,
  formatDateTime,
  type DupePairItem,
  type MediaSummaryItem,
} from '../api/client'
import { useAppState } from '../composables/useAppState'
import { useNotifications } from '../composables/useNotifications'

const { dupes, dupesLoading, loadDupes, refreshAll } = useAppState()
const { notify } = useNotifications()

const previewOpen = ref(false)
const previewItem = ref<MediaSummaryItem | null>(null)
const purgeOneDialogOpen = ref(false)
const pendingPurgePair = ref<DupePairItem | null>(null)
const purgeAllDialogOpen = ref(false)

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
  try {
    await api.purgeDupe(pair.loser.id)
    notify(`Purged '${pair.loser.original_filename}'`, 'success')
    await refreshAll()
  } catch (err) {
    notify(err instanceof Error ? err.message : 'Failed to purge file', 'error')
  }
}

async function confirmPurgeAll(): Promise<void> {
  purgeAllDialogOpen.value = false
  try {
    const res = await api.purgeAllDupes()
    notify(`Purged ${res.purged_count} quarantined duplicate(s)`, 'success')
    await refreshAll()
  } catch (err) {
    notify(err instanceof Error ? err.message : 'Failed to purge duplicates', 'error')
  }
}
</script>
