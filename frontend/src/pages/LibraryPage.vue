<template>
  <div :class="['library-shell', { 'library-shell--with-scrubber': showScrubber }]">
    <!-- Page Header -->
    <div class="d-flex flex-wrap align-center justify-space-between ga-3 mb-4">
      <div>
        <h1 class="page-heading">Photo Library</h1>
        <div class="text-body-2 text-medium-emphasis" data-testid="library-total-subtitle">
          {{ totalCount.toLocaleString() }} synced {{ totalCount === 1 ? 'item' : 'items' }} in
          <code class="mono-code">/photos</code>
          <span v-if="hasActiveFilters"> · Filtered</span>
        </div>
      </div>

      <div class="d-flex flex-wrap align-center ga-2">
        <v-btn
          :variant="selectMode ? 'flat' : 'tonal'"
          :color="selectMode ? 'primary' : 'secondary'"
          size="small"
          :prepend-icon="selectMode ? 'mdi-check' : 'mdi-checkbox-multiple-marked-outline'"
          :disabled="items.length === 0 && !selectMode"
          data-testid="library-select-mode-btn"
          @click="toggleSelectMode"
        >
          {{ selectMode ? 'Done Selecting' : 'Select' }}
        </v-btn>
        <v-btn
          variant="text"
          size="small"
          prepend-icon="mdi-refresh"
          :loading="loading && items.length === 0"
          data-testid="library-refresh-btn"
          @click="reloadLibrary(windowStartOffset)"
        >
          Refresh
        </v-btn>
      </div>
    </div>

    <!-- Filter & Jump Bar -->
    <v-card class="md3-card pa-3 pa-sm-4 mb-4" data-testid="library-filters-card">
      <div class="d-flex flex-wrap align-center ga-2 ga-sm-3">
        <v-btn-toggle
          v-model="mediaTypeFilter"
          mandatory
          density="compact"
          rounded="pill"
          variant="outlined"
          color="primary"
          data-testid="library-type-toggle"
        >
          <v-btn value="all" size="small" data-testid="library-type-all">All</v-btn>
          <v-btn value="photo" size="small" data-testid="library-type-photo">Photos</v-btn>
          <v-btn value="video" size="small" data-testid="library-type-video">Videos</v-btn>
        </v-btn-toggle>

        <v-select
          v-model="accountFilter"
          :items="accountOptions"
          density="compact"
          variant="outlined"
          hide-details
          clearable
          placeholder="All accounts"
          style="min-width: 150px; max-width: 210px"
          data-testid="library-account-filter"
        />

        <v-select
          v-if="timelineBuckets.length > 0"
          :model-value="selectedJumpKey"
          :items="jumpMonthOptions"
          item-title="title"
          item-value="value"
          density="compact"
          variant="outlined"
          hide-details
          prepend-inner-icon="mdi-calendar-search"
          placeholder="Jump to month..."
          style="min-width: 175px; max-width: 230px"
          data-testid="library-jump-month"
          @update:model-value="onJumpSelect"
        />

        <v-btn-toggle
          v-model="sortOrder"
          mandatory
          density="compact"
          rounded="pill"
          variant="outlined"
          color="primary"
          data-testid="library-sort-toggle"
        >
          <v-btn value="newest" size="small" data-testid="library-sort-newest">Newest</v-btn>
          <v-btn value="oldest" size="small" data-testid="library-sort-oldest">Oldest</v-btn>
        </v-btn-toggle>

        <v-text-field
          v-model="searchInput"
          density="compact"
          variant="outlined"
          hide-details
          clearable
          prepend-inner-icon="mdi-magnify"
          placeholder="Search filename..."
          style="min-width: 180px; flex: 1 1 200px"
          data-testid="library-search-input"
        />
      </div>
    </v-card>

    <!-- Multi-Select Action Bar -->
    <v-card
      v-if="selectMode || selectedIds.size > 0"
      class="md3-card library-selection-bar pa-3 mb-4"
      color="surface"
      elevation="4"
      data-testid="library-selection-bar"
    >
      <div class="d-flex flex-wrap align-center justify-space-between ga-2">
        <div class="d-flex flex-wrap align-center ga-2">
          <v-chip color="primary" variant="tonal" size="small" class="font-weight-bold">
            {{ selectedIds.size }} selected
          </v-chip>
          <v-chip
            v-if="selectedPairedLiveCount > 0"
            color="secondary"
            variant="tonal"
            size="x-small"
            prepend-icon="mdi-motion-play-outline"
            data-testid="selection-live-video-note"
          >
            +{{ selectedPairedLiveCount }} paired Live
            {{ selectedPairedLiveCount === 1 ? 'video' : 'videos' }}
          </v-chip>
          <span v-if="selectedIds.size === 0" class="text-caption text-medium-emphasis">
            Tap items below to select (Shift+click for range)
          </span>
        </div>

        <div class="d-flex flex-wrap align-center ga-2">
          <v-btn
            variant="text"
            size="small"
            :disabled="items.length === 0"
            data-testid="library-select-loaded-btn"
            @click="selectAllLoaded"
          >
            Select Loaded ({{ items.length }})
          </v-btn>
          <v-btn
            variant="text"
            size="small"
            :disabled="selectedIds.size === 0"
            data-testid="library-clear-selection-btn"
            @click="clearSelection"
          >
            Clear
          </v-btn>
          <v-btn
            variant="flat"
            color="error"
            size="small"
            prepend-icon="mdi-delete-forever-outline"
            :disabled="selectedIds.size === 0"
            data-testid="library-purge-selected-btn"
            @click="openPurgeDialog(Array.from(selectedIds))"
          >
            Purge Selected ({{ selectedIds.size }})
          </v-btn>
        </div>
      </div>
    </v-card>

    <!-- Jumped Mid-Timeline Banner -->
    <v-alert
      v-if="windowStartOffset > 0"
      type="info"
      variant="tonal"
      density="compact"
      rounded="xl"
      class="mb-4"
      data-testid="library-jump-banner"
    >
      <div class="d-flex flex-wrap align-center justify-space-between ga-2">
        <span class="text-body-2">
          Viewing from <strong>{{ currentJumpLabel }}</strong> (item
          {{ (windowStartOffset + 1).toLocaleString() }} of {{ totalCount.toLocaleString() }})
        </span>
        <div class="d-flex flex-wrap ga-2">
          <v-btn
            variant="tonal"
            size="x-small"
            prepend-icon="mdi-arrow-up"
            :loading="loadingPrev"
            data-testid="library-load-prev-btn"
            @click="loadPreviousSlice"
          >
            Load Newer Above
          </v-btn>
          <v-btn
            variant="text"
            size="x-small"
            prepend-icon="mdi-arrow-collapse-up"
            data-testid="library-back-to-top-btn"
            @click="jumpToOffset(0)"
          >
            Back to Top
          </v-btn>
        </div>
      </div>
    </v-alert>

    <!-- Initial Loading Bar -->
    <v-progress-linear
      v-if="loading && items.length === 0"
      indeterminate
      color="primary"
      rounded
      class="mb-4"
    />

    <!-- Grouped Media Grid -->
    <div v-if="groupedSections.length > 0" data-testid="library-grid">
      <section
        v-for="section in groupedSections"
        :key="section.key"
        class="mb-6 library-month-section"
        :data-testid="`library-section-${section.key}`"
      >
        <div class="d-flex align-center justify-space-between ga-2 mb-3">
          <div class="d-flex align-center ga-2">
            <h2 class="text-subtitle-1 font-weight-bold mb-0">{{ section.label }}</h2>
            <v-chip size="x-small" variant="tonal" class="font-weight-medium">
              {{ section.items.length }}
            </v-chip>
          </div>
          <v-btn
            v-if="selectMode"
            variant="text"
            size="x-small"
            @click="toggleSectionSelection(section.items)"
          >
            {{ isSectionFullySelected(section.items) ? 'Deselect month' : 'Select month' }}
          </v-btn>
        </div>

        <div class="library-grid">
          <div
            v-for="item in section.items"
            :key="item.id"
            :class="[
              'library-tile',
              { 'library-tile--selected': selectedIds.has(item.id) },
            ]"
            :data-testid="`library-tile-${item.id}`"
            @click="onTileClick(item, $event)"
          >
            <div
              v-if="item.media_type === 'video'"
              class="library-tile-video-card"
              :data-testid="`video-card-${item.id}`"
            >
              <div class="library-tile-video-play">
                <v-icon icon="mdi-play" size="26" />
              </div>
              <div class="text-caption font-weight-medium text-truncate w-100 px-1">
                {{ item.original_filename }}
              </div>
              <div class="text-caption text-medium-emphasis" style="font-size: 0.68rem !important">
                {{ formatBytes(item.file_size) }}
              </div>
            </div>
            <img
              v-else-if="item.thumb_url && !failedThumbs.has(item.id)"
              :src="`${item.thumb_url}?size=320`"
              :alt="item.original_filename"
              loading="lazy"
              decoding="async"
              class="library-tile-img"
              @error="markThumbFailed(item.id)"
            />
            <div v-else class="library-tile-fallback">
              <v-icon
                icon="mdi-image-off-outline"
                size="30"
                class="text-medium-emphasis"
              />
              <div class="text-caption text-medium-emphasis text-truncate w-100">
                {{ item.original_filename }}
              </div>
            </div>

            <!-- Live Photo indicator -->
            <span
              v-if="item.live_video_id !== null"
              class="library-tile-badge library-tile-badge--live"
              :data-testid="`live-badge-${item.id}`"
            >
              <v-icon icon="mdi-motion-play-outline" size="12" />
              LIVE
            </span>

            <!-- Video badge -->
            <span
              v-if="item.media_type === 'video'"
              class="library-tile-badge library-tile-badge--video"
              :data-testid="`video-badge-${item.id}`"
            >
              <v-icon icon="mdi-play-circle-outline" size="13" />
              Video
            </span>

            <!-- Selection checkbox -->
            <button
              type="button"
              :aria-label="`Select ${item.original_filename}`"
              :class="[
                'library-tile-check',
                {
                  'library-tile-check--checked': selectedIds.has(item.id),
                  'library-tile-check--hover-only': !selectMode && !selectedIds.has(item.id),
                },
              ]"
              :data-testid="`library-select-${item.id}`"
              @click.stop="toggleSelectItem(item, $event)"
            >
              <v-icon v-if="selectedIds.has(item.id)" icon="mdi-check" size="15" />
            </button>
          </div>
        </div>
      </section>

      <!-- Infinite Scroll Sentinel & Load More Button -->
      <div ref="sentinelEl" class="d-flex justify-center py-4">
        <v-btn
          v-if="hasMore"
          variant="tonal"
          color="primary"
          size="small"
          :loading="loadingMore"
          data-testid="library-load-more-btn"
          @click="loadMore"
        >
          Load More ({{ (totalCount - (windowStartOffset + items.length)).toLocaleString() }} remaining)
        </v-btn>
        <span v-else class="text-caption text-medium-emphasis">
          Showing end of library
        </span>
      </div>
    </div>

    <!-- Empty State -->
    <v-card v-else-if="!loading" class="md3-card pa-8 text-center" data-testid="library-empty-state">
      <v-icon icon="mdi-image-multiple-outline" size="44" color="primary" class="mb-2" />
      <div class="text-subtitle-1 font-weight-bold mb-1">
        {{ hasActiveFilters ? 'No matching media found' : 'Your Photo Library is empty' }}
      </div>
      <div class="text-body-2 text-medium-emphasis mb-4">
        {{
          hasActiveFilters
            ? 'Try clearing the search query or switching your account/type filters.'
            : 'Run a sync from the Dashboard or Sync Runs page to import photos into /photos.'
        }}
      </div>
      <v-btn
        v-if="hasActiveFilters"
        variant="tonal"
        color="primary"
        size="small"
        @click="resetFilters"
      >
        Reset Filters
      </v-btn>
    </v-card>

    <!-- Right-Edge Timeline Scrubber -->
    <div
      v-if="showScrubber"
      class="timeline-scrubber"
      data-testid="timeline-scrubber"
    >
      <div
        ref="scrubberTrackEl"
        class="timeline-scrubber-track"
        role="slider"
        aria-label="Timeline scrubber"
        :aria-valuemin="0"
        :aria-valuemax="Math.max(0, totalCount - 1)"
        :aria-valuenow="activeScrubberOffset"
        @pointerdown="onScrubberPointerDown"
        @pointermove="onScrubberPointerMove"
        @pointerup="onScrubberPointerUp"
        @pointercancel="onScrubberPointerCancel"
        @pointerleave="onScrubberPointerLeave"
      >
        <span
          v-for="marker in visibleYearMarkers"
          :key="marker.year"
          class="timeline-scrubber-year"
          :style="{ top: `${marker.percent}%` }"
        >
          {{ marker.year }}
        </span>

        <div
          class="timeline-scrubber-thumb"
          :style="{ top: `${scrubberThumbPercent}%` }"
        />

        <div
          v-if="hoverBucket"
          class="timeline-scrubber-pill"
          :style="{ top: `${hoverPercent}%` }"
          data-testid="timeline-scrubber-pill"
        >
          {{ hoverBucket.label }} · {{ hoverBucket.count.toLocaleString() }}
        </div>
      </div>
    </div>

    <!-- Full-Screen Photo / Video Lightbox -->
    <v-dialog
      v-model="lightboxOpen"
      fullscreen
      transition="dialog-bottom-transition"
      data-testid="library-lightbox"
    >
      <v-card v-if="activeLightboxItem" color="#0b0d12" class="d-flex flex-column lightbox-card">
        <!-- Lightbox Top Bar -->
        <div
          class="d-flex align-center justify-space-between ga-2 px-3 px-sm-5 py-2 py-sm-3 border-b flex-shrink-0 overflow-hidden"
          style="border-color: rgba(255, 255, 255, 0.12) !important"
          data-testid="library-lightbox-topbar"
        >
          <div class="d-flex flex-column flex-sm-row align-start align-sm-center ga-0 ga-sm-2 min-w-0 flex-grow-1 overflow-hidden">
            <span
              class="text-subtitle-2 font-weight-bold text-white text-truncate min-w-0"
              style="max-width: 100%"
              data-testid="library-lightbox-filename"
            >
              {{ activeLightboxItem.original_filename }}
            </span>
            <span
              v-if="xs"
              class="text-caption text-medium-emphasis text-no-wrap"
              style="font-size: 0.7rem !important; line-height: 1.2 !important"
              data-testid="library-lightbox-counter"
            >
              {{ (windowStartOffset + lightboxIndex + 1).toLocaleString() }} /
              {{ totalCount.toLocaleString() }}
            </span>
            <v-chip
              v-else
              size="x-small"
              variant="tonal"
              color="primary"
              class="flex-shrink-0"
              data-testid="library-lightbox-counter"
            >
              {{ (windowStartOffset + lightboxIndex + 1).toLocaleString() }} /
              {{ totalCount.toLocaleString() }}
            </v-chip>
          </div>

          <div class="d-flex align-center flex-shrink-0 ga-1 ga-sm-2">
            <v-btn
              v-if="activeLightboxItem.live_video_url"
              :size="xs ? 'default' : 'small'"
              :variant="showingLiveVideo ? 'flat' : 'tonal'"
              color="primary"
              :icon="xs"
              :class="{ 'lightbox-mobile-icon-btn': xs }"
              :prepend-icon="xs ? undefined : (showingLiveVideo ? 'mdi-image-outline' : 'mdi-motion-play-outline')"
              :aria-label="showingLiveVideo ? 'Show Photo' : 'Play Live'"
              data-testid="lightbox-live-toggle-btn"
              @click="showingLiveVideo = !showingLiveVideo"
            >
              <v-icon
                v-if="xs"
                :icon="showingLiveVideo ? 'mdi-image-outline' : 'mdi-motion-play-outline'"
                size="22"
              />
              <template v-else>{{ showingLiveVideo ? 'Show Photo' : 'Play Live' }}</template>
            </v-btn>
            <template v-if="!xs">
              <v-btn
                size="small"
                :variant="infoDrawerOpen ? 'flat' : 'tonal'"
                :color="infoDrawerOpen ? 'primary' : 'white'"
                :prepend-icon="infoDrawerOpen ? 'mdi-information' : 'mdi-information-outline'"
                :aria-label="infoDrawerOpen ? 'Hide info and EXIF' : 'Show info and EXIF'"
                :aria-pressed="infoDrawerOpen"
                data-testid="lightbox-info-btn"
                @click="toggleInfoDrawer"
              >
                Info
                <v-tooltip activator="parent" location="bottom">
                  Info &amp; EXIF (I)
                </v-tooltip>
              </v-btn>
              <v-btn
                v-if="activeLightboxItem.file_url"
                size="small"
                variant="tonal"
                color="secondary"
                prepend-icon="mdi-download-outline"
                aria-label="Download original file"
                :href="`${activeLightboxItem.file_url}?download=true`"
                data-testid="lightbox-download-btn"
              >
                Download
              </v-btn>
              <v-btn
                size="small"
                variant="tonal"
                color="error"
                prepend-icon="mdi-delete-forever-outline"
                aria-label="Purge file"
                data-testid="lightbox-purge-btn"
                @click="openPurgeDialog([activeLightboxItem.id])"
              >
                Purge
              </v-btn>
            </template>
            <v-btn
              icon
              variant="text"
              color="white"
              :size="xs ? 'default' : 'small'"
              :class="{ 'lightbox-mobile-icon-btn': xs }"
              aria-label="Close lightbox"
              data-testid="library-lightbox-close-btn"
              @click="lightboxOpen = false"
            >
              <v-icon icon="mdi-close" :size="xs ? 24 : 20" />
            </v-btn>
          </div>
        </div>

        <!-- Lightbox Body: Stage Column + Optional Docked/Overlay Info Drawer -->
        <div class="d-flex flex-grow-1 overflow-hidden position-relative lightbox-body">
          <div class="d-flex flex-column flex-grow-1 min-w-0 overflow-hidden">
            <!-- Lightbox Main Stage -->
            <div
              class="flex-grow-1 position-relative d-flex align-center justify-center pa-3 pa-sm-6 overflow-hidden lightbox-stage"
              data-testid="library-lightbox-stage"
              @touchstart.passive="onLightboxTouchStart"
              @touchmove.passive="onLightboxTouchMove"
              @touchend="onLightboxTouchEnd"
              @touchcancel="onLightboxTouchCancel"
            >
              <v-btn
                v-if="!xs && (lightboxIndex > 0 || windowStartOffset > 0)"
                icon="mdi-chevron-left"
                variant="text"
                color="white"
                size="large"
                class="position-absolute lightbox-nav-btn lightbox-nav-left"
                aria-label="Previous photo"
                data-testid="library-lightbox-prev-btn"
                @click="stepLightbox(-1)"
              />

              <video
                v-if="activeLightboxItem.media_type === 'video' && activeLightboxItem.file_url"
                :key="`vid-${activeLightboxItem.id}`"
                :src="activeLightboxItem.file_url"
                controls
                autoplay
                playsinline
                class="lightbox-video"
                data-testid="lightbox-video-player"
              />
              <video
                v-else-if="showingLiveVideo && activeLightboxItem.live_video_url"
                :key="`live-${activeLightboxItem.id}`"
                :src="activeLightboxItem.live_video_url"
                controls
                autoplay
                loop
                playsinline
                class="lightbox-video"
                data-testid="lightbox-live-video-player"
              />
              <img
                v-else-if="activeLightboxItem.thumb_url"
                :key="`img-${activeLightboxItem.id}`"
                :src="`${activeLightboxItem.thumb_url}?size=1200`"
                :alt="activeLightboxItem.original_filename"
                class="lightbox-img"
                data-testid="lightbox-photo-img"
              />

              <v-btn
                v-if="!xs && (lightboxIndex < items.length - 1 || hasMore)"
                icon="mdi-chevron-right"
                variant="text"
                color="white"
                size="large"
                class="position-absolute lightbox-nav-btn lightbox-nav-right"
                aria-label="Next photo"
                data-testid="library-lightbox-next-btn"
                @click="stepLightbox(1)"
              />
            </div>

            <!-- Lightbox Metadata Footer & Mobile Bottom Action Bar -->
            <div
              :class="[
                'px-3 px-sm-4 py-2 py-sm-3 text-caption border-t flex-shrink-0',
                { 'lightbox-bottom-bar': xs },
              ]"
              style="border-color: rgba(255, 255, 255, 0.12) !important; color: rgba(255, 255, 255, 0.8)"
            >
              <div class="d-flex flex-wrap align-center justify-space-between ga-2">
                <div class="d-flex flex-wrap align-center ga-2">
                  <v-chip size="x-small" variant="tonal" color="primary">
                    {{ activeLightboxItem.source_account }}
                  </v-chip>
                  <span>{{ formatDateTime(activeLightboxItem.capture_date) }}</span>
                  <span v-if="activeLightboxItem.width && activeLightboxItem.height">
                    · {{ activeLightboxItem.width }} × {{ activeLightboxItem.height }}
                  </span>
                  <span>· {{ formatBytes(activeLightboxItem.file_size) }}</span>
                  <v-chip
                    v-if="activeLightboxItem.has_gps"
                    :href="`/api/media/maps/${activeLightboxItem.id}`"
                    target="_blank"
                    rel="noopener noreferrer"
                    link
                    size="x-small"
                    variant="tonal"
                    color="success"
                    prepend-icon="mdi-map-marker-outline"
                    append-icon="mdi-open-in-new"
                    data-testid="library-lightbox-gps-chip"
                    @click.stop
                  >
                    GPS
                    <v-tooltip activator="parent" location="top">
                      Open location in Google Maps
                    </v-tooltip>
                  </v-chip>
                  <v-chip
                    v-if="activeLightboxItem.live_video_filename"
                    size="x-small"
                    variant="tonal"
                    color="info"
                    prepend-icon="mdi-motion-play-outline"
                  >
                    Live Photo ({{ activeLightboxItem.live_video_filename }})
                  </v-chip>
                </div>
                <code
                  v-if="!xs"
                  class="mono-code text-truncate"
                  style="max-width: 100%; opacity: 0.72"
                >
                  {{ activeLightboxItem.dest_path }}
                </code>
              </div>

              <!-- Thumb-Friendly Mobile Action Bar (44px+ touch targets) -->
              <div
                v-if="xs"
                class="lightbox-mobile-action-grid mt-3"
                data-testid="library-lightbox-mobile-actions"
              >
                <v-btn
                  :variant="infoDrawerOpen ? 'flat' : 'tonal'"
                  :color="infoDrawerOpen ? 'primary' : 'white'"
                  rounded="lg"
                  class="lightbox-mobile-action-btn"
                  :prepend-icon="infoDrawerOpen ? 'mdi-information' : 'mdi-information-outline'"
                  :aria-label="infoDrawerOpen ? 'Hide info and EXIF' : 'Show info and EXIF'"
                  :aria-pressed="infoDrawerOpen"
                  data-testid="lightbox-info-btn"
                  @click="toggleInfoDrawer"
                >
                  Info
                </v-btn>
                <v-btn
                  v-if="activeLightboxItem.file_url"
                  variant="tonal"
                  color="secondary"
                  rounded="lg"
                  class="lightbox-mobile-action-btn"
                  prepend-icon="mdi-download-outline"
                  aria-label="Download original file"
                  :href="`${activeLightboxItem.file_url}?download=true`"
                  data-testid="lightbox-download-btn"
                >
                  Download
                </v-btn>
                <v-btn
                  variant="tonal"
                  color="error"
                  rounded="lg"
                  class="lightbox-mobile-action-btn"
                  prepend-icon="mdi-delete-forever-outline"
                  aria-label="Purge file"
                  data-testid="lightbox-purge-btn"
                  @click="openPurgeDialog([activeLightboxItem.id])"
                >
                  Purge
                </v-btn>
              </div>
            </div>
          </div>

          <!-- Mobile Overlay Scrim -->
          <div
            v-if="infoDrawerOpen && smAndDown"
            class="lightbox-info-scrim"
            data-testid="lightbox-info-scrim"
            @click="infoDrawerOpen = false"
          />

          <!-- Docked Desktop Side Panel / Mobile Overlay Drawer -->
          <LightboxInfoDrawer
            v-if="infoDrawerOpen"
            :item="activeLightboxItem"
            :metadata="activeItemMetadata"
            :loading="metadataLoading"
            :error="metadataError"
            :overlay="smAndDown"
            @close="infoDrawerOpen = false"
            @retry="loadActiveItemMetadata(true)"
          />
        </div>
      </v-card>
    </v-dialog>

    <!-- Permanent Purge Confirmation Dialog -->
    <AppDialog
      v-model="purgeDialogOpen"
      title="Permanently Purge from Library?"
      :max-width="480"
      close-label="Cancel"
      close-aria-label="Cancel purge"
      test-id="library-purge-dialog"
      close-icon-test-id="library-purge-close-icon"
      close-button-test-id="library-purge-cancel-btn"
    >
      <p class="text-body-2 mb-3">
        This will permanently delete
        <strong>{{ pendingPurgeIds.length }}</strong>
        {{ pendingPurgeIds.length === 1 ? 'file' : 'files' }} from
        <code class="mono-code">/photos</code>.
      </p>
      <v-alert
        v-if="pendingPurgePairedLiveCount > 0"
        type="info"
        variant="tonal"
        density="compact"
        rounded="lg"
        class="mb-3"
        data-testid="purge-dialog-live-warning"
      >
        Also purges <strong>{{ pendingPurgePairedLiveCount }}</strong> paired Live Photo companion
        {{ pendingPurgePairedLiveCount === 1 ? 'video' : 'videos' }}.
      </v-alert>
      <p class="text-caption text-medium-emphasis mb-0">
        Their SHA-256 hashes remain recorded as <code class="mono-code">purged</code> in
        <code class="mono-code">sync.db</code>, so future Takeout syncs and database restores will
        automatically skip them and they will not come back.
      </p>

      <template #actions>
        <v-btn
          variant="flat"
          color="error"
          prepend-icon="mdi-delete-forever-outline"
          :loading="purging"
          data-testid="confirm-library-purge-btn"
          @click="confirmPurge"
        >
          Purge Permanently
        </v-btn>
      </template>
    </AppDialog>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { useDisplay } from 'vuetify'
import AppDialog from '../components/AppDialog.vue'
import LightboxInfoDrawer from '../components/LightboxInfoDrawer.vue'
import {
  api,
  formatBytes,
  formatDateTime,
  type LibraryMediaItem,
  type LibraryMediaTypeFilter,
  type LibrarySortOption,
  type LibraryTimelineBucket,
  type LibraryTimelineYear,
  type MediaMetadataResponse,
} from '../api/client'
import { useAppState } from '../composables/useAppState'
import { useNotifications } from '../composables/useNotifications'

const PAGE_SIZE = 80

const { xs, smAndDown } = useDisplay()
const { accounts, loadStatus } = useAppState()
const { notify } = useNotifications()

const items = ref<LibraryMediaItem[]>([])
const totalCount = ref(0)
const windowStartOffset = ref(0)
const hasMore = ref(false)
const loading = ref(false)
const loadingMore = ref(false)
const loadingPrev = ref(false)

const timelineBuckets = ref<LibraryTimelineBucket[]>([])
const timelineYears = ref<LibraryTimelineYear[]>([])

const accountFilter = ref<string | null>(null)
const mediaTypeFilter = ref<LibraryMediaTypeFilter>('all')
const sortOrder = ref<LibrarySortOption>('newest')
const searchInput = ref('')
const searchQuery = ref('')

const selectMode = ref(false)
const selectedIds = ref<Set<number>>(new Set())
const lastSelectedIndex = ref<number | null>(null)
const failedThumbs = ref<Set<number>>(new Set())

// Lightbox state
const lightboxOpen = ref(false)
const lightboxIndex = ref(0)
const showingLiveVideo = ref(false)
const infoDrawerOpen = ref(false)
const metadataCache = new Map<number, MediaMetadataResponse>()
const activeItemMetadata = ref<MediaMetadataResponse | null>(null)
const metadataLoading = ref(false)
const metadataError = ref<string | null>(null)
let metadataRequestSeq = 0

// Purge dialog state
const purgeDialogOpen = ref(false)
const pendingPurgeIds = ref<number[]>([])
const purging = ref(false)

// Scrubber state
const scrubberTrackEl = ref<HTMLElement | null>(null)
const isScrubbing = ref(false)
const hoverPercent = ref(0)
const hoverBucket = ref<LibraryTimelineBucket | null>(null)

// Infinite scroll sentinel
const sentinelEl = ref<HTMLElement | null>(null)
let observer: IntersectionObserver | null = null
let searchDebounceTimer: number | null = null

const accountOptions = computed(() => accounts.value.map((a) => a.name))

const hasActiveFilters = computed(() =>
  Boolean(accountFilter.value || mediaTypeFilter.value !== 'all' || searchQuery.value),
)

const jumpMonthOptions = computed(() =>
  timelineBuckets.value.map((b) => ({
    title: `${b.label} (${b.count.toLocaleString()})`,
    value: b.key,
  })),
)

const selectedJumpKey = computed(() => {
  if (!items.value.length) return null
  return items.value[0].month_key
})

const currentJumpLabel = computed(() => {
  if (!items.value.length) return ''
  return formatMonthKey(items.value[0].month_key)
})

const showScrubber = computed(() => timelineBuckets.value.length > 1 && totalCount.value > 0)

function formatMonthKey(key: string): string {
  if (!key || key === 'unknown') return 'Unknown Date'
  const match = timelineBuckets.value.find((b) => b.key === key)
  if (match) return match.label
  const [yStr, mStr] = key.split('-')
  const year = Number(yStr)
  const month = Number(mStr)
  if (!year || !month) return key
  const d = new Date(Date.UTC(year, month - 1, 15))
  return d.toLocaleString(undefined, { month: 'long', year: 'numeric', timeZone: 'UTC' })
}

interface MonthSection {
  key: string
  label: string
  items: LibraryMediaItem[]
}

const groupedSections = computed<MonthSection[]>(() => {
  const sections: MonthSection[] = []
  let current: MonthSection | null = null
  for (const item of items.value) {
    const key = item.month_key || 'unknown'
    if (!current || current.key !== key) {
      current = {
        key,
        label: formatMonthKey(key),
        items: [],
      }
      sections.push(current)
    }
    current.items.push(item)
  }
  return sections
})

function countPairedLiveVideosForIds(ids: Iterable<number>): number {
  const idSet = new Set(ids)
  const pairedLiveIds = new Set<number>()
  for (const item of items.value) {
    if (
      idSet.has(item.id) &&
      item.live_video_id !== null &&
      !idSet.has(item.live_video_id)
    ) {
      pairedLiveIds.add(item.live_video_id)
    }
  }
  return pairedLiveIds.size
}

const selectedPairedLiveCount = computed(() => countPairedLiveVideosForIds(selectedIds.value))
const pendingPurgePairedLiveCount = computed(() =>
  countPairedLiveVideosForIds(pendingPurgeIds.value),
)

const activeLightboxItem = computed<LibraryMediaItem | null>(() => {
  if (!lightboxOpen.value) return null
  return items.value[lightboxIndex.value] ?? null
})

watch(activeLightboxItem, (item) => {
  showingLiveVideo.value = false
  if (!item) {
    activeItemMetadata.value = null
    metadataLoading.value = false
    metadataError.value = null
    return
  }
  if (infoDrawerOpen.value) {
    void loadActiveItemMetadata(false)
  } else {
    activeItemMetadata.value = metadataCache.get(item.id) ?? null
    metadataError.value = null
  }
})

watch(infoDrawerOpen, (open) => {
  if (open && activeLightboxItem.value) {
    void loadActiveItemMetadata(false)
  }
})

function toggleInfoDrawer(): void {
  infoDrawerOpen.value = !infoDrawerOpen.value
}

async function loadActiveItemMetadata(forceRefresh = false): Promise<void> {
  const item = activeLightboxItem.value
  if (!item) return
  const targetId = item.id
  if (!forceRefresh && metadataCache.has(targetId)) {
    activeItemMetadata.value = metadataCache.get(targetId) ?? null
    metadataLoading.value = false
    metadataError.value = null
    return
  }

  const seq = ++metadataRequestSeq
  activeItemMetadata.value = metadataCache.get(targetId) ?? null
  metadataLoading.value = true
  metadataError.value = null
  try {
    const res = await api.getMediaMetadata(targetId)
    if (metadataCache.size >= 150) {
      const oldestKey = metadataCache.keys().next().value
      if (oldestKey !== undefined) metadataCache.delete(oldestKey)
    }
    metadataCache.set(targetId, res)
    if (seq === metadataRequestSeq && activeLightboxItem.value?.id === targetId) {
      activeItemMetadata.value = res
    }
  } catch (err) {
    if (seq === metadataRequestSeq && activeLightboxItem.value?.id === targetId) {
      metadataError.value = err instanceof Error ? err.message : 'Failed to load EXIF metadata'
    }
  } finally {
    if (seq === metadataRequestSeq) {
      metadataLoading.value = false
    }
  }
}

// Timeline scrubber markers & thumb calculation
const activeScrubberOffset = computed(() => {
  if (isScrubbing.value && hoverBucket.value) {
    return hoverBucket.value.offset
  }
  return windowStartOffset.value
})

const scrubberThumbPercent = computed(() => {
  if (isScrubbing.value) {
    return hoverPercent.value
  }
  if (totalCount.value <= 1) return 4
  const ratio = windowStartOffset.value / Math.max(1, totalCount.value - 1)
  return Math.max(4, Math.min(96, ratio * 92 + 4))
})

const visibleYearMarkers = computed(() => {
  if (totalCount.value <= 0 || timelineYears.value.length === 0) return []
  const markers: Array<{ year: number; percent: number }> = []
  let lastPercent = -100
  for (const yr of timelineYears.value) {
    const pct = Math.max(4, Math.min(96, (yr.offset / Math.max(1, totalCount.value)) * 92 + 4))
    if (pct - lastPercent >= 7) {
      markers.push({ year: yr.year, percent: pct })
      lastPercent = pct
    }
  }
  return markers
})

function bucketForPercent(percent: number): LibraryTimelineBucket | null {
  if (!timelineBuckets.value.length || totalCount.value <= 0) return null
  const clamped = Math.max(0, Math.min(100, percent))
  const targetOffset = Math.floor((clamped / 100) * Math.max(0, totalCount.value - 1))
  let chosen = timelineBuckets.value[0]
  for (const bucket of timelineBuckets.value) {
    if (bucket.offset <= targetOffset) {
      chosen = bucket
    } else {
      break
    }
  }
  return chosen
}

function updateScrubberFromEvent(ev: PointerEvent): LibraryTimelineBucket | null {
  const el = scrubberTrackEl.value
  if (!el) return null
  const rect = el.getBoundingClientRect()
  const rawPct = ((ev.clientY - rect.top) / Math.max(1, rect.height)) * 100
  const clamped = Math.max(3, Math.min(97, rawPct))
  hoverPercent.value = clamped
  const bucket = bucketForPercent(((clamped - 3) / 94) * 100)
  hoverBucket.value = bucket
  return bucket
}

function onScrubberPointerDown(ev: PointerEvent): void {
  const el = scrubberTrackEl.value
  if (!el) return
  el.setPointerCapture(ev.pointerId)
  isScrubbing.value = true
  updateScrubberFromEvent(ev)
}

function onScrubberPointerMove(ev: PointerEvent): void {
  updateScrubberFromEvent(ev)
}

function onScrubberPointerUp(ev: PointerEvent): void {
  const bucket = updateScrubberFromEvent(ev)
  isScrubbing.value = false
  hoverBucket.value = null
  if (bucket) {
    jumpToOffset(bucket.offset)
  }
}

function onScrubberPointerCancel(): void {
  isScrubbing.value = false
  hoverBucket.value = null
}

function onScrubberPointerLeave(): void {
  if (!isScrubbing.value) {
    hoverBucket.value = null
  }
}

function currentFilterParams() {
  return {
    account: accountFilter.value,
    media_type: mediaTypeFilter.value,
    search: searchQuery.value || null,
    sort: sortOrder.value,
  }
}

async function fetchTimeline(): Promise<void> {
  try {
    const res = await api.getLibraryTimeline(currentFilterParams())
    timelineBuckets.value = res.buckets
    timelineYears.value = res.years
    totalCount.value = res.total
  } catch (err) {
    notify(err instanceof Error ? err.message : 'Failed to load library timeline', 'error')
  }
}

async function reloadLibrary(startOffset = 0): Promise<void> {
  loading.value = true
  try {
    const [timelineRes, mediaRes] = await Promise.all([
      api.getLibraryTimeline(currentFilterParams()),
      api.getLibraryMedia({
        ...currentFilterParams(),
        offset: startOffset,
        limit: PAGE_SIZE,
      }),
    ])
    timelineBuckets.value = timelineRes.buckets
    timelineYears.value = timelineRes.years
    totalCount.value = mediaRes.total
    windowStartOffset.value = mediaRes.offset
    items.value = mediaRes.items
    hasMore.value = mediaRes.has_more
    failedThumbs.value = new Set()
  } catch (err) {
    notify(err instanceof Error ? err.message : 'Failed to load photo library', 'error')
  } finally {
    loading.value = false
  }
}

async function jumpToOffset(offset: number): Promise<void> {
  const cleanOffset = Math.max(0, Math.min(offset, Math.max(0, totalCount.value - 1)))
  loading.value = true
  try {
    const res = await api.getLibraryMedia({
      ...currentFilterParams(),
      offset: cleanOffset,
      limit: PAGE_SIZE,
    })
    totalCount.value = res.total
    windowStartOffset.value = res.offset
    items.value = res.items
    hasMore.value = res.has_more
    window.scrollTo({ top: 0, behavior: 'smooth' })
  } catch (err) {
    notify(err instanceof Error ? err.message : 'Failed to jump in timeline', 'error')
  } finally {
    loading.value = false
  }
}

function onJumpSelect(monthKey: string | null): void {
  if (!monthKey) return
  const bucket = timelineBuckets.value.find((b) => b.key === monthKey)
  if (bucket) {
    jumpToOffset(bucket.offset)
  }
}

async function loadMore(): Promise<void> {
  if (loadingMore.value || !hasMore.value) return
  loadingMore.value = true
  try {
    const nextOffset = windowStartOffset.value + items.value.length
    const res = await api.getLibraryMedia({
      ...currentFilterParams(),
      offset: nextOffset,
      limit: PAGE_SIZE,
    })
    const existingIds = new Set(items.value.map((i) => i.id))
    const appended = res.items.filter((i) => !existingIds.has(i.id))
    items.value = [...items.value, ...appended]
    totalCount.value = res.total
    hasMore.value = res.has_more
  } catch (err) {
    notify(err instanceof Error ? err.message : 'Failed to load more items', 'error')
  } finally {
    loadingMore.value = false
  }
}

async function loadPreviousSlice(): Promise<number> {
  if (loadingPrev.value || windowStartOffset.value <= 0) return 0
  loadingPrev.value = true
  try {
    const newStart = Math.max(0, windowStartOffset.value - PAGE_SIZE)
    const sliceLimit = windowStartOffset.value - newStart
    const res = await api.getLibraryMedia({
      ...currentFilterParams(),
      offset: newStart,
      limit: sliceLimit,
    })
    const existingIds = new Set(items.value.map((i) => i.id))
    const prepended = res.items.filter((i) => !existingIds.has(i.id))
    items.value = [...prepended, ...items.value]
    windowStartOffset.value = newStart
    totalCount.value = res.total
    return prepended.length
  } catch (err) {
    notify(err instanceof Error ? err.message : 'Failed to load newer items', 'error')
    return 0
  } finally {
    loadingPrev.value = false
  }
}

function markThumbFailed(id: number): void {
  const next = new Set(failedThumbs.value)
  next.add(id)
  failedThumbs.value = next
}

function toggleSelectMode(): void {
  selectMode.value = !selectMode.value
  if (!selectMode.value) {
    selectedIds.value = new Set()
    lastSelectedIndex.value = null
  }
}

function toggleSelectItem(item: LibraryMediaItem, ev?: MouseEvent): void {
  if (!selectMode.value) {
    selectMode.value = true
  }
  const idx = items.value.findIndex((x) => x.id === item.id)
  const next = new Set(selectedIds.value)

  if (ev?.shiftKey && lastSelectedIndex.value !== null && idx >= 0) {
    const start = Math.min(lastSelectedIndex.value, idx)
    const end = Math.max(lastSelectedIndex.value, idx)
    for (let i = start; i <= end; i += 1) {
      next.add(items.value[i].id)
    }
  } else if (next.has(item.id)) {
    next.delete(item.id)
  } else {
    next.add(item.id)
  }

  selectedIds.value = next
  lastSelectedIndex.value = idx >= 0 ? idx : null
}

function selectAllLoaded(): void {
  const next = new Set(selectedIds.value)
  for (const item of items.value) {
    next.add(item.id)
  }
  selectedIds.value = next
}

function clearSelection(): void {
  selectedIds.value = new Set()
  lastSelectedIndex.value = null
}

function isSectionFullySelected(sectionItems: LibraryMediaItem[]): boolean {
  return sectionItems.length > 0 && sectionItems.every((i) => selectedIds.value.has(i.id))
}

function toggleSectionSelection(sectionItems: LibraryMediaItem[]): void {
  const next = new Set(selectedIds.value)
  if (isSectionFullySelected(sectionItems)) {
    for (const item of sectionItems) next.delete(item.id)
  } else {
    for (const item of sectionItems) next.add(item.id)
  }
  selectedIds.value = next
}

function onTileClick(item: LibraryMediaItem, ev: MouseEvent): void {
  if (selectMode.value) {
    toggleSelectItem(item, ev)
    return
  }
  const idx = items.value.findIndex((x) => x.id === item.id)
  if (idx >= 0) {
    lightboxIndex.value = idx
    showingLiveVideo.value = false
    lightboxOpen.value = true
  }
}

async function stepLightbox(delta: number): Promise<void> {
  const target = lightboxIndex.value + delta
  if (target < 0) {
    if (windowStartOffset.value > 0) {
      const added = await loadPreviousSlice()
      if (added > 0) {
        lightboxIndex.value = Math.max(0, added + target)
      }
    }
    return
  }
  if (target >= items.value.length) {
    if (hasMore.value) {
      await loadMore()
      if (target < items.value.length) {
        lightboxIndex.value = target
      }
    }
    return
  }
  lightboxIndex.value = target
}

// Lightbox touch swipe support (mobile)
let touchStartX = 0
let touchStartY = 0
let touchLastX = 0
let touchLastY = 0
let touchActive = false

function onLightboxTouchStart(ev: TouchEvent): void {
  if (ev.touches.length !== 1) {
    touchActive = false
    return
  }
  const t = ev.touches[0]
  touchStartX = t.clientX
  touchStartY = t.clientY
  touchLastX = t.clientX
  touchLastY = t.clientY
  touchActive = true
}

function onLightboxTouchMove(ev: TouchEvent): void {
  if (!touchActive || ev.touches.length !== 1) return
  touchLastX = ev.touches[0].clientX
  touchLastY = ev.touches[0].clientY
}

function onLightboxTouchEnd(): void {
  if (!touchActive) return
  touchActive = false
  const dx = touchLastX - touchStartX
  const dy = touchLastY - touchStartY
  if (Math.abs(dx) >= 48 && Math.abs(dx) > Math.abs(dy) * 1.4) {
    stepLightbox(dx < 0 ? 1 : -1)
  }
}

function onLightboxTouchCancel(): void {
  touchActive = false
}

function onKeyDown(ev: KeyboardEvent): void {
  if (!lightboxOpen.value || purgeDialogOpen.value) return
  const target = ev.target as HTMLElement | null
  if (
    target &&
    (target.tagName === 'INPUT' || target.tagName === 'TEXTAREA' || target.isContentEditable)
  ) {
    return
  }
  if (ev.key === 'ArrowLeft') {
    ev.preventDefault()
    stepLightbox(-1)
  } else if (ev.key === 'ArrowRight') {
    ev.preventDefault()
    stepLightbox(1)
  } else if ((ev.key === 'i' || ev.key === 'I') && !ev.ctrlKey && !ev.metaKey && !ev.altKey) {
    ev.preventDefault()
    toggleInfoDrawer()
  } else if (ev.key === 'Escape') {
    if (infoDrawerOpen.value && smAndDown.value) {
      infoDrawerOpen.value = false
    } else {
      lightboxOpen.value = false
    }
  }
}

function openPurgeDialog(ids: number[]): void {
  if (!ids.length) return
  pendingPurgeIds.value = [...ids]
  purgeDialogOpen.value = true
}

async function confirmPurge(): Promise<void> {
  if (!pendingPurgeIds.value.length) return
  purging.value = true
  try {
    const res = await api.purgeLibraryMedia(pendingPurgeIds.value, true)
    const purgedSet = new Set(res.purged_ids)
    for (const id of res.purged_ids) {
      metadataCache.delete(id)
    }
    items.value = items.value.filter((item) => !purgedSet.has(item.id))

    const nextSelected = new Set(selectedIds.value)
    for (const id of res.purged_ids) {
      nextSelected.delete(id)
    }
    selectedIds.value = nextSelected
    if (nextSelected.size === 0 && selectMode.value) {
      selectMode.value = false
    }

    if (lightboxOpen.value) {
      if (items.value.length === 0) {
        lightboxOpen.value = false
      } else if (lightboxIndex.value >= items.value.length) {
        lightboxIndex.value = items.value.length - 1
      }
    }

    purgeDialogOpen.value = false
    pendingPurgeIds.value = []

    const liveNote =
      res.purged_live_videos_count > 0
        ? ` (including ${res.purged_live_videos_count} paired Live Photo ${res.purged_live_videos_count === 1 ? 'video' : 'videos'})`
        : ''
    notify(
      `Permanently purged ${res.purged_count} ${res.purged_count === 1 ? 'file' : 'files'}${liveNote}`,
      'success',
    )

    await Promise.all([fetchTimeline(), loadStatus()])
  } catch (err) {
    notify(err instanceof Error ? err.message : 'Failed to purge selected media', 'error')
  } finally {
    purging.value = false
  }
}

function resetFilters(): void {
  accountFilter.value = null
  mediaTypeFilter.value = 'all'
  searchInput.value = ''
  searchQuery.value = ''
  sortOrder.value = 'newest'
}

watch(searchInput, (val) => {
  if (searchDebounceTimer !== null) {
    window.clearTimeout(searchDebounceTimer)
  }
  searchDebounceTimer = window.setTimeout(() => {
    searchQuery.value = (val || '').trim()
  }, 250)
})

watch([accountFilter, mediaTypeFilter, sortOrder, searchQuery], () => {
  clearSelection()
  reloadLibrary(0)
})

watch(sentinelEl, (el) => {
  if (observer) {
    observer.disconnect()
    observer = null
  }
  if (!el) return
  observer = new IntersectionObserver(
    (entries) => {
      if (entries.some((e) => e.isIntersecting) && hasMore.value && !loadingMore.value) {
        loadMore()
      }
    },
    { rootMargin: '400px' },
  )
  observer.observe(el)
})

onMounted(() => {
  window.addEventListener('keydown', onKeyDown)
  reloadLibrary(0)
})

onUnmounted(() => {
  window.removeEventListener('keydown', onKeyDown)
  if (observer) {
    observer.disconnect()
    observer = null
  }
  if (searchDebounceTimer !== null) {
    window.clearTimeout(searchDebounceTimer)
  }
})
</script>
