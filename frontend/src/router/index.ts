import { createRouter, createWebHistory } from 'vue-router'

import Overview from '@/views/Overview.vue'
import RebarCertificateView from '@/views/RebarCertificateView.vue'
import WorkbenchView from '@/views/WorkbenchView.vue'

const router = createRouter({
  history: createWebHistory(),
  routes: [
    { path: '/', name: 'overview', component: Overview },
    { path: '/rebar-certificates', name: 'rebar-certificates', component: RebarCertificateView },
    { path: '/:moduleKey', name: 'module', component: WorkbenchView, props: true },
  ],
})

export default router
