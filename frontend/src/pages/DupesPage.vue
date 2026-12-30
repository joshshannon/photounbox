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
                  <div
                    class="d-flex flex-nowrap align-center justify-space-between ga-2 mb-3"
                    data-testid="dupe-loser-header"
                  >
                    <v-chip
                      size="small"
                      color="warning"
                      variant="tonal"
                      prepend-icon="mdi-alert-outline"
                      class="font-weight-medium flex-shrink-0"
                    >
                      Quarantined<span class="d-none d-sm-inline">&nbsp;Loser (/dupes_review)</span>
                    </v-chip>
                    <v-chip
                      size="x-small"
                      variant="tonal"
                      prepend-icon="mdi-account-outline"
                      class="dupe-account-chip min-w-0"
                      data-testid="dupe-loser-account-chip"
                    >
                      <span class="text-truncate">{{ dupes[vRow.index].loser.source_account }}</span>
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
                      :href="`/api/media/maps/${dupes[vRow.index].loser.id}`"
                      target="_blank"
                      rel="noopener noreferrer"
                      link
                      size="small"
                      color="success"
                      variant="tonal"
                      prepend-icon="mdi-map-marker-outline"
                      append-icon="mdi-open-in-new"
                      :data-testid="`dupe-loser-gps-chip-${dupes[vRow.index].loser.id}`"
                      @click.stop
                    >
                      GPS
                      <v-tooltip activator="parent" location="top">
                        Open location in Google Maps
                      </v-tooltip>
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
                  <div
                    class="d-flex flex-nowrap align-center justify-space-between ga-2 mb-3"
                    data-testid="dupe-winner-header"
                  >
                    <v-chip
                      size="small"
                      color="success"
                      variant="tonal"
                      prepend-icon="mdi-check-decagram-outline"
                      class="font-weight-medium flex-shrink-0"
                    >
                      Kept Winner<span class="d-none d-sm-inline">&nbsp;(/photos)</span>
                    </v-chip>
                    <v-chip
                      v-if="dupes[vRow.index].winner"
                      size="x-small"
                      variant="tonal"
                      prepend-icon="mdi-account-outline"
                      class="dupe-account-chip min-w-0"
                      data-testid="dupe-winner-account-chip"
                    >
                      <span class="text-truncate">{{ dupes[vRow.index].winner?.source_account }}</span>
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
                      :href="`/api/media/maps/${dupes[vRow.index].winner?.id}`"
                      target="_blank"
                      rel="noopener noreferrer"
                      link
                      size="small"
                      color="success"
                      variant="tonal"
                      prepend-icon="mdi-map-marker-outline"
                      append-icon="mdi-open-in-new"
                      :data-testid="`dupe-winner-gps-chip-${dupes[vRow.index].loser.id}`"
                      @click.stop
                    >
                      GPS
                      <v-tooltip activator="parent" location="top">
                        Open location in Google Maps
                      </v-tooltip>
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
                  pHash Distance: {{ dupes[vRow.index].hamming_distance }} / 64
                  <v-tooltip activator="parent" location="top">
                    Perceptual hash difference (0 = identical; lower is closer)
                  </v-tooltip>
                </v-chip>
                <v-chip
                  v-else-if="dupes[vRow.index].match_reason !== 'google_edit'"
                  size="small"
                  color="warning"
                  variant="tonal"
                  prepend-icon="mdi-fingerprint"
                >
                  pHash Distance: — / 64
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
                      subtitle="Keep this in /photos & purge old winner"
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
      <v-card color="black" theme="dark" rounded="0" class="d-flex flex-column lightbox-card">
        <v-toolbar color="black" density="comfortable" class="px-2 border-b" style="border-color: rgba(255, 255, 255, 0.12) !important">
          <div class="d-flex align-center ga-2 min-w-0 flex-grow-1 overflow-hidden">
            <v-chip
              size="small"
              :color="previewSide === 'winner' ? 'success' : 'warning'"
              variant="flat"
              :prepend-icon="previewSide === 'winner' ? 'mdi-check-decagram-outline' : 'mdi-alert-outline'"
              class="flex-shrink-0 font-weight-medium"
              :class="{ 'cursor-pointer': canTogglePreview }"
              data-testid="lightbox-side-badge"
              @click="canTogglePreview && togglePreviewSide()"
            >
              {{ previewSide === 'winner' ? 'Kept Winner' : 'Quarantined' }}
            </v-chip>
            <v-chip
              v-if="previewItem?.source_account"
              size="small"
              variant="tonal"
              color="grey-lighten-2"
              prepend-icon="mdi-account-outline"
              class="flex-shrink-0 d-none d-sm-inline-flex font-weight-medium"
              data-testid="lightbox-account-chip"
            >
              {{ previewItem.source_account }}
            </v-chip>
            <v-chip
              v-if="previewPairIndex >= 0 && dupesTotal > 0"
              size="x-small"
              variant="tonal"
              color="grey-lighten-1"
              class="flex-shrink-0 font-weight-medium"
              data-testid="lightbox-pair-counter"
            >
              {{ previewPairIndex + 1 }} / {{ dupesTotal.toLocaleString() }}
            </v-chip>
            <div class="min-w-0 text-truncate text-white">
              <span class="text-subtitle-2 font-weight-medium" data-testid="lightbox-filename">
                {{ previewItem?.filename }}
              </span>
              <span class="text-caption text-grey-lighten-1 ml-2 d-none d-sm-inline" data-testid="lightbox-meta">
                {{ previewItem?.width || '?' }} × {{ previewItem?.height || '?' }} ·
                {{ formatBytes(previewItem?.file_size) }}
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

          <div class="d-flex align-center ga-1 flex-shrink-0">
            <v-btn
              v-if="mdAndUp"
              size="small"
              :variant="infoDrawerOpen ? 'flat' : 'tonal'"
              :color="infoDrawerOpen ? 'primary' : 'white'"
              :prepend-icon="infoDrawerOpen ? 'mdi-information' : 'mdi-information-outline'"
              :aria-label="infoDrawerOpen ? 'Hide info and EXIF' : 'Show info and EXIF'"
              :aria-pressed="infoDrawerOpen"
              class="mr-1"
              data-testid="lightbox-info-btn"
              @click="toggleInfoDrawer"
            >
              Info
              <v-tooltip activator="parent" location="bottom">
                Info &amp; EXIF (I)
              </v-tooltip>
            </v-btn>
            <v-btn
              icon="mdi-chevron-up"
              color="white"
              size="small"
              variant="text"
              :disabled="!canGoPrevPair || purging"
              aria-label="Previous duplicate pair"
              data-testid="lightbox-prev-pair-btn"
              @click="navigatePreviewPair(-1)"
            >
              <v-icon icon="mdi-chevron-up" />
              <v-tooltip activator="parent" location="bottom">Previous pair (↑)</v-tooltip>
            </v-btn>
            <v-btn
              icon="mdi-chevron-down"
              color="white"
              size="small"
              variant="text"
              :disabled="!canGoNextPair || purging"
              aria-label="Next duplicate pair"
              data-testid="lightbox-next-pair-btn"
              @click="navigatePreviewPair(1)"
            >
              <v-icon icon="mdi-chevron-down" />
              <v-tooltip activator="parent" location="bottom">Next pair (↓)</v-tooltip>
            </v-btn>
            <v-btn
              icon
              color="white"
              variant="text"
              :class="{ 'lightbox-mobile-icon-btn': !mdAndUp }"
              aria-label="Close preview"
              data-testid="close-lightbox-btn"
              @click="previewOpen = false"
            >
              <v-icon icon="mdi-close" :size="mdAndUp ? 22 : 24" />
            </v-btn>
          </div>
        </v-toolbar>

        <!-- Lightbox Body: Stage + Bottom Bar Column + Optional Docked/Overlay Info Drawer -->
        <div class="d-flex flex-grow-1 overflow-hidden position-relative lightbox-body">
          <div class="d-flex flex-column flex-grow-1 min-w-0 overflow-hidden">
            <div
              class="position-relative d-flex align-center justify-center flex-grow-1 overflow-hidden pa-3 pa-sm-6 lightbox-stage"
              data-testid="lightbox-stage"
              @touchstart.passive="onLightboxTouchStart"
              @touchmove.passive="onLightboxTouchMove"
              @touchend="onLightboxTouchEnd"
              @touchcancel="resetLightboxTouch"
            >
              <!-- Side arrow buttons for desktop mouse switching -->
              <v-btn
                v-if="canTogglePreview"
                icon="mdi-chevron-left"
                color="white"
                variant="tonal"
                size="large"
                class="position-absolute d-none d-sm-flex lightbox-nav-btn lightbox-nav-left"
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
                class="position-absolute d-none d-sm-flex lightbox-nav-btn lightbox-nav-right"
                aria-label="Switch photo"
                data-testid="lightbox-next-btn"
                @click="togglePreviewSide"
              />
            </div>

            <!-- Bottom bar: instant decision actions + keyboard shortcut legend -->
            <div
              v-if="previewItem && previewPair"
              class="d-flex flex-column align-center ga-2 px-3 px-sm-4 pt-2 lightbox-bottom-bar border-t flex-shrink-0"
              style="border-color: rgba(255, 255, 255, 0.12) !important; background: rgba(12, 14, 18, 0.94)"
              data-testid="lightbox-bottom-bar"
            >
              <div class="d-flex d-sm-none flex-wrap align-center justify-center ga-2 text-caption text-grey-lighten-1">
                <v-chip
                  v-if="previewItem.source_account"
                  size="x-small"
                  variant="tonal"
                  color="grey-lighten-2"
                  prepend-icon="mdi-account-outline"
                  class="font-weight-medium"
                  data-testid="lightbox-mobile-account-chip"
                >
                  {{ previewItem.source_account }}
                </v-chip>
                <span>
                  {{ previewItem.width || '?' }} × {{ previewItem.height || '?' }} ·
                  {{ formatBytes(previewItem.file_size) }}
                </span>
              </div>

              <!-- Desktop (md+): inline instant decision buttons with keyboard shortcut hints -->
              <div
                v-if="mdAndUp"
                class="d-flex flex-wrap align-center justify-center ga-2"
                data-testid="lightbox-decision-bar"
              >
                <v-btn
                  size="small"
                  variant="flat"
                  color="error"
                  prepend-icon="mdi-delete-outline"
                  :loading="purging"
                  :disabled="purging"
                  data-testid="lightbox-purge-btn"
                  @click="executePurgeOne(previewPair, { advanceLightbox: true })"
                >
                  Purge Quarantined
                  <kbd class="lightbox-kbd">P</kbd>
                </v-btn>
                <v-btn
                  size="small"
                  variant="tonal"
                  color="primary"
                  prepend-icon="mdi-content-copy"
                  :disabled="purging"
                  data-testid="lightbox-keep-both-btn"
                  @click="executeKeepBoth(previewPair, { advanceLightbox: true })"
                >
                  Keep Both
                  <kbd class="lightbox-kbd">K</kbd>
                </v-btn>
                <v-btn
                  size="small"
                  variant="tonal"
                  color="secondary"
                  prepend-icon="mdi-swap-horizontal"
                  :disabled="purging || !previewPair.winner || !previewPair.winner?.exists"
                  data-testid="lightbox-swap-winner-btn"
                  @click="executeSwapWinner(previewPair, { advanceLightbox: true })"
                >
                  Swap Winner
                  <kbd class="lightbox-kbd">S</kbd>
                </v-btn>
                <v-btn
                  size="small"
                  variant="outlined"
                  color="error"
                  prepend-icon="mdi-delete-forever-outline"
                  :disabled="purging || !previewPair.winner"
                  data-testid="lightbox-purge-both-btn"
                  @click="executePurgeBoth(previewPair, { advanceLightbox: true })"
                >
                  Purge Both
                  <kbd class="lightbox-kbd">⇧P</kbd>
                </v-btn>
              </div>

              <!-- Compact / Mobile (< md): thumb-sized Info button + split decision action -->
              <div
                v-else
                class="d-flex align-center justify-center ga-2 w-100"
                data-testid="lightbox-decision-bar"
              >
                <v-btn
                  :variant="infoDrawerOpen ? 'flat' : 'tonal'"
                  :color="infoDrawerOpen ? 'primary' : 'white'"
                  rounded="lg"
                  class="lightbox-mobile-action-btn flex-shrink-0"
                  :prepend-icon="infoDrawerOpen ? 'mdi-information' : 'mdi-information-outline'"
                  :aria-label="infoDrawerOpen ? 'Hide info and EXIF' : 'Show info and EXIF'"
                  :aria-pressed="infoDrawerOpen"
                  data-testid="lightbox-info-btn"
                  @click="toggleInfoDrawer"
                >
                  Info
                </v-btn>
                <div class="split-action-group flex-grow-1" style="max-width: 260px">
                  <v-btn
                    size="default"
                    variant="flat"
                    color="error"
                    prepend-icon="mdi-delete-outline"
                    :loading="purging"
                    :disabled="purging"
                    class="split-action-primary lightbox-mobile-action-btn flex-grow-1"
                    data-testid="lightbox-purge-mobile-btn"
                    @click="executePurgeOne(previewPair, { advanceLightbox: true })"
                  >
                    Purge
                  </v-btn>
                  <v-menu location="top end">
                    <template #activator="{ props }">
                      <v-btn
                        v-bind="props"
                        size="default"
                        variant="flat"
                        color="error"
                        :disabled="purging"
                        class="split-action-menu lightbox-mobile-action-btn"
                        aria-label="More decision actions"
                        data-testid="lightbox-actions-menu"
                      >
                        <v-icon icon="mdi-chevron-up" size="20" />
                      </v-btn>
                    </template>
                    <v-list density="compact" nav rounded="lg" min-width="240">
                      <v-list-item
                        prepend-icon="mdi-content-copy"
                        title="Keep Both"
                        subtitle="Restore quarantined copy to /photos"
                        rounded="lg"
                        data-testid="lightbox-keep-both-option"
                        @click="executeKeepBoth(previewPair, { advanceLightbox: true })"
                      />
                      <v-list-item
                        prepend-icon="mdi-swap-horizontal"
                        title="Swap Winner"
                        subtitle="Keep this in /photos & purge old winner"
                        rounded="lg"
                        :disabled="!previewPair.winner || !previewPair.winner?.exists"
                        data-testid="lightbox-swap-winner-option"
                        @click="executeSwapWinner(previewPair, { advanceLightbox: true })"
                      />
                      <v-divider class="my-1" />
                      <v-list-item
                        prepend-icon="mdi-delete-forever-outline"
                        title="Purge Both"
                        subtitle="Delete quarantined copy & winner in /photos"
                        base-color="error"
                        rounded="lg"
                        :disabled="!previewPair.winner"
                        data-testid="lightbox-purge-both-option"
                        @click="executePurgeBoth(previewPair, { advanceLightbox: true })"
                      />
                    </v-list>
                  </v-menu>
                </div>
              </div>

              <div
                class="text-caption text-grey d-none d-md-inline text-center"
                data-testid="lightbox-shortcuts-hint"
              >
                ← / → / Space: Compare · ↑ / ↓: Prev / Next pair · I: Info · P: Purge · K: Keep Both · S: Swap Winner · Shift+P: Purge Both · Esc: Close
              </div>
            </div>
          </div>

          <!-- Mobile Overlay Scrim -->
          <div
            v-if="infoDrawerOpen && !mdAndUp"
            class="lightbox-info-scrim"
            data-testid="lightbox-info-scrim"
            @click="infoDrawerOpen = false"
          />

          <!-- Docked Desktop Side Panel / Mobile Overlay Drawer -->
          <LightboxInfoDrawer
            v-if="infoDrawerOpen && previewItem"
            :item="previewItem"
            :metadata="activeItemMetadata"
            :loading="metadataLoading"
            :error="metadataError"
            :overlay="!mdAndUp"
            :side-badge="previewSide === 'winner' ? 'Kept Winner' : 'Quarantined'"
            :side-badge-color="previewSide === 'winner' ? 'success' : 'warning'"
            @close="infoDrawerOpen = false"
            @retry="retryLoadActiveMetadata"
          />
        </div>
      </v-card>
    </v-dialog>

    <!-- Confirm Purge Single Dialog -->
    <AppDialog
      v-model="purgeOneDialogOpen"
      title="Purge quarantined duplicate?"
      :max-width="460"
      close-label="Cancel"
      close-aria-label="Close purge dialog"
      test-id="purge-one-dialog"
      close-icon-test-id="close-purge-one-icon-btn"
      body-class="text-body-2 text-medium-emphasis"
    >
      Permanently delete <strong>{{ pendingActionPair?.loser.original_filename }}</strong> from
      <code class="mono-code">/dupes_review/</code>? The winning higher-resolution copy in
      <code class="mono-code">/photos/</code> will not be touched.
      <template #actions>
        <v-btn variant="flat" color="error" :loading="purging" @click="confirmPurgeOne">
          Purge File
        </v-btn>
      </template>
    </AppDialog>

    <!-- Confirm Keep Both Dialog -->
    <AppDialog
      v-model="keepBothDialogOpen"
      title="Keep both photos?"
      :max-width="480"
      close-label="Cancel"
      close-aria-label="Close keep both dialog"
      test-id="keep-both-dialog"
      close-icon-test-id="close-keep-both-icon-btn"
      body-class="text-body-2 text-medium-emphasis"
    >
      Restore <strong>{{ pendingActionPair?.loser.original_filename }}</strong> from
      <code class="mono-code">/dupes_review/</code> into its chronological folder under
      <code class="mono-code">/photos/</code> and mark it active in
      <code class="mono-code">/data/sync.db</code>? Both photos will be kept in your library.
      <template #actions>
        <v-btn
          variant="flat"
          color="primary"
          :loading="purging"
          data-testid="confirm-keep-both-btn"
          @click="confirmKeepBoth"
        >
          Keep Both
        </v-btn>
      </template>
    </AppDialog>

    <!-- Confirm Swap Winner Dialog -->
    <AppDialog
      v-model="swapWinnerDialogOpen"
      title="Swap winner and purge old copy?"
      :max-width="480"
      close-label="Cancel"
      close-aria-label="Close swap winner dialog"
      test-id="swap-winner-dialog"
      close-icon-test-id="close-swap-winner-icon-btn"
      body-class="text-body-2 text-medium-emphasis"
    >
      Promote <strong>{{ pendingActionPair?.loser.original_filename }}</strong> into
      <code class="mono-code">/photos/</code> and permanently purge the replaced winner
      (<strong>{{ pendingActionPair?.winner?.filename }}</strong>)? Its hash remains in
      <code class="mono-code">/data/sync.db</code> so future yearly Takeout exports automatically
      skip it.
      <template #actions>
        <v-btn
          variant="flat"
          color="primary"
          :loading="purging"
          data-testid="confirm-swap-winner-btn"
          @click="confirmSwapWinner"
        >
          Swap &amp; Purge Old
        </v-btn>
      </template>
    </AppDialog>

    <!-- Confirm Purge Both Dialog -->
    <AppDialog
      v-model="purgeBothDialogOpen"
      title="Permanently delete both photos?"
      title-class="text-error"
      :max-width="480"
      close-label="Cancel"
      close-aria-label="Close purge both dialog"
      test-id="purge-both-dialog"
      close-icon-test-id="close-purge-both-icon-btn"
      body-class="text-body-2 text-medium-emphasis"
    >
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
      <template #actions>
        <v-btn
          variant="flat"
          color="error"
          :loading="purging"
          data-testid="confirm-purge-both-btn"
          @click="confirmPurgeBoth"
        >
          Purge Both
        </v-btn>
      </template>
    </AppDialog>

    <!-- Confirm Purge Loaded Dialog -->
    <AppDialog
      v-model="purgeLoadedDialogOpen"
      :title="`Purge ${dupes.length} loaded file(s)?`"
      :max-width="460"
      close-label="Cancel"
      close-aria-label="Close purge loaded dialog"
      test-id="purge-loaded-dialog"
      close-icon-test-id="close-purge-loaded-icon-btn"
      body-class="text-body-2 text-medium-emphasis"
    >
      Only the <strong>{{ dupes.length }}</strong> quarantined duplicates currently loaded on
      screen will be deleted from <code class="mono-code">/dupes_review/</code>. Winning files
      in <code class="mono-code">/photos/</code> will not be touched.
      <template #actions>
        <v-btn variant="flat" color="error" :loading="purging" @click="confirmPurgeLoaded">
          Purge Loaded
        </v-btn>
      </template>
    </AppDialog>

    <!-- Confirm Purge All / Filtered Dialog -->
    <AppDialog
      v-model="purgeAllDialogOpen"
      :title="
        hasActiveFilters
          ? `Purge ${purgeBulkTargetCount.toLocaleString()} filtered file(s)?`
          : `Purge all ${purgeBulkTargetCount.toLocaleString()} quarantined file(s)?`
      "
      :max-width="480"
      close-label="Cancel"
      close-aria-label="Close purge all dialog"
      test-id="purge-all-dialog"
      close-icon-test-id="close-purge-all-icon-btn"
      body-class="text-body-2 text-medium-emphasis"
    >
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
      <template #actions>
        <v-btn variant="flat" color="error" :loading="purging" @click="confirmPurgeAll">
          {{ hasActiveFilters ? 'Purge Filtered' : 'Purge All' }}
        </v-btn>
      </template>
    </AppDialog>
  </div>
</template>

<script setup lang="ts">
import { useWindowVirtualizer } from '@tanstack/vue-virtual'
import { computed, nextTick, onMounted, onUnmounted, ref, watch, type ComponentPublicInstance } from 'vue'
import AppDialog from '../components/AppDialog.vue'
import LightboxInfoDrawer from '../components/LightboxInfoDrawer.vue'
import { useDisplay } from 'vuetify'
import {
  api,
  formatBytes,
  formatDateTime,
  type DupeMatchReasonFilter,
  type DupePairItem,
  type DupeSortOption,
  type MediaMetadataResponse,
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
const infoDrawerOpen = ref(false)
const metadataCache = new Map<number, MediaMetadataResponse>()
const activeItemMetadata = ref<MediaMetadataResponse | null>(null)
const metadataLoading = ref(false)
const metadataError = ref<string | null>(null)
let metadataFetchSeq = 0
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
const previewPairIndex = computed(() => {
  const id = previewPair.value?.loser.id
  if (id === undefined) return -1
  return dupes.value.findIndex((p) => p.loser.id === id)
})
const canGoPrevPair = computed(() => previewPairIndex.value > 0)
const canGoNextPair = computed(
  () =>
    previewPairIndex.value >= 0 &&
    (previewPairIndex.value < dupes.value.length - 1 || dupesHasMore.value),
)
const anyConfirmDialogOpen = computed(
  () =>
    purgeOneDialogOpen.value ||
    purgeBothDialogOpen.value ||
    keepBothDialogOpen.value ||
    swapWinnerDialogOpen.value ||
    purgeLoadedDialogOpen.value ||
    purgeAllDialogOpen.value,
)
const purgeOneDialogOpen = ref(false)
const purgeBothDialogOpen = ref(false)
const keepBothDialogOpen = ref(false)
const swapWinnerDialogOpen = ref(false)
const pendingActionPair = ref<DupePairItem | null>(null)
const purgeLoadedDialogOpen = ref(false)
const purgeAllDialogOpen = ref(false)
const purging = ref(false)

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
        ? 'pHash Distance = 0 / 64'
        : `pHash Distance ≤ ${dupesMaxDistance.value} / 64`,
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

async function refreshDupes(): Promise<void> {
  await Promise.all([loadStatus(), loadDupes()])
}

function openPreview(pair: DupePairItem, side: 'loser' | 'winner'): void {
  previewPair.value = pair
  previewSide.value = side === 'winner' && pair.winner?.exists ? 'winner' : 'loser'
  previewOpen.value = true
}

async function loadActiveMetadata(recordId: number, force = false): Promise<void> {
  const seq = ++metadataFetchSeq
  metadataError.value = null
  if (!force && metadataCache.has(recordId)) {
    activeItemMetadata.value = metadataCache.get(recordId) ?? null
    metadataLoading.value = false
    return
  }
  activeItemMetadata.value = null
  metadataLoading.value = true
  try {
    const data = await api.getMediaMetadata(recordId)
    if (seq !== metadataFetchSeq) return
    metadataCache.set(recordId, data)
    activeItemMetadata.value = data
  } catch (err) {
    if (seq !== metadataFetchSeq) return
    metadataError.value = err instanceof Error ? err.message : 'Failed to load EXIF metadata'
  } finally {
    if (seq === metadataFetchSeq) {
      metadataLoading.value = false
    }
  }
}

function toggleInfoDrawer(): void {
  infoDrawerOpen.value = !infoDrawerOpen.value
  if (infoDrawerOpen.value && previewItem.value) {
    void loadActiveMetadata(previewItem.value.id)
  }
}

function retryLoadActiveMetadata(): void {
  if (previewItem.value) {
    void loadActiveMetadata(previewItem.value.id, true)
  }
}

watch([previewOpen, infoDrawerOpen, previewItem], ([open, drawerOpen, item]) => {
  if (!open) {
    infoDrawerOpen.value = false
    activeItemMetadata.value = null
    metadataError.value = null
    metadataLoading.value = false
    return
  }
  if (drawerOpen && item) {
    void loadActiveMetadata(item.id)
  }
})

function togglePreviewSide(): void {
  if (!canTogglePreview.value) return
  previewSide.value = previewSide.value === 'winner' ? 'loser' : 'winner'
}

async function navigatePreviewPair(delta: -1 | 1): Promise<void> {
  const idx = previewPairIndex.value
  if (idx < 0) return
  const targetIdx = idx + delta
  if (targetIdx < 0) return
  if (targetIdx >= dupes.value.length) {
    if (!dupesHasMore.value || dupesLoadingMore.value) return
    await loadMoreDupes()
  }
  const nextPair = dupes.value[targetIdx]
  if (!nextPair) return
  previewPair.value = nextPair
  previewSide.value = nextPair.winner?.exists ? 'winner' : 'loser'
  if (
    targetIdx >= dupes.value.length - 4 &&
    dupesHasMore.value &&
    !dupesLoadingMore.value
  ) {
    loadMoreDupes()
  }
}

async function advanceLightboxAfterRemoval(removedIndex: number): Promise<void> {
  if (!previewOpen.value) return
  if (dupes.value.length === 0 && dupesHasMore.value) {
    await loadMoreDupes()
  }
  if (dupes.value.length === 0) {
    previewOpen.value = false
    previewPair.value = null
    return
  }
  const nextIdx = Math.min(Math.max(0, removedIndex), dupes.value.length - 1)
  const nextPair = dupes.value[nextIdx]
  previewPair.value = nextPair
  previewSide.value = nextPair.winner?.exists ? 'winner' : 'loser'
  if (
    nextIdx >= dupes.value.length - 4 &&
    dupesHasMore.value &&
    !dupesLoadingMore.value
  ) {
    loadMoreDupes()
  }
}

function handleLightboxKeydown(e: KeyboardEvent): void {
  if (!previewOpen.value || anyConfirmDialogOpen.value) return
  if (e.metaKey || e.ctrlKey || e.altKey) return
  const target = e.target as HTMLElement | null
  if (
    target &&
    (target.tagName === 'INPUT' ||
      target.tagName === 'TEXTAREA' ||
      target.tagName === 'SELECT' ||
      target.isContentEditable)
  ) {
    return
  }

  if (e.key === 'i' || e.key === 'I') {
    e.preventDefault()
    toggleInfoDrawer()
    return
  }

  if (e.key === 'ArrowLeft' || e.key === 'ArrowRight' || e.key === ' ') {
    if (canTogglePreview.value) {
      e.preventDefault()
      togglePreviewSide()
    }
    return
  }
  if (e.key === 'ArrowUp') {
    e.preventDefault()
    navigatePreviewPair(-1)
    return
  }
  if (e.key === 'ArrowDown') {
    e.preventDefault()
    navigatePreviewPair(1)
    return
  }

  const pair = previewPair.value
  if (!pair || purging.value) return

  if ((e.key === 'p' && !e.shiftKey) || e.key === 'Delete' || e.key === 'Backspace') {
    e.preventDefault()
    executePurgeOne(pair, { advanceLightbox: true })
  } else if (e.key === 'P' && e.shiftKey) {
    if (pair.winner) {
      e.preventDefault()
      executePurgeBoth(pair, { advanceLightbox: true })
    }
  } else if (e.key === 'k' || e.key === 'K') {
    e.preventDefault()
    executeKeepBoth(pair, { advanceLightbox: true })
  } else if (e.key === 's' || e.key === 'S') {
    if (pair.winner && pair.winner.exists) {
      e.preventDefault()
      executeSwapWinner(pair, { advanceLightbox: true })
    }
  }
}

const LIGHTBOX_SWIPE_MIN_PX = 48
let lightboxTouchActive = false
let lightboxTouchStartX = 0
let lightboxTouchStartY = 0
let lightboxTouchLastX = 0
let lightboxTouchLastY = 0

function resetLightboxTouch(): void {
  lightboxTouchActive = false
}

function onLightboxTouchStart(e: TouchEvent): void {
  if (!canTogglePreview.value || e.touches.length !== 1) {
    lightboxTouchActive = false
    return
  }
  const touch = e.touches[0]
  lightboxTouchActive = true
  lightboxTouchStartX = touch.clientX
  lightboxTouchStartY = touch.clientY
  lightboxTouchLastX = touch.clientX
  lightboxTouchLastY = touch.clientY
}

function onLightboxTouchMove(e: TouchEvent): void {
  if (!lightboxTouchActive) return
  if (e.touches.length !== 1) {
    lightboxTouchActive = false
    return
  }
  const touch = e.touches[0]
  lightboxTouchLastX = touch.clientX
  lightboxTouchLastY = touch.clientY
}

function onLightboxTouchEnd(e: TouchEvent): void {
  if (!lightboxTouchActive) return
  lightboxTouchActive = false
  if (!canTogglePreview.value || e.touches.length > 0) return

  const endTouch = e.changedTouches[0]
  const endX = endTouch ? endTouch.clientX : lightboxTouchLastX
  const endY = endTouch ? endTouch.clientY : lightboxTouchLastY
  const deltaX = endX - lightboxTouchStartX
  const deltaY = endY - lightboxTouchStartY

  if (Math.abs(deltaX) >= LIGHTBOX_SWIPE_MIN_PX && Math.abs(deltaX) > Math.abs(deltaY) * 1.3) {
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

async function executePurgeOne(
  pair: DupePairItem,
  options?: { advanceLightbox?: boolean },
): Promise<void> {
  if (purging.value) return
  const removedIndex = dupes.value.findIndex((p) => p.loser.id === pair.loser.id)
  purging.value = true
  try {
    await api.purgeDupe(pair.loser.id)
    removeDupeLocally(pair.loser.id)
    notify(`Purged '${pair.loser.original_filename}'`, 'success')
    if (options?.advanceLightbox) {
      await advanceLightboxAfterRemoval(removedIndex)
    } else if (dupes.value.length === 0 && dupesHasMore.value) {
      await loadMoreDupes()
    }
    void loadStatus().catch(() => {})
  } catch (err) {
    notify(err instanceof Error ? err.message : 'Failed to purge file', 'error')
  } finally {
    purging.value = false
  }
}

async function executePurgeBoth(
  pair: DupePairItem,
  options?: { advanceLightbox?: boolean },
): Promise<void> {
  if (purging.value || !pair.winner) return
  const removedIndex = dupes.value.findIndex((p) => p.loser.id === pair.loser.id)
  purging.value = true
  try {
    await api.purgeBothDupes(pair.loser.id)
    removeDupeLocally(pair.loser.id)
    notify(
      `Purged both '${pair.loser.original_filename}' and '${pair.winner?.filename || 'winner'}'`,
      'success',
    )
    if (options?.advanceLightbox) {
      await advanceLightboxAfterRemoval(removedIndex)
    } else if (dupes.value.length === 0 && dupesHasMore.value) {
      await loadMoreDupes()
    }
    void loadStatus().catch(() => {})
  } catch (err) {
    notify(err instanceof Error ? err.message : 'Failed to purge both files', 'error')
  } finally {
    purging.value = false
  }
}

async function executeKeepBoth(
  pair: DupePairItem,
  options?: { advanceLightbox?: boolean },
): Promise<void> {
  if (purging.value) return
  const removedIndex = dupes.value.findIndex((p) => p.loser.id === pair.loser.id)
  purging.value = true
  try {
    await api.keepBothDupe(pair.loser.id)
    removeDupeLocally(pair.loser.id)
    notify(`Restored '${pair.loser.original_filename}' to /photos`, 'success')
    if (options?.advanceLightbox) {
      await advanceLightboxAfterRemoval(removedIndex)
    } else if (dupes.value.length === 0 && dupesHasMore.value) {
      await loadMoreDupes()
    }
    void loadStatus().catch(() => {})
  } catch (err) {
    notify(err instanceof Error ? err.message : 'Failed to restore file', 'error')
  } finally {
    purging.value = false
  }
}

async function executeSwapWinner(
  pair: DupePairItem,
  options?: { advanceLightbox?: boolean },
): Promise<void> {
  if (purging.value || !pair.winner || !pair.winner.exists) return
  const removedIndex = dupes.value.findIndex((p) => p.loser.id === pair.loser.id)
  purging.value = true
  try {
    await api.swapDupeWinner(pair.loser.id)
    removeDupeLocally(pair.loser.id)
    notify(
      `Promoted '${pair.loser.original_filename}' to /photos and purged old winner`,
      'success',
    )
    if (options?.advanceLightbox) {
      await advanceLightboxAfterRemoval(removedIndex)
    } else if (dupes.value.length === 0 && dupesHasMore.value) {
      await loadMoreDupes()
    }
    void loadStatus().catch(() => {})
  } catch (err) {
    notify(err instanceof Error ? err.message : 'Failed to swap winner', 'error')
  } finally {
    purging.value = false
  }
}

async function confirmPurgeOne(): Promise<void> {
  const pair = pendingActionPair.value
  if (!pair) return
  purgeOneDialogOpen.value = false
  await executePurgeOne(pair)
}

async function confirmPurgeBoth(): Promise<void> {
  const pair = pendingActionPair.value
  if (!pair) return
  purgeBothDialogOpen.value = false
  await executePurgeBoth(pair)
}

async function confirmKeepBoth(): Promise<void> {
  const pair = pendingActionPair.value
  if (!pair) return
  keepBothDialogOpen.value = false
  await executeKeepBoth(pair)
}

async function confirmSwapWinner(): Promise<void> {
  const pair = pendingActionPair.value
  if (!pair) return
  swapWinnerDialogOpen.value = false
  await executeSwapWinner(pair)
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
