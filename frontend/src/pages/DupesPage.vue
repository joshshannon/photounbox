<template>
  <div>
    <div ref="headerBlockRef">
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
            color="primary"
            prepend-icon="mdi-auto-fix"
            :loading="reconcilingPreview"
            :disabled="purging || reconciling || Boolean(status?.running)"
            data-testid="reconcile-edits-btn"
            @click="openReconcileEdits"
          >
            Clean Up Edits
          </v-btn>
          <v-btn
            variant="tonal"
            color="error"
            prepend-icon="mdi-delete-variant"
            :disabled="dupes.length === 0 || purging"
            data-testid="purge-loaded-btn"
            @click="purgeLoadedDialogOpen = true"
          >
            Purge Loaded ({{ dupes.length }})
          </v-btn>
          <v-btn
            variant="flat"
            color="error"
            prepend-icon="mdi-delete-sweep-outline"
            :disabled="purgeBulkTargetCount === 0 || purging"
            data-testid="purge-all-btn"
            @click="purgeAllDialogOpen = true"
          >
            {{
              hasActiveFilters
                ? `Purge Filtered (${purgeBulkTargetCount.toLocaleString()})`
                : `Purge All (${purgeBulkTargetCount.toLocaleString()})`
            }}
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

      <!-- Filter & Sort Toolbar -->
      <v-card class="md3-card pa-4 mb-5" data-testid="dupes-toolbar">
        <v-row density="comfortable" align="center">
          <v-col cols="12" sm="6" md="3">
            <div class="d-flex align-center ga-2">
              <v-select
                :model-value="dupesSort"
                :items="sortOptions"
                item-title="title"
                item-value="value"
                label="Sort by"
                variant="outlined"
                density="compact"
                hide-details
                prepend-inner-icon="mdi-sort"
                class="flex-grow-1"
                data-testid="dupes-sort-select"
                @update:model-value="onSortChange"
              />
              <v-btn
                variant="outlined"
                size="small"
                height="40"
                min-width="42"
                class="px-2 rounded-lg"
                :aria-label="sortOrderTooltip"
                data-testid="dupes-order-toggle"
                @click="toggleSortOrder"
              >
                <v-icon
                  :icon="dupesOrder === 'asc' ? 'mdi-sort-ascending' : 'mdi-sort-descending'"
                  size="20"
                />
                <v-tooltip activator="parent" location="top">
                  {{ sortOrderTooltip }}
                </v-tooltip>
              </v-btn>
            </div>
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
              v-model="dupesMatchReason"
              :items="matchReasonOptions"
              item-title="title"
              item-value="value"
              label="Match Type"
              variant="outlined"
              density="compact"
              hide-details
              prepend-inner-icon="mdi-auto-fix"
              data-testid="dupes-reason-select"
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
        </v-row>

        <div class="d-flex flex-wrap align-center justify-space-between ga-2 mt-4 pt-3 border-t">
          <div class="text-body-2 text-medium-emphasis" data-testid="dupes-range-summary">
            <template v-if="dupesTotal > 0">
              Showing <strong>{{ dupes.length.toLocaleString() }}</strong> of
              <strong>{{ dupesTotal.toLocaleString() }}</strong> quarantined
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

          <v-btn
            v-if="hasActiveFilters"
            variant="text"
            size="small"
            prepend-icon="mdi-filter-off-outline"
            @click="resetFilters"
          >
            Clear Filters
          </v-btn>
        </div>
      </v-card>

      <v-progress-linear
        v-if="dupesLoading"
        indeterminate
        color="primary"
        rounded
        class="mb-4"
      />
    </div>

    <!-- Window-Virtualized Infinite Scroll List (O(1) DOM nodes regardless of total count) -->
    <div v-if="dupes.length">
      <div
        ref="listRef"
        class="position-relative w-100"
        :style="{ height: `${totalSize}px` }"
        data-testid="dupes-virtual-list"
      >
        <div
          v-for="vRow in virtualRows"
          :key="String(vRow.key)"
          :data-index="vRow.index"
          :ref="measureRow"
          :style="{
            position: 'absolute',
            top: 0,
            left: 0,
            width: '100%',
            transform: `translateY(${vRow.start - virtualizer.options.scrollMargin}px)`,
          }"
        >
          <v-card
            v-if="dupes[vRow.index]"
            class="md3-card"
            :data-testid="`dupe-card-${dupes[vRow.index].loser.id}`"
          >
            <v-card-text class="pa-4 pa-sm-5">
              <v-row>
                <!-- Quarantined Loser -->
                <v-col cols="12" md="6">
                  <div class="d-flex flex-wrap align-center justify-space-between ga-2 mb-3">
                    <v-chip
                      size="small"
                      color="warning"
                      variant="tonal"
                      prepend-icon="mdi-alert-outline"
                      class="font-weight-medium"
                    >
                      Quarantined Loser (/dupes_review)
                    </v-chip>
                    <v-chip
                      size="x-small"
                      variant="tonal"
                      class="text-truncate"
                      style="max-width: 100%"
                    >
                      Account: {{ dupes[vRow.index].loser.source_account }}
                    </v-chip>
                  </div>

                  <div
                    class="position-relative rounded-lg overflow-hidden bg-black cursor-pointer"
                    :data-testid="`dupe-loser-img-${dupes[vRow.index].loser.id}`"
                    @click="openPreview(dupes[vRow.index], 'loser')"
                  >
                    <v-img
                      v-if="dupes[vRow.index].loser.exists && dupes[vRow.index].loser.thumb_url"
                      :src="`${dupes[vRow.index].loser.thumb_url}?size=480`"
                      :aspect-ratio="16 / 10"
                      cover
                    >
                      <template #placeholder>
                        <div class="d-flex align-center justify-center fill-height">
                          <v-icon icon="mdi-image-outline" size="32" class="text-medium-emphasis" />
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
                      v-if="dupes[vRow.index].loser.exists"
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

                  <div class="text-subtitle-2 font-weight-bold mt-3 text-break">
                    {{ dupes[vRow.index].loser.original_filename }}
                  </div>
                  <div class="d-flex flex-wrap align-center ga-2 mt-2">
                    <v-chip size="small" variant="tonal" prepend-icon="mdi-aspect-ratio">
                      {{ dupes[vRow.index].loser.width || '?' }} ×
                      {{ dupes[vRow.index].loser.height || '?' }}
                    </v-chip>
                    <v-chip size="small" variant="tonal" prepend-icon="mdi-harddisk">
                      {{ formatBytes(dupes[vRow.index].loser.file_size) }}
                    </v-chip>
                    <v-chip
                      v-if="dupes[vRow.index].loser.has_gps"
                      size="small"
                      color="success"
                      variant="tonal"
                      prepend-icon="mdi-map-marker-outline"
                    >
                      GPS
                    </v-chip>
                    <v-chip
                      v-if="dupes[vRow.index].loser.has_description"
                      size="small"
                      color="info"
                      variant="tonal"
                      prepend-icon="mdi-text-short"
                    >
                      Caption
                    </v-chip>
                  </div>
                  <div class="text-caption text-medium-emphasis mono-code text-truncate mt-2">
                    {{ dupes[vRow.index].loser.dest_path }}
                  </div>
                </v-col>

                <!-- Kept Winner -->
                <v-col cols="12" md="6">
                  <div class="d-flex flex-wrap align-center justify-space-between ga-2 mb-3">
                    <v-chip
                      size="small"
                      color="success"
                      variant="tonal"
                      prepend-icon="mdi-check-decagram-outline"
                      class="font-weight-medium"
                    >
                      Kept Winner (/photos)
                    </v-chip>
                    <v-chip
                      v-if="dupes[vRow.index].winner"
                      size="x-small"
                      variant="tonal"
                      class="text-truncate"
                      style="max-width: 100%"
                    >
                      Account: {{ dupes[vRow.index].winner?.source_account }}
                    </v-chip>
                  </div>

                  <div
                    class="position-relative rounded-lg overflow-hidden bg-black cursor-pointer"
                    :data-testid="`dupe-winner-img-${dupes[vRow.index].loser.id}`"
                    @click="dupes[vRow.index].winner && openPreview(dupes[vRow.index], 'winner')"
                  >
                    <v-img
                      v-if="
                        dupes[vRow.index].winner &&
                        dupes[vRow.index].winner?.exists &&
                        dupes[vRow.index].winner?.thumb_url
                      "
                      :src="`${dupes[vRow.index].winner?.thumb_url}?size=480`"
                      :aspect-ratio="16 / 10"
                      cover
                    >
                      <template #placeholder>
                        <div class="d-flex align-center justify-center fill-height">
                          <v-icon icon="mdi-image-outline" size="32" class="text-medium-emphasis" />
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
                      v-if="dupes[vRow.index].winner?.exists"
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

                  <div class="text-subtitle-2 font-weight-bold mt-3 text-break">
                    {{ dupes[vRow.index].winner?.filename || '—' }}
                  </div>
                  <div v-if="dupes[vRow.index].winner" class="d-flex flex-wrap align-center ga-2 mt-2">
                    <v-chip
                      size="small"
                      color="success"
                      variant="tonal"
                      prepend-icon="mdi-aspect-ratio"
                    >
                      {{ dupes[vRow.index].winner?.width || '?' }} ×
                      {{ dupes[vRow.index].winner?.height || '?' }}
                    </v-chip>
                    <v-chip size="small" color="success" variant="tonal" prepend-icon="mdi-harddisk">
                      {{ formatBytes(dupes[vRow.index].winner?.file_size) }}
                    </v-chip>
                    <v-chip
                      v-if="dupes[vRow.index].winner?.has_gps"
                      size="small"
                      color="success"
                      variant="tonal"
                      prepend-icon="mdi-map-marker-outline"
                    >
                      GPS
                    </v-chip>
                    <v-chip
                      v-if="dupes[vRow.index].winner?.has_description"
                      size="small"
                      color="info"
                      variant="tonal"
                      prepend-icon="mdi-text-short"
                    >
                      Caption
                    </v-chip>
                  </div>
                  <div class="text-caption text-medium-emphasis mono-code text-truncate mt-2">
                    {{ dupes[vRow.index].winner?.dest_path || '—' }}
                  </div>
                </v-col>
              </v-row>
            </v-card-text>

            <v-divider />

            <v-card-actions class="px-4 px-sm-5 py-3 d-flex flex-wrap align-center justify-space-between ga-3">
              <div class="d-flex align-center flex-wrap ga-2 text-caption text-medium-emphasis">
                <v-chip
                  v-if="dupes[vRow.index].match_reason === 'google_edit'"
                  size="small"
                  color="primary"
                  variant="tonal"
                  prepend-icon="mdi-auto-fix"
                  data-testid="dupe-google-edit-chip"
                >
                  Google Photos Edit
                </v-chip>
                <v-chip
                  v-if="dupes[vRow.index].hamming_distance !== null && dupes[vRow.index].hamming_distance !== undefined"
                  size="small"
                  color="warning"
                  variant="tonal"
                  prepend-icon="mdi-fingerprint"
                >
                  Hamming Distance: {{ dupes[vRow.index].hamming_distance }} / 64
                </v-chip>
                <v-chip
                  v-else-if="dupes[vRow.index].match_reason !== 'google_edit'"
                  size="small"
                  color="warning"
                  variant="tonal"
                  prepend-icon="mdi-fingerprint"
                >
                  Hamming Distance: — / 64
                </v-chip>
                <span>Captured: {{ formatDateTime(dupes[vRow.index].loser.capture_date) }}</span>
              </div>

              <!-- Desktop (md+): separate 1-click action buttons for fast reviewing -->
              <div v-if="mdAndUp" class="d-flex flex-wrap align-center ga-2">
                <v-btn
                  variant="tonal"
                  color="error"
                  size="small"
                  prepend-icon="mdi-delete-outline"
                  :disabled="purging"
                  :data-testid="`purge-dupe-btn-${dupes[vRow.index].loser.id}`"
                  @click="openPurgeOne(dupes[vRow.index])"
                >
                  Purge Quarantined
                </v-btn>
                <v-btn
                  variant="tonal"
                  color="primary"
                  size="small"
                  prepend-icon="mdi-content-copy"
                  :disabled="purging"
                  :data-testid="`keep-both-btn-${dupes[vRow.index].loser.id}`"
                  @click="openKeepBoth(dupes[vRow.index])"
                >
                  Keep Both
                </v-btn>
                <v-btn
                  variant="tonal"
                  color="secondary"
                  size="small"
                  prepend-icon="mdi-swap-horizontal"
                  :disabled="
                    purging || !dupes[vRow.index].winner || !dupes[vRow.index].winner?.exists
                  "
                  :data-testid="`swap-winner-btn-${dupes[vRow.index].loser.id}`"
                  @click="openSwapWinner(dupes[vRow.index])"
                >
                  Swap Winner
                </v-btn>
                <v-btn
                  variant="outlined"
                  color="error"
                  size="small"
                  prepend-icon="mdi-delete-forever-outline"
                  :disabled="purging || !dupes[vRow.index].winner"
                  :data-testid="`purge-both-btn-${dupes[vRow.index].loser.id}`"
                  @click="openPurgeBoth(dupes[vRow.index])"
                >
                  Purge Both
                </v-btn>
              </div>

              <!-- Compact / Mobile (< md): combined MD3 split action button -->
              <div v-else class="split-action-group">
                <v-btn
                  variant="tonal"
                  color="error"
                  prepend-icon="mdi-delete-outline"
                  :disabled="purging"
                  class="split-action-primary"
                  :data-testid="`purge-dupe-mobile-btn-${dupes[vRow.index].loser.id}`"
                  @click="openPurgeOne(dupes[vRow.index])"
                >
                  Purge Quarantined Copy
                </v-btn>
                <v-menu location="top end">
                  <template #activator="{ props }">
                    <v-btn
                      v-bind="props"
                      variant="tonal"
                      color="error"
                      :disabled="purging"
                      class="split-action-menu"
                      :aria-label="`More actions for ${dupes[vRow.index].loser.original_filename}`"
                      :data-testid="`dupe-actions-menu-${dupes[vRow.index].loser.id}`"
                    >
                      <v-icon icon="mdi-chevron-down" size="18" />
                    </v-btn>
                  </template>
                  <v-list density="compact" nav rounded="lg" min-width="240">
                    <v-list-item
                      prepend-icon="mdi-content-copy"
                      title="Keep Both"
                      subtitle="Restore quarantined copy to /photos"
                      rounded="lg"
                      :data-testid="`keep-both-option-${dupes[vRow.index].loser.id}`"
                      @click="openKeepBoth(dupes[vRow.index])"
                    />
                    <v-list-item
                      prepend-icon="mdi-swap-horizontal"
                      title="Swap Winner"
                      subtitle="Keep this in /photos, quarantine current"
                      rounded="lg"
                      :disabled="!dupes[vRow.index].winner || !dupes[vRow.index].winner?.exists"
                      :data-testid="`swap-winner-option-${dupes[vRow.index].loser.id}`"
                      @click="openSwapWinner(dupes[vRow.index])"
                    />
                    <v-divider class="my-1" />
                    <v-list-item
                      prepend-icon="mdi-delete-forever-outline"
                      title="Purge Both"
                      subtitle="Delete quarantined copy & winner in /photos"
                      base-color="error"
                      rounded="lg"
                      :disabled="!dupes[vRow.index].winner"
                      :data-testid="`purge-both-option-${dupes[vRow.index].loser.id}`"
                      @click="openPurgeBoth(dupes[vRow.index])"
                    />
                  </v-list>
                </v-menu>
              </div>
            </v-card-actions>
          </v-card>
        </div>
      </div>

      <!-- Infinite Scroll Sentinel & Status Footer -->
      <div
        ref="sentinelEl"
        class="d-flex flex-column align-center justify-center py-5 ga-2"
        data-testid="dupes-infinite-sentinel"
      >
        <template v-if="dupesLoadingMore">
          <v-progress-circular indeterminate color="primary" size="26" width="3" />
          <div class="text-caption text-medium-emphasis">Loading more duplicates...</div>
        </template>
        <template v-else-if="dupesHasMore">
          <v-btn
            variant="tonal"
            color="primary"
            prepend-icon="mdi-chevron-down"
            data-testid="dupes-load-more-btn"
            @click="loadMoreDupes"
          >
            Load More ({{ (dupesTotal - dupes.length).toLocaleString() }} remaining)
          </v-btn>
        </template>
        <template v-else>
          <div class="text-caption text-medium-emphasis">
            All {{ dupesTotal.toLocaleString() }}
            {{ hasActiveFilters ? 'matching ' : '' }}duplicates loaded
          </div>
        </template>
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

    <!-- Full-size Lightbox Preview Dialog with Instant Pair Toggle -->
    <v-dialog v-model="previewOpen" fullscreen>
      <v-card color="black" rounded="0" class="d-flex flex-column" style="height: 100vh">
        <v-toolbar color="black" density="comfortable" class="px-2 border-b" style="border-color: rgba(255, 255, 255, 0.12) !important">
          <div class="d-flex align-center ga-2 min-w-0 flex-grow-1 overflow-hidden">
            <v-chip
              size="small"
              :color="previewSide === 'winner' ? 'success' : 'warning'"
              variant="flat"
              :prepend-icon="previewSide === 'winner' ? 'mdi-check-decagram-outline' : 'mdi-alert-outline'"
              class="flex-shrink-0 font-weight-medium"
              data-testid="lightbox-side-badge"
            >
              {{ previewSide === 'winner' ? 'Kept Winner' : 'Quarantined' }}
            </v-chip>
            <div class="min-w-0 text-truncate text-white">
              <span class="text-subtitle-2 font-weight-medium" data-testid="lightbox-filename">
                {{ previewItem?.filename }}
              </span>
              <span class="text-caption text-grey-lighten-1 ml-2 d-none d-sm-inline" data-testid="lightbox-meta">
                {{ previewItem?.width || '?' }} × {{ previewItem?.height || '?' }} ·
                {{ formatBytes(previewItem?.file_size) }} ·
                Account: {{ previewItem?.source_account }}
              </span>
            </div>
          </div>

          <div v-if="canTogglePreview" class="d-none d-md-flex align-center mx-3 flex-shrink-0">
            <div class="lightbox-segmented d-inline-flex align-center ga-1 pa-1 rounded-pill">
              <v-btn
                size="small"
                rounded="pill"
                prepend-icon="mdi-alert-outline"
                :color="previewSide === 'loser' ? 'warning' : undefined"
                :variant="previewSide === 'loser' ? 'flat' : 'text'"
                :class="previewSide === 'loser' ? 'font-weight-semibold' : 'lightbox-seg-inactive'"
                data-testid="lightbox-toggle-loser"
                @click="previewSide = 'loser'"
              >
                Quarantined
              </v-btn>
              <v-btn
                size="small"
                rounded="pill"
                prepend-icon="mdi-check-decagram-outline"
                :color="previewSide === 'winner' ? 'success' : undefined"
                :variant="previewSide === 'winner' ? 'flat' : 'text'"
                :class="previewSide === 'winner' ? 'font-weight-semibold' : 'lightbox-seg-inactive'"
                data-testid="lightbox-toggle-winner"
                @click="previewSide = 'winner'"
              >
                Kept Winner
              </v-btn>
            </div>
          </div>

          <v-btn
            icon="mdi-close"
            color="white"
            aria-label="Close preview"
            data-testid="close-lightbox-btn"
            @click="previewOpen = false"
          />
        </v-toolbar>

        <div class="position-relative d-flex align-center justify-center flex-grow-1 overflow-hidden pa-3 pa-sm-6">
          <!-- Side arrow buttons for effortless mouse/touch switching -->
          <v-btn
            v-if="canTogglePreview"
            icon="mdi-chevron-left"
            color="white"
            variant="tonal"
            size="large"
            class="position-absolute lightbox-nav-btn lightbox-nav-left"
            aria-label="Switch photo"
            data-testid="lightbox-prev-btn"
            @click="togglePreviewSide"
          />

          <!-- Keep both 1200px images mounted with v-show for 0ms flicker-free visual comparison -->
          <img
            v-if="previewPair?.loser?.exists && previewPair?.loser?.thumb_url"
            v-show="previewSide === 'loser'"
            :src="`${previewPair.loser.thumb_url}?size=1200`"
            :alt="previewPair.loser.filename"
            class="lightbox-img"
            data-testid="lightbox-loser-img"
          />
          <img
            v-if="previewPair?.winner?.exists && previewPair?.winner?.thumb_url"
            v-show="previewSide === 'winner'"
            :src="`${previewPair.winner.thumb_url}?size=1200`"
            :alt="previewPair.winner.filename"
            class="lightbox-img"
            data-testid="lightbox-winner-img"
          />

          <v-btn
            v-if="canTogglePreview"
            icon="mdi-chevron-right"
            color="white"
            variant="tonal"
            size="large"
            class="position-absolute lightbox-nav-btn lightbox-nav-right"
            aria-label="Switch photo"
            data-testid="lightbox-next-btn"
            @click="togglePreviewSide"
          />
        </div>

        <!-- Bottom bar: mobile metadata + quick toggle pill + keyboard hint -->
        <div
          v-if="previewItem"
          class="d-flex flex-wrap align-center justify-center ga-3 px-4 py-2 border-t"
          style="border-color: rgba(255, 255, 255, 0.12) !important; background: rgba(12, 14, 18, 0.92)"
        >
          <span class="text-caption text-grey-lighten-1 d-inline d-sm-none">
            {{ previewItem.width || '?' }} × {{ previewItem.height || '?' }} ·
            {{ formatBytes(previewItem.file_size) }}
          </span>
          <v-btn
            v-if="canTogglePreview"
            size="small"
            rounded="pill"
            variant="tonal"
            :color="previewSide === 'winner' ? 'warning' : 'success'"
            prepend-icon="mdi-swap-horizontal"
            data-testid="lightbox-swap-btn"
            @click="togglePreviewSide"
          >
            {{ previewSide === 'winner' ? 'Show Quarantined' : 'Show Kept Winner' }}
          </v-btn>
          <span v-if="canTogglePreview" class="text-caption text-grey d-none d-md-inline">
            Tip: Press ← / → or Space to compare · Esc to close
          </span>
        </div>
      </v-card>
    </v-dialog>

    <!-- Confirm Purge Single Dialog -->
    <v-dialog v-model="purgeOneDialogOpen" max-width="460">
      <v-card class="pa-2">
        <v-card-title class="text-h6">Purge quarantined duplicate?</v-card-title>
        <v-card-text class="text-body-2 text-medium-emphasis">
          Permanently delete <strong>{{ pendingActionPair?.loser.original_filename }}</strong> from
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

    <!-- Confirm Keep Both Dialog -->
    <v-dialog v-model="keepBothDialogOpen" max-width="480">
      <v-card class="pa-2">
        <v-card-title class="text-h6">Keep both photos?</v-card-title>
        <v-card-text class="text-body-2 text-medium-emphasis">
          Restore <strong>{{ pendingActionPair?.loser.original_filename }}</strong> from
          <code class="mono-code">/dupes_review/</code> into its chronological folder under
          <code class="mono-code">/photos/</code> and mark it active in
          <code class="mono-code">/data/sync.db</code>? Both photos will be kept in your library.
        </v-card-text>
        <v-card-actions>
          <v-spacer />
          <v-btn variant="text" @click="keepBothDialogOpen = false">Cancel</v-btn>
          <v-btn
            variant="flat"
            color="primary"
            :loading="purging"
            data-testid="confirm-keep-both-btn"
            @click="confirmKeepBoth"
          >
            Keep Both
          </v-btn>
        </v-card-actions>
      </v-card>
    </v-dialog>

    <!-- Confirm Swap Winner Dialog -->
    <v-dialog v-model="swapWinnerDialogOpen" max-width="480">
      <v-card class="pa-2">
        <v-card-title class="text-h6">Swap quarantined photo with winner?</v-card-title>
        <v-card-text class="text-body-2 text-medium-emphasis">
          Promote <strong>{{ pendingActionPair?.loser.original_filename }}</strong> into
          <code class="mono-code">/photos/</code> and move the current winner
          (<strong>{{ pendingActionPair?.winner?.filename }}</strong>) to
          <code class="mono-code">/dupes_review/</code>? Neither file is deleted — you can purge the
          old winner afterward if you wish.
        </v-card-text>
        <v-card-actions>
          <v-spacer />
          <v-btn variant="text" @click="swapWinnerDialogOpen = false">Cancel</v-btn>
          <v-btn
            variant="flat"
            color="primary"
            :loading="purging"
            data-testid="confirm-swap-winner-btn"
            @click="confirmSwapWinner"
          >
            Swap Winner
          </v-btn>
        </v-card-actions>
      </v-card>
    </v-dialog>

    <!-- Confirm Purge Both Dialog -->
    <v-dialog v-model="purgeBothDialogOpen" max-width="480">
      <v-card class="pa-2">
        <v-card-title class="text-h6 text-error">Permanently delete both photos?</v-card-title>
        <v-card-text class="text-body-2 text-medium-emphasis">
          This will permanently delete <strong>both</strong> files from disk:
          <ul class="mt-2 ml-4">
            <li>
              <strong>{{ pendingActionPair?.loser.original_filename }}</strong> in
              <code class="mono-code">/dupes_review/</code>
            </li>
            <li>
              <strong>{{ pendingActionPair?.winner?.filename }}</strong> in
              <code class="mono-code">/photos/</code>
            </li>
          </ul>
          <div class="mt-2">
            Both hashes remain in <code class="mono-code">/data/sync.db</code> so future yearly
            Takeout exports automatically skip them.
          </div>
        </v-card-text>
        <v-card-actions>
          <v-spacer />
          <v-btn variant="text" @click="purgeBothDialogOpen = false">Cancel</v-btn>
          <v-btn
            variant="flat"
            color="error"
            :loading="purging"
            data-testid="confirm-purge-both-btn"
            @click="confirmPurgeBoth"
          >
            Purge Both
          </v-btn>
        </v-card-actions>
      </v-card>
    </v-dialog>

    <!-- Confirm Purge Loaded Dialog -->
    <v-dialog v-model="purgeLoadedDialogOpen" max-width="460">
      <v-card class="pa-2">
        <v-card-title class="text-h6">
          Purge {{ dupes.length }} loaded file(s)?
        </v-card-title>
        <v-card-text class="text-body-2 text-medium-emphasis">
          Only the <strong>{{ dupes.length }}</strong> quarantined duplicates currently loaded on
          screen will be deleted from <code class="mono-code">/dupes_review/</code>. Winning files
          in <code class="mono-code">/photos/</code> will not be touched.
        </v-card-text>
        <v-card-actions>
          <v-spacer />
          <v-btn variant="text" @click="purgeLoadedDialogOpen = false">Cancel</v-btn>
          <v-btn variant="flat" color="error" :loading="purging" @click="confirmPurgeLoaded">
            Purge Loaded
          </v-btn>
        </v-card-actions>
      </v-card>
    </v-dialog>

    <!-- Confirm Purge All / Filtered Dialog -->
    <v-dialog v-model="purgeAllDialogOpen" max-width="480">
      <v-card class="pa-2">
        <v-card-title class="text-h6">
          <template v-if="hasActiveFilters">
            Purge {{ purgeBulkTargetCount.toLocaleString() }} filtered file(s)?
          </template>
          <template v-else>
            Purge all {{ purgeBulkTargetCount.toLocaleString() }} quarantined file(s)?
          </template>
        </v-card-title>
        <v-card-text class="text-body-2 text-medium-emphasis">
          <template v-if="hasActiveFilters">
            Permanently delete only the
            <strong>{{ purgeBulkTargetCount.toLocaleString() }}</strong> quarantined duplicates
            matching <strong>{{ activeFilterSummary }}</strong> from
            <code class="mono-code">/dupes_review/</code> while preserving their hashes in
            <code class="mono-code">/data/sync.db</code>. Other quarantined items outside this
            filter and all winning files in <code class="mono-code">/photos/</code> will not be
            touched.
          </template>
          <template v-else>
            All files in <code class="mono-code">/dupes_review/</code> will be permanently deleted
            while preserving their hashes in <code class="mono-code">/data/sync.db</code>. Winning
            files in <code class="mono-code">/photos/</code> will not be touched.
          </template>
        </v-card-text>
        <v-card-actions>
          <v-spacer />
          <v-btn variant="text" @click="purgeAllDialogOpen = false">Cancel</v-btn>
          <v-btn variant="flat" color="error" :loading="purging" @click="confirmPurgeAll">
            {{ hasActiveFilters ? 'Purge Filtered' : 'Purge All' }}
          </v-btn>
        </v-card-actions>
      </v-card>
    </v-dialog>

    <!-- Retroactive Google Photos Edit Cleanup Preview & Confirm Dialog -->
    <v-dialog v-model="reconcileDialogOpen" max-width="600" scrollable>
      <v-card data-testid="reconcile-edits-dialog">
        <v-card-title
          class="d-flex flex-wrap align-center justify-space-between ga-2 px-5 pt-4 pb-2 text-h6"
          data-testid="reconcile-dialog-header"
        >
          <span class="text-wrap">Clean Up Google Photos Edits</span>
          <v-chip
            v-if="reconcilePreview"
            size="x-small"
            color="primary"
            variant="tonal"
            class="mono-code flex-shrink-0"
            data-testid="reconcile-policy-chip"
          >
            EDIT_POLICY={{ reconcilePreview.edit_policy }}
          </v-chip>
        </v-card-title>

        <v-divider />

        <v-card-text v-if="reconcilePreview" class="px-5 py-4 text-body-2 text-medium-emphasis">
          <template v-if="reconcilePreview.edit_policy === 'keep_both'">
            <v-alert type="info" variant="tonal" rounded="lg">
              Your container is configured with <code class="mono-code">EDIT_POLICY=keep_both</code>,
              so originals and edited variants are kept side-by-side. Set
              <code class="mono-code">EDIT_POLICY=prefer_skip</code> (default) or
              <code class="mono-code">prefer_quarantine</code> to clean up superseded originals.
            </v-alert>
          </template>

          <template v-else-if="reconcilePreview.total_actions === 0">
            <div class="d-flex align-center ga-3 py-2">
              <v-icon icon="mdi-check-circle-outline" color="success" size="28" />
              <div>
                <div class="text-body-1 font-weight-medium text-high-emphasis">
                  Your library is already clean!
                </div>
                <div class="text-caption text-medium-emphasis">
                  No same-account Google Photos edits or Pixel Portrait pairs need cleanup.
                </div>
              </div>
            </div>
          </template>

          <template v-else>
            <p class="mb-3">
              Dry-run scan found <strong>{{ reconcilePreview.groups_matched.toLocaleString() }}</strong>
              same-account edit {{ reconcilePreview.groups_matched === 1 ? 'pair' : 'pairs' }}
              ready to clean up:
            </p>
            <div class="d-flex flex-column ga-2 mb-4" data-testid="reconcile-summary-list">
              <div
                v-if="reconcilePreview.edits_promoted_from_quarantine > 0"
                class="d-flex align-start ga-2 text-body-2 text-high-emphasis"
              >
                <v-icon
                  icon="mdi-arrow-up-bold-circle-outline"
                  size="18"
                  class="mt-1 flex-shrink-0 text-medium-emphasis"
                />
                <span>
                  Promote <strong>{{ reconcilePreview.edits_promoted_from_quarantine.toLocaleString() }}</strong>
                  edit(s) from <code class="mono-code">/dupes_review/</code> into
                  <code class="mono-code">/photos/</code>
                </span>
              </div>
              <div
                v-if="reconcilePreview.photos_originals_removed > 0"
                class="d-flex align-start ga-2 text-body-2 text-high-emphasis"
              >
                <v-icon
                  icon="mdi-delete-outline"
                  size="18"
                  class="mt-1 flex-shrink-0 text-medium-emphasis"
                />
                <span>
                  Remove <strong>{{ reconcilePreview.photos_originals_removed.toLocaleString() }}</strong>
                  superseded original(s) from <code class="mono-code">/photos/</code>
                </span>
              </div>
              <div
                v-if="reconcilePreview.photos_originals_quarantined > 0"
                class="d-flex align-start ga-2 text-body-2 text-high-emphasis"
              >
                <v-icon
                  icon="mdi-folder-move-outline"
                  size="18"
                  class="mt-1 flex-shrink-0 text-medium-emphasis"
                />
                <span>
                  Move <strong>{{ reconcilePreview.photos_originals_quarantined.toLocaleString() }}</strong>
                  superseded original(s) from <code class="mono-code">/photos/</code> to
                  <code class="mono-code">/dupes_review/</code>
                </span>
              </div>
              <div
                v-if="reconcilePreview.dupes_originals_cleared > 0"
                class="d-flex align-start ga-2 text-body-2 text-high-emphasis"
              >
                <v-icon
                  icon="mdi-broom"
                  size="18"
                  class="mt-1 flex-shrink-0 text-medium-emphasis"
                />
                <span>
                  Clear <strong>{{ reconcilePreview.dupes_originals_cleared.toLocaleString() }}</strong>
                  superseded original(s) from <code class="mono-code">/dupes_review/</code>
                </span>
              </div>
              <div
                v-if="reconcilePreview.dupes_tagged_as_edit > 0"
                class="d-flex align-start ga-2 text-body-2 text-high-emphasis"
              >
                <v-icon
                  icon="mdi-tag-outline"
                  size="18"
                  class="mt-1 flex-shrink-0 text-medium-emphasis"
                />
                <span>
                  Tag <strong>{{ reconcilePreview.dupes_tagged_as_edit.toLocaleString() }}</strong>
                  quarantined pair(s) as Google Photos Edits
                </span>
              </div>
              <div
                v-if="reconcilePreview.metadata_rescued > 0"
                class="d-flex align-start ga-2 text-body-2 text-high-emphasis"
              >
                <v-icon
                  icon="mdi-map-marker-check-outline"
                  size="18"
                  class="mt-1 flex-shrink-0 text-medium-emphasis"
                />
                <span>
                  Rescue missing GPS/captions into <strong>{{ reconcilePreview.metadata_rescued.toLocaleString() }}</strong>
                  winning edit(s)
                </span>
              </div>
            </div>

            <div v-if="reconcilePreview.sample_actions.length" class="mt-2">
              <div class="text-caption font-weight-medium text-high-emphasis mb-1">
                Sample changes ({{ reconcilePreview.sample_actions.length }} shown):
              </div>
              <div
                class="rounded-lg border px-3 py-1 mono-code text-caption overflow-y-auto"
                style="max-height: 210px"
                data-testid="reconcile-samples-list"
              >
                <div
                  v-for="(sample, idx) in reconcilePreview.sample_actions"
                  :key="idx"
                  class="py-2"
                  :class="{ 'border-t': idx > 0 }"
                >
                  <div class="text-success text-break">Keep {{ sample.winner_filename }}</div>
                  <div class="d-flex align-start ga-1 text-warning pl-2">
                    <span class="flex-shrink-0">↳</span>
                    <span class="text-break">{{ sample.loser_filename }}</span>
                  </div>
                </div>
              </div>
            </div>

            <div class="text-caption mt-3">
              Superseded originals keep their <code class="mono-code">raw_sha256</code> in
              <code class="mono-code">/data/sync.db</code> so future full Takeout exports continue
              skipping them automatically.
            </div>
          </template>
        </v-card-text>

        <v-divider />

        <v-card-actions class="px-5 py-3">
          <v-spacer />
          <v-btn variant="text" @click="reconcileDialogOpen = false">
            {{ reconcilePreview && reconcilePreview.total_actions > 0 ? 'Cancel' : 'Close' }}
          </v-btn>
          <v-btn
            v-if="reconcilePreview && reconcilePreview.total_actions > 0"
            variant="flat"
            color="primary"
            prepend-icon="mdi-auto-fix"
            :loading="reconciling"
            data-testid="confirm-reconcile-edits-btn"
            @click="confirmReconcileEdits"
          >
            Run Cleanup
          </v-btn>
        </v-card-actions>
      </v-card>
    </v-dialog>
  </div>
</template>

<script setup lang="ts">
import { useWindowVirtualizer } from '@tanstack/vue-virtual'
import { computed, nextTick, onMounted, onUnmounted, ref, watch, type ComponentPublicInstance } from 'vue'
import { useDisplay } from 'vuetify'
import {
  api,
  formatBytes,
  formatDateTime,
  type DupeMatchReasonFilter,
  type DupePairItem,
  type DupeSortOption,
  type EditReconcileSummary,
  type MediaSummaryItem,
} from '../api/client'
import { useAppState } from '../composables/useAppState'
import { useNotifications } from '../composables/useNotifications'

const {
  status,
  accounts,
  dupes,
  dupesTotal,
  dupesHasMore,
  dupesSort,
  dupesOrder,
  dupesAccountFilter,
  dupesMaxDistance,
  dupesMatchReason,
  dupesLoading,
  dupesLoadingMore,
  loadStatus,
  loadDupes,
  loadMoreDupes,
  removeDupeLocally,
  replaceDupeLocally,
} = useAppState()
const { notify } = useNotifications()
const { mdAndUp } = useDisplay()

const headerBlockRef = ref<HTMLElement | null>(null)
const listRef = ref<HTMLElement | null>(null)
const sentinelEl = ref<HTMLElement | null>(null)
const listOffsetTop = ref(0)

let intersectionObserver: IntersectionObserver | null = null
let headerResizeObserver: ResizeObserver | null = null

const previewOpen = ref(false)
const previewPair = ref<DupePairItem | null>(null)
const previewSide = ref<'loser' | 'winner'>('loser')
const previewItem = computed<MediaSummaryItem | null>(() => {
  if (!previewPair.value) return null
  if (previewSide.value === 'winner' && previewPair.value.winner) {
    return previewPair.value.winner
  }
  return previewPair.value.loser
})
const canTogglePreview = computed(() =>
  Boolean(
    previewPair.value?.loser?.exists &&
      previewPair.value?.loser?.thumb_url &&
      previewPair.value?.winner?.exists &&
      previewPair.value?.winner?.thumb_url,
  ),
)
const purgeOneDialogOpen = ref(false)
const purgeBothDialogOpen = ref(false)
const keepBothDialogOpen = ref(false)
const swapWinnerDialogOpen = ref(false)
const pendingActionPair = ref<DupePairItem | null>(null)
const purgeLoadedDialogOpen = ref(false)
const purgeAllDialogOpen = ref(false)
const purging = ref(false)
const reconcileDialogOpen = ref(false)
const reconcilingPreview = ref(false)
const reconciling = ref(false)
const reconcilePreview = ref<EditReconcileSummary | null>(null)

const sortOptions: { title: string; value: DupeSortOption }[] = [
  { title: 'Match closeness', value: 'closest' },
  { title: 'Date captured', value: 'captured' },
  { title: 'File size', value: 'size' },
]

const sortOrderTooltip = computed(() => {
  if (dupesSort.value === 'captured') {
    return dupesOrder.value === 'desc'
      ? 'Newest captured first (click for Oldest first)'
      : 'Oldest captured first (click for Newest first)'
  }
  if (dupesSort.value === 'size') {
    return dupesOrder.value === 'desc'
      ? 'Largest file first (click for Smallest first)'
      : 'Smallest file first (click for Largest first)'
  }
  return dupesOrder.value === 'asc'
    ? 'Closest match first (click for Farthest first)'
    : 'Farthest match first (click for Closest first)'
})

function onSortChange(nextSort: DupeSortOption): void {
  dupesSort.value = nextSort
  dupesOrder.value = nextSort === 'closest' ? 'asc' : 'desc'
  window.scrollTo({ top: 0 })
  loadDupes()
}

function toggleSortOrder(): void {
  dupesOrder.value = dupesOrder.value === 'asc' ? 'desc' : 'asc'
  window.scrollTo({ top: 0 })
  loadDupes()
}

const matchReasonOptions: { title: string; value: DupeMatchReasonFilter }[] = [
  { title: 'All match types', value: null },
  { title: 'Google Photos Edits', value: 'google_edit' },
  { title: 'Perceptual Dupes', value: 'phash' },
]

const distanceOptions: { title: string; value: number | null }[] = [
  { title: 'Any distance', value: null },
  { title: 'Exact match (0)', value: 0 },
  { title: 'Very close (≤ 1)', value: 1 },
  { title: 'Close (≤ 2)', value: 2 },
  { title: 'Threshold (≤ 4)', value: 4 },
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
  () =>
    dupesAccountFilter.value !== null ||
    dupesMaxDistance.value !== null ||
    dupesMatchReason.value !== null,
)

const purgeBulkTargetCount = computed(() =>
  hasActiveFilters.value ? dupesTotal.value : totalQuarantined.value,
)

const activeFilterSummary = computed(() => {
  const parts: string[] = []
  if (dupesAccountFilter.value !== null) {
    parts.push(`Account = ${dupesAccountFilter.value}`)
  }
  if (dupesMatchReason.value === 'google_edit') {
    parts.push('Match Type = Google Photos Edits')
  } else if (dupesMatchReason.value === 'phash') {
    parts.push('Match Type = Perceptual Dupes')
  }
  if (dupesMaxDistance.value !== null) {
    parts.push(
      dupesMaxDistance.value === 0
        ? 'Hamming Distance = 0 / 64'
        : `Hamming Distance ≤ ${dupesMaxDistance.value} / 64`,
    )
  }
  return parts.join(' and ')
})

const virtualizerOptions = computed(() => ({
  count: dupes.value.length,
  estimateSize: () => (typeof window !== 'undefined' && window.innerWidth < 960 ? 920 : 540),
  overscan: 3,
  gap: 20,
  scrollMargin: listOffsetTop.value,
  getItemKey: (index: number) => dupes.value[index]?.loser.id ?? index,
}))

const virtualizer = useWindowVirtualizer(virtualizerOptions)
const virtualRows = computed(() => virtualizer.value.getVirtualItems())
const totalSize = computed(() => virtualizer.value.getTotalSize())

function measureRow(el: Element | ComponentPublicInstance | null): void {
  if (el instanceof Element) {
    virtualizer.value.measureElement(el)
  }
}

function updateListOffset(): void {
  if (!listRef.value) return
  const rect = listRef.value.getBoundingClientRect()
  listOffsetTop.value = Math.max(0, Math.round(rect.top + window.scrollY))
}

function handleWindowResize(): void {
  updateListOffset()
  virtualizer.value.measure()
}

function resetFilters(): void {
  dupesAccountFilter.value = null
  dupesMaxDistance.value = null
  dupesMatchReason.value = null
}

async function openReconcileEdits(): Promise<void> {
  reconcilingPreview.value = true
  try {
    reconcilePreview.value = await api.reconcileEdits(true)
    reconcileDialogOpen.value = true
  } catch (err) {
    notify(err instanceof Error ? err.message : 'Failed to preview edit cleanup', 'error')
  } finally {
    reconcilingPreview.value = false
  }
}

async function confirmReconcileEdits(): Promise<void> {
  reconciling.value = true
  try {
    const res = await api.reconcileEdits(false)
    reconcileDialogOpen.value = false
    reconcilePreview.value = null
    notify(
      `Cleaned up ${res.groups_matched.toLocaleString()} Google Photos edit pair(s) (${res.total_actions.toLocaleString()} action(s))`,
      'success',
    )
    await refreshDupes()
  } catch (err) {
    notify(err instanceof Error ? err.message : 'Failed to clean up Google Photos edits', 'error')
  } finally {
    reconciling.value = false
  }
}

async function refreshDupes(): Promise<void> {
  await Promise.all([loadStatus(), loadDupes()])
}

function openPreview(pair: DupePairItem, side: 'loser' | 'winner'): void {
  previewPair.value = pair
  previewSide.value = side === 'winner' && pair.winner?.exists ? 'winner' : 'loser'
  previewOpen.value = true
}

function togglePreviewSide(): void {
  if (!canTogglePreview.value) return
  previewSide.value = previewSide.value === 'winner' ? 'loser' : 'winner'
}

function handleLightboxKeydown(e: KeyboardEvent): void {
  if (!previewOpen.value || !canTogglePreview.value) return
  if (e.key === 'ArrowLeft' || e.key === 'ArrowRight' || e.key === ' ') {
    e.preventDefault()
    togglePreviewSide()
  }
}

function openPurgeOne(pair: DupePairItem): void {
  pendingActionPair.value = pair
  purgeOneDialogOpen.value = true
}

function openPurgeBoth(pair: DupePairItem): void {
  pendingActionPair.value = pair
  purgeBothDialogOpen.value = true
}

function openKeepBoth(pair: DupePairItem): void {
  pendingActionPair.value = pair
  keepBothDialogOpen.value = true
}

function openSwapWinner(pair: DupePairItem): void {
  pendingActionPair.value = pair
  swapWinnerDialogOpen.value = true
}

async function confirmPurgeOne(): Promise<void> {
  const pair = pendingActionPair.value
  if (!pair) return
  purgeOneDialogOpen.value = false
  purging.value = true
  try {
    await api.purgeDupe(pair.loser.id)
    removeDupeLocally(pair.loser.id)
    notify(`Purged '${pair.loser.original_filename}'`, 'success')
    await loadStatus()
    if (dupes.value.length === 0 && dupesHasMore.value) {
      await loadMoreDupes()
    }
  } catch (err) {
    notify(err instanceof Error ? err.message : 'Failed to purge file', 'error')
  } finally {
    purging.value = false
  }
}

async function confirmPurgeBoth(): Promise<void> {
  const pair = pendingActionPair.value
  if (!pair) return
  purgeBothDialogOpen.value = false
  purging.value = true
  try {
    await api.purgeBothDupes(pair.loser.id)
    removeDupeLocally(pair.loser.id)
    notify(
      `Purged both '${pair.loser.original_filename}' and '${pair.winner?.filename || 'winner'}'`,
      'success',
    )
    await loadStatus()
    if (dupes.value.length === 0 && dupesHasMore.value) {
      await loadMoreDupes()
    }
  } catch (err) {
    notify(err instanceof Error ? err.message : 'Failed to purge both files', 'error')
  } finally {
    purging.value = false
  }
}

async function confirmKeepBoth(): Promise<void> {
  const pair = pendingActionPair.value
  if (!pair) return
  keepBothDialogOpen.value = false
  purging.value = true
  try {
    await api.keepBothDupe(pair.loser.id)
    removeDupeLocally(pair.loser.id)
    notify(`Restored '${pair.loser.original_filename}' to /photos`, 'success')
    await loadStatus()
    if (dupes.value.length === 0 && dupesHasMore.value) {
      await loadMoreDupes()
    }
  } catch (err) {
    notify(err instanceof Error ? err.message : 'Failed to restore file', 'error')
  } finally {
    purging.value = false
  }
}

async function confirmSwapWinner(): Promise<void> {
  const pair = pendingActionPair.value
  if (!pair) return
  swapWinnerDialogOpen.value = false
  purging.value = true
  try {
    const res = await api.swapDupeWinner(pair.loser.id)
    replaceDupeLocally(pair.loser.id, res.pair)
    notify(`Promoted '${pair.loser.original_filename}' to /photos and quarantined old winner`, 'success')
    await loadStatus()
  } catch (err) {
    notify(err instanceof Error ? err.message : 'Failed to swap winner', 'error')
  } finally {
    purging.value = false
  }
}

async function confirmPurgeLoaded(): Promise<void> {
  const ids = dupes.value.map((pair) => pair.loser.id)
  if (!ids.length) return
  purgeLoadedDialogOpen.value = false
  purging.value = true
  try {
    const res = await api.purgeDupeBatch(ids)
    notify(`Purged ${res.purged_count} loaded quarantined duplicate(s)`, 'success')
    await refreshDupes()
  } catch (err) {
    notify(err instanceof Error ? err.message : 'Failed to purge loaded duplicates', 'error')
  } finally {
    purging.value = false
  }
}

async function confirmPurgeAll(): Promise<void> {
  purgeAllDialogOpen.value = false
  purging.value = true
  try {
    const res = await api.purgeAllDupes(
      hasActiveFilters.value
        ? {
            account: dupesAccountFilter.value,
            max_distance: dupesMaxDistance.value,
            match_reason: dupesMatchReason.value,
          }
        : undefined,
    )
    const label = hasActiveFilters.value ? 'filtered quarantined' : 'quarantined'
    notify(`Purged ${res.purged_count.toLocaleString()} ${label} duplicate(s)`, 'success')
    await refreshDupes()
  } catch (err) {
    notify(err instanceof Error ? err.message : 'Failed to purge duplicates', 'error')
  } finally {
    purging.value = false
  }
}

function setupIntersectionObserver(el: HTMLElement | null): void {
  if (intersectionObserver) {
    intersectionObserver.disconnect()
    intersectionObserver = null
  }
  if (!el || typeof IntersectionObserver === 'undefined') return
  intersectionObserver = new IntersectionObserver(
    (entries) => {
      if (entries.some((entry) => entry.isIntersecting)) {
        loadMoreDupes()
      }
    },
    { rootMargin: '400px 0px' },
  )
  intersectionObserver.observe(el)
}

// Auto-fetch next batch whenever virtual viewport nears the end of currently loaded items
watch(
  virtualRows,
  (rows) => {
    const last = rows[rows.length - 1]
    if (!last) return
    if (
      last.index >= dupes.value.length - 4 &&
      dupesHasMore.value &&
      !dupesLoadingMore.value &&
      !dupesLoading.value
    ) {
      loadMoreDupes()
    }
  },
  { immediate: true },
)

watch(listRef, async (el) => {
  if (!el) return
  await nextTick()
  updateListOffset()
})

watch(sentinelEl, (el) => {
  setupIntersectionObserver(el)
})

watch([dupesAccountFilter, dupesMaxDistance, dupesMatchReason], () => {
  window.scrollTo({ top: 0 })
  loadDupes()
})

onMounted(() => {
  loadDupes()
  window.addEventListener('resize', handleWindowResize, { passive: true })
  window.addEventListener('keydown', handleLightboxKeydown)
  if (headerBlockRef.value && typeof ResizeObserver !== 'undefined') {
    headerResizeObserver = new ResizeObserver(() => {
      updateListOffset()
    })
    headerResizeObserver.observe(headerBlockRef.value)
  }
})

onUnmounted(() => {
  window.removeEventListener('resize', handleWindowResize)
  window.removeEventListener('keydown', handleLightboxKeydown)
  if (intersectionObserver) {
    intersectionObserver.disconnect()
    intersectionObserver = null
  }
  if (headerResizeObserver) {
    headerResizeObserver.disconnect()
    headerResizeObserver = null
  }
})
</script>
