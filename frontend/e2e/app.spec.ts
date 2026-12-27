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
    await expect(page).toHaveTitle('PhotoUnbox')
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
    await expect(page.getByTestId('kpi-accounts-count')).toContainText('3')
    await expect(page.getByTestId('kpi-quarantined')).toContainText('2')

    // Verify top app bar stays clean (no redundant Dry-Run/Sync Now buttons) and brand stays visible when drawer collapses
    await expect(page.getByTestId('header-dry-run-btn')).toHaveCount(0)
    await expect(page.getByTestId('header-sync-now-btn')).toHaveCount(0)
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

  test('navigates Accounts page, edits folder inline, and captures screenshots', async ({
    page,
  }) => {
    await page.goto('/accounts')
    await expect(page.getByTestId('accounts-table')).toContainText('alice@example.com')
    await expect(page.getByTestId('accounts-table')).toContainText('Needs Re-auth')

    // Dark screenshot
    await page.getByTestId('theme-switcher').click()
    await page.getByTestId('theme-option-dark').click()
    await page.evaluate(() => window.scrollTo(0, 0))
    await page.waitForTimeout(250)
    await page.screenshot({
      path: path.join(SCREENSHOT_DIR, 'vuetify-03-accounts-dark.png'),
      fullPage: true,
    })

    // Light screenshot
    await page.getByTestId('theme-switcher').click()
    await page.getByTestId('theme-option-light').click()
    await page.evaluate(() => window.scrollTo(0, 0))
    await page.waitForTimeout(250)
    await page.screenshot({
      path: path.join(SCREENSHOT_DIR, 'vuetify-04-accounts-light.png'),
      fullPage: true,
    })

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
  })

  test('navigates Runs & Logs page and triggers a local-only dry-run', async ({ page }) => {
    await page.goto('/runs')
    await expect(page.getByTestId('runs-table')).toBeVisible()
    await expect(page.getByTestId('logs-terminal')).toContainText('PhotoUnbox')

    await page.getByTestId('theme-switcher').click()
    await page.getByTestId('theme-option-dark').click()
    await page.waitForTimeout(250)
    await page.screenshot({
      path: path.join(SCREENSHOT_DIR, 'vuetify-05-runs-dark.png'),
      fullPage: true,
    })

    await page.getByTestId('local-dry-run-btn').click()
    await expect(page.getByTestId('app-snackbar')).toContainText('Dry-run started')
  })

  test('renders Dupes Review side-by-side HEIC/JPEG thumbnails and lightbox preview', async ({
    page,
  }) => {
    await page.goto('/dupes')
    await expect(page.getByTestId('dupes-toolbar')).toBeVisible()
    await expect(page.getByTestId('dupes-range-summary')).toContainText('Showing 2 of 2')
    await expect(page.getByTestId('purge-loaded-btn')).toContainText('Purge Loaded (2)')
    await expect(page.getByTestId('purge-all-btn')).toContainText('Purge All (2)')
    await expect(page.getByTestId('dupes-infinite-sentinel')).toContainText('All 2 duplicates loaded')

    const cards = page.locator('[data-testid^="dupe-card-"]')
    await expect(cards).toHaveCount(2)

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

    // Verify all rendered comparison images loaded with naturalWidth > 0
    const imgs = page.locator('.v-img__img')
    await expect(imgs).toHaveCount(4)
    for (let i = 0; i < 4; i++) {
      await imgs.nth(i).scrollIntoViewIfNeeded()
      await expect
        .poll(async () => imgs.nth(i).evaluate((el: HTMLImageElement) => el.naturalWidth))
        .toBeGreaterThan(0)
    }

    // Dark mode screenshot
    await page.getByTestId('theme-switcher').click()
    await page.getByTestId('theme-option-dark').click()
    await page.evaluate(() => window.scrollTo(0, 0))
    await page.waitForTimeout(250)
    await page.screenshot({
      path: path.join(SCREENSHOT_DIR, 'vuetify-06-dupes-dark.png'),
      fullPage: true,
    })

    // Light mode screenshot
    await page.getByTestId('theme-switcher').click()
    await page.getByTestId('theme-option-light').click()
    await page.evaluate(() => window.scrollTo(0, 0))
    await page.waitForTimeout(250)
    await page.screenshot({
      path: path.join(SCREENSHOT_DIR, 'vuetify-07-dupes-light.png'),
      fullPage: true,
    })

    // Open full-size lightbox preview and close it cleanly
    await page.locator('[data-testid^="dupe-winner-img-"]').first().click()
    await expect(page.getByTestId('close-lightbox-btn')).toBeVisible()
    await page.getByTestId('close-lightbox-btn').click()
    await expect(page.getByTestId('close-lightbox-btn')).toBeHidden()

    // Filter by Max pHash Distance <= 1 and confirm button switches to Purge Filtered (1)
    await page.getByTestId('dupes-distance-select').click()
    await page.getByRole('option', { name: 'Very close (≤ 1)' }).click()
    await expect(page.getByTestId('purge-all-btn')).toContainText('Purge Filtered (1)')
    await expect(cards).toHaveCount(1)
    await page.getByRole('button', { name: 'Clear Filters' }).click()
    await expect(page.getByTestId('purge-all-btn')).toContainText('Purge All (2)')
    await expect(cards).toHaveCount(2)

    // Verify Date Captured sort + Asc/Desc order toggle flips card order cleanly
    await page.getByTestId('dupes-sort-select').click()
    await page.getByRole('option', { name: 'Date captured' }).click()
    await expect(cards.first()).toContainText('PXL_20250803_compressed.jpg')
    await page.getByTestId('dupes-order-toggle').click()
    await expect(cards.first()).toContainText('IMG_4821_shared.jpg')
    // Reset sort back to Match closeness
    await page.getByTestId('dupes-sort-select').click()
    await page.getByRole('option', { name: 'Match closeness' }).click()

    // Verify split action dropdown reveals Keep Both, Swap Winner, & Purge Both, and test round-trip Swap Winner
    const firstMenuBtn = page.locator('[data-testid^="dupe-actions-menu-"]').first()
    await firstMenuBtn.click()
    await expect(page.locator('[data-testid^="keep-both-option-"]').first()).toBeVisible()
    await expect(page.locator('[data-testid^="swap-winner-option-"]').first()).toBeVisible()
    await expect(page.locator('[data-testid^="purge-both-option-"]').first()).toBeVisible()
    await page.locator('[data-testid^="swap-winner-option-"]').first().click()
    await page.getByTestId('confirm-swap-winner-btn').click()
    await expect(page.getByTestId('app-snackbar')).toContainText('Promoted')

    // Swap back so demo state stays clean for repeated runs
    await page.locator('[data-testid^="dupe-actions-menu-"]').first().click()
    await page.locator('[data-testid^="swap-winner-option-"]').first().click()
    await page.getByTestId('confirm-swap-winner-btn').click()
    await expect(page.getByTestId('app-snackbar')).toContainText('Promoted')

    // Verify zero horizontal overflow and zero card overlap on narrow mobile viewport (390x844)
    await page.setViewportSize({ width: 390, height: 844 })
    await page.waitForTimeout(300)
    const hasOverflow = await page.evaluate(
      () => document.documentElement.scrollWidth > window.innerWidth,
    )
    expect(hasOverflow).toBe(false)
    await expect
      .poll(async () => {
        const b0 = await cards.nth(0).boundingBox()
        const b1 = await cards.nth(1).boundingBox()
        return b0 && b1 ? b1.y >= b0.y + b0.height : false
      })
      .toBe(true)
  })
})
