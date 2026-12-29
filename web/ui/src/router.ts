import { createRouter, createWebHashHistory } from 'vue-router'

const router = createRouter({
  history: createWebHashHistory(),
  routes: [
    { path: '/', redirect: '/projects' },
    { path: '/projects', component: () => import('@/features/projects/ProjectsView.vue'), meta: { title: '项目' } },
    { path: '/story', component: () => import('@/features/story/StoryView.vue'), meta: { title: '故事' } },
    { path: '/script', component: () => import('@/features/story/ScriptView.vue'), meta: { title: '剧本' } },
    { path: '/assets', component: () => import('@/features/assets/AssetsView.vue'), meta: { title: '资产' } },
    { path: '/shots', component: () => import('@/features/shots/ShotsView.vue'), meta: { title: '分镜' } },
    { path: '/produce', component: () => import('@/features/produce/ProduceView.vue'), meta: { title: '出片' } },
    { path: '/compose', component: () => import('@/features/compose/ComposeView.vue'), meta: { title: '合成' } },
    { path: '/gen', component: () => import('@/features/gen/GenView.vue'), meta: { title: '片场' } },
    { path: '/gen/archive', component: () => import('@/features/gen/ArchiveView.vue'), meta: { title: '归档成片' } },
    { path: '/gen/images', component: () => import('@/features/gen/ImageArchiveView.vue'), meta: { title: '归档图片' } },
    { path: '/settings', component: () => import('@/features/settings/SettingsView.vue'), meta: { title: '设置' } },
    { path: '/:pathMatch(.*)*', redirect: '/projects' },
  ],
})

router.afterEach((to) => {
  const t = (to.meta && (to.meta.title as string)) || ''
  document.title = t ? `XiaoGuang · ${t}` : 'XiaoGuang'
})

export default router