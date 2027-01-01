export interface AuthUser {
  sub: string
  email: string
  name: string
  picture: string | null
}

export interface AuthMeResponse {
  auth_enabled: boolean
  authenticated: boolean
  user: AuthUser | null
}

export type ActiveRunPhase =
  | 'starting'
  | 'discovering'
  | 'downloading'
  | 'extracting'
  | 'downloading_and_extracting'
  | 'processing'
  | 'cleaning_up'
  | string

export interface TransferStageProgress {
  status: 'waiting' | 'active' | 'completed' | string
  items_done: number
  items_total: number
  active_count: number
  active_items: string[]
  bytes_done: number
  bytes_total: number
  percent: number | null
  speed_bps: number | null
  detail: string | null
}

export interface ActiveRunStages {
  downloading?: TransferStageProgress
  extracting?: TransferStageProgress
}

export interface ActiveRunProgress {
  phase: ActiveRunPhase
  account: string | null
  batch_id: string | null
  batch_index: number
  total_batches: number
  current_item: string | null
  items_done: number
  items_total: number
  bytes_done: number
  bytes_total: number
  percent: number | null
  detail: string | null
  stages?: ActiveRunStages | null
}

export interface ActiveRunInfo {
  run_id: number | null
  trigger: string
  dry_run: boolean
  account_filter: string | null
  local_only: boolean
  started_at: string
  cancelling?: boolean
  progress?: ActiveRunProgress | null
  summary?: RunSummaryMetrics | null
}

export interface LibraryStats {
  active: number
  quarantined: number
  superseded?: number
  purged: number
  total: number
  active_bytes?: number
  quarantined_bytes?: number
  superseded_bytes?: number
  purged_bytes?: number
  reclaimed_bytes?: number
}

export interface AccountStorageItem {
  account: string
  count: number
  bytes: number
}

export interface VolumeDiskUsage {
  id: 'photos' | 'staging' | 'dupes_review' | 'data' | 'backups' | string
  label: string
  path: string
  exists: boolean
  fs_group: number | null
  total_bytes: number | null
  used_bytes: number | null
  free_bytes: number | null
  used_percent: number | null
  status: 'ok' | 'warning' | 'critical' | 'unknown' | string
}

export interface StorageTelemetry {
  by_account: AccountStorageItem[]
  db_size_bytes: number
  disk_space_multiplier: number
  staging_max_archive_bytes: number | null
  volumes: VolumeDiskUsage[]
}

export type EditPolicy = 'prefer_skip' | 'prefer_quarantine' | 'keep_both'

export interface AppConfigSummary {
  oauth_configured: boolean
  oauth_redirect_uri: string
  auth_enabled?: boolean
  base_url: string
  google_drive_scope: string
  schedule_cron: string
  backup_dir?: string
  backup_cron?: string
  backup_retention_count?: number
  dry_run_default: boolean
  delete_from_drive: boolean
  keep_staging_zips?: boolean
  download_workers?: number
  extract_workers?: number
  skip_trashed: boolean
  purge_trashed_from_library: boolean
  enable_phash_dedupe: boolean
  phash_threshold: number
  phash_window_hours: number
  edit_policy?: EditPolicy | string
  run_log_retention_days?: number
  stale_export_alert_days?: number
  tz: string
}

export interface ConfigItem {
  env: string
  label: string
  value: string
  default_value: string
  is_custom: boolean
  value_type: 'boolean' | 'secret' | 'code' | 'text' | string
  bool_value: boolean | null
  description: string
}

export interface ConfigSection {
  id: string
  title: string
  icon: string
  items: ConfigItem[]
}

export interface PublicConfigResponse {
  version: string
  oauth_redirect_uri: string
  ntfy_enabled?: boolean
  webhook_enabled?: boolean
  notifications_enabled?: boolean
  sections: ConfigSection[]
}

export interface BackupFileItem {
  filename: string
  size_bytes: number
  created_at: string
}

export interface BackupsListResponse {
  backup_dir: string
  backup_cron: string
  retention_count: number
  next_scheduled_backup: string | null
  backups: BackupFileItem[]
}

export interface BackupCreateResponse {
  backup: BackupFileItem
  pruned_count: number
  backups: BackupFileItem[]
}

export interface BackupDeleteResponse {
  deleted: string
  backups: BackupFileItem[]
}

export interface StatusResponse {
  version: string
  running: boolean
  active_run: ActiveRunInfo | null
  next_scheduled_run: string | null
  next_scheduled_backup?: string | null
  library: LibraryStats
  storage?: StorageTelemetry
  accounts_count: number
  config: AppConfigSummary
  logs: string[]
}

export interface AccountItem {
  id: number
  name: string
  email: string | null
  drive_folder: string
  enabled: boolean
  status: 'healthy' | 'needs_reauth' | 'error' | string
  last_error: string | null
  last_sync_at: string | null
  last_export_at?: string | null
  days_since_export?: number | null
  stale_export?: boolean
  completed_batches_count?: number
  scopes: string[]
  needs_scope_upgrade?: boolean
  created_at: string | null
  updated_at: string | null
}

export interface ResetAccountBatchesResponse {
  account_id: number
  account_name: string
  batch_id: string | null
  cleared_count: number
  account: AccountItem
  drive_status: AccountDriveStatus | null
}

export interface DriveQuotaInfo {
  limit_bytes: number | null
  usage_bytes: number | null
  drive_bytes: number | null
  trash_bytes: number | null
  free_bytes: number | null
  used_percent: number | null
  status: 'ok' | 'warning' | 'critical' | 'unlimited' | 'unknown' | string
}

export interface DriveFolderInfo {
  path: string
  found: boolean
  total_files: number
  total_bytes: number
  zip_count: number
  zip_bytes: number
}

export interface DriveBatchesSummary {
  pending_batches: number
  pending_bytes: number
  ready_batches: number
  settling_batches: number
  incomplete_batches: number
  completed_batches: number
}

export interface DriveBatchInfo {
  batch_id: string
  state: 'ready' | 'settling' | 'incomplete' | 'completed' | string
  parts_count: number
  part_numbers: number[]
  total_bytes: number
  newest_modified_at: string | null
  settle_remaining_seconds: number | null
}

export interface AccountDriveStatus {
  account_id: number | null
  account_name: string
  ok: boolean
  error: string | null
  error_kind: 'needs_reauth' | 'error' | null | string
  checked_at: string
  quota: DriveQuotaInfo | null
  folder: DriveFolderInfo | null
  summary: DriveBatchesSummary | null
  batches: DriveBatchInfo[]
}

export interface RunSummaryMetrics {
  accounts_count?: number
  batches_processed?: number
  batches_skipped?: number
  total_files?: number
  new_imported?: number
  restored_missing?: number
  metadata_merged?: number
  metadata_warnings?: number
  gps_written?: number
  exact_dupes_skipped_same_account?: number
  exact_dupes_skipped_cross_account?: number
  phash_dupes_quarantined?: number
  phash_upgrades_replaced?: number
  edits_superseded_skipped?: number
  edits_upgraded_replaced?: number
  errors?: number
  unmatched_json?: number
}

export interface SyncRunItem {
  id: number
  trigger: string
  dry_run: boolean
  account_filter: string | null
  local_only: boolean
  status: string
  started_at: string
  finished_at: string | null
  summary: RunSummaryMetrics
  error_message: string | null
  has_log?: boolean
  log_size_bytes?: number | null
  progress?: ActiveRunProgress | null
}

export interface GetRunsOptions {
  limit?: number
  statuses?: string[]
  started_after?: string | null
  started_before?: string | null
}

export interface RunsListResponse {
  runs: SyncRunItem[]
  total?: number
}

export interface RunStatusOption {
  title: string
  value: string
}

export const RUN_STATUS_OPTIONS: RunStatusOption[] = [
  { title: 'completed', value: 'completed' },
  { title: 'up_to_date', value: 'up_to_date' },
  { title: 'skipped', value: 'skipped' },
  { title: 'running', value: 'running' },
  { title: 'completed_with_errors', value: 'completed_with_errors' },
  { title: 'failed', value: 'failed' },
  { title: 'cancelled', value: 'cancelled' },
  { title: 'interrupted', value: 'interrupted' },
]

export interface RunLogsResponse {
  run_id: number
  content: string
  size_bytes: number
  truncated: boolean
  running: boolean
}

export interface MediaSummaryItem {
  id: number
  original_filename: string
  dest_path: string
  filename: string
  exists: boolean
  width: number | null
  height: number | null
  file_size: number
  has_gps: boolean
  has_description: boolean
  capture_date: string | null
  source_account: string
  export_batch_id: string
  processed_at: string
  status: string
  hamming_distance: number | null
  is_edited?: boolean
  edit_rank?: number
  base_stem?: string | null
  match_reason?: string | null
  thumb_url: string | null
}

export type DupeMatchReasonFilter = 'phash' | 'google_edit' | null

export interface DupePairItem {
  loser: MediaSummaryItem
  winner: MediaSummaryItem | null
  hamming_distance: number | null
  match_reason?: 'phash' | 'google_edit' | string
}

export interface DupeGroupMember extends MediaSummaryItem {
  is_winner: boolean
  distance: number | null
}

export interface DupeGroupItem {
  group_id: string
  member_count: number
  quarantined_count: number
  min_distance: number | null
  max_distance: number | null
  match_reasons: string[]
  capture_date: string | null
  total_quarantined_bytes: number
  winner: MediaSummaryItem | null
  losers: MediaSummaryItem[]
  members: DupeGroupMember[]
}

export type DupeSortOption = 'closest' | 'group_size' | 'captured' | 'size'
export type DupeSortOrder = 'asc' | 'desc'

export interface DupesQueryParams {
  page?: number
  page_size?: number
  offset?: number
  account?: string | null
  max_distance?: number | null
  match_reason?: DupeMatchReasonFilter
  sort?: DupeSortOption
  order?: DupeSortOrder
}

export interface DupesPageResponse {
  count: number
  total: number
  page: number
  page_size: number
  offset: number
  has_more: boolean
  total_pages: number
  sort: DupeSortOption
  order: DupeSortOrder
  dupes: DupePairItem[]
}

export interface DupeGroupsPageResponse {
  count: number
  total: number
  total_groups: number
  total_quarantined: number
  page: number
  page_size: number
  offset: number
  has_more: boolean
  total_pages: number
  sort: DupeSortOption
  order: DupeSortOrder
  groups: DupeGroupItem[]
}

export interface ResolveDupeGroupResponse {
  resolved: boolean
  kept_ids: number[]
  promoted_ids: number[]
  purged_ids: number[]
  ignored_pairs_added: number
  restored_paths: Record<string, string>
}

export interface DupeScanSampleMember {
  id: number
  filename: string
  source_account: string
  width: number | null
  height: number | null
  file_size: number
  distance: number
  is_winner: boolean
  thumb_url: string
}

export interface DupeScanSampleGroup {
  winner_id: number
  winner_filename: string
  winner_account: string
  capture_date: string | null
  size: number
  min_distance: number
  max_distance: number
  members: DupeScanSampleMember[]
}

export interface DupeScanResponse {
  dry_run: boolean
  threshold: number
  window_seconds: number
  account_filter: string | null
  respect_ignored: boolean
  scanned_active_photos: number
  eligible_with_phash: number
  missing_phash_count: number
  phashes_computed: number
  ignored_pairs_skipped: number
  groups_found: number
  total_photos_in_groups: number
  photos_quarantined: number
  largest_group_size: number
  metadata_rescued: number
  errors: number
  group_size_breakdown: Record<string, number>
  distance_histogram: Record<string, number>
  sample_groups: DupeScanSampleGroup[]
}

export type LibraryMediaTypeFilter = 'all' | 'photo' | 'video'
export type LibrarySortOption = 'newest' | 'oldest'

export interface LibraryTimelineBucket {
  key: string
  year: number | null
  month: number | null
  label: string
  count: number
  offset: number
}

export interface LibraryTimelineYear {
  year: number
  count: number
  offset: number
}

export interface LibraryTimelineResponse {
  total: number
  sort: LibrarySortOption
  buckets: LibraryTimelineBucket[]
  years: LibraryTimelineYear[]
}

export interface LibraryMediaItem {
  id: number
  original_filename: string
  dest_path: string
  filename: string
  exists: boolean
  media_type: 'image' | 'video'
  width: number | null
  height: number | null
  file_size: number
  has_gps: boolean
  has_description: boolean
  capture_date: string | null
  capture_epoch: number | null
  month_key: string
  day_key: string
  source_account: string
  export_batch_id: string
  processed_at: string
  is_edited: boolean
  thumb_url: string | null
  file_url: string | null
  live_video_id: number | null
  live_video_filename: string | null
  live_video_url: string | null
}

export interface LibraryQueryParams {
  offset?: number
  limit?: number
  account?: string | null
  media_type?: LibraryMediaTypeFilter
  search?: string | null
  sort?: LibrarySortOption
}

export interface LibraryMediaResponse {
  total: number
  offset: number
  limit: number
  has_more: boolean
  sort: LibrarySortOption
  items: LibraryMediaItem[]
}

export interface LibraryPurgeResponse {
  purged_count: number
  purged_ids: number[]
  purged_live_video_ids: number[]
  purged_live_videos_count: number
}

export interface MediaGpsCoordinates {
  latitude: number
  longitude: number
  altitude: number | null
  maps_url: string
}

export interface MediaLiveVideoInfo {
  id: number
  filename: string
  dest_path: string
  file_size: number
  file_url: string
}

export interface MediaMetadataRecord {
  id: number
  original_filename: string
  filename: string
  dest_path: string
  media_type: 'image' | 'video'
  status: string
  file_size: number
  width: number | null
  height: number | null
  has_gps: boolean
  has_description: boolean
  capture_date: string | null
  capture_epoch: number | null
  source_account: string
  export_batch_id: string
  processed_at: string
  is_edited: boolean
  edit_rank: number
  base_stem: string | null
  match_reason: string | null
  raw_sha256: string
  final_sha256: string | null
  phash: string | null
  file_url: string | null
  live_video: MediaLiveVideoInfo | null
}

export interface MediaExifDetails {
  exif_available: boolean
  capture_date_utc: string | null
  capture_date_raw: string | null
  timezone_offset: string | null
  gps: MediaGpsCoordinates | null
  description: string | null
  rating: number | null
  favorited: boolean
  people: string[]
  keywords: string[]
  width: number | null
  height: number | null
  megapixels: number | null
  file_type: string | null
  mime_type: string | null
  orientation: number | null
  color_space: string | null
  camera_make: string | null
  camera_model: string | null
  lens_model: string | null
  software: string | null
  focal_length_mm: number | null
  focal_length_35mm: number | null
  aperture: number | null
  exposure_time: number | null
  shutter_speed: string | null
  iso: number | null
  exposure_bias: number | null
  flash: string | null
  white_balance: string | null
  duration_seconds: number | null
  frame_rate: number | null
  video_codec: string | null
  audio_codec: string | null
  bitrate_bps: number | null
}

export interface MediaMetadataResponse {
  record: MediaMetadataRecord
  exif: MediaExifDetails
}

let unauthorizedHandler: (() => void) | null = null

export function setUnauthorizedHandler(handler: (() => void) | null): void {
  unauthorizedHandler = handler
}

async function request<T>(url: string, init?: RequestInit): Promise<T> {
  const resp = await fetch(url, {
    credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json' },
    ...init,
  })
  const data = await resp.json().catch(() => ({}))
  if (!resp.ok) {
    if (resp.status === 401 && url !== '/api/auth/me' && unauthorizedHandler) {
      unauthorizedHandler()
    }
    const detail = typeof data?.detail === 'string' ? data.detail : `HTTP ${resp.status}`
    throw new Error(detail)
  }
  return data as T
}

export const api = {
  getAuthMe(): Promise<AuthMeResponse> {
    return request<AuthMeResponse>('/api/auth/me')
  },

  logout(): Promise<{ signed_out: boolean }> {
    return request<{ signed_out: boolean }>('/auth/logout', {
      method: 'POST',
    })
  },

  logoutAll(): Promise<{ signed_out: boolean; revoked_all: boolean; session_epoch: number }> {
    return request<{ signed_out: boolean; revoked_all: boolean; session_epoch: number }>(
      '/auth/logout-all',
      {
        method: 'POST',
      },
    )
  },

  getStatus(logLines = 150): Promise<StatusResponse> {
    return request<StatusResponse>(`/api/status?log_lines=${logLines}`)
  },

  getConfig(): Promise<PublicConfigResponse> {
    return request<PublicConfigResponse>('/api/config')
  },

  getBackups(): Promise<BackupsListResponse> {
    return request<BackupsListResponse>('/api/backups')
  },

  createDbBackup(): Promise<BackupCreateResponse> {
    return request<BackupCreateResponse>('/api/backup/db', {
      method: 'POST',
    })
  },

  deleteDbBackup(filename: string): Promise<BackupDeleteResponse> {
    return request<BackupDeleteResponse>(`/api/backups/${encodeURIComponent(filename)}`, {
      method: 'DELETE',
    })
  },

  sendTestNotification(): Promise<{ ok: boolean; message: string }> {
    return request<{ ok: boolean; message: string }>('/api/notifications/test', {
      method: 'POST',
    })
  },

  getAccounts(): Promise<{ accounts: AccountItem[] }> {
    return request<{ accounts: AccountItem[] }>('/api/accounts')
  },

  getAccountsDriveStatus(): Promise<{ statuses: Record<string, AccountDriveStatus> }> {
    return request<{ statuses: Record<string, AccountDriveStatus> }>('/api/accounts/drive-status')
  },

  refreshAllAccountsDriveStatus(
    includeDisabled = false,
  ): Promise<{ statuses: Record<string, AccountDriveStatus> }> {
    const qs = includeDisabled ? '?include_disabled=true' : ''
    return request<{ statuses: Record<string, AccountDriveStatus> }>(
      `/api/accounts/drive-status/refresh${qs}`,
      { method: 'POST' },
    )
  },

  refreshAccountDriveStatus(id: number): Promise<{ status: AccountDriveStatus }> {
    return request<{ status: AccountDriveStatus }>(`/api/accounts/${id}/drive-status`, {
      method: 'POST',
    })
  },

  startOAuth(payload: {
    name: string
    drive_folder: string
    reconnect_account_id?: number | null
  }): Promise<{ auth_url: string }> {
    return request<{ auth_url: string }>('/api/accounts/oauth/start', {
      method: 'POST',
      body: JSON.stringify(payload),
    })
  },

  patchAccount(
    id: number,
    payload: { drive_folder?: string; enabled?: boolean },
  ): Promise<{ account: AccountItem }> {
    return request<{ account: AccountItem }>(`/api/accounts/${id}`, {
      method: 'PATCH',
      body: JSON.stringify(payload),
    })
  },

  deleteAccount(id: number): Promise<{ deleted: boolean }> {
    return request<{ deleted: boolean }>(`/api/accounts/${id}`, {
      method: 'DELETE',
    })
  },

  resetAccountBatches(
    id: number,
    batchId?: string | null,
  ): Promise<ResetAccountBatchesResponse> {
    const qs = batchId ? `?batch_id=${encodeURIComponent(batchId)}` : ''
    return request<ResetAccountBatchesResponse>(`/api/accounts/${id}/batches${qs}`, {
      method: 'DELETE',
    })
  },

  triggerSync(payload: {
    dry_run?: boolean | null
    account?: string | null
    local_only?: boolean
    force_resync?: boolean
    batch_id?: string | null
  }): Promise<{ started: boolean; dry_run: boolean }> {
    return request<{ started: boolean; dry_run: boolean }>('/api/sync/run', {
      method: 'POST',
      body: JSON.stringify(payload),
    })
  },

  cancelSync(): Promise<{ cancelling: boolean; run_id: number | null; stale_cleared: number }> {
    return request<{ cancelling: boolean; run_id: number | null; stale_cleared: number }>(
      '/api/sync/cancel',
      { method: 'POST' },
    )
  },

  cancelRun(
    runId: number,
  ): Promise<{ cancelling: boolean; run_id: number | null; stale_cleared: number }> {
    return request<{ cancelling: boolean; run_id: number | null; stale_cleared: number }>(
      `/api/runs/${runId}/cancel`,
      { method: 'POST' },
    )
  },

  getRuns(
    limitOrOptions: number | GetRunsOptions = 30,
  ): Promise<RunsListResponse> {
    const opts: GetRunsOptions =
      typeof limitOrOptions === 'number' ? { limit: limitOrOptions } : limitOrOptions
    const params = new URLSearchParams()
    params.set('limit', String(opts.limit ?? 30))
    if (opts.statuses && opts.statuses.length > 0) {
      for (const st of opts.statuses) {
        params.append('status', st)
      }
    }
    if (opts.started_after) {
      params.set('started_after', opts.started_after)
    }
    if (opts.started_before) {
      params.set('started_before', opts.started_before)
    }
    return request<RunsListResponse>(`/api/runs?${params.toString()}`)
  },

  getRunLogs(runId: number): Promise<RunLogsResponse> {
    return request<RunLogsResponse>(`/api/runs/${runId}/logs`)
  },

  deleteRun(runId: number): Promise<{ deleted: boolean; id: number }> {
    return request<{ deleted: boolean; id: number }>(`/api/runs/${runId}`, {
      method: 'DELETE',
    })
  },

  getDupes(params?: DupesQueryParams): Promise<DupesPageResponse> {
    const qs = new URLSearchParams()
    if (params?.page) qs.set('page', String(params.page))
    if (params?.page_size) qs.set('page_size', String(params.page_size))
    if (params?.offset !== undefined && params?.offset !== null) {
      qs.set('offset', String(params.offset))
    }
    if (params?.account) qs.set('account', params.account)
    if (params?.max_distance !== undefined && params?.max_distance !== null) {
      qs.set('max_distance', String(params.max_distance))
    }
    if (params?.match_reason) qs.set('match_reason', params.match_reason)
    if (params?.sort) qs.set('sort', params.sort)
    if (params?.order) qs.set('order', params.order)
    const query = qs.toString()
    return request<DupesPageResponse>(query ? `/api/dupes?${query}` : '/api/dupes')
  },

  getDupeGroups(params?: DupesQueryParams): Promise<DupeGroupsPageResponse> {
    const qs = new URLSearchParams()
    if (params?.page) qs.set('page', String(params.page))
    if (params?.page_size) qs.set('page_size', String(params.page_size))
    if (params?.offset !== undefined && params?.offset !== null) {
      qs.set('offset', String(params.offset))
    }
    if (params?.account) qs.set('account', params.account)
    if (params?.max_distance !== undefined && params?.max_distance !== null) {
      qs.set('max_distance', String(params.max_distance))
    }
    if (params?.match_reason) qs.set('match_reason', params.match_reason)
    if (params?.sort) qs.set('sort', params.sort)
    if (params?.order) qs.set('order', params.order)
    const query = qs.toString()
    return request<DupeGroupsPageResponse>(
      query ? `/api/dupes/groups?${query}` : '/api/dupes/groups',
    )
  },

  resolveDupeGroup(keepIds: number[], purgeIds: number[]): Promise<ResolveDupeGroupResponse> {
    return request<ResolveDupeGroupResponse>('/api/dupes/groups/resolve', {
      method: 'POST',
      body: JSON.stringify({
        keep_ids: keepIds,
        purge_ids: purgeIds,
      }),
    })
  },

  scanLibraryDupes(payload: {
    threshold?: number | null
    window_seconds?: number | null
    account?: string | null
    dry_run: boolean
    recompute_missing?: boolean
    respect_ignored?: boolean
  }): Promise<DupeScanResponse> {
    return request<DupeScanResponse>('/api/dupes/scan', {
      method: 'POST',
      body: JSON.stringify(payload),
    })
  },

  purgeDupe(id: number): Promise<{ purged: boolean; id: number }> {
    return request<{ purged: boolean; id: number }>(`/api/dupes/${id}/purge`, {
      method: 'POST',
    })
  },

  purgeBothDupes(
    id: number,
  ): Promise<{ purged_both: boolean; loser_id: number; winner_id: number }> {
    return request<{ purged_both: boolean; loser_id: number; winner_id: number }>(
      `/api/dupes/${id}/purge-both`,
      {
        method: 'POST',
      },
    )
  },

  keepBothDupe(id: number): Promise<{ restored: boolean; id: number; dest_path: string }> {
    return request<{ restored: boolean; id: number; dest_path: string }>(
      `/api/dupes/${id}/keep-both`,
      {
        method: 'POST',
      },
    )
  },

  swapDupeWinner(id: number): Promise<{
    swapped: boolean
    purged_old_winner: boolean
    new_winner_id: number
    new_winner_path: string
    purged_winner_id: number
  }> {
    return request(`/api/dupes/${id}/swap`, {
      method: 'POST',
    })
  },

  purgeDupeBatch(ids: number[]): Promise<{ purged_count: number }> {
    return request<{ purged_count: number }>('/api/dupes/purge-batch', {
      method: 'POST',
      body: JSON.stringify({ ids }),
    })
  },

  purgeAllDupes(filters?: {
    account?: string | null
    max_distance?: number | null
    match_reason?: DupeMatchReasonFilter
    include_group_siblings?: boolean
  }): Promise<{ purged_count: number; filtered?: boolean }> {
    return request<{ purged_count: number; filtered?: boolean }>('/api/dupes/purge-all', {
      method: 'POST',
      body: JSON.stringify({
        account: filters?.account ?? null,
        max_distance: filters?.max_distance ?? null,
        match_reason: filters?.match_reason ?? null,
        include_group_siblings: filters?.include_group_siblings ?? false,
      }),
    })
  },

  restoreAllDupes(options?: {
    account?: string | null
    max_distance?: number | null
    match_reason?: DupeMatchReasonFilter
    include_group_siblings?: boolean
    remember_ignored_pairs?: boolean
  }): Promise<{
    restored_count: number
    missing_count: number
    ignored_pairs_added: number
    filtered: boolean
    remember_ignored_pairs: boolean
  }> {
    return request('/api/dupes/restore-all', {
      method: 'POST',
      body: JSON.stringify({
        account: options?.account ?? null,
        max_distance: options?.max_distance ?? null,
        match_reason: options?.match_reason ?? null,
        include_group_siblings: options?.include_group_siblings ?? true,
        remember_ignored_pairs: options?.remember_ignored_pairs ?? false,
      }),
    })
  },

  getLibraryTimeline(params?: {
    account?: string | null
    media_type?: LibraryMediaTypeFilter
    search?: string | null
    sort?: LibrarySortOption
  }): Promise<LibraryTimelineResponse> {
    const qs = new URLSearchParams()
    if (params?.account) qs.set('account', params.account)
    if (params?.media_type && params.media_type !== 'all') qs.set('media_type', params.media_type)
    if (params?.search) qs.set('search', params.search)
    if (params?.sort) qs.set('sort', params.sort)
    const query = qs.toString()
    return request<LibraryTimelineResponse>(
      query ? `/api/library/timeline?${query}` : '/api/library/timeline',
    )
  },

  getLibraryMedia(params?: LibraryQueryParams): Promise<LibraryMediaResponse> {
    const qs = new URLSearchParams()
    if (params?.offset !== undefined) qs.set('offset', String(params.offset))
    if (params?.limit !== undefined) qs.set('limit', String(params.limit))
    if (params?.account) qs.set('account', params.account)
    if (params?.media_type && params.media_type !== 'all') qs.set('media_type', params.media_type)
    if (params?.search) qs.set('search', params.search)
    if (params?.sort) qs.set('sort', params.sort)
    const query = qs.toString()
    return request<LibraryMediaResponse>(
      query ? `/api/library/media?${query}` : '/api/library/media',
    )
  },

  purgeLibraryMedia(
    ids: number[],
    includeLiveVideos = true,
  ): Promise<LibraryPurgeResponse> {
    return request<LibraryPurgeResponse>('/api/library/purge', {
      method: 'POST',
      body: JSON.stringify({
        ids,
        include_live_videos: includeLiveVideos,
      }),
    })
  },

  getMediaMetadata(recordId: number): Promise<MediaMetadataResponse> {
    return request<MediaMetadataResponse>(`/api/media/metadata/${recordId}`)
  },
}

export function formatBytes(bytes: number | null | undefined): string {
  if (bytes == null || Number.isNaN(bytes)) return '—'
  const units = ['B', 'KB', 'MB', 'GB', 'TB']
  let v = Number(bytes)
  let i = 0
  while (v >= 1024 && i < units.length - 1) {
    v /= 1024
    i += 1
  }
  return `${v.toFixed(i === 0 ? 0 : 1)} ${units[i]}`
}

export function formatSpeed(bytesPerSecond: number | null | undefined): string {
  if (bytesPerSecond == null || Number.isNaN(bytesPerSecond) || bytesPerSecond <= 0) return ''
  return `${formatBytes(bytesPerSecond)}/s`
}

export function formatDateTime(iso: string | null | undefined): string {
  if (!iso) return '—'
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return iso
  return d.toLocaleString(undefined, {
    year: 'numeric',
    month: 'short',
    day: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
  })
}

export function formatDuration(
  startedAt: string | null | undefined,
  finishedAt: string | null | undefined,
  nowMs?: number,
): string {
  if (!startedAt) return '—'
  const startMs = Date.parse(startedAt)
  if (Number.isNaN(startMs)) return '—'

  let endMs: number
  if (finishedAt) {
    endMs = Date.parse(finishedAt)
    if (Number.isNaN(endMs)) return '—'
  } else if (nowMs !== undefined) {
    endMs = nowMs
  } else {
    return '—'
  }

  const diffMs = Math.max(0, endMs - startMs)
  if (finishedAt && diffMs < 1000) {
    return '<1s'
  }
  const totalSeconds = Math.floor(diffMs / 1000)
  if (totalSeconds < 60) {
    return `${totalSeconds}s`
  }
  const hours = Math.floor(totalSeconds / 3600)
  const minutes = Math.floor((totalSeconds % 3600) / 60)
  const seconds = totalSeconds % 60
  if (hours > 0) {
    return minutes > 0 ? `${hours}h ${minutes}m` : `${hours}h`
  }
  return seconds > 0 ? `${minutes}m ${seconds}s` : `${minutes}m`
}

export function formatVisualDupesSummary(
  summary: RunSummaryMetrics | null | undefined,
): string {
  const review = summary?.phash_dupes_quarantined ?? 0
  const upgraded = summary?.phash_upgrades_replaced ?? 0
  const editsSkipped = summary?.edits_superseded_skipped ?? 0
  const editsUpgraded = summary?.edits_upgraded_replaced ?? 0
  const totalEdits = editsSkipped + editsUpgraded
  if (review === 0 && upgraded === 0 && totalEdits === 0) return '0 visual'
  const parts: string[] = []
  if (review > 0) parts.push(`${review} review`)
  if (upgraded > 0) parts.push(`${upgraded} upgraded`)
  if (totalEdits > 0) parts.push(`${totalEdits} edit${totalEdits === 1 ? '' : 's'}`)
  return parts.join(' · ')
}

export function runStatusColor(status: string): string | undefined {
  if (status === 'completed') return 'success'
  if (status === 'running') return 'warning'
  if (status === 'up_to_date' || status === 'skipped') return undefined
  if (status === 'cancelled' || status === 'interrupted') return 'secondary'
  return 'error'
}

export function runStatusTooltip(
  run: Pick<SyncRunItem, 'status' | 'error_message' | 'summary'>,
): string | null {
  if (run.error_message) return run.error_message
  if (run.status === 'up_to_date') {
    const skipped = run.summary?.batches_skipped ?? 0
    if (skipped > 0) {
      return `All ${skipped} discovered ${skipped === 1 ? 'batch was' : 'batches were'} already processed`
    }
    return 'All discovered Takeout batches were already processed'
  }
  if (run.status === 'skipped') {
    return 'No ready Takeout batches were found to process'
  }
  return null
}
