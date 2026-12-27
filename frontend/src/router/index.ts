import { createRouter, createWebHistory } from 'vue-router'
import DashboardPage from '../pages/DashboardPage.vue'
import AccountsPage from '../pages/AccountsPage.vue'
import RunsPage from '../pages/RunsPage.vue'
import DupesPage from '../pages/DupesPage.vue'

export const router = createRouter({
  history: createWebHistory(),
  routes: [
    { path: '/', name: 'dashboard', component: DashboardPage },
    { path: '/accounts', name: 'accounts', component: AccountsPage },
    { path: '/runs', name: 'runs', component: RunsPage },
    { path: '/dupes', name: 'dupes', component: DupesPage },
    { path: '/:pathMatch(.*)*', redirect: '/' },
  ],
})
