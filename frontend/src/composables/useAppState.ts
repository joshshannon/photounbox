import { ref } from 'vue'
import {
  api,
  type AccountItem,
  type DupeGroupItem,
  type DupeMatchReasonFilter,
  type DupeSortOption,
  type DupeSortOrder,
  type StatusResponse,
  type SyncRunItem,
} from '../api/client'
import { useNotifications } from './useNotifications'

const DUPES_BATCH_SIZE = 12

const status = ref<StatusResponse | null>(null)
const accounts = ref<AccountItem[]>([])
const runs = ref<SyncRunItem[]>([])
const dupeGroups = ref<DupeGroupItem[]>([])
const dupesTotal = ref(0)
const dupesTotalQuarantined = ref(0)
const dupesHasMore = ref(false)
const dupesSort = ref<DupeSortOption>('closest')
const dupesOrder = ref<DupeSortOrder>('asc')
const dupesAccountFilter = ref<string | null>(null)
const dupesMaxDistance = ref<number | null>(null)
const dupesMatchReason = ref<DupeMatchReasonFilter>(null)
const loading = ref(false)
const dupesLoading = ref(false)
const dupesLoadingMore = ref(false)

let pollTimer: number | null = null
let dupesRequestSeq = 0

export function useAppState() {
  const { notify } = useNotifications()

  async function loadStatus(): Promise<void> {
    status.value = await api.getStatus(180)
  }

  async function loadAccounts(): Promise<void> {
    const res = await api.getAccounts()
    accounts.value = res.accounts
  }

  async function loadRuns(): Promise<void> {
    const res = await api.getRuns(30)
    runs.value = res.runs
  }

  async function loadDupes(): Promise<void> {
    const seq = ++dupesRequestSeq
    dupesLoading.value = true
    dupesLoadingMore.value = false
    try {
      const res = await api.getDupeGroups({
        offset: 0,
        page_size: DUPES_BATCH_SIZE,
        account: dupesAccountFilter.value,
        max_distance: dupesMaxDistance.value,
        match_reason: dupesMatchReason.value,
        sort: dupesSort.value,
        order: dupesOrder.value,
      })
      if (seq !== dupesRequestSeq) return
      dupeGroups.value = res.groups
      dupesTotal.value = res.total_groups
      dupesTotalQuarantined.value = res.total_quarantined
      dupesHasMore.value = res.has_more
    } catch (err) {
      if (seq !== dupesRequestSeq) return
      notify(err instanceof Error ? err.message : 'Failed to load duplicates', 'error')
    } finally {
      if (seq === dupesRequestSeq) {
        dupesLoading.value = false
      }
    }
  }

  async function loadMoreDupes(): Promise<void> {
    if (dupesLoading.value || dupesLoadingMore.value || !dupesHasMore.value) return
    const seq = dupesRequestSeq
    dupesLoadingMore.value = true
    try {
      const res = await api.getDupeGroups({
        offset: dupeGroups.value.length,
        page_size: DUPES_BATCH_SIZE,
        account: dupesAccountFilter.value,
        max_distance: dupesMaxDistance.value,
        match_reason: dupesMatchReason.value,
        sort: dupesSort.value,
        order: dupesOrder.value,
      })
      if (seq !== dupesRequestSeq) return
      const seen = new Set(dupeGroups.value.map((group) => group.group_id))
      const fresh = res.groups.filter((group) => !seen.has(group.group_id))
      if (fresh.length > 0) {
        dupeGroups.value = [...dupeGroups.value, ...fresh]
      }
      dupesTotal.value = res.total_groups
      dupesTotalQuarantined.value = res.total_quarantined
      dupesHasMore.value = res.has_more && fresh.length > 0
    } catch (err) {
      if (seq !== dupesRequestSeq) return
      notify(err instanceof Error ? err.message : 'Failed to load more duplicates', 'error')
    } finally {
      if (seq === dupesRequestSeq) {
        dupesLoadingMore.value = false
      }
    }
  }

  function removeDupeGroupLocally(groupId: string): void {
    const target = dupeGroups.value.find((group) => group.group_id === groupId)
    if (!target) return
    dupeGroups.value = dupeGroups.value.filter((group) => group.group_id !== groupId)
    dupesTotal.value = Math.max(0, dupesTotal.value - 1)
    dupesTotalQuarantined.value = Math.max(
      0,
      dupesTotalQuarantined.value - target.quarantined_count,
    )
    dupesHasMore.value = dupeGroups.value.length < dupesTotal.value
  }

  async function refreshAll(): Promise<void> {
    loading.value = true
    try {
      await Promise.all([loadStatus(), loadAccounts(), loadRuns()])
    } catch (err) {
      notify(err instanceof Error ? err.message : 'Failed to refresh application data', 'error')
    } finally {
      loading.value = false
    }
  }

  async function triggerSync(opts: {
    dryRun: boolean
    account?: string | null
    localOnly?: boolean
  }): Promise<void> {
    try {
      await api.triggerSync({
        dry_run: opts.dryRun,
        account: opts.account ?? null,
        local_only: opts.localOnly ?? false,
      })
      const modeLabel = opts.dryRun ? 'Dry-run' : 'Live sync'
      const scopeLabel = opts.localOnly
        ? ' (local staging)'
        : opts.account
          ? ` for '${opts.account}'`
          : ''
      notify(`${modeLabel} started${scopeLabel}`, 'success')
      await Promise.all([loadStatus(), loadRuns()])
    } catch (err) {
      notify(err instanceof Error ? err.message : 'Failed to trigger sync', 'error')
    }
  }

  async function cancelSync(runId?: number): Promise<void> {
    try {
      const res = runId !== undefined ? await api.cancelRun(runId) : await api.cancelSync()
      if (res.cancelling) {
        notify('Stopping active sync run...', 'warning')
      } else if (res.stale_cleared > 0) {
        notify(`Cleared ${res.stale_cleared} stale running entry`, 'success')
      }
      await Promise.all([loadStatus(), loadRuns()])
    } catch (err) {
      notify(err instanceof Error ? err.message : 'Failed to stop sync run', 'error')
    }
  }

  function startPolling(idleIntervalMs = 5000, activeIntervalMs = 2000): void {
    if (pollTimer !== null) return
    const scheduleNext = () => {
      const delay = status.value?.running ? activeIntervalMs : idleIntervalMs
      pollTimer = window.setTimeout(async () => {
        pollTimer = null
        if (!document.hidden) {
          const wasRunning = Boolean(status.value?.running)
          try {
            await loadStatus()
            if (status.value?.running || wasRunning) {
              await loadRuns()
            }
          } catch {
            // ignore transient poll errors
          }
        }
        scheduleNext()
      }, delay)
    }
    scheduleNext()
  }

  function stopPolling(): void {
    if (pollTimer !== null) {
      window.clearTimeout(pollTimer)
      pollTimer = null
    }
  }

  return {
    status,
    accounts,
    runs,
    dupeGroups,
    dupesTotal,
    dupesTotalQuarantined,
    dupesHasMore,
    dupesSort,
    dupesOrder,
    dupesAccountFilter,
    dupesMaxDistance,
    dupesMatchReason,
    loading,
    dupesLoading,
    dupesLoadingMore,
    loadStatus,
    loadAccounts,
    loadRuns,
    loadDupes,
    loadMoreDupes,
    removeDupeGroupLocally,
    refreshAll,
    triggerSync,
    cancelSync,
    startPolling,
    stopPolling,
  }
}
