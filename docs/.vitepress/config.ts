import { spawnSync } from 'node:child_process'
import { defineConfig } from 'vitepress'

const hasGit = spawnSync('git', ['--version'], { stdio: 'ignore' }).status === 0

export default defineConfig({
  title: 'PhotoUnbox',
  description:
    'Unbox, merge & deduplicate Google Photos Takeout archives into a clean chronological media library.',
  base: '/photounbox/',
  lastUpdated: hasGit,
  cleanUrls: true,

  head: [
    ['link', { rel: 'icon', href: '/photounbox/favicon.ico' }],
    ['link', { rel: 'icon', type: 'image/png', sizes: '32x32', href: '/photounbox/favicon-32x32.png' }],
    ['link', { rel: 'icon', type: 'image/png', sizes: '16x16', href: '/photounbox/favicon-16x16.png' }],
    ['link', { rel: 'apple-touch-icon', sizes: '180x180', href: '/photounbox/apple-touch-icon.png' }],
    ['meta', { name: 'theme-color', content: '#1565c0' }],
  ],

  themeConfig: {
    logo: '/logo.png',
    siteTitle: 'PhotoUnbox',

    nav: [
      { text: 'Guide', link: '/guide/architecture', activeMatch: '/guide/' },
      { text: 'Features', link: '/features/deduplication', activeMatch: '/features/' },
      { text: 'Reference', link: '/reference/configuration', activeMatch: '/reference/' },
      { text: 'Gallery', link: '/gallery' },
      { text: 'Development', link: '/development/local-dev', activeMatch: '/development/' },
    ],

    sidebar: {
      '/guide/': [
        {
          text: 'Introduction',
          items: [
            { text: 'How PhotoUnbox Works', link: '/guide/architecture' },
            { text: 'Getting Started', link: '/guide/getting-started' },
          ],
        },
        {
          text: 'Setup Walkthrough',
          items: [
            { text: 'Google Cloud OAuth', link: '/guide/google-oauth' },
            { text: 'Deploy Container', link: '/guide/deployment' },
            { text: 'Connect & Schedule Takeout', link: '/guide/takeout-setup' },
            { text: 'Local Staging Mode', link: '/guide/local-staging' },
          ],
        },
      ],
      '/features/': [
        {
          text: 'Features & Workflows',
          items: [
            { text: 'Deduplication & Dupes Review', link: '/features/deduplication' },
            { text: 'Metadata & Organization', link: '/features/metadata' },
            { text: 'Authentication & Security', link: '/features/authentication' },
            { text: 'Backups & Self-Healing', link: '/features/backups' },
            { text: 'Notifications & Webhooks', link: '/features/notifications' },
          ],
        },
      ],
      '/reference/': [
        {
          text: 'Reference',
          items: [
            { text: 'Configuration & Volumes', link: '/reference/configuration' },
            { text: 'CLI Commands', link: '/reference/cli' },
          ],
        },
      ],
      '/development/': [
        {
          text: 'Development',
          items: [
            { text: 'Local Dev & Testing', link: '/development/local-dev' },
          ],
        },
      ],
    },

    socialLinks: [
      { icon: 'github', link: 'https://github.com/joshshannon/photounbox' },
    ],

    search: {
      provider: 'local',
    },

    editLink: {
      pattern: 'https://github.com/joshshannon/photounbox/edit/main/docs/:path',
      text: 'Edit this page on GitHub',
    },

    footer: {
      message: 'PhotoUnbox · Released under the MIT License.',
      copyright: 'Copyright © 2026 Joshua Shannon',
    },

    outline: {
      level: [2, 3],
    },
  },
})
