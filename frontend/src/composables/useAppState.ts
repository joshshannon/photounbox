import { ref } from 'vue'
import {
  api,
  type AccountItem,
  type DupePairItem,
  type StatusResponse,
  type SyncRunItem,
} from '../api/client'
import { useNotifications } from './useNotifications'

const status = ref<StatusResponse | null>(null)
const accounts = ref<AccountItem[]>([])
const runs = ref<SyncRunItem[]>([])
const dupes = ref<DupePairItem[]>([])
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
      const res = await api.getDupes()
      dupes.value = res.dupes
    } finally {
      dupesLoading.value = false
    }
  }

  async function refreshAll(): Promise<void> {
    loading.value = true
    try {
      await Promise.all([loadStatus(), loadAccounts(), loadRuns(), loadDupes()])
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
