import { createRouter, createWebHistory } from 'vue-router'
import DashboardPage from '../pages/DashboardPage.vue'
import LibraryPage from '../pages/LibraryPage.vue'
import AccountsPage from '../pages/AccountsPage.vue'
import RunsPage from '../pages/RunsPage.vue'
import LogsPage from '../pages/LogsPage.vue'
import DupesPage from '../pages/DupesPage.vue'
import ConfigPage from '../pages/ConfigPage.vue'

export const router = createRouter({
  history: createWebHistory(),
  scrollBehavior(to, _from, savedPosition) {
    if (savedPosition) {
      return savedPosition
    }
    if (to.hash) {
      return { el: to.hash, behavior: 'smooth' }
    }
    return { top: 0, left: 0 }
  },
  routes: [
    { path: '/', name: 'dashboard', component: DashboardPage, meta: { title: 'Dashboard' } },
    { path: '/library', name: 'library', component: LibraryPage, meta: { title: 'Photo Library' } },
    {
      path: '/accounts',
      name: 'accounts',
      component: AccountsPage,
      meta: { title: 'Google Accounts' },
    },
    { path: '/runs', name: 'runs', component: RunsPage, meta: { title: 'Sync Runs History' } },
    { path: '/dupes', name: 'dupes', component: DupesPage, meta: { title: 'Dupes Review' } },
    { path: '/logs', name: 'logs', component: LogsPage, meta: { title: 'Container Logs' } },
    { path: '/config', name: 'config', component: ConfigPage, meta: { title: 'Config' } },
    { path: '/:pathMatch(.*)*', redirect: '/' },
  ],
})

router.afterEach((to) => {
  const pageTitle = typeof to.meta.title === 'string' ? to.meta.title : ''
  document.title = pageTitle ? `PhotoUnbox - ${pageTitle}` : 'PhotoUnbox'
})
