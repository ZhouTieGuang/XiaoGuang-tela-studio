import { createRouter, createWebHashHistory } from 'vue-router'

const router = createRouter({
  history: createWebHashHistory(),
  routes: [
    { path: '/', redirect: '/story' },
    { path: '/projects', component: () => import('@/views/ProjectsView.vue'), meta: { title: '项目' } },
    { path: '/story', component: () => import('@/views/StoryView.vue'), meta: { title: '故事' } },
    { path: '/script', component: () => import('@/views/ScriptView.vue'), meta: { title: '剧本' } },
    { path: '/assets', component: () => import('@/views/AssetsView.vue'), meta: { title: '资产' } },
    { path: '/shots', component: () => import('@/views/ShotsView.vue'), meta: { title: '分镜' } },
    { path: '/compose', component: () => import('@/views/ComposeView.vue'), meta: { title: '合成' } },
    { path: '/gen', component: () => import('@/views/GenView.vue'), meta: { title: '片场' } },
    { path: '/settings', component: () => import('@/views/SettingsView.vue'), meta: { title: '设置' } },
    { path: '/:pathMatch(.*)*', redirect: '/story' },
  ],
})

router.afterEach((to) => {
  const t = (to.meta && (to.meta.title as string)) || ''
  document.title = t ? `Tela Studio · ${t}` : 'Tela Studio'
})

export default router