<template>
  <aside
    :class="[
      'lightbox-info-drawer',
      overlay ? 'lightbox-info-drawer--overlay' : 'lightbox-info-drawer--docked',
    ]"
    data-testid="lightbox-info-drawer"
    @touchstart.stop
    @touchmove.stop
    @touchend.stop
  >
    <!-- Sticky Drawer Header -->
    <div class="lightbox-info-header d-flex align-center justify-space-between ga-2 px-4 py-3">
      <div class="d-flex align-center ga-2 min-w-0">
        <v-icon icon="mdi-information-outline" size="18" color="primary" />
        <span class="text-subtitle-2 font-weight-bold text-white">Info</span>
        <v-chip
          v-if="sideBadge"
          size="x-small"
          :color="sideBadgeColor || 'secondary'"
          variant="tonal"
          data-testid="info-side-badge"
        >
          {{ sideBadge }}
        </v-chip>
        <v-chip
          v-if="metadata?.exif.favorited"
          size="x-small"
          color="amber"
          variant="tonal"
          prepend-icon="mdi-star"
          data-testid="info-favorite-chip"
        >
          Favorite
        </v-chip>
        <v-chip
          v-else-if="metadata?.exif.rating && metadata.exif.rating > 0"
          size="x-small"
          color="amber"
          variant="tonal"
          prepend-icon="mdi-star-outline"
          data-testid="info-rating-chip"
        >
          {{ metadata.exif.rating }} / 5
        </v-chip>
      </div>
      <v-btn
        icon="mdi-close"
        variant="text"
        size="x-small"
        color="white"
        aria-label="Close info panel"
        data-testid="lightbox-info-close-btn"
        @click="$emit('close')"
      />
    </div>

    <!-- Loading Indicator -->
    <v-progress-linear
      v-if="loading"
      indeterminate
      color="primary"
      height="2"
      data-testid="lightbox-info-loading"
    />

    <!-- Scrollable Body -->
    <div class="lightbox-info-body pa-4">
      <!-- Error Notice -->
      <v-alert
        v-if="error"
        type="warning"
        variant="tonal"
        density="compact"
        rounded="lg"
        class="mb-4"
        data-testid="lightbox-info-error"
      >
        <div class="d-flex align-center justify-space-between ga-2">
          <span class="text-caption">{{ error }}</span>
          <v-btn size="x-small" variant="text" @click="$emit('retry')">Retry</v-btn>
        </div>
      </v-alert>

      <!-- Caption / Description -->
      <section
        v-if="metadata?.exif.description"
        class="lightbox-info-section mb-4"
        data-testid="info-caption-section"
      >
        <div class="lightbox-info-label mb-1">Caption</div>
        <div class="lightbox-info-caption" data-testid="info-caption-text">
          {{ metadata.exif.description }}
        </div>
      </section>

      <!-- People & Keywords -->
      <section
        v-if="peopleList.length > 0 || extraKeywords.length > 0"
        class="lightbox-info-section mb-4"
        data-testid="info-people-section"
      >
        <template v-if="peopleList.length > 0">
          <div class="lightbox-info-label mb-2">
            People ({{ peopleList.length }})
          </div>
          <div class="d-flex flex-wrap ga-1 mb-3" data-testid="info-people-list">
            <v-chip
              v-for="person in peopleList"
              :key="person"
              size="small"
              variant="tonal"
              color="primary"
              prepend-icon="mdi-account-outline"
              :data-testid="`info-person-${person}`"
            >
              {{ person }}
            </v-chip>
          </div>
        </template>

        <template v-if="extraKeywords.length > 0">
          <div class="lightbox-info-label mb-2">Keywords</div>
          <div class="d-flex flex-wrap ga-1" data-testid="info-keywords-list">
            <v-chip
              v-for="kw in extraKeywords"
              :key="kw"
              size="x-small"
              variant="outlined"
              color="secondary"
              prepend-icon="mdi-tag-outline"
            >
              {{ kw }}
            </v-chip>
          </div>
        </template>
      </section>

      <!-- Details (Date, File, Video, Live Photo) -->
      <section class="lightbox-info-section mb-4" data-testid="info-details-section">
        <div class="lightbox-info-label mb-2">Details</div>

        <!-- Capture Date -->
        <div class="lightbox-info-row">
          <v-icon icon="mdi-calendar-clock" size="18" class="lightbox-info-icon" />
          <div class="min-w-0 flex-grow-1">
            <div class="text-body-2 font-weight-medium text-white" data-testid="info-capture-date">
              {{ formattedCaptureDate }}
            </div>
            <div class="text-caption lightbox-info-muted">
              <span v-if="metadata?.exif.timezone_offset">
                Timezone {{ metadata.exif.timezone_offset }}
              </span>
              <span v-else-if="item.capture_date">Captured timestamp</span>
              <span v-else>No capture timestamp in EXIF or Takeout JSON</span>
            </div>
          </div>
        </div>

        <!-- File & Resolution -->
        <div class="lightbox-info-row">
          <v-icon
            :icon="itemMediaType === 'video' ? 'mdi-movie-outline' : 'mdi-image-outline'"
            size="18"
            class="lightbox-info-icon"
          />
          <div class="min-w-0 flex-grow-1">
            <div class="d-flex flex-wrap align-center ga-1">
              <span
                class="text-body-2 font-weight-medium text-white text-break"
                data-testid="info-filename"
              >
                {{ item.original_filename }}
              </span>
              <v-chip
                v-if="fileFormatBadge"
                size="x-small"
                variant="tonal"
                color="secondary"
                class="text-uppercase"
                data-testid="info-format-chip"
              >
                {{ fileFormatBadge }}
              </v-chip>
            </div>
            <div class="text-caption lightbox-info-muted" data-testid="info-dimensions-size">
              <span v-if="resolvedWidth && resolvedHeight">
                {{ resolvedWidth }} × {{ resolvedHeight }}
                <template v-if="megapixelsLabel"> · {{ megapixelsLabel }}</template>
                ·
              </span>
              {{ formatBytes(resolvedFileSize) }}
              <template v-if="metadata?.exif.color_space">
                · {{ metadata.exif.color_space }}
              </template>
            </div>
          </div>
        </div>

        <!-- Video Specs -->
        <div v-if="hasVideoSpecs" class="lightbox-info-row" data-testid="info-video-specs">
          <v-icon icon="mdi-filmstrip" size="18" class="lightbox-info-icon" />
          <div class="min-w-0 flex-grow-1">
            <div class="text-body-2 font-weight-medium text-white">
              {{ videoHeadline }}
            </div>
            <div v-if="videoSubline" class="text-caption lightbox-info-muted">
              {{ videoSubline }}
            </div>
          </div>
        </div>

        <!-- Live Photo Companion -->
        <div v-if="liveVideoInfo" class="lightbox-info-row" data-testid="info-live-photo-row">
          <v-icon icon="mdi-motion-play-outline" size="18" class="lightbox-info-icon" />
          <div class="min-w-0 flex-grow-1">
            <div class="text-body-2 font-weight-medium text-white">
              Live Photo companion video
            </div>
            <div class="text-caption lightbox-info-muted text-break">
              {{ liveVideoInfo.filename }}
              <template v-if="liveVideoInfo.file_size">
                · {{ formatBytes(liveVideoInfo.file_size) }}
              </template>
            </div>
          </div>
        </div>
      </section>

      <!-- Camera & Exposure -->
      <section
        v-if="hasCameraInfo"
        class="lightbox-info-section mb-4"
        data-testid="info-camera-section"
      >
        <div class="lightbox-info-label mb-2">Camera &amp; Exposure</div>

        <div class="lightbox-info-row">
          <v-icon icon="mdi-camera-outline" size="18" class="lightbox-info-icon" />
          <div class="min-w-0 flex-grow-1">
            <div
              v-if="cameraDisplayName"
              class="text-body-2 font-weight-medium text-white"
              data-testid="info-camera-name"
            >
              {{ cameraDisplayName }}
            </div>
            <div
              v-if="metadata?.exif.lens_model"
              class="text-caption lightbox-info-muted"
              data-testid="info-lens-model"
            >
              {{ metadata.exif.lens_model }}
            </div>
            <div
              v-if="exposurePills.length > 0"
              class="d-flex flex-wrap ga-1 mt-2"
              data-testid="info-exposure-pills"
            >
              <span
                v-for="pill in exposurePills"
                :key="pill"
                class="lightbox-exposure-pill"
              >
                {{ pill }}
              </span>
            </div>
            <div
              v-if="extraCameraDetails.length > 0"
              class="text-caption lightbox-info-muted mt-2"
              data-testid="info-camera-extras"
            >
              {{ extraCameraDetails.join(' · ') }}
            </div>
          </div>
        </div>
      </section>

      <!-- Location / GPS -->
      <section
        v-if="gpsInfo"
        class="lightbox-info-section mb-4"
        data-testid="info-location-section"
      >
        <div class="lightbox-info-label mb-2">Location</div>

        <div class="lightbox-info-row">
          <v-icon icon="mdi-map-marker-outline" size="18" color="success" class="lightbox-info-icon" />
          <div class="min-w-0 flex-grow-1">
            <div class="text-body-2 font-weight-medium text-white mono-code" data-testid="info-gps-coords">
              {{ gpsCoordsLabel }}
            </div>
            <div v-if="gpsInfo.altitude !== null" class="text-caption lightbox-info-muted">
              Altitude: {{ gpsInfo.altitude }} m
            </div>
            <div class="d-flex flex-wrap align-center ga-2 mt-2">
              <v-btn
                :href="gpsInfo.maps_url"
                target="_blank"
                rel="noopener noreferrer"
                size="x-small"
                variant="tonal"
                color="success"
                prepend-icon="mdi-map-outline"
                append-icon="mdi-open-in-new"
                data-testid="info-gps-maps-btn"
              >
                Google Maps
              </v-btn>
              <v-btn
                size="x-small"
                variant="text"
                color="white"
                prepend-icon="mdi-content-copy"
                data-testid="info-gps-copy-btn"
                @click="copyText(gpsCoordsLabel, 'GPS coordinates')"
              >
                Copy
              </v-btn>
            </div>
          </div>
        </div>
      </section>

      <!-- Archive & Integrity (PhotoUnbox DB) -->
      <section class="lightbox-info-section" data-testid="info-archive-section">
        <div class="lightbox-info-label mb-2">Archive &amp; Sync</div>

        <div class="lightbox-info-kv-grid">
          <div class="lightbox-info-kv">
            <span class="lightbox-info-kv-key">Account</span>
            <v-chip size="x-small" variant="tonal" color="primary" data-testid="info-account-chip">
              {{ item.source_account }}
            </v-chip>
          </div>

          <div class="lightbox-info-kv">
            <span class="lightbox-info-kv-key">Export Batch</span>
            <code class="mono-code text-caption text-white text-break" data-testid="info-batch-id">
              {{ item.export_batch_id }}
            </code>
          </div>

          <div class="lightbox-info-kv">
            <span class="lightbox-info-kv-key">Synced</span>
            <span class="text-caption text-white">{{ formatDateTime(item.processed_at) }}</span>
          </div>

          <div v-if="item.is_edited" class="lightbox-info-kv">
            <span class="lightbox-info-kv-key">Variant</span>
            <v-chip size="x-small" variant="tonal" color="info">Google Photos Edit</v-chip>
          </div>
        </div>

        <!-- Library Path -->
        <div class="mt-3">
          <div class="d-flex align-center justify-space-between ga-1 mb-1">
            <span class="lightbox-info-kv-key">Library Path</span>
            <v-btn
              size="x-small"
              variant="text"
              color="white"
              prepend-icon="mdi-content-copy"
              data-testid="info-copy-path-btn"
              @click="copyText(item.dest_path, 'Library path')"
            >
              Copy
            </v-btn>
          </div>
          <code class="lightbox-info-code-box mono-code" data-testid="info-dest-path">
            {{ item.dest_path }}
          </code>
        </div>

        <!-- Technical Hashes -->
        <div v-if="metadata?.record" class="mt-3">
          <div class="lightbox-info-kv-key mb-1">Integrity Hashes</div>
          <div class="d-flex flex-column ga-1">
            <div class="d-flex align-center justify-space-between ga-2 lightbox-hash-row">
              <span class="text-caption lightbox-info-muted flex-shrink-0">Raw SHA-256</span>
              <div class="d-flex align-center ga-1 min-w-0">
                <code class="mono-code text-caption text-white text-truncate" data-testid="info-raw-sha">
                  {{ metadata.record.raw_sha256.slice(0, 16) }}…
                </code>
                <v-btn
                  icon
                  size="x-small"
                  variant="text"
                  color="white"
                  aria-label="Copy raw SHA-256"
                  @click="copyText(metadata.record.raw_sha256, 'Raw SHA-256')"
                >
                  <v-icon icon="mdi-content-copy" size="14" />
                </v-btn>
              </div>
            </div>

            <div
              v-if="metadata.record.phash"
              class="d-flex align-center justify-space-between ga-2 lightbox-hash-row"
            >
              <span class="text-caption lightbox-info-muted flex-shrink-0">Perceptual pHash</span>
              <code class="mono-code text-caption text-white" data-testid="info-phash">
                {{ metadata.record.phash }}
              </code>
            </div>
          </div>
        </div>
      </section>
    </div>
  </aside>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import {
  formatBytes,
  formatDateTime,
  type LibraryMediaItem,
  type MediaMetadataResponse,
  type MediaSummaryItem,
} from '../api/client'
import { useNotifications } from '../composables/useNotifications'

type LightboxInfoItem = LibraryMediaItem | MediaSummaryItem

const props = defineProps<{
  item: LightboxInfoItem
  metadata: MediaMetadataResponse | null
  loading: boolean
  error: string | null
  overlay?: boolean
  sideBadge?: string | null
  sideBadgeColor?: string | null
}>()

defineEmits<{
  (e: 'close'): void
  (e: 'retry'): void
}>()

const { notify } = useNotifications()

const peopleList = computed(() => props.metadata?.exif.people ?? [])

const extraKeywords = computed(() => {
  const kws = props.metadata?.exif.keywords ?? []
  if (!kws.length) return []
  const peopleSet = new Set(peopleList.value.map((p) => p.toLowerCase()))
  return kws.filter((k) => !peopleSet.has(k.toLowerCase()))
})

const formattedCaptureDate = computed(() => {
  const iso = props.item.capture_date || props.metadata?.exif.capture_date_utc
  if (!iso) return 'Unknown date'
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return iso
  return d.toLocaleString(undefined, {
    weekday: 'short',
    year: 'numeric',
    month: 'short',
    day: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
  })
})

const resolvedWidth = computed(() => props.metadata?.record.width ?? props.item.width)
const resolvedHeight = computed(() => props.metadata?.record.height ?? props.item.height)
const resolvedFileSize = computed(() => props.metadata?.record.file_size ?? props.item.file_size)

const megapixelsLabel = computed(() => {
  const mp =
    props.metadata?.exif.megapixels ??
    (resolvedWidth.value && resolvedHeight.value
      ? Math.round(((resolvedWidth.value * resolvedHeight.value) / 1_000_000) * 100) / 100
      : null)
  if (mp == null || mp <= 0) return ''
  return mp >= 10 ? `${mp.toFixed(1)} MP` : `${mp.toFixed(2).replace(/\.?0+$/, '')} MP`
})

const fileFormatBadge = computed(() => {
  if (props.metadata?.exif.file_type) return props.metadata.exif.file_type
  const ext = props.item.original_filename.split('.').pop()
  return ext && ext.length <= 5 ? ext.toUpperCase() : null
})

const itemMediaType = computed(() => ('media_type' in props.item ? props.item.media_type : 'image'))

const liveVideoInfo = computed(() => {
  if (props.metadata?.record.live_video) return props.metadata.record.live_video
  if (
    'live_video_filename' in props.item &&
    props.item.live_video_filename &&
    props.item.live_video_id !== null
  ) {
    return {
      id: props.item.live_video_id,
      filename: props.item.live_video_filename,
      dest_path: '',
      file_size: 0,
      file_url: props.item.live_video_url || '',
    }
  }
  return null
})

function formatVideoDuration(sec: number): string {
  const total = Math.max(0, Math.round(sec))
  const h = Math.floor(total / 3600)
  const m = Math.floor((total % 3600) / 60)
  const s = total % 60
  if (h > 0) {
    return `${h}:${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}`
  }
  return `${m}:${String(s).padStart(2, '0')}`
}

const hasVideoSpecs = computed(() => {
  const ex = props.metadata?.exif
  if (!ex || itemMediaType.value !== 'video') return false
  return Boolean(
    ex.duration_seconds != null ||
      ex.frame_rate != null ||
      ex.video_codec ||
      ex.audio_codec ||
      ex.bitrate_bps != null,
  )
})

const videoHeadline = computed(() => {
  const ex = props.metadata?.exif
  if (!ex) return ''
  const parts: string[] = []
  if (ex.duration_seconds != null) parts.push(formatVideoDuration(ex.duration_seconds))
  if (ex.frame_rate != null) {
    const fps = Number.isInteger(ex.frame_rate) ? String(ex.frame_rate) : ex.frame_rate.toFixed(2).replace(/\.?0+$/, '')
    parts.push(`${fps} fps`)
  }
  if (ex.bitrate_bps != null && ex.bitrate_bps > 0) {
    const mbps = ex.bitrate_bps / 1_000_000
    parts.push(mbps >= 1 ? `${mbps.toFixed(1)} Mbps` : `${Math.round(ex.bitrate_bps / 1000)} kbps`)
  }
  return parts.join(' · ') || 'Video stream'
})

const videoSubline = computed(() => {
  const ex = props.metadata?.exif
  if (!ex) return ''
  const parts: string[] = []
  if (ex.video_codec) parts.push(`Video: ${ex.video_codec}`)
  if (ex.audio_codec) parts.push(`Audio: ${ex.audio_codec}`)
  return parts.join(' · ')
})

const cameraDisplayName = computed(() => {
  const make = props.metadata?.exif.camera_make?.trim() || ''
  const model = props.metadata?.exif.camera_model?.trim() || ''
  if (!make && !model) return ''
  if (!make) return model
  if (!model) return make
  if (model.toLowerCase().startsWith(make.toLowerCase())) return model
  return `${make} ${model}`
})

const exposurePills = computed(() => {
  const ex = props.metadata?.exif
  if (!ex) return []
  const pills: string[] = []
  if (ex.aperture != null) {
    const f = Number(ex.aperture).toFixed(1).replace(/\.0$/, '')
    pills.push(`ƒ/${f}`)
  }
  if (ex.shutter_speed) {
    pills.push(ex.shutter_speed)
  }
  if (ex.focal_length_mm != null) {
    const fl = Number(ex.focal_length_mm).toFixed(1).replace(/\.0$/, '')
    const eq =
      ex.focal_length_35mm && Math.round(ex.focal_length_mm) !== ex.focal_length_35mm
        ? ` (${ex.focal_length_35mm} mm eq)`
        : ''
    pills.push(`${fl} mm${eq}`)
  } else if (ex.focal_length_35mm) {
    pills.push(`${ex.focal_length_35mm} mm`)
  }
  if (ex.iso != null) {
    pills.push(`ISO ${ex.iso}`)
  }
  if (ex.exposure_bias != null && ex.exposure_bias !== 0) {
    const sign = ex.exposure_bias > 0 ? '+' : ''
    pills.push(`${sign}${ex.exposure_bias} EV`)
  }
  return pills
})

const extraCameraDetails = computed(() => {
  const ex = props.metadata?.exif
  if (!ex) return []
  const parts: string[] = []
  if (ex.flash) parts.push(`Flash: ${ex.flash}`)
  if (ex.white_balance) parts.push(`WB: ${ex.white_balance}`)
  if (ex.software) parts.push(ex.software)
  return parts
})

const hasCameraInfo = computed(() =>
  Boolean(
    cameraDisplayName.value ||
      props.metadata?.exif.lens_model ||
      exposurePills.value.length > 0 ||
      extraCameraDetails.value.length > 0,
  ),
)

const gpsInfo = computed(() => props.metadata?.exif.gps ?? null)

const gpsCoordsLabel = computed(() => {
  if (!gpsInfo.value) return ''
  return `${gpsInfo.value.latitude.toFixed(5)}, ${gpsInfo.value.longitude.toFixed(5)}`
})

async function copyText(value: string, label: string): Promise<void> {
  try {
    await navigator.clipboard.writeText(value)
    notify(`Copied ${label} to clipboard`, 'info')
  } catch {
    notify(`Could not copy ${label}`, 'warning')
  }
}
</script>
