import { expect, test } from '@playwright/test'
import fs from 'node:fs'
import path from 'node:path'

const SCREENSHOT_DIR = path.resolve(process.cwd(), 'screenshots')

test.beforeAll(() => {
  fs.mkdirSync(SCREENSHOT_DIR, { recursive: true })
})

test.describe('PhotoUnbox Vuetify 4 MD3 SPA', () => {
  test('renders dashboard, switches Light/Dark/System themes, and captures screenshots', async ({
    page,
  }) => {
    await page.goto('/')
    await expect(page).toHaveTitle('PhotoUnbox - Dashboard')
    await expect(page.getByTestId('brand-name')).toContainText('PhotoUnbox')
    await expect(page.getByTestId('brand-logo')).toBeVisible()
    await expect
      .poll(async () =>
        page.getByTestId('brand-logo').evaluate((el: HTMLImageElement) => el.naturalWidth),
      )
      .toBeGreaterThan(0)

    // Verify standalone favicon, web app icon suite, and manifest URLs are served cleanly
    for (const assetPath of [
      '/favicon.ico',
      '/favicon-16x16.png',
      '/favicon-32x32.png',
      '/favicon-48x48.png',
      '/favicon.png',
      '/logo.png',
      '/apple-touch-icon.png',
      '/android-chrome-192x192.png',
      '/android-chrome-512x512.png',
      '/maskable-icon-512x512.png',
      '/site.webmanifest',
    ]) {
      const resp = await page.request.get(assetPath)
      expect(resp.status(), `Expected 200 for ${assetPath}`).toBe(200)
    }
    await expect(page.getByTestId('app-tagline')).toContainText(
      'Unbox, merge & deduplicate Google Photos Takeout archives',
    )
    await expect(page.getByTestId('kpi-active-photos')).toBeVisible()
    await expect(page.getByTestId('kpi-library-subtitle')).toContainText(
      'Active unique files in /photos',
    )
    await expect(page.getByTestId('kpi-library-subtitle')).toHaveText(
      /Active unique files in \/photos\s*·\s*\d+(\.\d+)?\s*(B|KB|MB|GB|TB)/,
    )
    await expect(page.getByTestId('kpi-library-card')).not.toContainText('Edits:')
    await expect(page.getByTestId('kpi-accounts-count')).toContainText('3')
    await expect(page.getByTestId('dashboard-stale-badge-bob')).toContainText('Takeout Stale')
    await expect(page.getByTestId('dashboard-stale-badge-alice')).toHaveCount(0)
    await expect(page.getByTestId('dashboard-stale-badge-archive')).toHaveCount(0)
    await expect(page.getByTestId('storage-telemetry-card')).toBeVisible()
    await expect(page.getByTestId('storage-db-size')).toContainText('sync.db:')
    await expect(page.getByTestId('storage-account-row-alice')).toBeVisible()
    await expect(page.getByTestId('storage-account-row-bob')).toBeVisible()
    await expect(page.getByTestId('storage-volume-chip-photos')).toBeVisible()
    await expect(page.getByTestId('storage-volume-chip-staging')).toBeVisible()
    await expect(page.getByTestId('storage-staging-headroom')).toContainText('Staging headroom:')
    await expect(page.getByTestId('kpi-quarantined')).toContainText('3')

    // Clicking the Library Photos KPI card navigates to /library
    await page.getByTestId('kpi-library-card').click()
    await expect(page).toHaveURL(/\/library$/)
    await expect(page).toHaveTitle('PhotoUnbox - Photo Library')
    await page.getByTestId('nav-dashboard').click()
    await expect(page).toHaveURL(/\/$/)

    // Verify top app bar stays clean (no redundant Dry-Run/Sync Now buttons), includes GitHub link on desktop, and brand stays visible when drawer collapses
    await expect(page.getByTestId('header-dry-run-btn')).toHaveCount(0)
    await expect(page.getByTestId('header-sync-now-btn')).toHaveCount(0)
    const desktopGithubLink = page.getByTestId('header-github-link')
    await expect(desktopGithubLink).toBeVisible()
    await expect(desktopGithubLink).toHaveAttribute(
      'href',
      'https://github.com/joshshannon/photounbox',
    )
    await expect(desktopGithubLink).toHaveAttribute('target', '_blank')
    await expect(page.getByTestId('drawer-github-link')).toHaveCount(0)
    await page.getByTestId('nav-drawer-toggle').click()
    await expect(page.getByTestId('brand-logo')).toBeVisible()
    await expect(page.getByTestId('brand-name')).toBeVisible()
    await page.getByTestId('nav-drawer-toggle').click()

    // Switch to Dark mode and verify html[data-theme="dark"] + localStorage
    await page.getByTestId('theme-switcher').click()
    await page.getByTestId('theme-option-dark').click()
    await expect(page.locator('html')).toHaveAttribute('data-theme', 'dark')
    expect(await page.evaluate(() => localStorage.getItem('photounbox-theme'))).toBe('dark')
    await page.evaluate(() => window.scrollTo(0, 0))
    await page.waitForTimeout(250)
    await page.screenshot({
      path: path.join(SCREENSHOT_DIR, 'vuetify-01-dashboard-dark.png'),
      fullPage: true,
    })

    // Switch to Light mode and verify persistence across reload
    await page.getByTestId('theme-switcher').click()
    await page.getByTestId('theme-option-light').click()
    await expect(page.locator('html')).toHaveAttribute('data-theme', 'light')
    expect(await page.evaluate(() => localStorage.getItem('photounbox-theme'))).toBe('light')
    await page.reload()
    await expect(page.locator('html')).toHaveAttribute('data-theme', 'light')
    await page.waitForTimeout(250)
    await page.screenshot({
      path: path.join(SCREENSHOT_DIR, 'vuetify-02-dashboard-light.png'),
      fullPage: true,
    })

    // Switch back to System ('auto') and confirm stored
    await page.getByTestId('theme-switcher').click()
    await page.getByTestId('theme-option-auto').click()
    expect(await page.evaluate(() => localStorage.getItem('photounbox-theme'))).toBe('auto')
  })

  test('navigates Accounts page, edits folder inline, opens connect dialog, and captures desktop and mobile screenshots', async ({
    page,
  }) => {
    await page.goto('/accounts')
    await expect(page).toHaveTitle('PhotoUnbox - Google Accounts')
    await expect(page.getByTestId('accounts-grid')).toBeVisible()
    await expect(page.getByTestId('account-card-alice')).toContainText('alice@example.com')
    await expect(page.getByTestId('account-card-bob')).toContainText('Needs Re-auth')
    await expect(page.getByTestId('account-card-archive')).toContainText('Paused')
    await expect(page.getByTestId('stale-exports-banner')).toContainText('bob')
    await expect(page.getByTestId('stale-export-badge-bob')).toContainText('Takeout Stale (46d)')
    await expect(page.getByTestId('stale-export-badge-alice')).toHaveCount(0)
    await expect(page.getByTestId('stale-export-badge-archive')).toHaveCount(0)
    await expect(page.getByTestId('redirect-uri-chip')).toHaveCount(0)
    await expect(page.getByTestId('open-connect-dialog-btn')).toBeVisible()
    await expect(page.getByTestId('connect-account-dialog')).toHaveCount(0)

    // Switch to Dark theme before opening the modal dialog
    await page.getByTestId('theme-switcher').click()
    await page.getByTestId('theme-option-dark').click()

    // Test Connect Google Account dialog inline validation and clean close
    await page.getByTestId('open-connect-dialog-btn').click()
    await expect(page.getByTestId('connect-account-dialog')).toBeVisible()
    await expect(page.getByTestId('account-name-input')).toBeVisible()
    await expect(page.getByTestId('account-folder-input')).toBeVisible()
    await expect(page.getByTestId('connect-account-btn')).toBeEnabled()

    // Submitting with empty label & cleared folder shows inline validation errors without navigating
    await page.getByTestId('account-folder-input').locator('input').fill('')
    await page.getByTestId('connect-account-btn').click()
    await expect(page.getByTestId('connect-account-dialog')).toContainText(
      'Account label is required.',
    )
    await expect(page.getByTestId('connect-account-dialog')).toContainText(
      'Google Drive Takeout folder is required.',
    )

    // Invalid path characters in Account Label show inline error
    await page.getByTestId('account-name-input').locator('input').fill('alice/bad')
    await page.getByTestId('account-folder-input').locator('input').fill('Takeout')
    await page.getByTestId('connect-account-btn').click()
    await expect(page.getByTestId('connect-account-dialog')).toContainText(
      'Account label cannot contain /, \\, or "..".',
    )

    // Valid values clear validation errors cleanly
    await page.getByTestId('account-name-input').locator('input').fill('charlie')
    await page.getByTestId('account-name-input').locator('input').blur()
    await expect(page.getByTestId('connect-account-dialog')).not.toContainText(
      'Account label cannot contain',
    )
    await page.waitForTimeout(200)
    await page.screenshot({
      path: path.join(SCREENSHOT_DIR, 'vuetify-30-accounts-connect-dialog-dark.png'),
    })
    await page.getByTestId('close-connect-dialog-icon-btn').click()
    await expect(page.getByTestId('connect-account-dialog')).toBeHidden()

    // Test inline folder edit + revert back so demo state stays clean
    const folderInput = page.getByTestId('folder-input-alice').locator('input')
    await folderInput.fill('Takeout/Photos2026')
    await page.getByTestId('folder-save-alice').click()
    await expect(page.getByTestId('app-snackbar')).toContainText(
      "Updated Drive folder for 'alice'",
    )

    await folderInput.fill('Takeout')
    await page.getByTestId('folder-save-alice').click()
    await expect(folderInput).toHaveValue('Takeout')
    const dismissToast = page.getByTestId('app-snackbar-dismiss')
    if (await dismissToast.isVisible()) {
      await dismissToast.click()
    }

    // Verify integrated Google Drive section renders unchecked state and live refresh results
    await expect(page.getByTestId('drive-unchecked-alice')).toBeVisible()

    const accountsResp = await page.request.get('/api/accounts')
    const accountsJson = (await accountsResp.json()) as {
      accounts: Array<{ id: number; name: string }>
    }
    const aliceAcc = accountsJson.accounts.find((a) => a.name === 'alice')!
    const bobAcc = accountsJson.accounts.find((a) => a.name === 'bob')!
    const nowIso = new Date().toISOString()

    await page.route('**/api/accounts/drive-status/refresh*', async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          statuses: {
            [String(aliceAcc.id)]: {
              account_id: aliceAcc.id,
              account_name: 'alice',
              ok: true,
              error: null,
              error_kind: null,
              checked_at: nowIso,
              quota: {
                limit_bytes: 200 * 1024 ** 3,
                usage_bytes: 164 * 1024 ** 3,
                drive_bytes: 112 * 1024 ** 3,
                trash_bytes: 2.5 * 1024 ** 3,
                free_bytes: 36 * 1024 ** 3,
                used_percent: 82.0,
                status: 'warning',
              },
              folder: {
                path: 'Takeout',
                found: true,
                total_files: 4,
                total_bytes: 18.6 * 1024 ** 3,
                zip_count: 3,
                zip_bytes: 18.6 * 1024 ** 3,
              },
              summary: {
                pending_batches: 2,
                pending_bytes: 18.6 * 1024 ** 3,
                ready_batches: 1,
                settling_batches: 1,
                incomplete_batches: 0,
                completed_batches: 1,
              },
              batches: [
                {
                  batch_id: 'takeout-20261229T030000Z',
                  state: 'ready',
                  parts_count: 2,
                  part_numbers: [1, 2],
                  total_bytes: 14.2 * 1024 ** 3,
                  newest_modified_at: nowIso,
                  settle_remaining_seconds: null,
                },
                {
                  batch_id: 'takeout-20261229T145000Z',
                  state: 'settling',
                  parts_count: 1,
                  part_numbers: [1],
                  total_bytes: 4.4 * 1024 ** 3,
                  newest_modified_at: nowIso,
                  settle_remaining_seconds: 180,
                },
                {
                  batch_id: 'takeout-20260805T030000Z',
                  state: 'completed',
                  parts_count: 1,
                  part_numbers: [1],
                  total_bytes: 3.1 * 1024 ** 3,
                  newest_modified_at: '2026-08-05T03:00:00Z',
                  settle_remaining_seconds: null,
                },
              ],
            },
            [String(bobAcc.id)]: {
              account_id: bobAcc.id,
              account_name: 'bob',
              ok: false,
              error: 'OAuth refresh token expired or revoked — reconnect this account.',
              error_kind: 'needs_reauth',
              checked_at: nowIso,
              quota: null,
              folder: null,
              summary: null,
              batches: [],
            },
          },
        }),
      })
    })

    await page.getByTestId('check-all-drive-btn').click()
    await expect(page.getByTestId('drive-quota-alice')).toContainText('82% used')
    await expect(page.getByTestId('drive-folder-bytes-alice')).toContainText('18.6 GB')
    await expect(
      page.getByTestId('drive-batch-alice-takeout-20261229T030000Z'),
    ).toContainText('Ready')
    await expect(
      page.getByTestId('drive-batch-alice-takeout-20261229T145000Z'),
    ).toContainText('Settling (3m left)')
    await expect(
      page.getByTestId('drive-batch-alice-takeout-20260805T030000Z'),
    ).toContainText('Synced')
    await expect(
      page.getByTestId('reset-batch-btn-alice-takeout-20260805T030000Z'),
    ).toBeVisible()
    await expect(page.getByTestId('reset-all-batches-btn-alice')).toContainText('Clear Synced (1)')
    await expect(page.getByTestId('drive-error-bob')).toContainText('expired or revoked')
    if (await dismissToast.isVisible()) {
      await dismissToast.click()
    }

    // Desktop Dark screenshot (with loaded Drive telemetry & Synced/Reset action)
    await page.evaluate(() => window.scrollTo(0, 0))
    await page.waitForTimeout(250)
    await page.screenshot({
      path: path.join(SCREENSHOT_DIR, 'vuetify-03-accounts-dark.png'),
      fullPage: true,
    })

    // Desktop Light screenshot
    await page.getByTestId('theme-switcher').click()
    await page.getByTestId('theme-option-light').click()
    await page.evaluate(() => window.scrollTo(0, 0))
    await page.waitForTimeout(250)
    await page.screenshot({
      path: path.join(SCREENSHOT_DIR, 'vuetify-04-accounts-light.png'),
      fullPage: true,
    })

    // Mobile Dark screenshot (390x844) + zero horizontal overflow check
    await page.getByTestId('theme-switcher').click()
    await page.getByTestId('theme-option-dark').click()
    await page.setViewportSize({ width: 390, height: 844 })
    await page.evaluate(() => window.scrollTo(0, 0))
    await page.waitForTimeout(250)
    const mobileOverflow = await page.evaluate(
      () => document.documentElement.scrollWidth > window.innerWidth,
    )
    expect(mobileOverflow).toBe(false)
    await page.screenshot({
      path: path.join(SCREENSHOT_DIR, 'vuetify-31-accounts-mobile-dark.png'),
      fullPage: true,
    })
    await page.setViewportSize({ width: 1440, height: 900 })

    // Verify clearing Synced flag on a completed batch flips it to Ready WITHOUT starting a sync
    await page.getByTestId('reset-batch-btn-alice-takeout-20260805T030000Z').click()
    await expect(page.getByTestId('reset-batches-dialog')).toBeVisible()
    await expect(page.getByTestId('reset-batches-dialog')).toContainText(
      'No sync will be started automatically',
    )
    await page.getByTestId('confirm-reset-batches-btn').click()
    await expect(page.getByTestId('reset-batches-dialog')).toBeHidden()
    await expect(page.getByTestId('app-snackbar')).toContainText(
      "Cleared synced flag for 'takeout-20260805T030000Z'",
    )
    await expect(
      page.getByTestId('drive-batch-alice-takeout-20260805T030000Z'),
    ).toContainText('Ready')
    await expect(page.getByTestId('reset-all-batches-btn-alice')).toHaveCount(0)
    await expect(page.getByTestId('run-state-chip')).toContainText('Idle')
    await page.unroute('**/api/accounts/drive-status/refresh*')
  })

  test('navigates Sync Runs History and Container Logs pages, deletes a run, and triggers a local-only dry-run', async ({ page }) => {
    await page.goto('/runs')
    await expect(page).toHaveTitle('PhotoUnbox - Sync Runs History')
    await expect(page.getByTestId('runs-table')).toBeVisible()
    await expect(page.getByTestId('runs-filters-card')).toBeVisible()
    await expect(page.getByTestId('runs-status-filter')).toBeVisible()
    await expect(page.getByTestId('runs-date-from')).toBeVisible()
    await expect(page.getByTestId('runs-date-to')).toBeVisible()
    await expect(page.getByTestId('runs-table')).toContainText('2m 14s')
    await expect(page.getByTestId('runs-table')).toContainText('51 exact')
    await expect(page.getByTestId('runs-table')).toContainText('2 review · 1 upgraded')
    await expect(page.getByTestId('logs-terminal')).toHaveCount(0)

    // Filter by status multiselect (completed_with_errors only) and verify count + clear filters
    await page.getByTestId('runs-status-filter').click()
    await page.getByRole('option', { name: 'completed_with_errors' }).click()
    await page.keyboard.press('Escape')
    await expect(page.getByTestId('runs-count-chip')).toContainText('1 run')
    await expect(page.getByTestId('runs-table')).toContainText('completed_with_errors')
    await expect(page.getByTestId('runs-table')).not.toContainText('2m 14s')
    await expect(page.getByTestId('runs-clear-filters-btn')).toBeVisible()

    // Add a future date range so 0 runs match, then clear all filters
    await page.getByTestId('runs-date-from').locator('input').fill('2099-01-01')
    await expect(page.getByTestId('runs-table')).toContainText(
      'No sync runs match the selected filters.',
    )
    await page.getByTestId('runs-clear-filters-btn').click()
    await expect(page.getByTestId('runs-clear-filters-btn')).toHaveCount(0)
    await expect(page.getByTestId('runs-table')).toContainText('2m 14s')

    await page.getByTestId('theme-switcher').click()
    await page.getByTestId('theme-option-dark').click()
    await page.waitForTimeout(250)
    await page.screenshot({
      path: path.join(SCREENSHOT_DIR, 'vuetify-05-runs-dark.png'),
      fullPage: true,
    })

    // Verify dedicated Container Logs page (/logs) renders live terminal, search, and severity filter
    await page.getByTestId('nav-logs').click()
    await expect(page).toHaveURL(/\/logs$/)
    await expect(page).toHaveTitle('PhotoUnbox - Container Logs')
    await expect(page.getByTestId('logs-terminal')).toContainText('PhotoUnbox')
    await expect(page.getByTestId('container-log-search')).toBeVisible()
    await expect(page.getByTestId('container-log-level-all')).toBeVisible()
    await page.waitForTimeout(200)
    await page.screenshot({
      path: path.join(SCREENSHOT_DIR, 'vuetify-29-container-logs-dark.png'),
      fullPage: true,
    })
    await page.getByTestId('nav-runs').click()
    await expect(page).toHaveURL(/\/runs$/)

    // Verify Delete Run button opens confirmation dialog cleanly
    const firstDeleteBtn = page.locator('[data-testid^="delete-run-btn-"]').first()
    await expect(firstDeleteBtn).toBeVisible()
    await firstDeleteBtn.click()
    await expect(page.getByTestId('delete-run-dialog')).toBeVisible()
    await page.getByTestId('close-delete-run-icon-btn').click()
    await expect(page.getByTestId('delete-run-dialog')).toBeHidden()

    // Open per-run log viewer dialog on a historical run and verify search + level filter
    const firstLogBtn = page.locator('[data-testid^="view-run-logs-btn-"]').first()
    await expect(firstLogBtn).toBeVisible()
    await firstLogBtn.click()
    await expect(page.getByTestId('run-logs-dialog')).toBeVisible()
    await expect(page.getByTestId('run-logs-terminal')).toContainText('Starting sync run')
    await expect(page.getByTestId('download-run-log-btn')).toBeVisible()
    await page.waitForTimeout(250)
    await page.screenshot({
      path: path.join(SCREENSHOT_DIR, 'vuetify-12-run-logs-dialog-dark.png'),
    })
    await page.getByTestId('run-log-level-error').click()
    await page.getByTestId('run-log-level-all').click()
    await expect(page.getByTestId('close-run-logs-btn')).toBeVisible()
    await expect(page.getByTestId('close-run-logs-footer-btn')).toBeVisible()
    await page.getByTestId('close-run-logs-footer-btn').click()
    await expect(page.getByTestId('run-logs-dialog')).toBeHidden()

    // Verify live-polling run logs pause auto-scroll when user scrolls up and resume on "Jump to bottom"
    let pollCount = 0
    await page.route('**/api/runs/*/logs*', async (route) => {
      pollCount += 1
      const totalLines = 60 + pollCount * 5
      const content = Array.from(
        { length: totalLines },
        (_, idx) => `2026-08-07T03:00:${String(idx % 60).padStart(2, '0')}-0400 INFO    [photounbox.pipeline] Processed file #${idx + 1}`,
      ).join('\n')
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          run_id: 3,
          running: true,
          truncated: false,
          size_bytes: content.length,
          content,
        }),
      })
    })

    await firstLogBtn.click()
    const runLogsTerminal = page.getByTestId('run-logs-terminal')
    await expect(runLogsTerminal).toContainText('Processed file #65')
    // Initial open starts at the bottom
    await expect
      .poll(async () =>
        runLogsTerminal.evaluate((el) => el.scrollHeight - el.scrollTop - el.clientHeight),
      )
      .toBeLessThanOrEqual(40)

    // Scroll to top; Jump to bottom button appears and next live poll must NOT yank scroll back down
    await runLogsTerminal.evaluate((el) => {
      el.scrollTop = 0
      el.dispatchEvent(new Event('scroll'))
    })
    await expect(page.getByTestId('run-logs-jump-bottom-btn')).toBeVisible()
    await expect.poll(() => pollCount, { timeout: 6000 }).toBeGreaterThanOrEqual(2)
    await expect(runLogsTerminal).toContainText('Processed file #70')
    expect(await runLogsTerminal.evaluate((el) => el.scrollTop)).toBeLessThanOrEqual(10)

    // Clicking "Jump to bottom" returns to the latest line and re-enables auto-follow
    await page.getByTestId('run-logs-jump-bottom-btn').click()
    await expect(page.getByTestId('run-logs-jump-bottom-btn')).toBeHidden()
    await expect
      .poll(async () =>
        runLogsTerminal.evaluate((el) => el.scrollHeight - el.scrollTop - el.clientHeight),
      )
      .toBeLessThanOrEqual(40)
    await page.getByTestId('close-run-logs-btn').click()
    await expect(page.getByTestId('run-logs-dialog')).toBeHidden()
    await page.unroute('**/api/runs/*/logs*')

    // Trigger a local-only dry-run and then delete the newly created run entry to verify end-to-end deletion
    await page.getByTestId('local-dry-run-btn').click()
    await expect(page.getByTestId('app-snackbar')).toContainText('Dry-run started')
    // Wait for the dry-run to finish (no zips in staging -> finishes as skipped immediately)
    await expect(page.getByTestId('run-state-chip')).toContainText('Idle', { timeout: 10000 })
    await page.getByRole('button', { name: 'Refresh' }).click()
    await expect(page.getByTestId('runs-table')).toContainText('skipped')
    const newestDeleteBtn = page.locator('[data-testid^="delete-run-btn-"]').first()
    await expect(newestDeleteBtn).toBeEnabled()
    await newestDeleteBtn.click()
    await page.getByTestId('confirm-delete-run-btn').click()
    await expect(page.getByTestId('app-snackbar')).toContainText('Deleted sync run #')
  })

  test('keeps mobile drawer closed on initial load and lays out Run Logs dialog cleanly on mobile', async ({
    page,
  }) => {
    await page.setViewportSize({ width: 390, height: 844 })
    await page.goto('/')
    await expect(page).toHaveTitle('PhotoUnbox - Dashboard')

    // Mobile navigation drawer must be closed on first load
    const navDrawer = page.getByTestId('nav-drawer')
    await expect(navDrawer).not.toHaveClass(/v-navigation-drawer--active/)

    // Scrolling down on Dashboard and clicking "View All Runs" must reset scroll to top on /runs
    const viewAllRunsLink = page.getByRole('link', { name: 'View All Runs' })
    await viewAllRunsLink.scrollIntoViewIfNeeded()
    await expect.poll(async () => page.evaluate(() => window.scrollY)).toBeGreaterThan(0)
    await viewAllRunsLink.click()
    await expect(page).toHaveURL(/\/runs$/)
    await expect.poll(async () => page.evaluate(() => window.scrollY)).toBe(0)

    // Clicking the hamburger menu button opens the drawer (with GitHub link in drawer footer instead of crowded mobile header)
    await expect(page.getByTestId('header-github-link')).toHaveCount(0)
    await page.getByTestId('nav-drawer-toggle').click()
    await expect(navDrawer).toHaveClass(/v-navigation-drawer--active/)
    await expect(page.getByTestId('nav-dashboard')).toBeVisible()
    const mobileGithubLink = page.getByTestId('drawer-github-link')
    await expect(mobileGithubLink).toBeVisible()
    await expect(mobileGithubLink).toHaveAttribute(
      'href',
      'https://github.com/joshshannon/photounbox',
    )
    await expect(mobileGithubLink).toHaveAttribute('target', '_blank')

    // Navigating via the mobile drawer closes it automatically
    await page.getByTestId('nav-dashboard').click()
    await expect(page).toHaveURL(/\/$/)
    await expect(navDrawer).not.toHaveClass(/v-navigation-drawer--active/)

    // Open drawer again and navigate back to Sync Runs
    await page.getByTestId('nav-drawer-toggle').click()
    await expect(navDrawer).toHaveClass(/v-navigation-drawer--active/)
    await page.getByTestId('nav-runs').click()
    await expect(page).toHaveURL(/\/runs$/)
    await expect(navDrawer).not.toHaveClass(/v-navigation-drawer--active/)

    // Switch to dark theme for screenshot consistency
    await page.getByTestId('theme-switcher').click()
    await page.getByTestId('theme-option-dark').click()

    // Open per-run logs dialog on mobile and verify responsive header wrapping & zero overflow
    const firstLogBtn = page.locator('[data-testid^="view-run-logs-btn-"]').first()
    await expect(firstLogBtn).toBeVisible()
    await firstLogBtn.click()
    const dialog = page.getByTestId('run-logs-dialog')
    await expect(dialog).toBeVisible()
    await expect(page.getByTestId('run-logs-terminal')).toContainText('Starting sync run')
    await page.waitForTimeout(250)

    const metrics = await page.evaluate(() => {
      const card = document.querySelector('[data-testid="run-logs-dialog"]') as HTMLElement
      const header = document.querySelector('[data-testid="run-logs-dialog-header"]') as HTMLElement
      const meta = document.querySelector('[data-testid="run-logs-header-meta"]') as HTMLElement
      const actions = document.querySelector(
        '[data-testid="run-logs-header-actions"]',
      ) as HTMLElement
      const closeBtn = document.querySelector('[data-testid="close-run-logs-btn"]') as HTMLElement
      const cardRect = card.getBoundingClientRect()
      const metaRect = meta.getBoundingClientRect()
      const actionsRect = actions.getBoundingClientRect()
      const closeRect = closeBtn.getBoundingClientRect()
      return {
        pageOverflow: document.documentElement.scrollWidth > window.innerWidth,
        cardOverflow: card.scrollWidth > card.clientWidth + 1,
        headerOverflow: header.scrollWidth > header.clientWidth + 1,
        cardRight: cardRect.right,
        metaWidth: metaRect.width,
        metaBottom: metaRect.bottom,
        metaRight: metaRect.right,
        actionsTop: actionsRect.top,
        actionsRight: actionsRect.right,
        closeLeft: closeRect.left,
        closeRight: closeRect.right,
      }
    })

    expect(metrics.pageOverflow).toBe(false)
    expect(metrics.cardOverflow).toBe(false)
    expect(metrics.headerOverflow).toBe(false)
    expect(metrics.metaWidth).toBeGreaterThanOrEqual(220)
    expect(metrics.actionsTop).toBeGreaterThanOrEqual(metrics.metaBottom - 2)
    expect(metrics.actionsRight).toBeLessThanOrEqual(metrics.cardRight + 1)
    expect(metrics.closeLeft).toBeGreaterThanOrEqual(metrics.metaRight - 2)
    expect(metrics.closeRight).toBeLessThanOrEqual(metrics.cardRight + 1)

    await expect(page.getByTestId('close-run-logs-footer-btn')).toBeVisible()
    await page.screenshot({
      path: path.join(SCREENSHOT_DIR, 'vuetify-13-run-logs-dialog-mobile-dark.png'),
    })

    await page.getByTestId('close-run-logs-btn').click()
    await expect(dialog).toBeHidden()

    // Verify long unbroken filename toast wraps cleanly inside mobile viewport with readable Dismiss button
    const longNotice =
      "Purged 'alice_takeout-20261224T173602Z-1_00000PORTRAIT_00100_BURST20181229092730951_COVER.jpg'"
    await page.goto(`/?notice=${encodeURIComponent(longNotice)}`)
    const snackbar = page.getByTestId('app-snackbar')
    const dismissBtn = page.getByTestId('app-snackbar-dismiss')
    await expect(snackbar).toBeVisible()
    await expect(snackbar).toContainText('BURST20181229092730951_COVER.jpg')
    await expect(dismissBtn).toBeVisible()
    await page.waitForTimeout(200)

    const toastMetrics = await page.evaluate(() => {
      const wrapper = document.querySelector(
        '[data-testid="app-snackbar"] .v-snackbar__wrapper',
      ) as HTMLElement
      const dismiss = document.querySelector('[data-testid="app-snackbar-dismiss"]') as HTMLElement
      const text = document.querySelector('.app-snackbar-text') as HTMLElement
      const wRect = wrapper.getBoundingClientRect()
      const dRect = dismiss.getBoundingClientRect()
      const tRect = text.getBoundingClientRect()
      return {
        pageOverflow: document.documentElement.scrollWidth > window.innerWidth,
        wrapperOverflow: wrapper.scrollWidth > wrapper.clientWidth + 1,
        wrapperLeft: wRect.left,
        wrapperRight: wRect.right,
        viewportWidth: window.innerWidth,
        dismissLeft: dRect.left,
        dismissRight: dRect.right,
        dismissBottom: dRect.bottom,
        wrapperBottom: wRect.bottom,
        textRight: tRect.right,
        dismissColor: getComputedStyle(dismiss).color,
        wrapperColor: getComputedStyle(wrapper).color,
      }
    })
    expect(toastMetrics.pageOverflow).toBe(false)
    expect(toastMetrics.wrapperOverflow).toBe(false)
    expect(toastMetrics.wrapperLeft).toBeGreaterThanOrEqual(0)
    expect(toastMetrics.wrapperRight).toBeLessThanOrEqual(toastMetrics.viewportWidth + 1)
    expect(toastMetrics.dismissLeft).toBeGreaterThanOrEqual(toastMetrics.textRight - 2)
    expect(toastMetrics.dismissRight).toBeLessThanOrEqual(toastMetrics.wrapperRight + 1)
    expect(toastMetrics.dismissBottom).toBeLessThanOrEqual(toastMetrics.wrapperBottom + 1)
    expect(toastMetrics.dismissColor).toBe(toastMetrics.wrapperColor)

    await page.screenshot({
      path: path.join(SCREENSHOT_DIR, 'vuetify-18-toast-long-mobile-dark.png'),
    })
    await dismissBtn.click()
    await expect(snackbar).toBeHidden()

    // Verify mobile top bar stays usable during an active run (no redundant Stop Run button, theme + avatar fit cleanly)
    await page.route('**/api/auth/me', async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          auth_enabled: true,
          authenticated: true,
          user: {
            sub: 'sub-alice',
            email: 'alice@example.com',
            name: 'Alice Example',
            picture: null,
          },
        }),
      })
    })
    await page.route('**/api/status*', async (route) => {
      const response = await route.fetch()
      const json = await response.json()
      json.running = true
      json.active_run = {
        run_id: 99,
        trigger: 'manual',
        dry_run: false,
        local_only: false,
        account_filter: null,
        started_at: new Date(Date.now() - 83_000).toISOString(),
        cancelling: false,
        progress: {
          phase: 'downloading',
          account: 'alice',
          batch_id: 'takeout-20260807T030000Z',
          batch_index: 1,
          total_batches: 2,
          current_item: 'takeout-20260807T030000Z-002.zip',
          items_done: 2,
          items_total: 4,
          bytes_done: 1_520_000_000,
          bytes_total: 2_147_483_648,
          percent: 70.8,
          detail: null,
        },
        summary: {
          new_imported: 142,
          exact_dupes_skipped_same_account: 38,
          exact_dupes_skipped_cross_account: 13,
          phash_dupes_quarantined: 4,
          phash_upgrades_replaced: 1,
          errors: 0,
        },
      }
      await route.fulfill({ response, json })
    })

    await page.route('**/api/runs/99/logs*', async (route) => {
      const content = [
        '2026-12-31T10:21:00-0500 INFO    [photounbox.coordinator] Starting sync run #99 (trigger=manual, dry_run=False)',
        '2026-12-31T10:21:14-0500 INFO    [photounbox.drive_fetcher] Downloading takeout-20260807T030000Z-002.zip for alice',
        '2026-12-31T10:22:03-0500 INFO    [photounbox.pipeline] Processing media files: 3,412 / 8,920 (IMG_4821.HEIC)',
      ].join('\n')
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          run_id: 99,
          running: true,
          truncated: false,
          size_bytes: content.length,
          content,
        }),
      })
    })

    await page.goto('/')
    await expect(page.getByTestId('run-state-chip')).toContainText('Syncing')
    await expect(page.getByTestId('header-stop-run-btn')).toHaveCount(0)
    await expect(page.getByTestId('theme-switcher')).toBeVisible()
    await expect(page.getByTestId('user-menu-btn')).toBeVisible()
    await expect(page.getByTestId('active-run-progress-card')).toBeVisible()
    await expect(page.getByTestId('active-run-phase-chip')).toContainText('Downloading')
    await expect(page.getByTestId('active-run-percent')).toContainText('71%')
    await expect(page.getByTestId('active-run-imported')).toContainText('142')
    await expect(page.getByTestId('active-run-exact-dupes')).toContainText('51')
    await expect(page.getByTestId('active-run-logs-link')).toHaveCount(0)
    await expect(page.getByTestId('active-run-logs-btn')).toContainText('View Logs')
    await page.waitForTimeout(200)

    const runningHeaderMetrics = await page.evaluate(() => {
      const themeBtn = document.querySelector('[data-testid="theme-switcher"]') as HTMLElement
      const userBtn = document.querySelector('[data-testid="user-menu-btn"]') as HTMLElement
      const chip = document.querySelector('[data-testid="run-state-chip"]') as HTMLElement
      const logsBtn = document.querySelector('[data-testid="active-run-logs-btn"]') as HTMLElement
      return {
        pageOverflow: document.documentElement.scrollWidth > window.innerWidth,
        viewportWidth: window.innerWidth,
        chipRight: chip.getBoundingClientRect().right,
        themeLeft: themeBtn.getBoundingClientRect().left,
        themeRight: themeBtn.getBoundingClientRect().right,
        userRight: userBtn.getBoundingClientRect().right,
        logsBtnRight: logsBtn.getBoundingClientRect().right,
      }
    })
    expect(runningHeaderMetrics.pageOverflow).toBe(false)
    expect(runningHeaderMetrics.themeLeft).toBeGreaterThanOrEqual(
      runningHeaderMetrics.chipRight - 1,
    )
    expect(runningHeaderMetrics.themeRight).toBeLessThanOrEqual(
      runningHeaderMetrics.viewportWidth + 1,
    )
    expect(runningHeaderMetrics.userRight).toBeLessThanOrEqual(
      runningHeaderMetrics.viewportWidth + 1,
    )
    expect(runningHeaderMetrics.logsBtnRight).toBeLessThanOrEqual(
      runningHeaderMetrics.viewportWidth + 1,
    )

    await page.screenshot({
      path: path.join(SCREENSHOT_DIR, 'vuetify-19-running-topbar-mobile-dark.png'),
    })

    // Clicking View Logs on Dashboard opens the per-run logs dialog directly without navigating away
    await page.getByTestId('active-run-logs-btn').click()
    await expect(page).toHaveURL(/\/$/)
    await expect(page.getByTestId('run-logs-dialog')).toBeVisible()
    await expect(page.getByTestId('run-logs-dialog')).toContainText('Run #99 Logs')
    await expect(page.getByTestId('run-logs-terminal')).toContainText('Starting sync run #99')
    await page.getByTestId('close-run-logs-btn').click()
    await expect(page.getByTestId('run-logs-dialog')).toBeHidden()

    // Also verify desktop Active Run Progress Card on Dashboard & Sync Runs with live table row counts
    await page.setViewportSize({ width: 1440, height: 900 })
    await page.waitForTimeout(250)
    await page.screenshot({
      path: path.join(SCREENSHOT_DIR, 'vuetify-21-active-run-dashboard-desktop-dark.png'),
    })

    await page.route('**/api/runs?*', async (route) => {
      const response = await route.fetch()
      const json = await response.json()
      json.runs = [
        {
          id: 99,
          trigger: 'manual',
          dry_run: false,
          account_filter: null,
          local_only: false,
          status: 'running',
          started_at: new Date(Date.now() - 83_000).toISOString(),
          finished_at: null,
          summary: {
            new_imported: 142,
            exact_dupes_skipped_same_account: 38,
            exact_dupes_skipped_cross_account: 13,
            phash_dupes_quarantined: 4,
            phash_upgrades_replaced: 1,
            errors: 0,
          },
          progress: {
            phase: 'processing',
            account: 'alice',
            batch_id: 'takeout-20260807T030000Z',
            batch_index: 1,
            total_batches: 2,
            current_item: 'IMG_4821.HEIC',
            items_done: 3412,
            items_total: 8920,
            bytes_done: 0,
            bytes_total: 0,
            percent: 38.3,
            detail: null,
          },
          error_message: null,
          has_log: true,
          log_size_bytes: 12400,
        },
        ...(json.runs || []),
      ]
      await route.fulfill({ response, json })
    })
    await page.unroute('**/api/status*')
    await page.route('**/api/status*', async (route) => {
      const response = await route.fetch()
      const json = await response.json()
      json.running = true
      json.active_run = {
        run_id: 99,
        trigger: 'manual',
        dry_run: false,
        local_only: false,
        account_filter: null,
        started_at: new Date(Date.now() - 83_000).toISOString(),
        cancelling: false,
        progress: {
          phase: 'processing',
          account: 'alice',
          batch_id: 'takeout-20260807T030000Z',
          batch_index: 1,
          total_batches: 2,
          current_item: 'IMG_4821.HEIC',
          items_done: 3412,
          items_total: 8920,
          bytes_done: 0,
          bytes_total: 0,
          percent: 38.3,
          detail: null,
        },
        summary: {
          new_imported: 142,
          exact_dupes_skipped_same_account: 38,
          exact_dupes_skipped_cross_account: 13,
          phash_dupes_quarantined: 4,
          phash_upgrades_replaced: 1,
          errors: 0,
        },
      }
      await route.fulfill({ response, json })
    })

    await page.goto('/runs')
    await expect(page.getByTestId('active-run-progress-card')).toBeVisible()
    await expect(page.getByTestId('active-run-phase-chip')).toContainText('Processing')
    await expect(page.getByTestId('active-run-percent')).toContainText('38%')
    await expect(page.getByTestId('active-run-logs-btn')).toContainText('View Logs')
    await expect(page.getByTestId('runs-table')).toContainText('Processing 38%')
    await expect(page.getByTestId('runs-table')).toContainText('142')
    await expect(page.getByTestId('runs-table')).toContainText('51 exact')
    await page.waitForTimeout(250)
    await page.screenshot({
      path: path.join(SCREENSHOT_DIR, 'vuetify-22-active-run-runs-desktop-dark.png'),
    })

    // Clicking View Logs on Sync Runs active card opens Run #99 Logs dialog
    await page.getByTestId('active-run-logs-btn').click()
    await expect(page.getByTestId('run-logs-dialog')).toBeVisible()
    await expect(page.getByTestId('run-logs-dialog')).toContainText('Run #99 Logs')
    await expect(page.getByTestId('run-logs-terminal')).toContainText('IMG_4821.HEIC')
    await page.getByTestId('close-run-logs-btn').click()
    await expect(page.getByTestId('run-logs-dialog')).toBeHidden()

    // Verify Sync Runs active run card on mobile viewport as well
    await page.setViewportSize({ width: 390, height: 844 })
    await page.waitForTimeout(250)
    const runsMobileOverflow = await page.evaluate(
      () => document.documentElement.scrollWidth > window.innerWidth,
    )
    expect(runsMobileOverflow).toBe(false)
    await page.screenshot({
      path: path.join(SCREENSHOT_DIR, 'vuetify-34-active-run-runs-mobile-dark.png'),
    })
    await page.setViewportSize({ width: 1440, height: 900 })

    await page.unroute('**/api/runs/99/logs*')
    await page.unroute('**/api/runs?*')
    await page.unroute('**/api/status*')
    await page.unroute('**/api/auth/me')
  })

  test('renders grouped Dupes Review bursts, filmstrip lightbox, and Scan Library modal on desktop and mobile', async ({
    page,
  }) => {
    await page.goto('/dupes')
    await expect(page).toHaveTitle('PhotoUnbox - Dupes Review')
    await expect(page.getByTestId('dupes-toolbar')).toBeVisible()
    await expect(page.getByTestId('dupes-range-summary')).toContainText(
      'Showing 2 of 2 duplicate groups (3 quarantined files)',
    )
    await expect(page.getByTestId('restore-all-btn')).toContainText('Restore All (3)')
    await expect(page.getByTestId('purge-loaded-btn')).toContainText('Purge Loaded (3)')
    await expect(page.getByTestId('purge-all-btn')).toContainText('Purge All (3)')
    await expect(page.getByTestId('dupes-infinite-sentinel')).toContainText(
      'All 2 duplicate groups loaded',
    )

    const cards = page.locator('[data-testid^="dupe-card-"]')
    await expect(cards).toHaveCount(2)
    await expect(cards.first()).toContainText('3 similar photos')
    await expect(cards.nth(1)).toContainText('2 photos')

    // Ensure virtualized cards are measured cleanly with zero vertical overlap
    await expect
      .poll(async () => {
        const b0 = await cards.nth(0).boundingBox()
        const b1 = await cards.nth(1).boundingBox()
        return b0 && b1 ? b1.y >= b0.y + b0.height : false
      })
      .toBe(true)

    // Scroll each card into view so lazy-loaded <v-img> elements load cleanly
    for (let i = 0; i < 2; i++) {
      await cards.nth(i).scrollIntoViewIfNeeded()
    }

    // Verify all 5 rendered comparison images (3 in burst group + 2 in pair group) loaded
    const imgs = page.locator('.v-img__img')
    await expect(imgs).toHaveCount(5)
    for (let i = 0; i < 5; i++) {
      await imgs.nth(i).scrollIntoViewIfNeeded()
      await expect
        .poll(async () => imgs.nth(i).evaluate((el: HTMLImageElement) => el.naturalWidth))
        .toBeGreaterThan(0)
    }

    // Dark mode screenshot (desktop)
    await page.getByTestId('theme-switcher').click()
    await page.getByTestId('theme-option-dark').click()
    await page.evaluate(() => window.scrollTo(0, 0))
    await page.waitForTimeout(250)
    await page.screenshot({
      path: path.join(SCREENSHOT_DIR, 'vuetify-06-dupes-dark.png'),
      fullPage: true,
    })

    // Light mode screenshot (desktop)
    await page.getByTestId('theme-switcher').click()
    await page.getByTestId('theme-option-light').click()
    await page.evaluate(() => window.scrollTo(0, 0))
    await page.waitForTimeout(250)
    await page.screenshot({
      path: path.join(SCREENSHOT_DIR, 'vuetify-07-dupes-light.png'),
      fullPage: true,
    })

    // Switch back to Dark mode for lightbox & dialog screenshots
    await page.getByTestId('theme-switcher').click()
    await page.getByTestId('theme-option-dark').click()

    // Toggle Keep on the 2nd photo of the 3-photo burst card and verify summary + button update
    const secondKeepToggle = cards.first().locator('[data-testid^="dupe-keep-toggle-"]').nth(1)
    await expect(secondKeepToggle).toContainText('Purge')
    await secondKeepToggle.click()
    await expect(secondKeepToggle).toContainText('Keep')
    await expect(cards.first().locator('[data-testid^="apply-group-btn-"]')).toContainText(
      'Apply: Keep 2, Purge 1',
    )
    // Reset back to Best Only preset
    await cards.first().locator('[data-testid^="preset-best-only-"]').click()
    await expect(cards.first().locator('[data-testid^="apply-group-btn-"]')).toContainText(
      'Apply: Keep 1, Purge 2',
    )

    // Open full-size Filmstrip Lightbox on the 3-photo burst group
    await cards.first().locator('[data-testid^="dupe-member-img-"]').first().click()
    await expect(page.getByTestId('close-lightbox-btn')).toBeVisible()
    await expect(page.getByTestId('lightbox-role-badge')).toContainText('Winner')
    await expect(page.getByTestId('lightbox-keep-badge')).toContainText('Keep')
    await expect(page.getByTestId('lightbox-account-chip')).toContainText('alice')
    await expect(page.getByTestId('lightbox-group-counter')).toContainText('Group 1 / 2')
    await expect(page.getByTestId('lightbox-photo-counter')).toContainText('1 / 3')
    await expect(page.getByTestId('lightbox-filmstrip')).toBeVisible()
    await expect(page.locator('[data-testid^="lightbox-filmstrip-item-"]')).toHaveCount(3)
    await expect(page.getByTestId('lightbox-toggle-keep-btn')).toBeVisible()
    await expect(page.getByTestId('lightbox-keep-only-btn')).toBeVisible()
    await expect(page.getByTestId('lightbox-keep-all-btn')).toBeVisible()
    await expect(page.getByTestId('lightbox-apply-group-btn')).toContainText(
      'Apply: Keep 1, Purge 2',
    )
    await expect(page.getByTestId('lightbox-shortcuts-hint')).toBeVisible()

    // Open docked Info/EXIF drawer and capture desktop lightbox screenshot
    await page.getByTestId('lightbox-info-btn').click()
    await expect(page.getByTestId('lightbox-info-drawer')).toBeVisible()
    await expect(page.getByTestId('info-side-badge')).toContainText('Winner (/photos)')
    await expect(page.getByTestId('info-gps-maps-btn')).toHaveAttribute(
      'href',
      /https:\/\/www\.google\.com\/maps\?q=37\.7749/,
    )
    await page.waitForTimeout(250)
    await page.screenshot({
      path: path.join(SCREENSHOT_DIR, 'vuetify-11-lightbox-dark.png'),
    })

    // Step to photo 2 via keyboard ArrowRight, verify badge/account/info update, toggle Keep via Space
    await page.keyboard.press('ArrowRight')
    await expect(page.getByTestId('lightbox-photo-counter')).toContainText('2 / 3')
    await expect(page.getByTestId('lightbox-role-badge')).toContainText('Quarantined · d=1')
    await expect(page.getByTestId('lightbox-keep-badge')).toContainText('Purge')
    await expect(page.getByTestId('lightbox-account-chip')).toContainText('bob')
    await expect(page.getByTestId('info-account-chip')).toContainText('bob')

    await page.keyboard.press(' ')
    await expect(page.getByTestId('lightbox-keep-badge')).toContainText('Keep')
    await expect(page.getByTestId('lightbox-apply-group-btn')).toContainText(
      'Apply: Keep 2, Purge 1',
    )
    // Toggle back to Purge so default state stays clean
    await page.keyboard.press(' ')
    await expect(page.getByTestId('lightbox-keep-badge')).toContainText('Purge')

    // Jump straight to photo 3 with number key '3'
    await page.keyboard.press('3')
    await expect(page.getByTestId('lightbox-photo-counter')).toContainText('3 / 3')
    await expect(page.getByTestId('lightbox-role-badge')).toContainText('Quarantined · d=3')

    // Keyboard shortcut 'i' closes Info drawer cleanly
    await page.keyboard.press('i')
    await expect(page.getByTestId('lightbox-info-drawer')).toHaveCount(0)

    // Navigate between duplicate groups with ArrowDown / ArrowUp
    await page.keyboard.press('ArrowDown')
    await expect(page.getByTestId('lightbox-group-counter')).toContainText('Group 2 / 2')
    await expect(page.getByTestId('lightbox-photo-counter')).toContainText('1 / 2')
    await page.keyboard.press('ArrowUp')
    await expect(page.getByTestId('lightbox-group-counter')).toContainText('Group 1 / 2')
    await expect(page.getByTestId('lightbox-photo-counter')).toContainText('1 / 3')

    // Test instant Enter resolution in lightbox with mocked resolve route + auto-advance
    await page.route('**/api/dupes/groups/resolve', async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          resolved: true,
          kept_ids: [1],
          promoted_ids: [],
          purged_ids: [2, 3],
          ignored_pairs_added: 0,
          restored_paths: {},
        }),
      })
    })
    await page.keyboard.press('Enter')
    await expect(page.getByTestId('app-snackbar')).toContainText('Kept 1 photo and purged 2')
    await expect(page.getByTestId('lightbox-group-counter')).toContainText('Group 1 / 1')
    await expect(page.getByTestId('lightbox-photo-counter')).toContainText('1 / 2')
    await page.getByTestId('close-lightbox-btn').click()
    await page.unroute('**/api/dupes/groups/resolve')
    await page.getByRole('button', { name: 'Refresh' }).click()
    await expect(cards).toHaveCount(2)

    // Full-group filter test: Max pHash Distance <= 1 matches Group 1 and shows ALL 3 photos (including d=3!)
    await page.getByTestId('dupes-distance-select').click()
    await page.getByRole('option', { name: 'Very close (≤ 1)' }).click()
    await expect(cards).toHaveCount(1)
    await expect(cards.first()).toContainText('3 similar photos')
    await expect(page.getByTestId('restore-all-btn')).toContainText('Restore Filtered (2)')
    await expect(page.getByTestId('purge-all-btn')).toContainText('Purge Filtered (2)')
    await page.getByRole('button', { name: 'Clear Filters' }).click()
    await expect(page.getByTestId('restore-all-btn')).toContainText('Restore All (3)')
    await expect(page.getByTestId('purge-all-btn')).toContainText('Purge All (3)')
    await expect(cards).toHaveCount(2)

    // Verify Group Size sort flips 2-photo pair vs 3-photo burst cleanly
    await page.getByTestId('dupes-sort-select').click()
    await page.getByRole('option', { name: 'Group size' }).click()
    await expect(cards.first()).toContainText('3 similar photos')
    await page.getByTestId('dupes-order-toggle').click()
    await expect(cards.first()).toContainText('2 photos')
    await page.getByTestId('dupes-sort-select').click()
    await page.getByRole('option', { name: 'Match closeness' }).click()

    // Verify desktop Confirm Group Resolution dialog
    await cards.first().locator('[data-testid^="apply-group-btn-"]').click()
    await expect(page.getByTestId('resolve-group-dialog')).toBeVisible()
    await expect(page.getByTestId('confirm-resolve-group-btn')).toContainText(
      'Apply: Keep 1, Purge 2',
    )
    await expect(page.getByTestId('close-resolve-group-icon-btn')).toBeVisible()
    await page.waitForTimeout(200)
    await page.screenshot({
      path: path.join(SCREENSHOT_DIR, 'vuetify-16-confirm-dialog-desktop-dark.png'),
    })
    await page.getByTestId('close-resolve-group-icon-btn').click()
    await expect(page.getByTestId('resolve-group-dialog')).toBeHidden()

    // Verify Scan Library modal with live dry-run preview (finds the seeded aurora burst)
    await page.getByTestId('open-scan-dupes-btn').click()
    await expect(page.getByTestId('scan-dupes-dialog')).toBeVisible()
    await page.getByTestId('scan-dupes-preview-btn').click()
    await expect(page.getByTestId('scan-preview-results')).toBeVisible()
    await expect(page.getByTestId('scan-preview-results')).toContainText('Found 1 group')
    await expect(page.getByTestId('scan-dupes-apply-btn')).toContainText('Move 1 to Dupes Review')
    await page.waitForTimeout(200)
    await page.screenshot({
      path: path.join(SCREENSHOT_DIR, 'vuetify-35-dupes-scan-dialog-dark.png'),
    })
    await page.getByTestId('close-scan-dupes-icon-btn').click()
    await expect(page.getByTestId('scan-dupes-dialog')).toBeHidden()

    // Verify Restore All confirmation dialog clarity & checkbox toggle on desktop
    await page.getByTestId('restore-all-btn').click()
    await expect(page.getByTestId('restore-all-dialog')).toBeVisible()
    await expect(page.getByTestId('restore-remember-ignored-hint')).toContainText(
      'Unchecked (Undo mode)',
    )
    await page.waitForTimeout(200)
    await page.screenshot({
      path: path.join(SCREENSHOT_DIR, 'vuetify-36-dupes-restore-dialog-dark.png'),
    })
    await page.getByTestId('restore-remember-ignored-checkbox').locator('input').check()
    await expect(page.getByTestId('restore-remember-ignored-hint')).toContainText(
      'Checked (Keep permanently)',
    )
    await page.waitForTimeout(200)
    await page.screenshot({
      path: path.join(SCREENSHOT_DIR, 'vuetify-37-dupes-restore-dialog-checked-dark.png'),
    })
    await page.getByTestId('close-restore-all-icon-btn').click()
    await expect(page.getByTestId('restore-all-dialog')).toBeHidden()

    // Verify mobile viewport (390x844) layout, zero horizontal overflow, single-row headers, and filmstrip lightbox
    await page.setViewportSize({ width: 390, height: 844 })
    await page.waitForTimeout(300)

    const mobileHeaderMetrics = await page.evaluate(() => {
      const headers = Array.from(
        document.querySelectorAll('[data-testid="dupe-member-header"]'),
      ) as HTMLElement[]
      const accts = Array.from(
        document.querySelectorAll('[data-testid="dupe-member-account-chip"]'),
      ) as HTMLElement[]
      return {
        count: headers.length,
        maxHeight: Math.max(...headers.map((h) => h.getBoundingClientRect().height)),
        maxRightDelta: Math.max(
          ...headers.map((h, i) =>
            Math.abs(accts[i].getBoundingClientRect().right - h.getBoundingClientRect().right),
          ),
        ),
        pageOverflow: document.documentElement.scrollWidth > window.innerWidth,
      }
    })
    expect(mobileHeaderMetrics.count).toBeGreaterThanOrEqual(3)
    expect(mobileHeaderMetrics.maxHeight).toBeLessThan(40)
    expect(mobileHeaderMetrics.maxRightDelta).toBeLessThan(4)
    expect(mobileHeaderMetrics.pageOverflow).toBe(false)

    // Dismiss any active toast before capturing mobile card screenshot
    const dismissBtn = page.getByRole('button', { name: 'Dismiss' })
    if (await dismissBtn.isVisible()) {
      await dismissBtn.click()
      await expect(dismissBtn).toBeHidden()
    }
    await page.evaluate(() => {
      const card = document.querySelector('[data-testid^="dupe-card-"]') as HTMLElement | null
      if (card) {
        const y = card.getBoundingClientRect().top + window.scrollY - 76
        window.scrollTo({ top: Math.max(0, y), behavior: 'instant' })
      }
    })
    await page.waitForTimeout(250)
    await page.screenshot({
      path: path.join(SCREENSHOT_DIR, 'vuetify-25-dupes-card-mobile-dark.png'),
    })

    // Confirm mobile Purge All dialog stays compact
    await page.getByTestId('purge-all-btn').click()
    const mobileConfirmDialog = page.getByTestId('purge-all-dialog')
    await expect(mobileConfirmDialog).toBeVisible()
    await expect(page.getByTestId('close-purge-all-icon-btn')).toBeVisible()
    await page.waitForTimeout(250)
    const confirmRect = await mobileConfirmDialog.boundingBox()
    expect(confirmRect?.height ?? 0).toBeLessThan(600)
    await page.screenshot({
      path: path.join(SCREENSHOT_DIR, 'vuetify-17-confirm-dialog-mobile-dark.png'),
    })
    await page.getByTestId('close-purge-all-icon-btn').click()
    await expect(mobileConfirmDialog).toBeHidden()

    // Verify mobile Restore All dialog fits cleanly with zero horizontal overflow
    await page.getByTestId('restore-all-btn').click()
    const mobileRestoreDialog = page.getByTestId('restore-all-dialog')
    await expect(mobileRestoreDialog).toBeVisible()
    await page.waitForTimeout(200)
    const restoreOverflow = await page.evaluate(
      () => document.documentElement.scrollWidth > window.innerWidth,
    )
    expect(restoreOverflow).toBe(false)
    await page.screenshot({
      path: path.join(SCREENSHOT_DIR, 'vuetify-38-dupes-restore-dialog-mobile-dark.png'),
    })
    await page.getByTestId('close-restore-all-icon-btn').click()
    await expect(mobileRestoreDialog).toBeHidden()

    // Mobile Filmstrip Lightbox + swipe + Info drawer
    await cards.first().locator('[data-testid^="dupe-member-img-"]').first().scrollIntoViewIfNeeded()
    await cards.first().locator('[data-testid^="dupe-member-img-"]').first().click()
    await expect(page.getByTestId('lightbox-role-badge')).toContainText('Winner')
    await expect(page.getByTestId('lightbox-filmstrip')).toBeVisible()
    await expect(page.getByTestId('lightbox-mobile-account-chip')).toContainText('alice')
    await expect(page.getByTestId('lightbox-info-btn')).toBeVisible()
    await expect(page.getByTestId('lightbox-mobile-toggle-keep-btn')).toBeVisible()
    await expect(page.getByTestId('lightbox-apply-mobile-btn')).toBeVisible()
    await page.waitForTimeout(250)
    await page.screenshot({
      path: path.join(SCREENSHOT_DIR, 'vuetify-26-dupes-lightbox-mobile-dark.png'),
    })

    // Mobile Info/EXIF overlay drawer
    await page.getByTestId('lightbox-info-btn').click()
    await expect(page.getByTestId('lightbox-info-drawer')).toBeVisible()
    await expect(page.getByTestId('lightbox-info-scrim')).toBeVisible()
    await expect(page.getByTestId('info-gps-maps-btn')).toBeVisible()
    await page.waitForTimeout(200)
    await page.screenshot({
      path: path.join(SCREENSHOT_DIR, 'vuetify-33-dupes-lightbox-info-mobile-dark.png'),
    })
    await page.getByTestId('lightbox-info-close-btn').click()
    await expect(page.getByTestId('lightbox-info-drawer')).toHaveCount(0)

    const swipeLightbox = async (startX: number, startY: number, endX: number, endY: number) => {
      await page.getByTestId('lightbox-stage').evaluate(
        (el, coords) => {
          const mkTouch = (x: number, y: number) =>
            new Touch({ identifier: 1, target: el, clientX: x, clientY: y })
          el.dispatchEvent(
            new TouchEvent('touchstart', {
              bubbles: true,
              touches: [mkTouch(coords.startX, coords.startY)],
              changedTouches: [mkTouch(coords.startX, coords.startY)],
            }),
          )
          el.dispatchEvent(
            new TouchEvent('touchmove', {
              bubbles: true,
              touches: [mkTouch(coords.endX, coords.endY)],
              changedTouches: [mkTouch(coords.endX, coords.endY)],
            }),
          )
          el.dispatchEvent(
            new TouchEvent('touchend', {
              bubbles: true,
              touches: [],
              changedTouches: [mkTouch(coords.endX, coords.endY)],
            }),
          )
        },
        { startX, startY, endX, endY },
      )
    }

    // Swipe left advances photo 1 -> photo 2 (bob)
    await swipeLightbox(280, 400, 120, 405)
    await expect(page.getByTestId('lightbox-photo-counter')).toContainText('2 / 3')
    await expect(page.getByTestId('lightbox-mobile-account-chip')).toContainText('bob')

    // Vertical drag does NOT switch photos
    await swipeLightbox(200, 300, 210, 500)
    await expect(page.getByTestId('lightbox-photo-counter')).toContainText('2 / 3')

    // Swipe right returns photo 2 -> photo 1 (alice)
    await swipeLightbox(120, 400, 280, 395)
    await expect(page.getByTestId('lightbox-photo-counter')).toContainText('1 / 3')

    await page.getByTestId('close-lightbox-btn').click()
    await expect(page.getByTestId('close-lightbox-btn')).toBeHidden()
    await page.setViewportSize({ width: 1440, height: 900 })
  })

  test('renders read-only System Config page with Default/Custom badges on desktop and mobile', async ({
    page,
  }) => {
    await page.goto('/config')
    await expect(page).toHaveTitle('PhotoUnbox - Config')
    await expect(page.getByTestId('config-readonly-banner')).toBeVisible()
    await expect(page.getByTestId('config-backups-card')).toBeVisible()
    await expect(
      page.getByTestId('config-backups-card').getByTestId('backups-refresh-btn'),
    ).toBeVisible()
    await page.getByTestId('backups-refresh-btn').click()
    await expect(page.getByTestId('backups-dir')).toContainText('/backups')
    await expect(page.getByTestId('backups-schedule')).toContainText('0 2 * * *')
    await expect(page.getByTestId('backups-schedule')).toContainText('Keep last 7')
    await expect(page.getByTestId('download-db-backup-btn')).toHaveAttribute('href', '/api/backup/db')

    // Trigger an on-demand hot SQLite backup and verify it appears in the stored backups list
    await page.getByTestId('backup-now-btn').click()
    await expect(page.getByTestId('backups-list')).toContainText('photounbox-sync-')
    const dismissToastBtn = page.getByRole('button', { name: 'Dismiss' })
    await expect(dismissToastBtn).toBeVisible()
    await dismissToastBtn.click()
    await expect(dismissToastBtn).toBeHidden()

    // Verify live backup download endpoint streams a valid SQLite file
    const liveDbResp = await page.request.get('/api/backup/db')
    expect(liveDbResp.status()).toBe(200)
    const liveDbBytes = await liveDbResp.body()
    expect(liveDbBytes.subarray(0, 16).toString('utf8')).toBe('SQLite format 3\0')

    await expect(page.getByTestId('config-section-schedule_sync')).toBeVisible()
    await expect(page.getByTestId('config-section-dedupe_edits')).toBeVisible()
    await expect(page.getByTestId('config-section-oauth_auth')).toBeVisible()
    await expect(page.getByTestId('config-section-storage_runtime')).toBeVisible()
    await expect(page.getByTestId('config-section-notifications')).toBeVisible()
    await expect(page.getByTestId('config-row-NTFY_URL')).toBeVisible()
    await expect(page.getByTestId('config-row-STALE_EXPORT_ALERT_DAYS')).toBeVisible()
    await expect(page.getByTestId('config-value-STALE_EXPORT_ALERT_DAYS')).toContainText('40 days')
    await expect(page.getByTestId('ntfy-test-btn')).toBeDisabled()
    await expect(page.getByTestId('config-row-BACKUP_CRON')).toBeVisible()
    await expect(page.getByTestId('config-row-BACKUP_RETENTION_COUNT')).toBeVisible()
    await expect(page.getByTestId('config-row-BACKUP_DIR')).toBeVisible()

    // Seeded dev container overrides TZ=America/New_York and DRY_RUN=true while keeping SCHEDULE_CRON default
    await expect(page.getByTestId('config-badge-TZ')).toContainText('Custom')
    await expect(page.getByTestId('config-default-TZ')).toContainText('UTC')
    await expect(page.getByTestId('config-badge-SCHEDULE_CRON')).toContainText('Default')
    await expect(page.getByTestId('config-value-GOOGLE_CLIENT_SECRET')).toContainText('Configured')

    await page.getByTestId('theme-switcher').click()
    await page.getByTestId('theme-option-dark').click()
    await page.waitForTimeout(250)
    await page.screenshot({
      path: path.join(SCREENSHOT_DIR, 'vuetify-23-config-desktop-dark.png'),
      fullPage: true,
    })

    // Verify All/Custom scope toggle sits below the Database Backups card beside the search input
    const desktopPlacement = await page.evaluate(() => {
      const backups = document
        .querySelector('[data-testid="config-backups-card"]')!
        .getBoundingClientRect()
      const search = document
        .querySelector('[data-testid="config-search-input"]')!
        .getBoundingClientRect()
      const toggle = document
        .querySelector('[data-testid="config-scope-toggle"]')!
        .getBoundingClientRect()
      return {
        toggleBelowBackups: toggle.top >= backups.bottom - 1,
        toggleBesideSearch: Math.abs(toggle.top + toggle.height / 2 - (search.top + search.height / 2)) < 12,
      }
    })
    expect(desktopPlacement.toggleBelowBackups).toBe(true)
    expect(desktopPlacement.toggleBesideSearch).toBe(true)

    // Filter to Custom overrides only
    await page.getByTestId('config-filter-custom').click()
    await expect(page.getByTestId('config-row-TZ')).toBeVisible()
    await expect(page.getByTestId('config-row-SCHEDULE_CRON')).toHaveCount(0)

    // Switch back to All and search for EDIT_POLICY
    await page.getByTestId('config-filter-all').click()
    await page.getByTestId('config-search-input').locator('input').fill('EDIT_POLICY')
    await expect(page.getByTestId('config-row-EDIT_POLICY')).toBeVisible()
    await expect(page.getByTestId('config-row-TZ')).toHaveCount(0)
    await page.getByTestId('config-search-input').locator('input').fill('')

    // Verify clean mobile layout (390x844) with zero horizontal overflow or clipped alert contents
    await page.setViewportSize({ width: 390, height: 844 })
    await page.waitForTimeout(250)
    const mobileConfigMetrics = await page.evaluate(() => {
      const alert = document.querySelector('[data-testid="config-readonly-banner"]') as HTMLElement
      const copyBtn = document.querySelector(
        '[data-testid="config-copy-redirect-btn"]',
      ) as HTMLElement
      return {
        pageOverflow: document.documentElement.scrollWidth > window.innerWidth,
        alertOverflow: alert.scrollWidth > alert.clientWidth + 1,
        copyRight: copyBtn.getBoundingClientRect().right,
        alertRight: alert.getBoundingClientRect().right,
      }
    })
    expect(mobileConfigMetrics.pageOverflow).toBe(false)
    expect(mobileConfigMetrics.alertOverflow).toBe(false)
    expect(mobileConfigMetrics.copyRight).toBeLessThanOrEqual(mobileConfigMetrics.alertRight + 1)
    await page.screenshot({
      path: path.join(SCREENSHOT_DIR, 'vuetify-24-config-mobile-dark.png'),
    })

    // Verify deleting a persisted backup via confirmation dialog removes it from /backups
    await page.setViewportSize({ width: 1440, height: 900 })
    const deleteBackupBtn = page.locator('[data-testid^="delete-backup-"]').first()
    await expect(deleteBackupBtn).toBeVisible()
    await deleteBackupBtn.click()
    await expect(page.getByTestId('delete-backup-dialog')).toBeVisible()
    await page.getByTestId('close-delete-backup-icon-btn').click()
    await expect(page.getByTestId('delete-backup-dialog')).toBeHidden()
    await deleteBackupBtn.click()
    await expect(page.getByTestId('delete-backup-dialog')).toBeVisible()
    await page.getByTestId('confirm-delete-backup-btn').click()
    await expect(page.getByTestId('delete-backup-dialog')).toBeHidden()
    await expect(page.getByTestId('app-snackbar')).toContainText('Deleted backup photounbox-sync-')
    await expect(page.getByTestId('backups-list')).toContainText('No backups stored in')
  })

  test('browses Photo Library with timeline scrubber, video cards, lightbox, and multi-select Live Photo purge', async ({
    page,
  }) => {
    await page.goto('/library')
    await expect(page).toHaveTitle('PhotoUnbox - Photo Library')
    await expect(page.getByTestId('library-grid')).toBeVisible()
    await expect(page.getByTestId('timeline-scrubber')).toBeVisible()

    // Switch to dark theme and verify photo thumbnails and video placeholder cards load cleanly
    await page.getByTestId('theme-switcher').click()
    await page.getByTestId('theme-option-dark').click()
    await page.waitForTimeout(400)

    const videoBadge = page.locator('[data-testid^="video-badge-"]').first()
    await expect(videoBadge).toBeVisible()
    const liveBadge = page.locator('[data-testid^="live-badge-"]').first()
    await expect(liveBadge).toBeVisible()

    // Desktop Photo Library screenshot
    await page.evaluate(() => window.scrollTo(0, 0))
    await page.waitForTimeout(150)
    await page.screenshot({
      path: path.join(SCREENSHOT_DIR, 'vuetify-25-library-desktop-dark.png'),
      fullPage: true,
    })

    // Test Jump to Month dropdown (jump to 2024) + seamless backward auto-load from lightbox
    await page.getByTestId('library-jump-month').click()
    await page.getByRole('option', { name: /2024/ }).first().click()
    await expect(page.getByTestId('library-jump-banner')).toBeVisible()
    await page.locator('.library-tile').first().click()
    await expect(page.getByTestId('library-lightbox')).toBeVisible()
    const jumpedFilename = await page.getByTestId('library-lightbox-filename').innerText()
    // Clicking Previous at index 0 of a mid-timeline jump seamlessly loads newer items above
    await expect(page.getByTestId('library-lightbox-prev-btn')).toBeVisible()
    await page.getByTestId('library-lightbox-prev-btn').click()
    await expect(page.getByTestId('library-lightbox-filename')).not.toHaveText(jumpedFilename)
    await page.getByTestId('library-lightbox-close-btn').click()
    await expect(page.getByTestId('library-jump-banner')).toBeHidden()

    // Open Live Photo still in lightbox and verify Info/EXIF drawer, Play Live toggle, and navigation
    const liveTile = page.locator('.library-tile', { has: page.locator('[data-testid^="live-badge-"]') }).first()
    await liveTile.click()
    await expect(page.getByTestId('library-lightbox')).toBeVisible()
    await expect(page.getByTestId('lightbox-live-toggle-btn')).toBeVisible()
    await expect(page.getByTestId('lightbox-info-btn')).toBeVisible()
    await expect(page.getByTestId('lightbox-info-drawer')).toHaveCount(0)

    // Open Lightbox Info/EXIF drawer via button and verify embedded EXIF/XMP/IPTC + DB record details
    await page.getByTestId('lightbox-info-btn').click()
    const infoDrawer = page.getByTestId('lightbox-info-drawer')
    await expect(infoDrawer).toBeVisible()
    await expect(page.getByTestId('info-favorite-chip')).toContainText('Favorite')
    await expect(page.getByTestId('info-caption-text')).toContainText(
      'Golden hour over the coastal ridge',
    )
    await expect(page.getByTestId('info-person-Alice Example')).toBeVisible()
    await expect(page.getByTestId('info-person-Bob Example')).toBeVisible()
    await expect(page.getByTestId('info-keywords-list')).toContainText('Summer Trip')
    await expect(page.getByTestId('info-camera-name')).toContainText('Apple iPhone 15 Pro')
    await expect(page.getByTestId('info-exposure-pills')).toContainText('ƒ/1.8')
    await expect(page.getByTestId('info-exposure-pills')).toContainText('1/250 s')
    await expect(page.getByTestId('info-exposure-pills')).toContainText('ISO 100')
    await expect(page.getByTestId('info-gps-coords')).toContainText('37.77490, -122.41940')
    await expect(page.getByTestId('info-gps-maps-btn')).toHaveAttribute(
      'href',
      /https:\/\/www\.google\.com\/maps\?q=37\.7749/,
    )
    await expect(page.getByTestId('info-live-photo-row')).toContainText('IMG_4821.MOV')
    await expect(page.getByTestId('info-account-chip')).toContainText('alice')
    await expect(page.getByTestId('info-dest-path')).toContainText('IMG_4821.HEIC')
    await page.waitForTimeout(250)
    await page.screenshot({
      path: path.join(SCREENSHOT_DIR, 'vuetify-26-library-lightbox-dark.png'),
    })

    // Keyboard shortcut 'i' closes and re-opens the Info drawer cleanly
    await page.keyboard.press('i')
    await expect(infoDrawer).toHaveCount(0)
    await page.keyboard.press('i')
    await expect(infoDrawer).toBeVisible()
    await page.getByTestId('lightbox-info-close-btn').click()
    await expect(infoDrawer).toHaveCount(0)

    await page.getByTestId('lightbox-live-toggle-btn').click()
    await expect(page.getByTestId('lightbox-live-video-player')).toBeVisible()
    await page.getByTestId('library-lightbox-close-btn').click()
    await expect(page.getByTestId('library-lightbox')).toBeHidden()

    // Filter to Videos only, verify lightweight video placeholder card renders, and verify lightbox video playback
    await page.getByTestId('library-type-video').click()
    await expect(page.locator('[data-testid^="video-badge-"]').first()).toBeVisible()
    await expect(page.locator('[data-testid^="video-card-"]').first()).toBeVisible()
    await page.locator('.library-tile').first().click()
    await expect(page.getByTestId('lightbox-video-player')).toBeVisible()
    await expect
      .poll(async () =>
        page
          .getByTestId('lightbox-video-player')
          .evaluate((el: HTMLVideoElement) => el.videoWidth),
      )
      .toBeGreaterThan(0)
    await page.getByTestId('library-lightbox-close-btn').click()
    await expect(page.getByTestId('library-lightbox')).toBeHidden()
    await page.getByTestId('library-type-all').click()
    await expect(liveBadge).toBeVisible()

    // Enter Select mode, select the Live Photo still + another photo, and verify paired Live video warning
    await page.getByTestId('library-select-mode-btn').click()
    await expect(page.getByTestId('library-selection-bar')).toBeVisible()
    const beforeCount = await page.locator('.library-tile').count()
    await liveTile.click()
    await expect(page.getByTestId('selection-live-video-note')).toContainText('paired Live video')
    await page.waitForTimeout(200)
    await page.screenshot({
      path: path.join(SCREENSHOT_DIR, 'vuetify-27-library-select-dark.png'),
    })

    // Confirm purge via dialog and verify BOTH the Live Photo still AND its companion video are removed
    await page.getByTestId('library-purge-selected-btn').click()
    await expect(page.getByTestId('library-purge-dialog')).toBeVisible()
    await expect(page.getByTestId('purge-dialog-live-warning')).toContainText(
      '1 paired Live Photo companion video',
    )
    await page.getByTestId('confirm-library-purge-btn').click()
    await expect(page.getByTestId('library-purge-dialog')).toBeHidden()
    await expect(page.getByTestId('app-snackbar')).toContainText('Permanently purged 2 files')
    await expect(page.locator('.library-tile')).toHaveCount(beforeCount - 2)

    // Mobile viewport screenshot (390x844) with zero horizontal overflow
    const dismissPurgeToast = page.getByRole('button', { name: 'Dismiss' })
    if (await dismissPurgeToast.isVisible()) {
      await dismissPurgeToast.click()
      await expect(dismissPurgeToast).toBeHidden()
    }
    await page.setViewportSize({ width: 390, height: 844 })
    await page.evaluate(() => window.scrollTo(0, 0))
    await page.waitForTimeout(250)
    const mobileOverflow = await page.evaluate(
      () => document.documentElement.scrollWidth > window.innerWidth,
    )
    expect(mobileOverflow).toBe(false)
    await page.screenshot({
      path: path.join(SCREENSHOT_DIR, 'vuetify-28-library-mobile-dark.png'),
    })

    // Verify horizontal touch swipe left/right works on mobile full-screen lightbox
    // and that long filenames truncate cleanly without pushing top-bar action icons off-screen
    await page.locator('.library-tile').first().click()
    await expect(page.getByTestId('library-lightbox')).toBeVisible()
    const firstMobileName = await page.getByTestId('library-lightbox-filename').innerText()

    // Inject a very long Pixel-style filename in the DOM to verify truncation never clips right-side icons
    // and that mobile controls provide comfortable >= 44px touch targets
    await page.getByTestId('library-lightbox-filename').evaluate((el) => {
      el.textContent = 'PXL_20261125_213541480.TS-000~3_LONG_FILENAME_EXAMPLE.jpg'
    })
    await page.waitForTimeout(150)
    await expect(page.getByTestId('library-lightbox-mobile-actions')).toBeVisible()
    const mobileLightboxMetrics = await page.evaluate(() => {
      const topbar = document.querySelector('[data-testid="library-lightbox-topbar"]') as HTMLElement
      const filename = document.querySelector(
        '[data-testid="library-lightbox-filename"]',
      ) as HTMLElement
      const infoBtn = document.querySelector('[data-testid="lightbox-info-btn"]') as HTMLElement
      const dlBtn = document.querySelector('[data-testid="lightbox-download-btn"]') as HTMLElement
      const purgeBtn = document.querySelector('[data-testid="lightbox-purge-btn"]') as HTMLElement
      const closeBtn = document.querySelector(
        '[data-testid="library-lightbox-close-btn"]',
      ) as HTMLElement
      const fRect = filename.getBoundingClientRect()
      const cRect = closeBtn.getBoundingClientRect()
      const iRect = infoBtn.getBoundingClientRect()
      const dRect = dlBtn.getBoundingClientRect()
      const pRect = purgeBtn.getBoundingClientRect()
      return {
        viewportWidth: window.innerWidth,
        topbarOverflow: topbar.scrollWidth > topbar.clientWidth + 1,
        filenameRight: fRect.right,
        closeLeft: cRect.left,
        closeRight: cRect.right,
        closeWidth: cRect.width,
        closeHeight: cRect.height,
        infoHeight: iRect.height,
        dlHeight: dRect.height,
        purgeHeight: pRect.height,
        purgeRight: pRect.right,
      }
    })
    expect(mobileLightboxMetrics.topbarOverflow).toBe(false)
    expect(mobileLightboxMetrics.closeLeft).toBeGreaterThanOrEqual(
      mobileLightboxMetrics.filenameRight - 1,
    )
    expect(mobileLightboxMetrics.closeRight).toBeLessThanOrEqual(
      mobileLightboxMetrics.viewportWidth + 1,
    )
    // Allow 0.5px tolerance for Chromium subpixel layout rounding (e.g. 43.999996px on a 44px button)
    expect(mobileLightboxMetrics.closeWidth).toBeGreaterThanOrEqual(43.5)
    expect(mobileLightboxMetrics.closeHeight).toBeGreaterThanOrEqual(43.5)
    expect(mobileLightboxMetrics.infoHeight).toBeGreaterThanOrEqual(43.5)
    expect(mobileLightboxMetrics.dlHeight).toBeGreaterThanOrEqual(43.5)
    expect(mobileLightboxMetrics.purgeHeight).toBeGreaterThanOrEqual(43.5)
    expect(mobileLightboxMetrics.purgeRight).toBeLessThanOrEqual(
      mobileLightboxMetrics.viewportWidth + 1,
    )
    await page.screenshot({
      path: path.join(SCREENSHOT_DIR, 'vuetify-32-library-lightbox-mobile-dark.png'),
    })
    // Restore original filename text before swipe assertion
    await page.getByTestId('library-lightbox-filename').evaluate((el, orig) => {
      el.textContent = orig
    }, firstMobileName)
    const swipeLibraryStage = async (startX: number, startY: number, endX: number, endY: number) => {
      await page.getByTestId('library-lightbox-stage').evaluate(
        (el, coords) => {
          const mkTouch = (x: number, y: number) =>
            new Touch({ identifier: 1, target: el, clientX: x, clientY: y })
          el.dispatchEvent(
            new TouchEvent('touchstart', {
              bubbles: true,
              touches: [mkTouch(coords.startX, coords.startY)],
              changedTouches: [mkTouch(coords.startX, coords.startY)],
            }),
          )
          el.dispatchEvent(
            new TouchEvent('touchmove', {
              bubbles: true,
              touches: [mkTouch(coords.endX, coords.endY)],
              changedTouches: [mkTouch(coords.endX, coords.endY)],
            }),
          )
          el.dispatchEvent(
            new TouchEvent('touchend', {
              bubbles: true,
              touches: [],
              changedTouches: [mkTouch(coords.endX, coords.endY)],
            }),
          )
        },
        { startX, startY, endX, endY },
      )
    }
    await swipeLibraryStage(300, 400, 100, 405)
    await expect(page.getByTestId('library-lightbox-filename')).not.toHaveText(firstMobileName)
    await swipeLibraryStage(100, 400, 300, 395)
    await expect(page.getByTestId('library-lightbox-filename')).toHaveText(firstMobileName)

    // Verify mobile Info/EXIF drawer opens as a clean bottom overlay sheet with zero horizontal overflow
    await page.getByTestId('lightbox-info-btn').click()
    await expect(page.getByTestId('lightbox-info-drawer')).toBeVisible()
    await expect(page.getByTestId('lightbox-info-scrim')).toBeVisible()
    await expect(page.getByTestId('info-filename')).toBeVisible()
    const mobileDrawerOverflow = await page.evaluate(
      () => document.documentElement.scrollWidth > window.innerWidth,
    )
    expect(mobileDrawerOverflow).toBe(false)
    await page.getByTestId('lightbox-info-close-btn').click()
    await expect(page.getByTestId('lightbox-info-drawer')).toHaveCount(0)

    await page.getByTestId('library-lightbox-close-btn').click()
    await expect(page.getByTestId('library-lightbox')).toBeHidden()
  })

  test('renders Google OIDC Sign-In gate and top-bar user profile menu when auth is enabled', async ({
    page,
  }) => {
    // 1. Unauthenticated state -> Sign-In gate with error notice
    await page.route('**/api/auth/me', async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          auth_enabled: true,
          authenticated: false,
          user: null,
        }),
      })
    })

    await page.goto('/?auth_error=Access%20denied%3A%20not%20authorized')
    await expect(page).toHaveTitle('PhotoUnbox - Sign In')
    await expect(page.getByTestId('login-card')).toBeVisible()
    await expect(page.getByTestId('login-error-alert')).toContainText('Access denied')
    await expect(page.getByTestId('google-signin-btn')).toHaveAttribute('href', '/auth/login')
    await page.getByTestId('login-theme-switcher').click()
    await page.getByRole('listitem').filter({ hasText: 'Dark' }).click()
    await page.waitForTimeout(250)
    await page.screenshot({
      path: path.join(SCREENSHOT_DIR, 'vuetify-08-login-dark.png'),
      fullPage: true,
    })

    await page.getByTestId('login-theme-switcher').click()
    await page.getByRole('listitem').filter({ hasText: 'Light' }).click()
    await page.waitForTimeout(250)
    await page.screenshot({
      path: path.join(SCREENSHOT_DIR, 'vuetify-09-login-light.png'),
      fullPage: true,
    })

    // 2. Authenticated state -> Top-bar user avatar menu shows name, email, and Sign out
    await page.unroute('**/api/auth/me')
    await page.route('**/api/auth/me', async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          auth_enabled: true,
          authenticated: true,
          user: {
            sub: 'sub-alice',
            email: 'alice@example.com',
            name: 'Alice Example',
            picture: null,
          },
        }),
      })
    })

    await page.goto('/')
    await expect(page.getByTestId('user-menu-btn')).toBeVisible()
    await page.getByTestId('theme-switcher').click()
    await page.getByTestId('theme-option-dark').click()
    await page.getByTestId('user-menu-btn').click()
    await expect(page.getByTestId('user-menu-card')).toBeVisible()
    await expect(page.getByTestId('user-menu-name')).toContainText('Alice Example')
    await expect(page.getByTestId('user-menu-email')).toContainText('alice@example.com')
    await expect(page.getByTestId('sign-out-btn')).toBeVisible()
    await expect(page.getByTestId('sign-out-all-btn')).toBeVisible()
    await page.waitForTimeout(250)
    await page.screenshot({
      path: path.join(SCREENSHOT_DIR, 'vuetify-10-user-menu-dark.png'),
      fullPage: true,
    })
  })
})
