import { createRouter, createWebHashHistory, createWebHistory } from 'vue-router'
import { isAdminPath } from '@/shared/utils/realm'
import auth from '@/shared/utils/auth'
import { getStoredAdminCredential, isAdminCredentialLoggedIn } from '@/shared/utils/admin-auth'
import { useAdminStore } from '@/shared/stores/admin'
import { restoreCredentialFromDesktop } from '@/shared/utils/desktop-credential-sync'
import DefaultLayout from '@/user/layouts/DefaultLayout.vue'
import BlankLayout from '@/user/layouts/BlankLayout.vue'
import { shouldUseMobileShell } from '@/mobile/use-mobile-shell'
import { isDesktopAppModeAvailable } from '@/shared/utils/desktop-app-mode'
import { isDesktopClient } from '@/shared/config'

// 桌面端（Electron 内嵌，经 window.__DESKTOP_CONFIG__ 标记）以自定义协议/hash 加载，
// history 路由在 file:// 或自定义协议下无法依赖服务器 rewrite，改用 hash history。
const isDesktop = isDesktopClient()

// 桌面安装包不携带管理端代码（vite.config.ts 的 desktop-exclude-admin 会把 @/admin/**
// 解析为空模块）。此时 /admin 路由指向空组件，必须直接拦掉——管理后台走浏览器 Web 入口。
const excludesAdminInBuild = import.meta.env.VITE_DESKTOP_BUILD === '1'

const router = createRouter({
  history: isDesktop
    ? createWebHashHistory(import.meta.env.BASE_URL)
    : createWebHistory(import.meta.env.BASE_URL),
  routes: [
    {
      path: '/',
      component: DefaultLayout,
      children: [
        {
          path: '',
          redirect: 'home',
        },
        {
          path: 'home',
          name: 'pages-home',
          component: () => import('@/user/views/pages/HomeView.vue'),
        },
        {
          path: 'schedules',
          name: 'user-schedules',
          component: () => import('@/user/views/space/schedules/ListView.vue'),
          meta: { requiresAuth: true },
        },
        {
          path: 'devices',
          name: 'user-devices',
          // 设备管理已收纳进「设置 → 我的设备」；保留旧路径做兼容跳转。
          redirect: { path: '/home', query: { settings: 'account', tab: 'myDevices' } },
          meta: { requiresAuth: true },
        },
        {
          path: 'approvals',
          name: 'user-approvals',
          component: () => import('@/user/views/space/approvals/ListView.vue'),
          meta: { requiresAuth: true },
        },
        {
          path: 'schedules/runs/:task_id',
          name: 'user-schedules-runs',
          component: () => import('@/user/views/space/schedules/RunsView.vue'),
          meta: { requiresAuth: true },
        },
        {
          path: 'my-knowledge/:dataset_id/documents',
          name: 'space-datasets-documents-list',
          component: () => import('@/user/views/space/datasets/documents/ListView.vue'),
        },
        {
          path: 'my-knowledge/:dataset_id/documents/:document_id/segments',
          name: 'space-datasets-documents-segments-list',
          component: () => import('@/user/views/space/datasets/documents/segments/ListView.vue'),
        },
        {
          path: 'my-knowledge/:dataset_id',
          name: 'space-datasets-detail',
          component: () => import('@/user/views/space/datasets/detail/IndexView.vue'),
          meta: { requiresAuth: true },
        },
        {
          path: 'store/public-apps',
          name: 'store-public-apps-list',
          component: () => import('@/user/views/store/public-apps/ListView.vue'),
        },
        {
          path: 'store/public-apps/:app_id',
          component: () => import('@/user/views/store/public-apps/AppPreviewLayoutView.vue'),
          children: [
            {
              path: 'preview',
              name: 'store-public-apps-preview',
              component: () => import('@/user/views/store/public-apps/AppPreviewDetailView.vue'),
            },
          ],
        },
        {
          path: 'search',
          name: 'conversation-search',
          component: () => import('@/user/views/home/ConversationSearchView.vue'),
        },
        {
          path: 'memory',
          name: 'user-memory-graph',
          component: () => import('@/user/views/settings/MemoryView.vue'),
          meta: { requiresAuth: true },
        },
        {
          path: 'my-knowledge',
          name: 'my-knowledge',
          component: () => import('@/user/views/space/datasets/ListView.vue'),
          meta: { requiresAuth: true },
        },
        {
          path: 'my-apps',
          name: 'my-apps',
          component: () => import('@/user/views/space/my-apps/ListView.vue'),
          meta: { requiresAuth: true },
        },
        {
          path: 'personas',
          name: 'personas',
          component: () => import('@/user/views/personas/PersonaListView.vue'),
          meta: { requiresAuth: true },
        },
        {
          path: 'personas/guide',
          name: 'persona-guide',
          component: () => import('@/user/views/personas/PersonaGuideView.vue'),
          meta: { requiresAuth: true },
        },
        {
          path: 'personas/new',
          name: 'persona-create',
          component: () => import('@/user/views/personas/PersonaEditView.vue'),
          meta: { requiresAuth: true },
        },
        {
          path: 'personas/market',
          name: 'persona-market',
          component: () => import('@/user/views/personas/PersonaMarketView.vue'),
          meta: { requiresAuth: true },
        },
        {
          path: 'personas/:persona_id',
          name: 'persona-detail',
          component: () => import('@/user/views/personas/PersonaEditView.vue'),
          meta: { requiresAuth: true },
        },
        {
          path: 'files',
          name: 'space-files',
          component: () => import('@/user/views/space/files/ListView.vue'),
          meta: { requiresAuth: true },
        },
        {
          path: 'recycle-bin',
          name: 'user-recycle-bin',
          component: () => import('@/user/views/space/recycle-bin/ListView.vue'),
          meta: { requiresAuth: true },
        },
        {
          path: 'membership',
          name: 'membership-index',
          component: () => import('@/user/views/membership/MembershipView.vue'),
        },
        // ------------------------------------------------------------------
        // 历史/外部深链兼容：这些路径曾被文档、书签或旧版导航引用，
        // 但当前路由表里没有对应页面，未做兼容时会落到 /errors/404。
        // 统一重定向到现行真实路由，避免「URL 打开是 404」。
        // /conversations：当前产品没有独立的会话列表页，会话入口就是 /home
        // （新会话 + 最近会话弹层），故重定向到 /home。
        // ------------------------------------------------------------------
        { path: 'conversations', redirect: '/home' },
        { path: 'space/files', redirect: '/files' },
        { path: 'user/approvals', redirect: '/approvals' },
        { path: 'user/schedules', redirect: '/schedules' },
        { path: 'user/devices', redirect: { path: '/home', query: { settings: 'account', tab: 'myDevices' } } },
        { path: 'user/memory-graph', redirect: '/memory' },
      ],
    },
    {
      // PC 客户端组件（Electron 无边框置顶窗口，主进程 loadFile hash=/widget）。
      // Web 构建没有形态切换能力：直接访问会被守卫弹回完整面板首页，不暴露该页面。
      path: '/widget',
      name: 'desktop-widget',
      component: () => import('@/widget/WidgetShell.vue'),
      // 刻意不要求登录：未登录时全局守卫会把整页登录界面塞进 54px 高的组件窗口
      // （2026-11-18 实测：切组件只显示一条登录页）。登录态由组件页自行提示并
      // 引导到完整面板登录（openInFullPanel('/auth/login')）。
      beforeEnter: () => (isDesktopAppModeAvailable() ? true : { path: '/home' }),
    },
    {
      // 移动端（独立布局壳，与桌面 DefaultLayout 互不影响）。
      // 入口：Capacitor 原生壳启动 / 显式 ?shell=mobile（见 use-mobile-shell）。
      path: '/m/onboarding',
      name: 'mobile-onboarding',
      component: () => import('@/mobile/MobileOnboarding.vue'),
      meta: { requiresAuth: true },
    },
    {
      path: '/m',
      component: () => import('@/mobile/MobileShell.vue'),
      meta: { requiresAuth: true },
      children: [
        { path: '', redirect: '/m/home' },
        {
          path: 'home',
          name: 'mobile-home',
          component: () => import('@/mobile/MobileHome.vue'),
        },
        {
          path: 'chat',
          name: 'mobile-chat',
          component: () => import('@/mobile/MobileSessions.vue'),
        },
        {
          path: 'sessions/manage',
          name: 'mobile-sessions-manage',
          component: () => import('@/mobile/MobileSessionManage.vue'),
        },
        {
          path: 'session/:id',
          name: 'mobile-session',
          component: () => import('@/mobile/MobileChat.vue'),
        },
        {
          path: 'approvals',
          name: 'mobile-approvals',
          component: () => import('@/mobile/MobileApprovals.vue'),
        },
        {
          path: 'knowledge',
          name: 'mobile-knowledge',
          component: () => import('@/mobile/MobileKnowledge.vue'),
        },
        {
          path: 'knowledge/:dataset_id',
          name: 'mobile-knowledge-detail',
          component: () => import('@/mobile/MobileKnowledgeDetail.vue'),
        },
        // 旧书签兜底：通知入口已并入审批（待处理 + 小钰动态）
        { path: 'notifications', redirect: '/m/approvals' },
        {
          path: 'devices',
          name: 'mobile-devices',
          component: () => import('@/mobile/MobileDevices.vue'),
        },
        {
          path: 'mine',
          name: 'mobile-mine',
          component: () => import('@/mobile/MobileMine.vue'),
        },
        {
          path: 'settings',
          name: 'mobile-settings',
          component: () => import('@/mobile/MobileSettings.vue'),
        },
        {
          path: 'membership',
          name: 'mobile-membership',
          component: () => import('@/mobile/MobileMembership.vue'),
        },
        {
          path: 'referral',
          name: 'mobile-referral',
          component: () => import('@/mobile/MobileReferral.vue'),
        },
      ],
    },
    // 移动端管理台属于管理端代码面：桌面安装包面向普通用户，构建时整段排除，
    // 避免打包出 MobileAdmin* 页面 chunk（与 @/admin 的 desktop-exclude-admin 同源）。
    ...(excludesAdminInBuild ? [] : [
    {
      // 管理员移动端登录：独立于用户登录页与桌面 /admin/login 的 admin 控制台入口。
      path: '/admin/m/login',
      name: 'mobile-admin-login',
      component: () => import('@/mobile/admin/MobileAdminLogin.vue'),
      meta: { adminRequired: true, realm: 'admin' },
    },
    {
      // 管理员移动端工作台：与桌面 /admin 同一套 admin token/权限/主题，
      // 但使用独立移动壳（桌面 AdminLayout 的固定 252px 侧栏在手机上不可用）。
      // 路由刻意放在 /admin/m（而不是 /m/admin），复用既有 isAdminPath 守卫。
      path: '/admin/m',
      component: () => import('@/mobile/admin/MobileAdminShell.vue'),
      meta: {
        adminRequired: true,
        requiresAuth: true,
        realm: 'admin',
        permissions: ['admin_workspace:read'],
      },
      children: [
        { path: '', redirect: '/admin/m/overview' },
        {
          path: 'overview',
          name: 'mobile-admin-overview',
          component: () => import('@/mobile/admin/MobileAdminOverview.vue'),
        },
        {
          path: 'inbox',
          name: 'mobile-admin-inbox',
          component: () => import('@/mobile/admin/MobileAdminInbox.vue'),
        },
        {
          path: 'agents',
          name: 'mobile-admin-agents',
          component: () => import('@/mobile/admin/MobileAdminAgents.vue'),
        },
        {
          path: 'chat',
          name: 'mobile-admin-chat-picker',
          component: () => import('@/mobile/admin/MobileAdminChat.vue'),
        },
        {
          path: 'chat/:agentId',
          name: 'mobile-admin-chat',
          component: () => import('@/mobile/admin/MobileAdminChat.vue'),
        },
        {
          path: 'runs',
          name: 'mobile-admin-runs',
          component: () => import('@/mobile/admin/MobileAdminRuns.vue'),
        },
        {
          path: 'schedules',
          name: 'mobile-admin-schedules',
          component: () => import('@/mobile/admin/MobileAdminSchedules.vue'),
        },
        {
          path: 'mine',
          name: 'mobile-admin-mine',
          component: () => import('@/mobile/admin/MobileAdminMine.vue'),
        },
      ],
    },
    ]),
    {
      path: '/',
      component: BlankLayout,
      children: [
        {
          path: 'auth/login',
          name: 'auth-login',
          component: () => import('@/user/views/auth/LoginView.vue'),
        },
        {
          // 旧分享链接兼容：历史二维码/链接指向 /register?invite=CODE。
          // 前端没有独立注册页（注册在登录页内切换视图），旧链接直接 404
          // （2026-11-29 实测）。这里原样把 invite 透传到登录页。
          path: 'register',
          name: 'auth-register',
          redirect: (to) => ({
            path: '/auth/login',
            query: {
              ...(typeof to.query.invite === 'string' ? { invite: to.query.invite } : {}),
              mode: 'register',
            },
          }),
        },
        {
          path: 'auth/forgot-password',
          name: 'auth-forgot-password',
          redirect: '/home',
        },
        {
          path: 'admin',
          // 懒加载：桌面构建会把 @/admin/** 解析为空模块（见 vite.config.ts 的
          // desktop-exclude-admin），静态 import 会把管理端布局带进安装包。
          component: () => import('@/admin/layouts/AdminLayout.vue'),
          meta: { adminRequired: true, realm: 'admin' },
          children: [
            {
              path: '',
              name: 'admin-index',
              component: () => import('@/admin/views/AdminDashboardView.vue'),
              meta: { adminRequired: true, requiresAuth: true, realm: 'admin', permissions: ['admin:access'] },
            },
            {
              path: 'apps',
              name: 'admin-apps',
              component: () => import('@/admin/views/AppsView.vue'),
              meta: { adminRequired: true, requiresAuth: true, realm: 'admin', permissions: ['app:read'] },
            },
            {
              path: 'workflows',
              name: 'admin-workflows',
              component: () => import('@/admin/views/AdminWorkflowsView.vue'),
              meta: { adminRequired: true, requiresAuth: true, realm: 'admin', permissions: ['workflow:read'] },
            },
            {
              // 2026-11-27 合并：工作流组件不再单独成板块，统一到「工作流」的组件库视图；
              // 旧路径重定向，保留书签/外链可用。
              path: 'workflow-components',
              redirect: { path: '/admin/workflows', query: { view: 'components' } },
            },
            {
              path: 'system-knowledge',
              name: 'admin-system-knowledge',
              component: () => import('@/admin/views/AdminSystemKnowledgeView.vue'),
              meta: { adminRequired: true, requiresAuth: true, realm: 'admin', permissions: ['system_knowledge:read'] },
            },
            {
              path: 'tools',
              name: 'admin-tools',
              component: () => import('@/admin/views/ToolsView.vue'),
              meta: { adminRequired: true, requiresAuth: true, realm: 'admin', permissions: ['tool:read'] },
            },
            {
              path: 'mcp',
              name: 'admin-mcp',
              component: () => import('@/admin/views/AdminMcpView.vue'),
              meta: { adminRequired: true, requiresAuth: true, realm: 'admin', permissions: ['mcp:read'] },
            },
            {
              path: 'skills',
              name: 'admin-skills',
              component: () => import('@/admin/views/AdminSkillsView.vue'),
              meta: { adminRequired: true, requiresAuth: true, realm: 'admin', permissions: ['skill:read'] },
            },
            {
              path: 'users',
              name: 'admin-users',
              component: () => import('@/admin/views/CustomerUsersView.vue'),
              meta: { adminRequired: true, requiresAuth: true, realm: 'admin', permissions: ['user:read'] },
            },
            {
              path: 'billing',
              name: 'admin-billing',
              component: () => import('@/admin/views/BillingView.vue'),
              meta: { adminRequired: true, requiresAuth: true, realm: 'admin', permissions: ['plan:read', 'redeem_code:read'] },
            },
            {
              path: 'billing-center',
              redirect: (to) => ({ path: '/admin/billing-cost', query: to.query }),
            },
            {
              path: 'billing-reconciliations',
              name: 'admin-billing-reconciliations',
              component: () => import('@/admin/views/BillingReconciliationView.vue'),
              meta: { adminRequired: true, requiresAuth: true, realm: 'admin', permissions: ['plan:read'] },
            },
            {
              path: 'plans',
              name: 'admin-plans',
              component: () => import('@/admin/views/PlanManageView.vue'),
              meta: { adminRequired: true, requiresAuth: true, realm: 'admin', permissions: ['plan:read'] },
            },
            {
              path: 'orders',
              name: 'admin-orders',
              component: () => import('@/admin/views/AdminOrdersView.vue'),
              meta: { adminRequired: true, requiresAuth: true, realm: 'admin', permissions: ['order:view'] },
            },
            {
              path: 'refunds',
              name: 'admin-refunds',
              component: () => import('@/admin/views/AdminRefundsView.vue'),
              meta: { adminRequired: true, requiresAuth: true, realm: 'admin', permissions: ['refund:view'] },
            },
            {
              path: 'withdrawals',
              name: 'admin-withdrawals',
              component: () => import('@/admin/views/AdminWithdrawalsView.vue'),
              meta: { adminRequired: true, requiresAuth: true, realm: 'admin', permissions: ['withdraw:view'] },
            },
            {
              path: 'payment-config',
              name: 'admin-payment-config',
              component: () => import('@/admin/views/AdminPaymentConfigView.vue'),
              meta: { adminRequired: true, requiresAuth: true, realm: 'admin', permissions: ['payment_config:read'] },
            },
            {
              path: 'mail-config',
              name: 'admin-mail-config',
              component: () => import('@/admin/views/AdminMailConfigView.vue'),
              meta: { adminRequired: true, requiresAuth: true, realm: 'admin', permissions: ['system_config:manage'] },
            },
            {
              path: 'sms-config',
              name: 'admin-sms-config',
              component: () => import('@/admin/views/AdminSmsConfigView.vue'),
              meta: { adminRequired: true, requiresAuth: true, realm: 'admin', permissions: ['system_config:manage'] },
            },
            {
              path: 'push-config',
              name: 'admin-push-config',
              component: () => import('@/admin/views/AdminPushConfigView.vue'),
              meta: { adminRequired: true, requiresAuth: true, realm: 'admin', permissions: ['system_config:manage'] },
            },
            {
              path: 'global-control-config',
              name: 'admin-global-control-config',
              component: () => import('@/admin/views/GlobalControlConfigView.vue'),
              meta: { adminRequired: true, requiresAuth: true, realm: 'admin', permissions: ['system_config:manage'] },
            },
            {
              path: 'billing-cost',
              name: 'admin-billing-cost',
              component: () => import('@/admin/views/BillingCostView.vue'),
              meta: { adminRequired: true, requiresAuth: true, realm: 'admin', permissions: ['plan:read', 'cost_stats:read'] },
            },
            {
              // 旧路由保留为别名：历史书签/外部跳转不 404
              path: 'cost-stats',
              redirect: (to) => ({ path: '/admin/billing-cost', query: to.query }),
            },
            {
              path: 'admin-users',
              name: 'admin-admin-users',
              component: () => import('@/admin/views/AdminUsersView.vue'),
              meta: { adminRequired: true, requiresAuth: true, realm: 'admin', permissions: ['admin_user:read'] },
            },
            {
              path: 'roles',
              name: 'admin-roles',
              component: () => import('@/admin/views/RolesView.vue'),
              meta: { adminRequired: true, requiresAuth: true, realm: 'admin', permissions: ['role:read'] },
            },
            {
              path: 'audit-logs',
              name: 'admin-audit-logs',
              component: () => import('@/admin/views/AuditLogsView.vue'),
              meta: { adminRequired: true, requiresAuth: true, realm: 'admin', permissions: ['audit_log:read'] },
            },
            {
              path: 'observability/agent-evolution',
              name: 'admin-agent-evolution',
              component: () => import('@/admin/views/AgentEvolutionView.vue'),
              meta: { adminRequired: true, requiresAuth: true, realm: 'admin', permissions: ['app:read'] },
            },
            {
              path: 'errors/403',
              name: 'admin-errors-forbidden',
              component: () => import('@/admin/views/AdminForbiddenView.vue'),
              meta: { adminRequired: true, requiresAuth: true, realm: 'admin' },
            },
            {
              path: 'recycle-bin',
              name: 'admin-recycle-bin',
              component: () => import('@/admin/views/AdminRecycleBinView.vue'),
              meta: { adminRequired: true, requiresAuth: true, realm: 'admin', permissions: ['recycle_bin:read'] },
            },
            {
              path: 'memory',
              name: 'admin-memory',
              component: () => import('@/admin/views/AdminMemoryView.vue'),
              meta: { adminRequired: true, requiresAuth: true, realm: 'admin', permissions: ['memory:read'] },
            },
            {
              path: 'storage',
              name: 'admin-storage',
              component: () => import('@/admin/views/AdminStorageView.vue'),
              meta: { adminRequired: true, requiresAuth: true, realm: 'admin', permissions: ['storage:read'] },
            },
            {
              path: 'sandbox',
              name: 'admin-sandbox',
              component: () => import('@/admin/views/AdminSandboxView.vue'),
              meta: { adminRequired: true, requiresAuth: true, realm: 'admin', permissions: ['sandbox:read'] },
            },
            {
              path: 'routing-logs',
              name: 'admin-routing-logs',
              component: () => import('@/admin/views/RoutingLogsView.vue'),
              meta: { adminRequired: true, requiresAuth: true, realm: 'admin', permissions: ['routing_log:read'] },
            },
            {
              path: 'orchestration-flags',
              name: 'admin-orchestration-flags',
              component: () => import('@/admin/views/OrchestrationFlagsView.vue'),
              meta: { adminRequired: true, requiresAuth: true, realm: 'admin', permissions: ['orchestration_flag:read'] },
            },
            {
              path: 'routing-quality',
              name: 'admin-routing-quality',
              component: () => import('@/admin/views/RoutingQualityView.vue'),
              meta: { adminRequired: true, requiresAuth: true, realm: 'admin', permissions: ['routing_quality:read'] },
            },
            {
              path: 'routing-quality/suggestions',
              name: 'admin-routing-quality-suggestions',
              component: () => import('@/admin/views/routing-quality/SuggestionsView.vue'),
              meta: { adminRequired: true, requiresAuth: true, realm: 'admin', permissions: ['routing_quality:read'] },
            },
            {
              path: 'routing-quality/task-quality',
              name: 'admin-task-quality',
              component: () => import('@/admin/views/TaskQualityView.vue'),
              meta: { adminRequired: true, requiresAuth: true, realm: 'admin', permissions: ['routing_quality:read'] },
            },
            {
              path: 'apps/:app_id/edit',
              name: 'admin-app-edit',
              component: () => import('@/admin/views/apps/AdminAppDetailView.vue'),
              meta: { adminRequired: true, requiresAuth: true, realm: 'admin', permissions: ['app:read'], fluid: true },
            },
            {
              path: 'apps/:app_id/published',
              name: 'admin-app-published',
              component: () => import('@/admin/views/apps/AdminAppPublishedView.vue'),
              meta: { adminRequired: true, requiresAuth: true, realm: 'admin', permissions: ['app:read'] },
            },
            {
              path: 'apps/:app_id/analysis',
              name: 'admin-app-analysis',
              component: () => import('@/admin/views/apps/AdminAppAnalysisView.vue'),
              meta: { adminRequired: true, requiresAuth: true, realm: 'admin', permissions: ['app:read'] },
            },
            {
              path: 'apps/:app_id/versions',
              name: 'admin-app-versions',
              component: () => import('@/admin/views/apps/AdminAppVersionComparisonView.vue'),
              meta: { adminRequired: true, requiresAuth: true, realm: 'admin', permissions: ['app:read'] },
            },
            {
              path: 'apps/:app_id/prompt-compare',
              name: 'admin-app-prompt-compare',
              component: () => import('@/admin/views/apps/AdminAppPromptCompareView.vue'),
              meta: { adminRequired: true, requiresAuth: true, realm: 'admin', permissions: ['app:read'] },
            },
            {
              path: 'store/public-apps',
              name: 'admin-store-apps',
              component: () => import('@/admin/views/StoreAppsView.vue'),
              meta: { adminRequired: true, requiresAuth: true, realm: 'admin', permissions: ['app:read'] },
            },
            {
              path: 'personas',
              name: 'admin-personas',
              component: () => import('@/admin/views/AdminPersonasView.vue'),
              meta: { adminRequired: true, requiresAuth: true, realm: 'admin', permissions: ['app:read'] },
            },
            {
              path: 'store/tools',
              name: 'admin-store-tools',
              component: () => import('@/admin/views/StoreToolsView.vue'),
              meta: { adminRequired: true, requiresAuth: true, realm: 'admin', permissions: ['tool:read'] },
            },
            {
              path: 'store/skills',
              name: 'admin-store-skills',
              component: () => import('@/admin/views/StoreSkillsView.vue'),
              meta: { adminRequired: true, requiresAuth: true, realm: 'admin', permissions: ['skill:read'] },
            },
            {
              path: 'store/mcp',
              name: 'admin-store-mcp',
              component: () => import('@/admin/views/StoreMcpView.vue'),
              meta: { adminRequired: true, requiresAuth: true, realm: 'admin', permissions: ['mcp:read'] },
            },
            {
              path: 'pool-governance',
              name: 'admin-pool-governance',
              component: () => import('@/admin/views/PoolGovernanceView.vue'),
              meta: {
                adminRequired: true,
                requiresAuth: true,
                realm: 'admin',
                anyPermissions: ['agent_pool:read', 'tool_governance:read'],
              },
            },
            {
              // 管理员 Agent 工作台只保留移动端远程控制台。
              // 桌面遗留地址统一收口到 /admin/m，避免维护第二套桌面 UI。
              path: 'workspace',
              redirect: '/admin/m/overview',
            },
            {
              path: 'workspace/:pathMatch(.*)*',
              redirect: '/admin/m/overview',
            },
            {
              path: 'agent-pool',
              redirect: { path: '/admin/pool-governance', query: { tab: 'agents' } },
            },
            {
              path: 'evolution/approvals',
              name: 'admin-evolution-approvals',
              component: () => import('@/admin/views/EvolutionApprovalsView.vue'),
              meta: {
                adminRequired: true,
                requiresAuth: true,
                realm: 'admin',
                anyPermissions: ['app:update', 'tool_governance:manage'],
              },
            },
            {
              path: 'agent-proposals',
              name: 'admin-agent-proposals',
              redirect: {
                path: '/admin/evolution/approvals',
                query: { type: 'agent_proposal' },
              },
            },
            {
              path: 'agent-hosts',
              name: 'admin-agent-hosts',
              component: () => import('@/admin/views/AgentHostView.vue'),
              meta: {
                adminRequired: true,
                requiresAuth: true,
                realm: 'admin',
                permissions: ['agent_host:read'],
              },
            },
            {
              path: 'tool-catalog',
              name: 'admin-tool-catalog',
              component: () => import('@/admin/views/ToolCatalogView.vue'),
              meta: { adminRequired: true, requiresAuth: true, realm: 'admin', permissions: ['tool_governance:read'] },
            },
            {
              path: 'tool-proposals',
              name: 'admin-tool-proposals',
              redirect: {
                path: '/admin/evolution/approvals',
                query: { type: 'tool_proposal' },
              },
            },
            {
              path: 'agents',
              name: 'admin-agents',
              redirect: '/admin/m/chat',
            },
            {
              path: 'agents/:id/chat',
              name: 'admin-agents-chat',
              redirect: (to) => `/admin/m/chat/${String(to.params.id || '')}`,
            },
            {
              path: 'sub-pool-definition',
              redirect: { path: '/admin/pool-governance', query: { tab: 'definitions' } },
            },
            {
              path: 'tool-governance',
              redirect: { path: '/admin/pool-governance', query: { tab: 'tools' } },
            },
            {
              path: 'models',
              name: 'admin-models',
              component: () => import('@/admin/views/ModelsView.vue'),
              meta: { adminRequired: true, requiresAuth: true, realm: 'admin', permissions: ['model_pool:read'] },
            },
            {
              path: 'public-ai-features',
              name: 'admin-public-ai-features',
              component: () => import('@/admin/views/PublicAIFeatureConfigView.vue'),
              meta: { adminRequired: true, requiresAuth: true, realm: 'admin', permissions: ['public_ai_feature:read'] },
            },
            {
              path: 'model-providers',
              name: 'AdminModelProviders',
              component: () => import('@/admin/views/ModelProvidersView.vue'),
              meta: { adminRequired: true, requiresAuth: true, realm: 'admin', permissions: ['model_provider:read'] },
            },
            {
              path: 'openapi',
              name: 'admin-openapi',
              component: () => import('@/user/views/openapi/IndexView.vue'),
              meta: { adminRequired: true, requiresAuth: true, realm: 'admin', permissions: ['openapi:read'] },
            },
            {
              path: 'openapi/contract',
              name: 'admin-openapi-contract',
              component: () => import('@/admin/views/OpenAPIContractView.vue'),
              meta: { adminRequired: true, requiresAuth: true, realm: 'admin', permissions: ['openapi:read'] },
            },
            {
              path: 'openapi/api-keys',
              name: 'admin-openapi-api-keys',
              component: () => import('@/user/views/openapi/api-keys/ListView.vue'),
              meta: { adminRequired: true, requiresAuth: true, realm: 'admin', permissions: ['openapi:read'] },
            },
            {
              // 管理端全局定时任务板块：复用共享定时任务页（admin 上下文自动切
              // /admin/schedule-tasks 的 scope=all），支持查看/启停/删除用户与平台任务
              path: 'schedules',
              name: 'admin-schedules',
              component: () => import('@/user/views/space/schedules/ListView.vue'),
              meta: { adminRequired: true, requiresAuth: true, realm: 'admin', permissions: ['schedule_task:read'] },
            },
            {
              path: 'schedules/runs/:task_id',
              name: 'admin-schedules-runs',
              component: () => import('@/user/views/space/schedules/RunsView.vue'),
              meta: { adminRequired: true, requiresAuth: true, realm: 'admin', permissions: ['schedule_task:read'] },
            },
          ],
        },
        {
          path: 'auth/authorize/:provider_name',
          name: 'auth-authorize',
          component: () => import('@/user/views/auth/AuthorizeView.vue'),
        },
        {
          path: 'admin/login',
          name: 'admin-login',
          component: () => import('@/admin/views/LoginView.vue'),
          meta: { adminGuestOnly: true },
        },
        {
          path: 'web-apps/:token',
          name: 'web-apps-index',
          component: () => import('@/user/views/web-apps/IndexView.vue'),
        },
        {
          path: '/errors/404',
          name: 'errors-not-found',
          component: () => import('@/user/views/errors/NotFoundView.vue'),
        },
        {
          path: '/errors/403',
          name: 'errors-forbidden',
          component: () => import('@/user/views/errors/ForbiddenView.vue'),
        },
        {
          path: '/:pathMatch(.*)*',
          redirect: '/errors/404' // 或者直接渲染404组件
        }
      ],
    },
  ],
})

// 仅保留真正面向游客公开的路由（登录/回调/错误页 + 对外分享页）。
// 其余用户端页面（含 /home 新建会话、会话搜索、WebApp）一律要求登录，
// 未登录访问统一重定向到 /auth/login?redirect=<原路径>。
const PUBLIC_ROUTE_NAMES = new Set([
  'auth-login',
  'auth-authorize',
  'auth-forgot-password',
  // PC 客户端组件页：未登录时必须能渲染「请先登录」而不是被塞进 54px 窗口的登录页。
  // 该路由有 Electron 守卫（Web 访问直接回 /home），不暴露任何未鉴权数据。
  'desktop-widget',
  'errors-not-found',
  'errors-forbidden',
  'store-public-apps-list',
  'store-public-apps-preview',
  'admin-login',
])

const ANONYMOUS_PROMPT_ROUTE_NAMES = new Set<string>()

export const getAuthGuardRedirect = ({
  path,
  routeName,
  isLoggedIn,
}: {
  path: string
  routeName: string
  isLoggedIn: boolean
}) => {
  if (isLoggedIn) return null
  if (isAdminPath(path)) return null
  // PC 客户端组件页按**路径**也放行：组件窗口 reload 时 routeName 偶发为空，
  // 只按 name 判断会把组件窗口重定向成整页登录页（登录卡被顶掉）。
  if (
    path === '/widget' ||
    path.startsWith('/widget?') ||
    PUBLIC_ROUTE_NAMES.has(routeName) ||
    ANONYMOUS_PROMPT_ROUTE_NAMES.has(routeName)
  ) {
    return null
  }

  // 未登录访问需登录页面 → 跳统一登录页，登录成功后回跳原路径
  return { path: '/auth/login' as const, query: { redirect: path } }
}

export const shouldEvaluateUserAuth = (path: string): boolean => {
  return !isAdminPath(path)
}

const CUSTOMER_CONFIG_ROUTE_NAMES = new Set<string>()

export const getCustomerConfigGuardRedirect = ({
  path,
  routeName,
  isAdminLoggedIn,
}: {
  path: string
  routeName: string
  isAdminLoggedIn: boolean
}) => {
  if (isAdminLoggedIn) {
    return null
  }
  if (CUSTOMER_CONFIG_ROUTE_NAMES.has(routeName)) {
    return { path: '/errors/403' as const }
  }
  if (path.includes('create_type=')) {
    return { path: '/errors/403' as const }
  }
  return null
}

export const getAdminAuthGuardRedirect = ({
  path,
  routeName,
  isAdminLoggedIn,
  adminPermissions = [],
  adminRoles = [],
  requiredPermissions,
  anyPermissions,
  requiredRoles,
  sessionExpired = false,
}: {
  path: string
  routeName: string
  isAdminLoggedIn: boolean
  adminPermissions?: string[]
  adminRoles?: string[]
  requiredPermissions?: string[]
  anyPermissions?: string[]
  requiredRoles?: string[]
  sessionExpired?: boolean
}) => {
  if (routeName === 'admin-login') {
    if (isAdminLoggedIn) {
      return { path: shouldUseMobileShell() ? '/admin/m' : '/admin' }
    }
    // 手机浏览器不再走桌面管理端登录页，统一进管理员移动控制台登录。
    return shouldUseMobileShell() ? { path: '/admin/m/login' } : null
  }
  if (routeName === 'mobile-admin-login') {
    // 移动端管理员登录页必须未登录也可访问；已登录则直接进远程控制台。
    return isAdminLoggedIn ? { path: '/admin/m/overview' } : null
  }
  if (!isAdminPath(path)) {
    return null
  }
  if (!isAdminLoggedIn) {
    return {
      path: '/admin/login' as const,
      query: sessionExpired
        ? { redirect: path, reason: 'expired' }
        : { redirect: path },
    }
  }
  if (requiredRoles && requiredRoles.length > 0) {
    const hasRole = requiredRoles.some((role) => adminRoles.includes(role))
    if (!hasRole) {
      return { path: '/admin/errors/403' as const }
    }
  }
  if (requiredPermissions && requiredPermissions.length > 0) {
    const hasAll = requiredPermissions.every((permission) => adminPermissions.includes(permission))
    if (!hasAll) {
      return { path: '/admin/errors/403' as const }
    }
  }
  if (anyPermissions && anyPermissions.length > 0) {
    const hasAny = anyPermissions.some((permission) => adminPermissions.includes(permission))
    if (!hasAny) {
      return { path: '/admin/errors/403' as const }
    }
  }
  return null
}

// 管理端权限快照刷新节流：此前每次 admin 导航都 await /admin/auth/me，真实网络下
// 等于给每个菜单点击额外加一次 RTT（实测接口 200ms 延迟 → 每次导航多等 200ms）。
// 60s 内复用成功结果；权限调整最迟 60s 生效，足以覆盖后台操作节奏。
const ADMIN_ME_REFRESH_INTERVAL_MS = 60_000
let adminMeRefreshedAt = 0

router.beforeEach(async (to) => {
  const adminStore = useAdminStore()
  const path = to.fullPath

  // 桌面安装包不含管理端代码：把 /admin 直接送回首页，避免渲染空组件
  if (excludesAdminInBuild && (to.path === '/admin' || to.path.startsWith('/admin/'))) {
    return { path: '/home' as const }
  }

  // 移动壳入口：Capacitor 原生环境、**手机/平板浏览器（H5 免装直达）**或显式
  // `?shell=mobile` 打开根路径/默认首页（/home）时，进入移动端界面；
  // `?shell=desktop` 可强制留在桌面端。桌面浏览器行为不变。
  // 注意用 `to.path`（不含 query）判断——`to.fullPath` 会把 `?shell=…` 带进来
  // 导致 `=== '/'` 永远不成立（曾因此让 `?shell=mobile` 静默失效）。
  //
  // 落点必须是 `/m/home`（极简首屏），不是 `/m/chat`（会话列表）：
  // → PRD `docs/prd/modules/11-mobile-client.md` §1.2 明确「`/m/home`，默认入口」，
  //   那套「按住说话 + 指代路由（home-route）+ 说法默认新会话」的设计只有在用户
  //   真正落到首屏时才生效。此前跳 `/m/chat` 让新用户第一次打开网址直接看到
  //   会话列表，整块首屏能力在首次入口上是白做的（2026-12-06 用户确认改回）。
  if ((to.path === '/' || to.path === '/home') && shouldUseMobileShell()) {
    return { path: '/m/home' as const }
  }

  // 桌面端启动回填：localStorage 无凭证但主进程 safeStorage 存有 token 时，
  // 在首次路由守卫内恢复登录态（仅第一次导航 await，后续导航该 Promise 已 resolve，近乎零开销）。
  await restoreCredentialFromDesktop()

  // 已登录的管理员：按节流刷新资料/权限快照（60s 一次），保证新增权限
  // （如 storage:read）与角色调整无需重新登录即可生效，同时避免每次导航都多一次 RTT。
  // /admin/auth/me 失败（如 token 失效）时标记登录失效，由下方守卫统一拦截
  // 并带上 reason=expired，管理端登录页据此提示「登录已失效」。
  let adminSessionExpired = false
  const adminLoggedIn = isAdminCredentialLoggedIn(getStoredAdminCredential())
  if (isAdminPath(path) && adminLoggedIn) {
    if (Date.now() - adminMeRefreshedAt > ADMIN_ME_REFRESH_INTERVAL_MS) {
      try {
        const { getCurrentAdmin } = await import('@/shared/services/admin-auth')
        await getCurrentAdmin()
        adminMeRefreshedAt = Date.now()
      } catch {
        adminSessionExpired = true
        adminMeRefreshedAt = 0
      }
    }
  } else if (isAdminPath(path) && !adminLoggedIn) {
    // 退出/换账号后，下一次登录必须立即刷新权限快照
    adminMeRefreshedAt = 0
  }

  const adminRedirect = getAdminAuthGuardRedirect({
    path,
    routeName: String(to.name || ''),
    isAdminLoggedIn: isAdminCredentialLoggedIn(getStoredAdminCredential()),
    adminPermissions: adminStore.admin.permissions,
    adminRoles: adminStore.admin.roles,
    requiredPermissions: to.meta?.permissions as string[] | undefined,
    anyPermissions: to.meta?.anyPermissions as string[] | undefined,
    requiredRoles: to.meta?.roles as string[] | undefined,
    sessionExpired: adminSessionExpired,
  })

  if (adminRedirect) {
    return adminRedirect
  }

  const customerConfigRedirect = getCustomerConfigGuardRedirect({
    path,
    routeName: String(to.name || ''),
    isAdminLoggedIn: isAdminCredentialLoggedIn(getStoredAdminCredential()),
  })

  if (customerConfigRedirect) {
    return customerConfigRedirect
  }

  const redirect = getAuthGuardRedirect({
    path,
    routeName: String(to.name || ''),
    isLoggedIn: shouldEvaluateUserAuth(path) ? auth.isLogin() : false,
  })

  if (redirect) {
    return redirect
  }
})

const DEFAULT_PAGE_TITLE = '钰见我'
const ADMIN_PAGE_TITLE = '钰见我Admin'

router.afterEach((to) => {
  if (typeof document === 'undefined') return
  document.title = isAdminPath(to.path) ? ADMIN_PAGE_TITLE : DEFAULT_PAGE_TITLE
})

export default router
