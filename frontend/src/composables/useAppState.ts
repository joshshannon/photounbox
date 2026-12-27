import { ref } from 'vue'
import {
  api,
  type AccountItem,
  type DupePairItem,
  type DupeSortOption,
  type StatusResponse,
  type SyncRunItem,
} from '../api/client'
import { useNotifications } from './useNotifications'

const status = ref<StatusResponse | null>(null)
const accounts = ref<AccountItem[]>([])
const runs = ref<SyncRunItem[]>([])
const dupes = ref<DupePairItem[]>([])
const dupesTotal = ref(0)
const dupesPage = ref(1)
const dupesPageSize = ref(12)
const dupesTotalPages = ref(0)
const dupesSort = ref<DupeSortOption>('closest')
const dupesAccountFilter = ref<string | null>(null)
const dupesMaxDistance = ref<number | null>(null)
const loading = ref(false)
const dupesLoading = ref(false)

let pollTimer: number | null = null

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
    dupesLoading.value = true
    try {
      let res = await api.getDupes({
        page: dupesPage.value,
        page_size: dupesPageSize.value,
        account: dupesAccountFilter.value,
        max_distance: dupesMaxDistance.value,
        sort: dupesSort.value,
      })
      // If user purged the final page, clamp back to the last non-empty page
      if (res.total > 0 && res.dupes.length === 0 && res.total_pages > 0 && dupesPage.value > res.total_pages) {
        dupesPage.value = res.total_pages
        res = await api.getDupes({
          page: dupesPage.value,
          page_size: dupesPageSize.value,
          account: dupesAccountFilter.value,
          max_distance: dupesMaxDistance.value,
          sort: dupesSort.value,
        })
      }
      dupes.value = res.dupes
      dupesTotal.value = res.total
      dupesTotalPages.value = res.total_pages
    } catch (err) {
      notify(err instanceof Error ? err.message : 'Failed to load duplicates', 'error')
    } finally {
      dupesLoading.value = false
    }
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
        ? ' (local inbox)'
        : opts.account
          ? ` for '${opts.account}'`
          : ''
      notify(`${modeLabel} started${scopeLabel}`, 'success')
      await Promise.all([loadStatus(), loadRuns()])
    } catch (err) {
      notify(err instanceof Error ? err.message : 'Failed to trigger sync', 'error')
    }
  }

  function startPolling(intervalMs = 5000): void {
    if (pollTimer !== null) return
    pollTimer = window.setInterval(() => {
      loadStatus().catch(() => {})
    }, intervalMs)
  }

  function stopPolling(): void {
    if (pollTimer !== null) {
      window.clearInterval(pollTimer)
      pollTimer = null
    }
  }

  return {
    status,
    accounts,
    runs,
    dupes,
    dupesTotal,
    dupesPage,
    dupesPageSize,
    dupesTotalPages,
    dupesSort,
    dupesAccountFilter,
    dupesMaxDistance,
    loading,
    dupesLoading,
    loadStatus,
    loadAccounts,
    loadRuns,
    loadDupes,
    refreshAll,
    triggerSync,
    startPolling,
    stopPolling,
  }
}
