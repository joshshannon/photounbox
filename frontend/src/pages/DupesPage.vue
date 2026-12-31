<template>
  <div>
    <div ref="headerBlockRef">
      <div class="d-flex flex-wrap align-center justify-space-between ga-3 mb-5">
        <div>
          <h1 class="page-heading">Dupes Review</h1>
          <div class="text-body-2 text-medium-emphasis">
            Review similar photo groups side-by-side and choose which shots to keep in /photos/ while purging the rest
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
            prepend-icon="mdi-magnify-scan"
            :disabled="purging"
            data-testid="open-scan-dupes-btn"
            @click="openScanDialog"
          >
            Scan Library
          </v-btn>
          <v-btn
            variant="tonal"
            color="success"
            prepend-icon="mdi-backup-restore"
            :disabled="purgeBulkTargetCount === 0 || purging"
            data-testid="restore-all-btn"
            @click="openRestoreAllDialog"
          >
            {{
              hasActiveFilters
                ? `Restore Filtered (${purgeBulkTargetCount.toLocaleString()})`
                : `Restore All (${purgeBulkTargetCount.toLocaleString()})`
            }}
          </v-btn>
          <v-btn
            variant="tonal"
            color="error"
            prepend-icon="mdi-delete-variant"
            :disabled="loadedQuarantinedCount === 0 || purging"
            data-testid="purge-loaded-btn"
            @click="purgeLoadedDialogOpen = true"
          >
            Purge Loaded ({{ loadedQuarantinedCount }})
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
        Pick which photo(s) to <strong>Keep</strong> in each group, then apply. Kept quarantined
        photos move to <code class="mono-code">/photos/</code> (and photos you keep together are
        remembered so future scans skip them). Purged files are deleted while keeping their
        <code class="mono-code">raw_sha256</code> in <code class="mono-code">/data/sync.db</code>
        so future Takeout exports skip them automatically.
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
              Showing <strong>{{ dupeGroups.length.toLocaleString() }}</strong> of
              <strong>{{ dupesTotal.toLocaleString() }}</strong> duplicate
              {{ dupesTotal === 1 ? 'group' : 'groups' }}
              (<strong>{{ dupesTotalQuarantined.toLocaleString() }}</strong> quarantined
              {{ dupesTotalQuarantined === 1 ? 'file' : 'files' }})
              <span v-if="hasActiveFilters"> · filtered (showing full matching groups)</span>
            </template>
            <template v-else-if="hasActiveFilters">
              No duplicate groups match the current filters.
            </template>
            <template v-else>
              0 duplicate groups waiting for review.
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

    <!-- Window-Virtualized Infinite Scroll Group List -->
    <div v-if="dupeGroups.length">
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
            v-if="dupeGroups[vRow.index]"
            class="md3-card"
            :data-testid="`dupe-card-${dupeGroups[vRow.index].group_id}`"
          >
            <!-- Group Header -->
            <div class="px-4 px-sm-5 pt-4 pb-3 border-b d-flex flex-wrap align-center justify-space-between ga-2">
              <div class="d-flex flex-wrap align-center ga-2 text-caption text-medium-emphasis">
                <v-chip
                  size="small"
                  :color="dupeGroups[vRow.index].member_count >= 3 ? 'primary' : 'secondary'"
                  variant="tonal"
                  :prepend-icon="
                    dupeGroups[vRow.index].member_count >= 3
                      ? 'mdi-image-multiple-outline'
                      : 'mdi-compare'
                  "
                  class="font-weight-semibold"
                  data-testid="dupe-group-count-badge"
                >
                  {{
                    dupeGroups[vRow.index].member_count >= 3
                      ? `${dupeGroups[vRow.index].member_count} similar photos`
                      : `${dupeGroups[vRow.index].member_count} photos`
                  }}
                </v-chip>
                <v-chip
                  v-if="dupeGroups[vRow.index].match_reasons.includes('google_edit')"
                  size="small"
                  color="primary"
                  variant="tonal"
                  prepend-icon="mdi-auto-fix"
                  data-testid="dupe-google-edit-chip"
                >
                  Google Photos Edit
                </v-chip>
                <v-chip
                  v-if="formatGroupDistance(dupeGroups[vRow.index]) !== null"
                  size="small"
                  color="warning"
                  variant="tonal"
                  prepend-icon="mdi-fingerprint"
                >
                  pHash Distance: {{ formatGroupDistance(dupeGroups[vRow.index]) }} / 64
                  <v-tooltip activator="parent" location="top">
                    Perceptual hash difference vs. winner (0 = identical; lower is closer)
                  </v-tooltip>
                </v-chip>
                <span>Captured: {{ formatDateTime(dupeGroups[vRow.index].capture_date) }}</span>
              </div>

              <!-- Quick selection presets -->
              <div class="d-flex flex-wrap align-center ga-1">
                <v-btn
                  v-if="dupeGroups[vRow.index].winner"
                  size="x-small"
                  variant="text"
                  prepend-icon="mdi-check-decagram-outline"
                  :disabled="isDefaultSelection(dupeGroups[vRow.index]) || purging"
                  :data-testid="`preset-best-only-${dupeGroups[vRow.index].group_id}`"
                  @click="selectWinnerOnly(dupeGroups[vRow.index])"
                >
                  Best Only
                </v-btn>
                <v-btn
                  size="x-small"
                  variant="text"
                  color="primary"
                  prepend-icon="mdi-check-all"
                  :disabled="getKeepCount(dupeGroups[vRow.index]) === dupeGroups[vRow.index].members.length || purging"
                  :data-testid="`preset-keep-all-${dupeGroups[vRow.index].group_id}`"
                  @click="selectKeepAll(dupeGroups[vRow.index])"
                >
                  Keep All
                </v-btn>
                <v-btn
                  size="x-small"
                  variant="text"
                  color="error"
                  prepend-icon="mdi-delete-sweep-outline"
                  :disabled="getKeepCount(dupeGroups[vRow.index]) === 0 || purging"
                  :data-testid="`preset-purge-all-${dupeGroups[vRow.index].group_id}`"
                  @click="selectPurgeAll(dupeGroups[vRow.index])"
                >
                  Purge All
                </v-btn>
              </div>
            </div>

            <!-- Photo Members Grid -->
            <v-card-text class="pa-4 pa-sm-5">
              <v-row density="comfortable">
                <v-col
                  v-for="(member, memberIdx) in dupeGroups[vRow.index].members"
                  :key="member.id"
                  cols="12"
                  :sm="dupeGroups[vRow.index].members.length >= 3 ? 6 : 12"
                  :md="
                    dupeGroups[vRow.index].members.length <= 2
                      ? 6
                      : dupeGroups[vRow.index].members.length === 3
                        ? 4
                        : 4
                  "
                  :lg="
                    dupeGroups[vRow.index].members.length <= 2
                      ? 6
                      : dupeGroups[vRow.index].members.length === 3
                        ? 4
                        : 3
                  "
                >
                  <div
                    class="dupe-member-tile"
                    :class="
                      isMemberKept(dupeGroups[vRow.index], member.id)
                        ? 'dupe-member-tile--keep'
                        : 'dupe-member-tile--purge'
                    "
                    :data-testid="`dupe-member-tile-${member.id}`"
                  >
                    <!-- Single-row role + account header -->
                    <div
                      class="d-flex flex-nowrap align-center justify-space-between ga-2 mb-2"
                      data-testid="dupe-member-header"
                    >
                      <v-chip
                        size="x-small"
                        :color="member.is_winner ? 'success' : 'warning'"
                        variant="tonal"
                        :prepend-icon="
                          member.is_winner ? 'mdi-check-decagram-outline' : 'mdi-alert-outline'
                        "
                        class="font-weight-medium flex-shrink-0"
                      >
                        <template v-if="member.is_winner">
                          Winner<span
                            v-if="dupeGroups[vRow.index].members.length <= 2"
                            class="d-none d-sm-inline"
                          >&nbsp;(/photos)</span>
                        </template>
                        <template v-else>
                          Quarantined<template v-if="member.distance !== null">&nbsp;· d={{ member.distance }}</template>
                        </template>
                      </v-chip>
                      <v-chip
                        size="x-small"
                        variant="tonal"
                        prepend-icon="mdi-account-outline"
                        class="dupe-account-chip min-w-0"
                        data-testid="dupe-member-account-chip"
                      >
                        <span class="text-truncate">{{ member.source_account }}</span>
                      </v-chip>
                    </div>

                    <!-- Thumbnail with Keep/Purge toggle & Zoom trigger -->
                    <div
                      class="dupe-member-img-wrap"
                      :data-testid="`dupe-member-img-${member.id}`"
                      @click="openPreview(dupeGroups[vRow.index], memberIdx)"
                    >
                      <v-img
                        v-if="member.exists && member.thumb_url"
                        :src="`${member.thumb_url}?size=480`"
                        :aspect-ratio="16 / 10"
                        cover
                      >
                        <template #placeholder>
                          <div class="d-flex align-center justify-center fill-height">
                            <v-icon
                              icon="mdi-image-outline"
                              size="32"
                              class="text-medium-emphasis"
                            />
                          </div>
                        </template>
                      </v-img>
                      <div
                        v-else
                        class="d-flex align-center justify-center text-medium-emphasis text-caption"
                        style="height: 190px"
                      >
                        File missing on disk
                      </div>

                      <v-btn
                        size="x-small"
                        rounded="pill"
                        :color="isMemberKept(dupeGroups[vRow.index], member.id) ? 'success' : 'error'"
                        variant="flat"
                        :prepend-icon="
                          isMemberKept(dupeGroups[vRow.index], member.id)
                            ? 'mdi-check-circle'
                            : 'mdi-delete-outline'
                        "
                        class="dupe-keep-pill"
                        :disabled="purging || (!member.exists && !isMemberKept(dupeGroups[vRow.index], member.id))"
                        :data-testid="`dupe-keep-toggle-${member.id}`"
                        @click.stop="toggleMemberKeep(dupeGroups[vRow.index], member.id)"
                      >
                        {{ isMemberKept(dupeGroups[vRow.index], member.id) ? 'Keep' : 'Purge' }}
                      </v-btn>

                      <v-chip
                        v-if="member.exists"
                        size="x-small"
                        color="black"
                        variant="flat"
                        prepend-icon="mdi-magnify-plus-outline"
                        class="position-absolute"
                        style="bottom: 8px; right: 8px; opacity: 0.85"
                      >
                        Zoom
                      </v-chip>
                    </div>

                    <div class="text-subtitle-2 font-weight-bold mt-2 text-break">
                      {{ member.original_filename }}
                    </div>

                    <div class="d-flex flex-wrap align-center ga-1 mt-2">
                      <v-chip
                        size="x-small"
                        :color="member.is_winner ? 'success' : undefined"
                        variant="tonal"
                        prepend-icon="mdi-aspect-ratio"
                      >
                        {{ member.width || '?' }} × {{ member.height || '?' }}
                      </v-chip>
                      <v-chip
                        size="x-small"
                        :color="member.is_winner ? 'success' : undefined"
                        variant="tonal"
                        prepend-icon="mdi-harddisk"
                      >
                        {{ formatBytes(member.file_size) }}
                      </v-chip>
                      <v-chip
                        v-if="member.has_gps"
                        :href="`/api/media/maps/${member.id}`"
                        target="_blank"
                        rel="noopener noreferrer"
                        link
                        size="x-small"
                        color="success"
                        variant="tonal"
                        prepend-icon="mdi-map-marker-outline"
                        append-icon="mdi-open-in-new"
                        :data-testid="`dupe-gps-chip-${member.id}`"
                        @click.stop
                      >
                        GPS
                        <v-tooltip activator="parent" location="top">
                          Open location in Google Maps
                        </v-tooltip>
                      </v-chip>
                      <v-chip
                        v-if="member.has_description"
                        size="x-small"
                        color="info"
                        variant="tonal"
                        prepend-icon="mdi-text-short"
                      >
                        Caption
                      </v-chip>
                    </div>

                    <div class="text-caption text-medium-emphasis mono-code text-truncate mt-2">
                      {{ member.dest_path }}
                    </div>
                  </div>
                </v-col>
              </v-row>
            </v-card-text>

            <v-divider />

            <!-- Group Commit Footer -->
            <v-card-actions class="px-4 px-sm-5 py-3 d-flex flex-wrap align-center justify-space-between ga-3">
              <div
                class="text-body-2 text-medium-emphasis"
                :data-testid="`dupe-group-summary-${dupeGroups[vRow.index].group_id}`"
              >
                {{ formatSelectionSummary(dupeGroups[vRow.index]) }}
              </div>

              <div class="d-flex flex-wrap align-center ga-2">
                <v-btn
                  size="small"
                  :variant="getApplyButtonVariant(dupeGroups[vRow.index])"
                  :color="getApplyButtonColor(dupeGroups[vRow.index])"
                  :prepend-icon="getApplyButtonIcon(dupeGroups[vRow.index])"
                  :disabled="purging"
                  :data-testid="`apply-group-btn-${dupeGroups[vRow.index].group_id}`"
                  @click="openResolveGroupDialog(dupeGroups[vRow.index])"
                >
                  {{ getApplyButtonLabel(dupeGroups[vRow.index]) }}
                </v-btn>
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
          <div class="text-caption text-medium-emphasis">Loading more duplicate groups...</div>
        </template>
        <template v-else-if="dupesHasMore">
          <v-btn
            variant="tonal"
            color="primary"
            prepend-icon="mdi-chevron-down"
            data-testid="dupes-load-more-btn"
            @click="loadMoreDupes"
          >
            Load More ({{ (dupesTotal - dupeGroups.length).toLocaleString() }} remaining)
          </v-btn>
        </template>
        <template v-else>
          <div class="text-caption text-medium-emphasis">
            All {{ dupesTotal.toLocaleString() }}
            {{ hasActiveFilters ? 'matching ' : '' }}duplicate
            {{ dupesTotal === 1 ? 'group' : 'groups' }} loaded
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
        {{ hasActiveFilters ? 'No matching duplicate groups' : 'All clean!' }}
      </div>
      <div class="text-body-2 text-medium-emphasis mt-1">
        {{
          hasActiveFilters
            ? 'Try relaxing or clearing the active filters above.'
            : 'No quarantined perceptual duplicates waiting in /dupes_review/. You can scan your existing /photos/ library to find similar burst shots.'
        }}
      </div>
      <div class="d-flex justify-center ga-2 mt-4">
        <v-btn
          v-if="hasActiveFilters"
          variant="tonal"
          color="primary"
          @click="resetFilters"
        >
          Clear Filters
        </v-btn>
        <v-btn
          v-else
          variant="tonal"
          color="primary"
          prepend-icon="mdi-magnify-scan"
          data-testid="empty-scan-dupes-btn"
          @click="openScanDialog"
        >
          Scan Library for Similar Photos
        </v-btn>
      </div>
    </v-card>

    <!-- Full-size Filmstrip Lightbox Preview Dialog -->
    <v-dialog v-model="previewOpen" fullscreen>
      <v-card color="black" theme="dark" rounded="0" class="d-flex flex-column lightbox-card">
        <v-toolbar
          color="black"
          density="comfortable"
          class="px-2 border-b"
          style="border-color: rgba(255, 255, 255, 0.12) !important"
        >
          <div class="d-flex align-center ga-2 min-w-0 flex-grow-1 overflow-hidden">
            <v-chip
              v-if="previewMember"
              size="small"
              :color="previewMember.is_winner ? 'success' : 'warning'"
              variant="tonal"
              :prepend-icon="
                previewMember.is_winner ? 'mdi-check-decagram-outline' : 'mdi-alert-outline'
              "
              class="flex-shrink-0 font-weight-medium"
              data-testid="lightbox-role-badge"
            >
              <template v-if="previewMember.is_winner">Winner</template>
              <template v-else>
                {{ smAndUp ? 'Quarantined' : 'Dupe' }}<template v-if="previewMember.distance !== null">&nbsp;· d={{ previewMember.distance }}</template>
              </template>
            </v-chip>
            <v-chip
              v-if="smAndUp && previewGroup && previewMember"
              size="small"
              :color="isMemberKept(previewGroup, previewMember.id) ? 'success' : 'error'"
              variant="flat"
              :prepend-icon="
                isMemberKept(previewGroup, previewMember.id)
                  ? 'mdi-check-circle'
                  : 'mdi-delete-outline'
              "
              class="flex-shrink-0 font-weight-medium cursor-pointer"
              data-testid="lightbox-keep-badge"
              @click="toggleMemberKeep(previewGroup, previewMember.id)"
            >
              {{ isMemberKept(previewGroup, previewMember.id) ? 'Keep' : 'Purge' }}
            </v-chip>
            <v-chip
              v-if="previewMember?.source_account"
              size="small"
              variant="tonal"
              color="grey-lighten-2"
              prepend-icon="mdi-account-outline"
              class="flex-shrink-0 d-none d-sm-inline-flex font-weight-medium"
              data-testid="lightbox-account-chip"
            >
              {{ previewMember.source_account }}
            </v-chip>
            <v-chip
              v-if="previewGroupIndex >= 0 && dupesTotal > 0"
              size="x-small"
              variant="tonal"
              color="grey-lighten-1"
              class="flex-shrink-0 font-weight-medium"
              data-testid="lightbox-group-counter"
            >
              {{ smAndUp ? 'Group ' : 'G' }}{{ previewGroupIndex + 1 }} / {{ dupesTotal.toLocaleString() }}
            </v-chip>
            <v-chip
              v-if="previewGroup && previewGroup.members.length > 0"
              size="x-small"
              variant="tonal"
              color="grey-lighten-2"
              class="flex-shrink-0 font-weight-medium"
              data-testid="lightbox-photo-counter"
            >
              {{ previewMemberIndex + 1 }} / {{ previewGroup.members.length }}
            </v-chip>
            <div class="min-w-0 text-truncate text-white d-none d-md-block">
              <span class="text-subtitle-2 font-weight-medium" data-testid="lightbox-filename">
                {{ previewMember?.original_filename }}
              </span>
              <span
                class="text-caption text-grey-lighten-1 ml-2"
                data-testid="lightbox-meta"
              >
                {{ previewMember?.width || '?' }} × {{ previewMember?.height || '?' }} ·
                {{ formatBytes(previewMember?.file_size) }}
              </span>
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
              :disabled="!canGoPrevGroup || purging"
              aria-label="Previous duplicate group"
              data-testid="lightbox-prev-group-btn"
              @click="navigatePreviewGroup(-1)"
            >
              <v-icon icon="mdi-chevron-up" />
              <v-tooltip activator="parent" location="bottom">Previous group (↑)</v-tooltip>
            </v-btn>
            <v-btn
              icon="mdi-chevron-down"
              color="white"
              size="small"
              variant="text"
              :disabled="!canGoNextGroup || purging"
              aria-label="Next duplicate group"
              data-testid="lightbox-next-group-btn"
              @click="navigatePreviewGroup(1)"
            >
              <v-icon icon="mdi-chevron-down" />
              <v-tooltip activator="parent" location="bottom">Next group (↓)</v-tooltip>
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

        <!-- Lightbox Body: Stage + Filmstrip + Bottom Bar + Optional Info Drawer -->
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
              <v-btn
                v-if="canCycleMember"
                icon="mdi-chevron-left"
                color="white"
                variant="tonal"
                size="large"
                class="position-absolute d-none d-sm-flex lightbox-nav-btn lightbox-nav-left"
                aria-label="Previous photo in group"
                data-testid="lightbox-prev-btn"
                @click="stepPreviewMember(-1)"
              />

              <!-- Keep all group members mounted with v-show for 0ms flicker-free burst comparison -->
              <template v-if="previewGroup">
                <template v-for="(member, idx) in previewGroup.members" :key="member.id">
                  <img
                    v-if="member.exists && member.thumb_url"
                    v-show="idx === previewMemberIndex"
                    :src="`${member.thumb_url}?size=1200`"
                    :alt="member.original_filename"
                    class="lightbox-img"
                    :data-testid="`lightbox-member-img-${member.id}`"
                  />
                  <div
                    v-else
                    v-show="idx === previewMemberIndex"
                    class="text-grey-lighten-1 text-body-1"
                  >
                    File missing on disk ({{ member.original_filename }})
                  </div>
                </template>
              </template>

              <v-btn
                v-if="canCycleMember"
                icon="mdi-chevron-right"
                color="white"
                variant="tonal"
                size="large"
                class="position-absolute d-none d-sm-flex lightbox-nav-btn lightbox-nav-right"
                aria-label="Next photo in group"
                data-testid="lightbox-next-btn"
                @click="stepPreviewMember(1)"
              />
            </div>

            <!-- Filmstrip + Bottom Decision Bar -->
            <div
              v-if="previewGroup && previewMember"
              class="d-flex flex-column align-center ga-2 px-3 px-sm-4 pt-2 lightbox-bottom-bar border-t flex-shrink-0"
              style="border-color: rgba(255, 255, 255, 0.12) !important; background: rgba(12, 14, 18, 0.95)"
              data-testid="lightbox-bottom-bar"
            >
              <!-- Filmstrip of all photos in this group -->
              <div
                v-if="previewGroup.members.length > 1"
                class="lightbox-filmstrip"
                data-testid="lightbox-filmstrip"
              >
                <button
                  v-for="(member, idx) in previewGroup.members"
                  :key="member.id"
                  type="button"
                  class="lightbox-filmstrip-item"
                  :class="{
                    'lightbox-filmstrip-item--active': idx === previewMemberIndex,
                    'lightbox-filmstrip-item--keep': isMemberKept(previewGroup, member.id),
                    'lightbox-filmstrip-item--purge': !isMemberKept(previewGroup, member.id),
                  }"
                  :aria-label="`Photo ${idx + 1}: ${member.original_filename}`"
                  :data-testid="`lightbox-filmstrip-item-${idx}`"
                  @click="previewMemberIndex = idx"
                >
                  <img
                    v-if="member.exists && member.thumb_url"
                    :src="`${member.thumb_url}?size=160`"
                    :alt="member.original_filename"
                    class="lightbox-filmstrip-thumb"
                  />
                  <span class="lightbox-filmstrip-index">{{ idx + 1 }}</span>
                  <span
                    class="lightbox-filmstrip-state"
                    :class="
                      isMemberKept(previewGroup, member.id)
                        ? 'lightbox-filmstrip-state--keep'
                        : 'lightbox-filmstrip-state--purge'
                    "
                    :title="
                      isMemberKept(previewGroup, member.id)
                        ? 'Marked to Keep (click to toggle)'
                        : 'Marked to Purge (click to toggle)'
                    "
                    @click.stop="toggleMemberKeep(previewGroup, member.id)"
                  >
                    <v-icon
                      :icon="isMemberKept(previewGroup, member.id) ? 'mdi-check' : 'mdi-close'"
                      size="12"
                    />
                  </span>
                </button>
              </div>

              <!-- Mobile compact metadata row -->
              <div class="d-flex d-md-none flex-wrap align-center justify-center ga-2 text-caption text-grey-lighten-1">
                <v-chip
                  v-if="previewMember.source_account"
                  size="x-small"
                  variant="tonal"
                  color="grey-lighten-2"
                  prepend-icon="mdi-account-outline"
                  class="font-weight-medium"
                  data-testid="lightbox-mobile-account-chip"
                >
                  {{ previewMember.source_account }}
                </v-chip>
                <span class="text-truncate" style="max-width: 180px">
                  {{ previewMember.original_filename }}
                </span>
                <span>
                  {{ previewMember.width || '?' }} × {{ previewMember.height || '?' }} ·
                  {{ formatBytes(previewMember.file_size) }}
                </span>
              </div>

              <!-- Desktop (md+): inline burst decision buttons -->
              <div
                v-if="mdAndUp"
                class="d-flex flex-wrap align-center justify-center ga-2"
                data-testid="lightbox-decision-bar"
              >
                <v-btn
                  size="small"
                  :variant="isMemberKept(previewGroup, previewMember.id) ? 'flat' : 'tonal'"
                  :color="isMemberKept(previewGroup, previewMember.id) ? 'success' : 'warning'"
                  :prepend-icon="
                    isMemberKept(previewGroup, previewMember.id)
                      ? 'mdi-check-circle'
                      : 'mdi-delete-outline'
                  "
                  :disabled="purging"
                  data-testid="lightbox-toggle-keep-btn"
                  @click="toggleMemberKeep(previewGroup, previewMember.id)"
                >
                  {{ isMemberKept(previewGroup, previewMember.id) ? 'Keeping This' : 'Mark to Keep' }}
                  <kbd class="lightbox-kbd">Space</kbd>
                </v-btn>
                <v-btn
                  size="small"
                  variant="tonal"
                  color="secondary"
                  prepend-icon="mdi-star-check-outline"
                  :disabled="purging || !previewMember.exists"
                  data-testid="lightbox-keep-only-btn"
                  @click="selectKeepOnly(previewGroup, previewMember.id)"
                >
                  Keep Only This
                  <kbd class="lightbox-kbd">O</kbd>
                </v-btn>
                <v-btn
                  size="small"
                  variant="tonal"
                  color="primary"
                  prepend-icon="mdi-check-all"
                  :disabled="purging"
                  data-testid="lightbox-keep-all-btn"
                  @click="selectKeepAll(previewGroup)"
                >
                  Keep All
                  <kbd class="lightbox-kbd">K</kbd>
                </v-btn>
                <v-btn
                  size="small"
                  variant="flat"
                  :color="getApplyButtonColor(previewGroup)"
                  :prepend-icon="getApplyButtonIcon(previewGroup)"
                  :loading="purging"
                  :disabled="purging"
                  data-testid="lightbox-apply-group-btn"
                  @click="executeResolveGroup(previewGroup, { advanceLightbox: true })"
                >
                  {{ getApplyButtonLabel(previewGroup) }}
                  <kbd class="lightbox-kbd">↵</kbd>
                </v-btn>
              </div>

              <!-- Compact / Mobile (< md): Info + Keep toggle + Apply split action -->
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
                <v-btn
                  :variant="isMemberKept(previewGroup, previewMember.id) ? 'flat' : 'tonal'"
                  :color="isMemberKept(previewGroup, previewMember.id) ? 'success' : 'warning'"
                  rounded="lg"
                  class="lightbox-mobile-action-btn flex-shrink-0"
                  :prepend-icon="
                    isMemberKept(previewGroup, previewMember.id)
                      ? 'mdi-check-circle'
                      : 'mdi-delete-outline'
                  "
                  :disabled="purging"
                  data-testid="lightbox-mobile-toggle-keep-btn"
                  @click="toggleMemberKeep(previewGroup, previewMember.id)"
                >
                  {{ isMemberKept(previewGroup, previewMember.id) ? 'Keep' : 'Purge' }}
                </v-btn>
                <div class="split-action-group flex-grow-1" style="max-width: 210px">
                  <v-btn
                    size="default"
                    variant="flat"
                    :color="getApplyButtonColor(previewGroup)"
                    :loading="purging"
                    :disabled="purging"
                    class="split-action-primary lightbox-mobile-action-btn flex-grow-1"
                    data-testid="lightbox-apply-mobile-btn"
                    @click="executeResolveGroup(previewGroup, { advanceLightbox: true })"
                  >
                    Apply ({{ getKeepCount(previewGroup) }}/{{ previewGroup.members.length }})
                  </v-btn>
                  <v-menu location="top end">
                    <template #activator="{ props }">
                      <v-btn
                        v-bind="props"
                        size="default"
                        variant="flat"
                        :color="getApplyButtonColor(previewGroup)"
                        :disabled="purging"
                        class="split-action-menu lightbox-mobile-action-btn"
                        aria-label="More selection presets"
                        data-testid="lightbox-actions-menu"
                      >
                        <v-icon icon="mdi-chevron-up" size="20" />
                      </v-btn>
                    </template>
                    <v-list density="compact" nav rounded="lg" min-width="230">
                      <v-list-item
                        prepend-icon="mdi-star-check-outline"
                        title="Keep Only This"
                        subtitle="Mark only this photo to keep"
                        rounded="lg"
                        :disabled="!previewMember.exists"
                        @click="selectKeepOnly(previewGroup, previewMember.id)"
                      />
                      <v-list-item
                        prepend-icon="mdi-check-all"
                        title="Keep All"
                        subtitle="Restore all photos in this group"
                        rounded="lg"
                        @click="selectKeepAll(previewGroup)"
                      />
                      <v-divider class="my-1" />
                      <v-list-item
                        prepend-icon="mdi-delete-forever-outline"
                        title="Purge All"
                        subtitle="Delete every photo in this group"
                        base-color="error"
                        rounded="lg"
                        @click="selectPurgeAll(previewGroup)"
                      />
                    </v-list>
                  </v-menu>
                </div>
              </div>

              <div
                class="text-caption text-grey d-none d-md-inline text-center"
                data-testid="lightbox-shortcuts-hint"
              >
                ← / → / 1–9: Switch photo · Space: Toggle Keep · O: Keep Only This · K: Keep All · Enter: Apply &amp; Next · ↑ / ↓: Prev / Next group · I: Info · Esc: Close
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
            v-if="infoDrawerOpen && previewMember"
            :item="previewMember"
            :metadata="activeItemMetadata"
            :loading="metadataLoading"
            :error="metadataError"
            :overlay="!mdAndUp"
            :side-badge="previewMember.is_winner ? 'Winner (/photos)' : 'Quarantined'"
            :side-badge-color="previewMember.is_winner ? 'success' : 'warning'"
            @close="infoDrawerOpen = false"
            @retry="retryLoadActiveMetadata"
          />
        </div>
      </v-card>
    </v-dialog>

    <!-- Confirm Group Resolution Dialog -->
    <AppDialog
      v-model="resolveDialogOpen"
      :title="resolveDialogTitle"
      :title-class="pendingResolveGroup && getKeepCount(pendingResolveGroup) === 0 ? 'text-error' : ''"
      :max-width="520"
      close-label="Cancel"
      close-aria-label="Close confirm dialog"
      test-id="resolve-group-dialog"
      close-icon-test-id="close-resolve-group-icon-btn"
      body-class="text-body-2 text-medium-emphasis"
    >
      <template v-if="pendingResolveGroup">
        <div v-if="getKeptMembers(pendingResolveGroup).length > 0" class="mb-3">
          <div class="font-weight-semibold text-success mb-1">
            Keeping in <code class="mono-code">/photos/</code> ({{ getKeptMembers(pendingResolveGroup).length }}):
          </div>
          <ul class="ml-5">
            <li v-for="m in getKeptMembers(pendingResolveGroup)" :key="`keep-${m.id}`">
              <strong>{{ m.original_filename }}</strong>
              <span v-if="!m.is_winner" class="text-caption"> (will be restored from /dupes_review)</span>
            </li>
          </ul>
          <div
            v-if="getKeptMembers(pendingResolveGroup).length >= 2"
            class="text-caption text-medium-emphasis mt-1"
          >
            PhotoUnbox will remember these {{ getKeptMembers(pendingResolveGroup).length }} kept photos together so future scans skip them.
          </div>
        </div>

        <div v-if="getPurgedMembers(pendingResolveGroup).length > 0">
          <div class="font-weight-semibold text-error mb-1">
            Permanently deleting ({{ getPurgedMembers(pendingResolveGroup).length }}):
          </div>
          <ul class="ml-5">
            <li v-for="m in getPurgedMembers(pendingResolveGroup)" :key="`purge-${m.id}`">
              <strong>{{ m.original_filename }}</strong>
              <span v-if="m.is_winner" class="text-caption text-error"> (current /photos/ winner)</span>
            </li>
          </ul>
          <div class="text-caption text-medium-emphasis mt-2">
            Purged <code class="mono-code">raw_sha256</code> hashes remain in
            <code class="mono-code">/data/sync.db</code> so future Takeout exports automatically skip them.
          </div>
        </div>
      </template>

      <template #actions>
        <v-btn
          variant="flat"
          :color="pendingResolveGroup ? getApplyButtonColor(pendingResolveGroup) : 'primary'"
          :loading="purging"
          data-testid="confirm-resolve-group-btn"
          @click="confirmResolveGroup"
        >
          {{ pendingResolveGroup ? getApplyButtonLabel(pendingResolveGroup) : 'Apply' }}
        </v-btn>
      </template>
    </AppDialog>

    <!-- Scan Library for Similar Photos Modal -->
    <AppDialog
      v-model="scanDialogOpen"
      title="Scan Library for Similar Photos"
      :max-width="640"
      close-label="Close"
      close-aria-label="Close scan library dialog"
      test-id="scan-dupes-dialog"
      close-icon-test-id="close-scan-dupes-icon-btn"
    >
      <div class="text-body-2 text-medium-emphasis mb-4">
        Scan existing active photos in <code class="mono-code">/photos/</code> using stored
        perceptual hashes to group bursts and near-duplicates for review. Always preview first —
        nothing moves until you click <strong>Move to Dupes Review</strong>.
      </div>

      <!-- Quick Presets -->
      <div class="d-flex flex-wrap align-center ga-2 mb-4">
        <span class="text-caption text-medium-emphasis font-weight-semibold mr-1">Presets:</span>
        <v-chip
          size="small"
          :color="activeScanPreset === 'burst' ? 'primary' : undefined"
          :variant="activeScanPreset === 'burst' ? 'flat' : 'tonal'"
          prepend-icon="mdi-camera-burst"
          data-testid="scan-preset-burst"
          @click="applyScanPreset('burst')"
        >
          Burst Photos (d≤8, 5m)
        </v-chip>
        <v-chip
          size="small"
          :color="activeScanPreset === 'strict' ? 'primary' : undefined"
          :variant="activeScanPreset === 'strict' ? 'flat' : 'tonal'"
          prepend-icon="mdi-compare"
          data-testid="scan-preset-strict"
          @click="applyScanPreset('strict')"
        >
          Strict Dupes (d≤4, 24h)
        </v-chip>
        <v-chip
          size="small"
          :color="activeScanPreset === 'loose' ? 'primary' : undefined"
          :variant="activeScanPreset === 'loose' ? 'flat' : 'tonal'"
          prepend-icon="mdi-image-multiple-outline"
          data-testid="scan-preset-loose"
          @click="applyScanPreset('loose')"
        >
          Loose Bursts (d≤12, 2m)
        </v-chip>
      </div>

      <!-- Scan Parameters -->
      <v-row density="comfortable">
        <v-col cols="12" sm="6">
          <div class="d-flex align-center justify-space-between text-caption mb-1">
            <span class="font-weight-medium">Max pHash Distance</span>
            <v-chip size="x-small" color="warning" variant="tonal">
              ≤ {{ scanThreshold }} / 64
            </v-chip>
          </div>
          <v-slider
            v-model="scanThreshold"
            :min="0"
            :max="20"
            :step="1"
            color="primary"
            hide-details
            thumb-label
            data-testid="scan-threshold-slider"
          />
        </v-col>

        <v-col cols="6" sm="3">
          <v-text-field
            v-model.number="scanWindowValue"
            type="number"
            min="0"
            label="Time window"
            variant="outlined"
            density="compact"
            hide-details
            data-testid="scan-window-input"
          />
        </v-col>
        <v-col cols="6" sm="3">
          <v-select
            v-model="scanWindowUnit"
            :items="[
              { title: 'Minutes', value: 'minutes' },
              { title: 'Hours', value: 'hours' },
            ]"
            item-title="title"
            item-value="value"
            label="Unit"
            variant="outlined"
            density="compact"
            hide-details
            data-testid="scan-window-unit"
          />
        </v-col>

        <v-col cols="12" sm="6">
          <v-select
            v-model="scanAccount"
            :items="accountFilterOptions"
            item-title="title"
            item-value="value"
            label="Account scope"
            variant="outlined"
            density="compact"
            hide-details
            prepend-inner-icon="mdi-account-outline"
            data-testid="scan-account-select"
          />
        </v-col>

        <v-col cols="12" sm="6" class="d-flex flex-column justify-center">
          <v-checkbox
            v-model="scanRespectIgnored"
            label="Skip photos previously kept together"
            density="compact"
            hide-details
            data-testid="scan-respect-ignored-checkbox"
          />
          <v-checkbox
            v-model="scanRecomputeMissing"
            label="Compute missing pHashes from disk"
            density="compact"
            hide-details
            data-testid="scan-recompute-checkbox"
          />
        </v-col>
      </v-row>

      <!-- Dry-Run Preview Results -->
      <v-card
        v-if="scanPreview"
        variant="tonal"
        :color="scanPreview.groups_found > 0 ? 'primary' : undefined"
        rounded="xl"
        class="pa-4 mt-4"
        data-testid="scan-preview-results"
      >
        <div class="d-flex flex-wrap align-center justify-space-between ga-2 mb-2">
          <div class="text-subtitle-2 font-weight-bold">
            <template v-if="scanPreview.groups_found > 0">
              Found {{ scanPreview.groups_found.toLocaleString() }}
              {{ scanPreview.groups_found === 1 ? 'group' : 'groups' }}
              ({{ scanPreview.photos_quarantined.toLocaleString() }}
              {{ scanPreview.photos_quarantined === 1 ? 'photo' : 'photos' }} to review)
            </template>
            <template v-else>
              No new duplicate groups found
            </template>
          </div>
          <span class="text-caption text-medium-emphasis">
            Scanned {{ scanPreview.scanned_active_photos.toLocaleString() }} active photos
          </span>
        </div>

        <div class="d-flex flex-wrap ga-2 mb-2">
          <v-chip
            v-if="scanPreview.group_size_breakdown['2']"
            size="x-small"
            variant="tonal"
          >
            2-photo: {{ scanPreview.group_size_breakdown['2'] }}
          </v-chip>
          <v-chip
            v-if="scanPreview.group_size_breakdown['3']"
            size="x-small"
            variant="tonal"
            color="primary"
          >
            3-photo: {{ scanPreview.group_size_breakdown['3'] }}
          </v-chip>
          <v-chip
            v-if="scanPreview.group_size_breakdown['4+']"
            size="x-small"
            variant="tonal"
            color="secondary"
          >
            4+ photos: {{ scanPreview.group_size_breakdown['4+'] }}
          </v-chip>
          <v-chip
            v-if="scanPreview.largest_group_size > 0"
            size="x-small"
            variant="tonal"
          >
            Largest group: {{ scanPreview.largest_group_size }}
          </v-chip>
          <v-chip
            v-if="scanPreview.ignored_pairs_skipped > 0"
            size="x-small"
            variant="tonal"
            color="success"
          >
            {{ scanPreview.ignored_pairs_skipped }} previously kept match(es) skipped
          </v-chip>
          <v-chip
            v-if="scanPreview.missing_phash_count > 0 && !scanRecomputeMissing"
            size="x-small"
            variant="tonal"
            color="warning"
          >
            {{ scanPreview.missing_phash_count }} missing pHash
          </v-chip>
        </div>

        <div v-if="scanPreview.sample_groups.length > 0" class="mt-3">
          <div class="text-caption text-medium-emphasis mb-2">Sample groups:</div>
          <div class="d-flex flex-column ga-2">
            <div
              v-for="sg in scanPreview.sample_groups.slice(0, 3)"
              :key="sg.winner_id"
              class="d-flex flex-column ga-1"
            >
              <div class="text-caption">
                <strong>{{ sg.size }} photos</strong> · {{ sg.winner_filename }}
                (d={{ sg.min_distance === sg.max_distance ? sg.min_distance : `${sg.min_distance}–${sg.max_distance}` }})
              </div>
              <div class="scan-sample-strip">
                <div
                  v-for="sm in sg.members.slice(0, 6)"
                  :key="sm.id"
                  class="scan-sample-thumb"
                  :class="{ 'scan-sample-thumb--winner': sm.is_winner }"
                >
                  <img
                    :src="`${sm.thumb_url}?size=160`"
                    :alt="sm.filename"
                    class="lightbox-filmstrip-thumb"
                  />
                </div>
              </div>
            </div>
          </div>
        </div>
      </v-card>

      <template #actions>
        <v-btn
          variant="tonal"
          color="primary"
          prepend-icon="mdi-eye-outline"
          :loading="scanRunning && scanMode === 'preview'"
          :disabled="scanRunning"
          data-testid="scan-dupes-preview-btn"
          @click="runLibraryScan(true)"
        >
          Preview Scan
        </v-btn>
        <v-btn
          v-if="scanPreview && scanPreview.photos_quarantined > 0"
          variant="flat"
          color="primary"
          prepend-icon="mdi-tray-arrow-down"
          :loading="scanRunning && scanMode === 'apply'"
          :disabled="scanRunning"
          data-testid="scan-dupes-apply-btn"
          @click="runLibraryScan(false)"
        >
          Move {{ scanPreview.photos_quarantined.toLocaleString() }} to Dupes Review
        </v-btn>
      </template>
    </AppDialog>

    <!-- Confirm Restore All / Filtered Dialog -->
    <AppDialog
      v-model="restoreAllDialogOpen"
      :title="
        hasActiveFilters
          ? `Restore ${purgeBulkTargetCount.toLocaleString()} filtered quarantined ${purgeBulkTargetCount === 1 ? 'photo' : 'photos'} to /photos/?`
          : `Restore all ${purgeBulkTargetCount.toLocaleString()} quarantined ${purgeBulkTargetCount === 1 ? 'photo' : 'photos'} to /photos/?`
      "
      :max-width="540"
      close-label="Cancel"
      close-aria-label="Close restore all dialog"
      test-id="restore-all-dialog"
      close-icon-test-id="close-restore-all-icon-btn"
      body-class="text-body-2 text-medium-emphasis"
    >
      <div v-if="hasActiveFilters">
        Move the <strong>{{ purgeBulkTargetCount.toLocaleString() }}</strong> quarantined
        {{ purgeBulkTargetCount === 1 ? 'photo' : 'photos' }} across groups matching
        <strong>{{ activeFilterSummary }}</strong> out of
        <code class="mono-code">/dupes_review/</code> back into their chronological
        <code class="mono-code">/photos/YYYY/MM/</code> folders and mark them
        <strong>active</strong>. Existing winners in <code class="mono-code">/photos/</code> and
        other quarantined groups will not be touched.
      </div>
      <div v-else>
        Move all <strong>{{ purgeBulkTargetCount.toLocaleString() }}</strong> quarantined
        {{ purgeBulkTargetCount === 1 ? 'photo' : 'photos' }} out of
        <code class="mono-code">/dupes_review/</code> back into their chronological
        <code class="mono-code">/photos/YYYY/MM/</code> folders and mark them
        <strong>active</strong>. Existing winners in <code class="mono-code">/photos/</code> are
        never overwritten.
      </div>

      <v-alert
        type="info"
        variant="tonal"
        density="compact"
        rounded="lg"
        class="mt-4 text-caption"
      >
        Future regular <strong>Google Takeout syncs</strong> automatically skip these restored
        photos because their <code class="mono-code">raw_sha256</code> hashes remain saved as
        active in <code class="mono-code">/data/sync.db</code>.
      </v-alert>

      <v-sheet
        variant="outlined"
        rounded="lg"
        class="pa-3 mt-4"
        style="border-color: rgba(var(--v-border-color), var(--v-border-opacity))"
      >
        <v-checkbox
          v-model="restoreRememberIgnored"
          color="primary"
          density="compact"
          hide-details
          label="Also remember these kept photos for future Library Scans"
          data-testid="restore-remember-ignored-checkbox"
        />
        <div
          class="text-caption text-medium-emphasis mt-1 ml-8"
          data-testid="restore-remember-ignored-hint"
        >
          <template v-if="restoreRememberIgnored">
            <strong>Checked (Keep permanently):</strong> remembers which photos you kept together
            in each group so future <strong>Scan Library</strong> runs skip them.
          </template>
          <template v-else>
            <strong>Unchecked (Undo mode):</strong> puts everything back in
            <code class="mono-code">/photos/</code> without adding ignore rules, so you can re-run
            <strong>Scan Library</strong> with tighter thresholds later.
          </template>
        </div>
      </v-sheet>

      <template #actions>
        <v-btn
          variant="flat"
          color="success"
          prepend-icon="mdi-backup-restore"
          :loading="purging"
          data-testid="confirm-restore-all-btn"
          @click="confirmRestoreAll"
        >
          {{ hasActiveFilters ? 'Restore Filtered to /photos/' : 'Restore All to /photos/' }}
        </v-btn>
      </template>
    </AppDialog>

    <!-- Confirm Purge Loaded Dialog -->
    <AppDialog
      v-model="purgeLoadedDialogOpen"
      :title="`Purge ${loadedQuarantinedCount} loaded quarantined file(s)?`"
      :max-width="460"
      close-label="Cancel"
      close-aria-label="Close purge loaded dialog"
      test-id="purge-loaded-dialog"
      close-icon-test-id="close-purge-loaded-icon-btn"
      body-class="text-body-2 text-medium-emphasis"
    >
      Only the <strong>{{ loadedQuarantinedCount }}</strong> quarantined copies across the
      <strong>{{ dupeGroups.length }}</strong> groups currently loaded on screen will be deleted
      from <code class="mono-code">/dupes_review/</code>. Winning files in
      <code class="mono-code">/photos/</code> will not be touched.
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
          ? `Purge ${purgeBulkTargetCount.toLocaleString()} filtered quarantined file(s)?`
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
        Permanently delete the
        <strong>{{ purgeBulkTargetCount.toLocaleString() }}</strong> quarantined copies across
        groups matching <strong>{{ activeFilterSummary }}</strong> from
        <code class="mono-code">/dupes_review/</code> while preserving their hashes in
        <code class="mono-code">/data/sync.db</code>. Winning files in
        <code class="mono-code">/photos/</code> will not be touched.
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
  type DupeGroupItem,
  type DupeGroupMember,
  type DupeMatchReasonFilter,
  type DupeScanResponse,
  type DupeSortOption,
  type MediaMetadataResponse,
} from '../api/client'
import { useAppState } from '../composables/useAppState'
import { useNotifications } from '../composables/useNotifications'

const {
  status,
  accounts,
  dupeGroups,
  dupesTotal,
  dupesTotalQuarantined,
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
  removeDupeGroupLocally,
} = useAppState()
const { notify } = useNotifications()
const { mdAndUp, smAndUp } = useDisplay()

const headerBlockRef = ref<HTMLElement | null>(null)
const listRef = ref<HTMLElement | null>(null)
const sentinelEl = ref<HTMLElement | null>(null)
const listOffsetTop = ref(0)

let intersectionObserver: IntersectionObserver | null = null
let headerResizeObserver: ResizeObserver | null = null

// Per-group selected keep IDs (default: active winner kept, quarantined copies unchecked)
const groupKeepIds = ref<Record<string, number[]>>({})

function defaultKeepIdsForGroup(group: DupeGroupItem): number[] {
  if (group.winner) {
    return [group.winner.id]
  }
  return []
}

function getSelectedKeepIds(group: DupeGroupItem): number[] {
  const existing = groupKeepIds.value[group.group_id]
  if (existing !== undefined) {
    return existing
  }
  return defaultKeepIdsForGroup(group)
}

function setSelectedKeepIds(group: DupeGroupItem, ids: number[]): void {
  const valid = new Set(group.members.map((m) => m.id))
  const next = Array.from(new Set(ids.filter((id) => valid.has(id))))
  groupKeepIds.value = {
    ...groupKeepIds.value,
    [group.group_id]: next,
  }
}

function isMemberKept(group: DupeGroupItem, memberId: number): boolean {
  return getSelectedKeepIds(group).includes(memberId)
}

function toggleMemberKeep(group: DupeGroupItem, memberId: number): void {
  const current = getSelectedKeepIds(group)
  if (current.includes(memberId)) {
    setSelectedKeepIds(
      group,
      current.filter((id) => id !== memberId),
    )
  } else {
    setSelectedKeepIds(group, [...current, memberId])
  }
}

function selectWinnerOnly(group: DupeGroupItem): void {
  setSelectedKeepIds(group, defaultKeepIdsForGroup(group))
}

function selectKeepAll(group: DupeGroupItem): void {
  setSelectedKeepIds(
    group,
    group.members.filter((m) => m.exists || m.is_winner).map((m) => m.id),
  )
}

function selectKeepOnly(group: DupeGroupItem, memberId: number): void {
  setSelectedKeepIds(group, [memberId])
}

function selectPurgeAll(group: DupeGroupItem): void {
  setSelectedKeepIds(group, [])
}

function getKeepCount(group: DupeGroupItem): number {
  return getSelectedKeepIds(group).length
}

function isDefaultSelection(group: DupeGroupItem): boolean {
  const current = getSelectedKeepIds(group)
  const def = defaultKeepIdsForGroup(group)
  if (current.length !== def.length) return false
  return def.every((id) => current.includes(id))
}

function getKeptMembers(group: DupeGroupItem): DupeGroupMember[] {
  const kept = new Set(getSelectedKeepIds(group))
  return group.members.filter((m) => kept.has(m.id))
}

function getPurgedMembers(group: DupeGroupItem): DupeGroupMember[] {
  const kept = new Set(getSelectedKeepIds(group))
  return group.members.filter((m) => !kept.has(m.id))
}

function formatGroupDistance(group: DupeGroupItem): string | null {
  if (group.min_distance === null || group.min_distance === undefined) return null
  if (
    group.max_distance === null ||
    group.max_distance === undefined ||
    group.min_distance === group.max_distance
  ) {
    return String(group.min_distance)
  }
  return `${group.min_distance}–${group.max_distance}`
}

function formatSelectionSummary(group: DupeGroupItem): string {
  const kept = getKeptMembers(group)
  const purged = getPurgedMembers(group)
  if (purged.length === 0) {
    return `Keeping all ${kept.length} photos in /photos/`
  }
  const reclaimBytes = purged.reduce((acc, m) => acc + (m.file_size || 0), 0)
  if (kept.length === 0) {
    return `Purging all ${purged.length} photos (reclaiming ${formatBytes(reclaimBytes)})`
  }
  return `Keeping ${kept.length} · Purging ${purged.length} (reclaiming ${formatBytes(reclaimBytes)})`
}

function getApplyButtonLabel(group: DupeGroupItem): string {
  const keepCount = getKeepCount(group)
  const purgeCount = group.members.length - keepCount
  if (purgeCount === 0) return `Keep All (${keepCount})`
  if (keepCount === 0) return `Purge All (${purgeCount})`
  return `Apply: Keep ${keepCount}, Purge ${purgeCount}`
}

function getApplyButtonColor(group: DupeGroupItem): string {
  const keepCount = getKeepCount(group)
  const purgeCount = group.members.length - keepCount
  if (purgeCount === 0) return 'primary'
  return 'error'
}

function getApplyButtonVariant(group: DupeGroupItem): 'flat' | 'tonal' {
  const keepCount = getKeepCount(group)
  if (keepCount === 0) return 'flat'
  const winnerPurged = Boolean(group.winner && !isMemberKept(group, group.winner.id))
  return winnerPurged ? 'flat' : 'tonal'
}

function getApplyButtonIcon(group: DupeGroupItem): string {
  const keepCount = getKeepCount(group)
  const purgeCount = group.members.length - keepCount
  if (purgeCount === 0) return 'mdi-check-all'
  if (keepCount === 0) return 'mdi-delete-forever-outline'
  return 'mdi-check'
}

// Lightbox state
const previewOpen = ref(false)
const previewGroup = ref<DupeGroupItem | null>(null)
const previewMemberIndex = ref(0)
const infoDrawerOpen = ref(false)
const metadataCache = new Map<number, MediaMetadataResponse>()
const activeItemMetadata = ref<MediaMetadataResponse | null>(null)
const metadataLoading = ref(false)
const metadataError = ref<string | null>(null)
let metadataFetchSeq = 0

const previewMember = computed<DupeGroupMember | null>(() => {
  const group = previewGroup.value
  if (!group || group.members.length === 0) return null
  const idx = Math.min(Math.max(0, previewMemberIndex.value), group.members.length - 1)
  return group.members[idx] ?? null
})

const canCycleMember = computed(() => (previewGroup.value?.members.length ?? 0) > 1)

const previewGroupIndex = computed(() => {
  const gid = previewGroup.value?.group_id
  if (!gid) return -1
  return dupeGroups.value.findIndex((g) => g.group_id === gid)
})

const canGoPrevGroup = computed(() => previewGroupIndex.value > 0)
const canGoNextGroup = computed(
  () =>
    previewGroupIndex.value >= 0 &&
    (previewGroupIndex.value < dupeGroups.value.length - 1 || dupesHasMore.value),
)

// Dialogs & busy state
const resolveDialogOpen = ref(false)
const pendingResolveGroup = ref<DupeGroupItem | null>(null)
const restoreAllDialogOpen = ref(false)
const restoreRememberIgnored = ref(false)
const purgeLoadedDialogOpen = ref(false)
const purgeAllDialogOpen = ref(false)
const purging = ref(false)

// Scan Library Modal state
const scanDialogOpen = ref(false)
const scanThreshold = ref(8)
const scanWindowValue = ref(5)
const scanWindowUnit = ref<'minutes' | 'hours'>('minutes')
const scanAccount = ref<string | null>(null)
const scanRespectIgnored = ref(true)
const scanRecomputeMissing = ref(false)
const scanRunning = ref(false)
const scanMode = ref<'preview' | 'apply'>('preview')
const scanPreview = ref<DupeScanResponse | null>(null)

const activeScanPreset = computed<'burst' | 'strict' | 'loose' | null>(() => {
  if (scanThreshold.value === 8 && scanWindowUnit.value === 'minutes' && scanWindowValue.value === 5) {
    return 'burst'
  }
  if (scanThreshold.value === 4 && scanWindowUnit.value === 'hours' && scanWindowValue.value === 24) {
    return 'strict'
  }
  if (scanThreshold.value === 12 && scanWindowUnit.value === 'minutes' && scanWindowValue.value === 2) {
    return 'loose'
  }
  return null
})

function applyScanPreset(preset: 'burst' | 'strict' | 'loose'): void {
  if (preset === 'burst') {
    scanThreshold.value = 8
    scanWindowValue.value = 5
    scanWindowUnit.value = 'minutes'
  } else if (preset === 'strict') {
    scanThreshold.value = 4
    scanWindowValue.value = 24
    scanWindowUnit.value = 'hours'
  } else {
    scanThreshold.value = 12
    scanWindowValue.value = 2
    scanWindowUnit.value = 'minutes'
  }
}

function openScanDialog(): void {
  scanPreview.value = null
  scanDialogOpen.value = true
}

watch(
  [scanThreshold, scanWindowValue, scanWindowUnit, scanAccount, scanRespectIgnored, scanRecomputeMissing],
  () => {
    scanPreview.value = null
  },
)

async function runLibraryScan(dryRun: boolean): Promise<void> {
  if (scanRunning.value) return
  const numWindow = Math.max(0, Number(scanWindowValue.value) || 0)
  const windowSeconds =
    scanWindowUnit.value === 'hours' ? Math.round(numWindow * 3600) : Math.round(numWindow * 60)
  scanRunning.value = true
  scanMode.value = dryRun ? 'preview' : 'apply'
  try {
    const res = await api.scanLibraryDupes({
      threshold: scanThreshold.value,
      window_seconds: windowSeconds,
      account: scanAccount.value,
      dry_run: dryRun,
      recompute_missing: scanRecomputeMissing.value,
      respect_ignored: scanRespectIgnored.value,
    })
    if (dryRun) {
      scanPreview.value = res
    } else {
      scanDialogOpen.value = false
      scanPreview.value = null
      notify(
        res.photos_quarantined > 0
          ? `Moved ${res.photos_quarantined.toLocaleString()} photo(s) across ${res.groups_found.toLocaleString()} group(s) into Dupes Review`
          : 'No new duplicate groups found to move',
        res.photos_quarantined > 0 ? 'success' : 'info',
      )
      await refreshDupes()
    }
  } catch (err) {
    notify(err instanceof Error ? err.message : 'Library duplicate scan failed', 'error')
  } finally {
    scanRunning.value = false
  }
}

const resolveDialogTitle = computed(() => {
  const g = pendingResolveGroup.value
  if (!g) return 'Apply selection?'
  const keepCount = getKeepCount(g)
  const purgeCount = g.members.length - keepCount
  if (keepCount === 0) return `Permanently delete all ${purgeCount} photos?`
  if (purgeCount === 0) return `Keep all ${keepCount} photos in /photos/?`
  return `Keep ${keepCount} and purge ${purgeCount} photo${purgeCount === 1 ? '' : 's'}?`
})

const anyConfirmDialogOpen = computed(
  () =>
    resolveDialogOpen.value ||
    scanDialogOpen.value ||
    restoreAllDialogOpen.value ||
    purgeLoadedDialogOpen.value ||
    purgeAllDialogOpen.value,
)

const sortOptions: { title: string; value: DupeSortOption }[] = [
  { title: 'Match closeness', value: 'closest' },
  { title: 'Group size', value: 'group_size' },
  { title: 'Date captured', value: 'captured' },
  { title: 'File size', value: 'size' },
]

const sortOrderTooltip = computed(() => {
  if (dupesSort.value === 'group_size') {
    return dupesOrder.value === 'desc'
      ? 'Largest burst groups first (click for Smallest first)'
      : 'Smallest groups first (click for Largest bursts first)'
  }
  if (dupesSort.value === 'captured') {
    return dupesOrder.value === 'desc'
      ? 'Newest captured first (click for Oldest first)'
      : 'Oldest captured first (click for Newest first)'
  }
  if (dupesSort.value === 'size') {
    return dupesOrder.value === 'desc'
      ? 'Largest quarantined size first (click for Smallest first)'
      : 'Smallest quarantined size first (click for Largest first)'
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
  { title: 'Standard (≤ 4)', value: 4 },
  { title: 'Burst (≤ 8)', value: 8 },
  { title: 'Loose (≤ 12)', value: 12 },
]

const accountFilterOptions = computed(() => {
  const names = new Set<string>()
  for (const acc of accounts.value) {
    names.add(acc.name)
  }
  for (const group of dupeGroups.value) {
    for (const member of group.members) {
      if (member.source_account) {
        names.add(member.source_account)
      }
    }
  }
  return [
    { title: 'All accounts', value: null as string | null },
    ...Array.from(names)
      .sort()
      .map((name) => ({ title: name, value: name })),
  ]
})

const loadedQuarantinedIds = computed(() =>
  dupeGroups.value.flatMap((g) => g.losers.map((l) => l.id)),
)

const loadedQuarantinedCount = computed(() => loadedQuarantinedIds.value.length)

const totalQuarantined = computed(
  () => status.value?.library.quarantined ?? dupesTotalQuarantined.value,
)

const hasActiveFilters = computed(
  () =>
    dupesAccountFilter.value !== null ||
    dupesMaxDistance.value !== null ||
    dupesMatchReason.value !== null,
)

const purgeBulkTargetCount = computed(() =>
  hasActiveFilters.value ? dupesTotalQuarantined.value : totalQuarantined.value,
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
  count: dupeGroups.value.length,
  estimateSize: () => (typeof window !== 'undefined' && window.innerWidth < 960 ? 960 : 580),
  overscan: 3,
  gap: 20,
  scrollMargin: listOffsetTop.value,
  getItemKey: (index: number) => dupeGroups.value[index]?.group_id ?? index,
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

function openPreview(group: DupeGroupItem, memberIdx = 0): void {
  previewGroup.value = group
  previewMemberIndex.value = Math.min(Math.max(0, memberIdx), Math.max(0, group.members.length - 1))
  previewOpen.value = true
}

function stepPreviewMember(delta: -1 | 1): void {
  const group = previewGroup.value
  if (!group || group.members.length <= 1) return
  const n = group.members.length
  previewMemberIndex.value = (previewMemberIndex.value + delta + n) % n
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
  if (infoDrawerOpen.value && previewMember.value) {
    void loadActiveMetadata(previewMember.value.id)
  }
}

function retryLoadActiveMetadata(): void {
  if (previewMember.value) {
    void loadActiveMetadata(previewMember.value.id, true)
  }
}

watch([previewOpen, infoDrawerOpen, previewMember], ([open, drawerOpen, item]) => {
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

async function navigatePreviewGroup(delta: -1 | 1): Promise<void> {
  const idx = previewGroupIndex.value
  if (idx < 0) return
  const targetIdx = idx + delta
  if (targetIdx < 0) return
  if (targetIdx >= dupeGroups.value.length) {
    if (!dupesHasMore.value || dupesLoadingMore.value) return
    await loadMoreDupes()
  }
  const nextGroup = dupeGroups.value[targetIdx]
  if (!nextGroup) return
  previewGroup.value = nextGroup
  previewMemberIndex.value = 0
  if (
    targetIdx >= dupeGroups.value.length - 4 &&
    dupesHasMore.value &&
    !dupesLoadingMore.value
  ) {
    loadMoreDupes()
  }
}

async function advanceLightboxAfterRemoval(removedIndex: number): Promise<void> {
  if (!previewOpen.value) return
  if (dupeGroups.value.length === 0 && dupesHasMore.value) {
    await loadMoreDupes()
  }
  if (dupeGroups.value.length === 0) {
    previewOpen.value = false
    previewGroup.value = null
    return
  }
  const nextIdx = Math.min(Math.max(0, removedIndex), dupeGroups.value.length - 1)
  previewGroup.value = dupeGroups.value[nextIdx]
  previewMemberIndex.value = 0
  if (
    nextIdx >= dupeGroups.value.length - 4 &&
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

  const group = previewGroup.value
  const member = previewMember.value

  if (e.key === 'i' || e.key === 'I') {
    e.preventDefault()
    toggleInfoDrawer()
    return
  }
  if (e.key === 'ArrowLeft') {
    if (canCycleMember.value) {
      e.preventDefault()
      stepPreviewMember(-1)
    }
    return
  }
  if (e.key === 'ArrowRight') {
    if (canCycleMember.value) {
      e.preventDefault()
      stepPreviewMember(1)
    }
    return
  }
  if (e.key === 'ArrowUp') {
    e.preventDefault()
    navigatePreviewGroup(-1)
    return
  }
  if (e.key === 'ArrowDown') {
    e.preventDefault()
    navigatePreviewGroup(1)
    return
  }

  if (group && e.key >= '1' && e.key <= '9') {
    const idx = Number(e.key) - 1
    if (idx < group.members.length) {
      e.preventDefault()
      previewMemberIndex.value = idx
    }
    return
  }

  if (!group || !member || purging.value) return

  if (e.key === ' ') {
    e.preventDefault()
    toggleMemberKeep(group, member.id)
  } else if (e.key === 'o' || e.key === 'O') {
    if (member.exists) {
      e.preventDefault()
      selectKeepOnly(group, member.id)
    }
  } else if (e.key === 'k' || e.key === 'K') {
    e.preventDefault()
    selectKeepAll(group)
  } else if (e.key === 'Enter') {
    e.preventDefault()
    executeResolveGroup(group, { advanceLightbox: true })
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
  if (!canCycleMember.value || e.touches.length !== 1) {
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
  if (!canCycleMember.value || e.touches.length > 0) return

  const endTouch = e.changedTouches[0]
  const endX = endTouch ? endTouch.clientX : lightboxTouchLastX
  const endY = endTouch ? endTouch.clientY : lightboxTouchLastY
  const deltaX = endX - lightboxTouchStartX
  const deltaY = endY - lightboxTouchStartY

  if (Math.abs(deltaX) >= LIGHTBOX_SWIPE_MIN_PX && Math.abs(deltaX) > Math.abs(deltaY) * 1.3) {
    stepPreviewMember(deltaX < 0 ? 1 : -1)
  }
}

function openResolveGroupDialog(group: DupeGroupItem): void {
  pendingResolveGroup.value = group
  resolveDialogOpen.value = true
}

async function executeResolveGroup(
  group: DupeGroupItem,
  options?: { advanceLightbox?: boolean },
): Promise<void> {
  if (purging.value) return
  const keepIds = getSelectedKeepIds(group)
  const keepSet = new Set(keepIds)
  const purgeIds = group.members.filter((m) => !keepSet.has(m.id)).map((m) => m.id)
  const removedIndex = dupeGroups.value.findIndex((g) => g.group_id === group.group_id)

  purging.value = true
  try {
    const res = await api.resolveDupeGroup(keepIds, purgeIds)
    removeDupeGroupLocally(group.group_id)
    const { [group.group_id]: _removed, ...restSelections } = groupKeepIds.value
    groupKeepIds.value = restSelections

    if (res.purged_ids.length === 0) {
      notify(`Kept all ${res.kept_ids.length} photos in /photos/`, 'success')
    } else if (res.kept_ids.length === 0) {
      notify(`Permanently purged all ${res.purged_ids.length} photos`, 'success')
    } else {
      notify(
        `Kept ${res.kept_ids.length} photo${res.kept_ids.length === 1 ? '' : 's'} and purged ${res.purged_ids.length}`,
        'success',
      )
    }

    if (options?.advanceLightbox) {
      await advanceLightboxAfterRemoval(removedIndex)
    } else if (dupeGroups.value.length === 0 && dupesHasMore.value) {
      await loadMoreDupes()
    }
    void loadStatus().catch(() => {})
  } catch (err) {
    notify(err instanceof Error ? err.message : 'Failed to apply group selection', 'error')
  } finally {
    purging.value = false
  }
}

async function confirmResolveGroup(): Promise<void> {
  const group = pendingResolveGroup.value
  if (!group) return
  resolveDialogOpen.value = false
  await executeResolveGroup(group)
}

function openRestoreAllDialog(): void {
  restoreRememberIgnored.value = false
  restoreAllDialogOpen.value = true
}

async function confirmRestoreAll(): Promise<void> {
  restoreAllDialogOpen.value = false
  purging.value = true
  try {
    const res = await api.restoreAllDupes({
      account: hasActiveFilters.value ? dupesAccountFilter.value : null,
      max_distance: hasActiveFilters.value ? dupesMaxDistance.value : null,
      match_reason: hasActiveFilters.value ? dupesMatchReason.value : null,
      include_group_siblings: true,
      remember_ignored_pairs: restoreRememberIgnored.value,
    })
    const label = hasActiveFilters.value ? 'filtered quarantined' : 'quarantined'
    const pairNote =
      res.remember_ignored_pairs && res.ignored_pairs_added > 0
        ? ' (remembered for future library scans)'
        : ''
    notify(
      `Restored ${res.restored_count.toLocaleString()} ${label} photo(s) to /photos/${pairNote}`,
      'success',
    )
    await refreshDupes()
  } catch (err) {
    notify(err instanceof Error ? err.message : 'Failed to restore duplicates', 'error')
  } finally {
    purging.value = false
  }
}

async function confirmPurgeLoaded(): Promise<void> {
  const ids = loadedQuarantinedIds.value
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
            include_group_siblings: true,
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

watch(
  virtualRows,
  (rows) => {
    const last = rows[rows.length - 1]
    if (!last) return
    if (
      last.index >= dupeGroups.value.length - 4 &&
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
