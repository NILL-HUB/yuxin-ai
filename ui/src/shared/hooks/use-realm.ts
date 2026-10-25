import { computed } from 'vue'
import { useRoute } from 'vue-router'

import { isAdminRoute } from '@/shared/utils/realm'

/**
 * 统一 admin/space 上下文（realm）检测。判据本身在 `shared/utils/realm.ts`，
 * 非组件场景（main.ts / router 守卫 / utils）复用同一份逻辑，不要再手写判断。
 *
 * 使用场景：
 * 节点信息面板、应用能力组件等需要在 admin/space 双上下文下
 * 切换数据源（admin 端点跨账号加载，space 端点仅加载当前账号）。
 *
 * @returns
 *   - realm: 'admin' | 'space'  当前 realm 字符串
 *   - isAdmin: ComputedRef<boolean>  是否为 admin 上下文
 */
export const useRealm = () => {
  const route = useRoute()
  const isAdmin = computed(() => isAdminRoute(route.path, route.meta))
  const realm = computed<'admin' | 'space'>(() => (isAdmin.value ? 'admin' : 'space'))
  return { realm, isAdmin }
}
