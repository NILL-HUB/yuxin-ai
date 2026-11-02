/**
 * 工作台（右侧通用多功能侧边栏）状态：单例响应式，供任意入口打开/导航作业面。
 *
 * 设计（2026-10-16 重构，参考 ZCode 侧栏模型）：
 * - 工作台是**通用容器**，所有「大型可视化作业」都在上面展示（出片草稿 / 文件预览 /
 *   图片查看与编辑 / 后续的文档·表格·PPT·PDF 预览等）；
 * - **导航栈**：`stack` 末位为当前作业面，长度 >1 时容器头部显示「返回」——
 *   「我的草稿 → 某草稿详情」这类层级导航用 `pushWorkbench` 压栈、`workbenchBack` 弹栈；
 *   工具声明/外部跳转用 `openWorkbench`（**重置栈**，语义是"切到新作业"而非"进入子页"）；
 * - 打开协议与对话内 `user_action` 同一条机制：「工具声明 → 进度载荷 → 前端渲染」——
 *   工具结果含 `workbench={type,id,...}` 时，前端在**终态**自动打开对应作业面；
 * - 同作业面幂等：栈顶已是该 type:id 时不重开（只更新数据），避免流式期间抖动。
 */
import { reactive } from 'vue'

export type WorkbenchPayload = {
  /** 作业面类型（registry 键）：workbench_home / video_draft / video_draft_list / file / image / image_edit / browser_session */
  type: string
  /** 作业面主键（草稿 id / 文档 id 等） */
  id?: string
  /** 顶栏标题（缺省用 registry 默认标题） */
  title?: string
  /** 文件/图片预览：可访问地址（签名 URL 或本地存储路由） */
  url?: string
  /** 文件/图片预览：文件名与扩展名 */
  name?: string
  extension?: string
  /** 文件中心节点 id（文件作业面据此保存编辑；无则不提供编辑） */
  entry_id?: string
  /** 当前上传版本（保存编辑时的 base_version 乐观锁令牌） */
  upload_file_id?: string
  /** 文档 ID（file / image / image_edit 作业面用它拉取与保存） */
  document_id?: string
  /** 文档所属知识库（document_id 直接预览时必填；有 url 时可省） */
  knowledge_base_id?: string
  /** 多图浏览（图片作业面）：[{url, name, document_id?}]；缺省为单图模式 */
  items?: Array<{ url?: string; name?: string; document_id?: string }>
  /** 浏览器作业面：会话绑定的桌面设备（空=自动解析最近在线设备） */
  device_id?: string
}

export const workbenchState = reactive({
  open: false,
  /** 导航栈：末位为当前作业面；长度 > 1 表示容器头部应显示「返回」 */
  stack: [] as WorkbenchPayload[],
  /**
   * 当前作用域绑定的会话 id（对话页）；非对话页 / 新会话未落库时为空。
   * 工作台是**当前上下文**的通用容器：每个会话各自持有独立的导航栈，
   * 切换会话不会看到别的会话打开过的草稿或文件。
   */
  conversationId: '',
})

/** 非对话页（文件中心/知识库等）的作用域：工作台只服务当前页面打开的作业。 */
export const WORKBENCH_GLOBAL_SCOPE = '__global__'
/** 新会话尚未落库（首轮请求前）的临时作用域；会话创建后迁移到真实 id。 */
export const WORKBENCH_NEW_CONVERSATION_SCOPE = '__new__'

type WorkbenchScopeState = { open: boolean; stack: WorkbenchPayload[] }

const scopes = new Map<string, WorkbenchScopeState>()
let activeScopeId = WORKBENCH_GLOBAL_SCOPE

const persistActiveScope = () => {
  scopes.set(activeScopeId, {
    open: workbenchState.open,
    stack: workbenchState.stack.slice(),
  })
}

const restoreScope = (scopeId: string) => {
  const state = scopes.get(scopeId) || { open: false, stack: [] }
  // 只有真实会话 id 才算"有会话上下文"；新建会话的临时作用域与非对话页都视为空
  workbenchState.conversationId =
    scopeId === WORKBENCH_GLOBAL_SCOPE || scopeId === WORKBENCH_NEW_CONVERSATION_SCOPE
      ? ''
      : scopeId
  workbenchState.open = state.open
  workbenchState.stack = state.stack.slice()
}

/**
 * 切换工作台作用域（会话隔离的唯一入口）。
 *
 * - 对话页：`conversation_id`（无 id 用 `__new__`）；非对话页：`__global__`。
 * - 每个作用域保存自己的 open/stack，切回旧会话时恢复；新会话默认是空的。
 * - 首轮请求创建会话后由 HomeView 调 `promoteNewConversationWorkbench` 迁移
 *   `__new__` 的临时内容（只认"新建会话"这一条路径，手动切历史会话不迁移）。
 */
export const switchWorkbenchScope = (scopeId: string | null | undefined) => {
  const next = String(scopeId || '').trim() || WORKBENCH_GLOBAL_SCOPE
  if (next === activeScopeId) return

  persistActiveScope()

  // 未 promote 就离开新会话 → 丢弃临时内容，避免下个新会话看到上一轮
  if (activeScopeId === WORKBENCH_NEW_CONVERSATION_SCOPE) {
    scopes.delete(WORKBENCH_NEW_CONVERSATION_SCOPE)
  }

  activeScopeId = next
  restoreScope(next)
}

/**
 * 首轮请求创建会话后，把 `__new__` 临时作用域的工作台内容迁移到真实会话 id。
 *
 * 只由 HomeView 的「创建会话 → 回写路由」路径调用；用户手动切换到历史会话
 * 走 `switchWorkbenchScope`，不会把新会话打开的内容带过去。
 */
export const promoteNewConversationWorkbench = (conversationId: string | null | undefined) => {
  const next = String(conversationId || '').trim()
  if (!next) return
  const pending = scopes.get(WORKBENCH_NEW_CONVERSATION_SCOPE)
  if (!pending) return
  const target = scopes.get(next)
  const targetIsEmpty = !target || (!target.open && target.stack.length === 0)
  if ((pending.open || pending.stack.length > 0) && targetIsEmpty) {
    scopes.set(next, { open: pending.open, stack: pending.stack.slice() })
  }
  scopes.delete(WORKBENCH_NEW_CONVERSATION_SCOPE)
  if (activeScopeId === WORKBENCH_NEW_CONVERSATION_SCOPE) {
    activeScopeId = next
    restoreScope(next)
  }
}

/** 重置全部作用域（测试隔离用）。 */
export const resetWorkbenchScopes = () => {
  scopes.clear()
  activeScopeId = WORKBENCH_GLOBAL_SCOPE
  workbenchState.open = false
  workbenchState.stack = []
  workbenchState.conversationId = ''
}

const keyOf = (payload: WorkbenchPayload) => {
  const type = String(payload.type || '')
  // 文件中心条目 / 文档 / URL / 文件名都可以唯一标识一个文件作业面；
  // 只认 id 时，按 URL 打开的两次不同文档会塌成同一个 key → 预览停在上一份。
  const identity =
    String(payload.id || '').trim()
    || String(payload.document_id || '').trim()
    || String(payload.entry_id || '').trim()
    || String(payload.url || '').trim()
    || String(payload.items?.[0]?.document_id || '').trim()
    || String(payload.items?.[0]?.url || '').trim()
    || String(payload.name || '').trim()
  return `${type}:${identity}`
}

/** 当前作业面（栈顶）；栈空返回 null。 */
export const currentWorkbench = (): WorkbenchPayload | null =>
  workbenchState.stack.length > 0
    ? workbenchState.stack[workbenchState.stack.length - 1]
    : null

/** 栈顶作业面键（type:id）——「同作业面不重开」的判据。 */
export const currentWorkbenchKey = (): string => {
  const top = currentWorkbench()
  return top ? keyOf(top) : ''
}

/** 是否可返回（栈深 > 1）。 */
export const canWorkbenchBack = (): boolean => workbenchState.stack.length > 1

/**
 * **切到**指定作业面（重置导航栈）。
 *
 * 适用：工具声明（对话内自动打开）、外部跳转——语义是"展示这个作业"，
 * 不保留来路（用户关掉/再开浮标不会回到上一个作业面）。
 */
export const openWorkbench = (payload: WorkbenchPayload | null | undefined) => {
  if (!payload || !String(payload.type || '').trim()) return
  workbenchState.stack = [{ ...payload }]
  workbenchState.open = true
  persistActiveScope()
}

/**
 * **进入**指定作业面（压栈，可返回）。
 *
 * 适用：层级导航——「我的草稿」列表点开某草稿、详情里再进子页（如素材预览）。
 * 栈顶已是同一作业面时不重复压（幂等）。
 */
export const pushWorkbench = (payload: WorkbenchPayload | null | undefined) => {
  if (!payload || !String(payload.type || '').trim()) return
  const item = { ...payload }
  if (workbenchState.open && currentWorkbenchKey() === keyOf(item)) return
  workbenchState.stack = [...workbenchState.stack, item]
  workbenchState.open = true
  persistActiveScope()
}

/** 返回上一层（弹栈）；已在栈底（无来路）时关闭工作台。 */
export const workbenchBack = () => {
  if (workbenchState.stack.length > 1) {
    workbenchState.stack = workbenchState.stack.slice(0, -1)
    persistActiveScope()
    return
  }
  workbenchState.open = false
  persistActiveScope()
}

export const closeWorkbench = () => {
  workbenchState.open = false
  persistActiveScope()
}

/**
 * 重新打开工作台（**保留原导航栈**——浮标点击用：与关闭前的层级完全一致，
 * 返回按钮该在还在）。栈为空时返回 false，由调用方决定打开默认页。
 */
export const reopenWorkbench = (): boolean => {
  if (workbenchState.stack.length === 0) return false
  workbenchState.open = true
  persistActiveScope()
  return true
}

/**
 * 工作台「首页」：通用空态（**不是草稿列表**）。
 *
 * 工作台是通用容器，首页只说明"这里展示当前上下文的作业"，并按当前会话给出
 * 「查看本会话成片草稿」入口；非对话页不提供任何跨会话列表。
 */
export const openWorkbenchHome = () => {
  openWorkbench({ type: 'workbench_home' })
}

/**
 * 消费进度载荷里的 `workbench` 声明（chat 流事件处调用）。
 *
 * 规则：仅终态（success/error）打开；栈顶已是同一作业面时静默跳过（不抖动）。
 */
export const consumeWorkbenchDeclaration = (
  workbench: unknown,
  status: unknown,
  conversationId?: unknown,
) => {
  if (!workbench || typeof workbench !== 'object' || Array.isArray(workbench)) return
  const candidate = workbench as Record<string, unknown>
  const type = String(candidate.type || '').trim()
  if (!type) return
  if (String(status || '').trim() === 'running') return
  // 会话归属校验：流事件属于旧会话（用户在流式期间切走）时，不把作业面弹到新会话
  const eventScope = String(conversationId || '').trim()
  const activeScope = String(workbenchState.conversationId || '').trim()
  if (eventScope && activeScope && eventScope !== activeScope) return
  const payload: WorkbenchPayload = {
    type,
    id: String(candidate.id || '').trim(),
    title: String(candidate.title || '').trim(),
    url: String(candidate.url || '').trim(),
    name: String(candidate.name || '').trim(),
    extension: String(candidate.extension || '').trim(),
    entry_id: String(candidate.entry_id || '').trim(),
    upload_file_id: String(candidate.upload_file_id || '').trim(),
    document_id: String(candidate.document_id || '').trim(),
    device_id: String(candidate.device_id || '').trim(),
  }
  if (workbenchState.open && currentWorkbenchKey() === keyOf(payload)) {
    // 同一作业面：合并新数据（新 url / 新标题），不新增一层也不抖动；
    // 新载荷缺省的字段沿用栈顶，避免把已展示的标题清空。
    const previous: WorkbenchPayload = currentWorkbench() || { type: payload.type }
    const merged: WorkbenchPayload = { ...previous }
    for (const [field, value] of Object.entries(payload)) {
      if (value === '' || value === undefined || value === null) continue
      ;(merged as Record<string, unknown>)[field] = value
    }
    workbenchState.stack = [...workbenchState.stack.slice(0, -1), merged]
    persistActiveScope()
    return
  }
  openWorkbench(payload)
}
