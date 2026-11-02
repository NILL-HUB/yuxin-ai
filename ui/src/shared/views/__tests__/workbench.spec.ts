/**
 * 工作台 store 单测（打开协议 / 导航栈 / 终态幂等 / 空载荷防御）。
 *
 * 协议：工具结果里的 `workbench={type,id,...}` 经进度载荷透传（后端
 * `_extract_workbench` → `build_tool_progress_thought`），前端在**终态**打开。
 * 导航（2026-10-16）：`pushWorkbench` 压栈（列表 → 详情，可返回）、
 * `workbenchBack` 弹栈、`openWorkbench` 重置栈（工具声明/外部跳转语义）。
 */
import { beforeEach, describe, expect, it } from 'vitest'
import {
  canWorkbenchBack,
  consumeWorkbenchDeclaration,
  currentWorkbench,
  currentWorkbenchKey,
  openWorkbench,
  openWorkbenchHome,
  promoteNewConversationWorkbench,
  pushWorkbench,
  resetWorkbenchScopes,
  switchWorkbenchScope,
  workbenchBack,
  workbenchState,
  WORKBENCH_GLOBAL_SCOPE,
  WORKBENCH_NEW_CONVERSATION_SCOPE,
} from '../workbench'

describe('workbench store', () => {
  beforeEach(() => {
    resetWorkbenchScopes()
  })

  it('home entry opens the generic workbench home, not the drafts list', () => {
    // 工作台是通用容器：无作业面可恢复时的落点是中性首页，
    // 而不是「账号下全部草稿」（草稿按会话隔离，见下面的作用域用例）
    expect(currentWorkbench()).toBeNull()
    openWorkbenchHome()
    expect(workbenchState.open).toBe(true)
    expect(currentWorkbench()?.type).toBe('workbench_home')
    expect(canWorkbenchBack()).toBe(false)
  })

  it('opens with a valid payload', () => {
    openWorkbench({ type: 'video_draft', id: 'd1', title: '抄经短片' })
    expect(workbenchState.open).toBe(true)
    expect(currentWorkbench()?.id).toBe('d1')
    expect(currentWorkbenchKey()).toBe('video_draft:d1')
  })

  it('pushWorkbench enters a detail view and enables back navigation', () => {
    // 列表 → 点开草稿：压栈式进入，容器头部据此显示「返回」
    openWorkbenchHome()
    pushWorkbench({ type: 'video_draft', id: 'd1', title: '抄经短片' })
    expect(canWorkbenchBack()).toBe(true)
    expect(currentWorkbench()?.type).toBe('video_draft')
    expect(workbenchState.stack.length).toBe(2)
  })

  it('pushWorkbench is idempotent on the same top', () => {
    openWorkbenchHome()
    pushWorkbench({ type: 'video_draft', id: 'd1' })
    pushWorkbench({ type: 'video_draft', id: 'd1' })
    expect(workbenchState.stack.length).toBe(2)
  })

  it('workbenchBack pops to the previous view', () => {
    openWorkbenchHome()
    pushWorkbench({ type: 'video_draft', id: 'd1' })
    workbenchBack()
    expect(currentWorkbench()?.type).toBe('workbench_home')
    expect(canWorkbenchBack()).toBe(false)
    expect(workbenchState.open).toBe(true)
  })

  it('workbenchBack at root closes the workbench', () => {
    openWorkbenchHome()
    workbenchBack()
    expect(workbenchState.open).toBe(false)
  })

  it('openWorkbench resets the stack (declaration semantics, no back to previous job)', () => {
    openWorkbenchHome()
    pushWorkbench({ type: 'video_draft', id: 'd1' })
    openWorkbench({ type: 'file', id: 'f1' })
    expect(workbenchState.stack.length).toBe(1)
    expect(canWorkbenchBack()).toBe(false)
    expect(currentWorkbench()?.type).toBe('file')
  })

  it('ignores payloads without type', () => {
    openWorkbench({ type: '' })
    openWorkbench(null)
    expect(workbenchState.open).toBe(false)
  })

  it('declaration opens the panel on terminal status', () => {
    consumeWorkbenchDeclaration({ type: 'video_draft', id: 'd2' }, 'success')
    expect(workbenchState.open).toBe(true)
    expect(currentWorkbench()?.id).toBe('d2')
  })

  it('declaration is ignored while running', () => {
    consumeWorkbenchDeclaration({ type: 'video_draft', id: 'd3' }, 'running')
    expect(workbenchState.open).toBe(false)
  })

  it('same panel declaration keeps existing payload (idempotent, no re-open churn)', () => {
    openWorkbench({ type: 'file', id: 'x', title: '保留标题' })
    consumeWorkbenchDeclaration({ type: 'file', id: 'x' }, 'success')
    expect(currentWorkbench()?.title).toBe('保留标题')
  })

  it('same panel declaration refreshes changed fields (new signed url)', () => {
    openWorkbench({ type: 'file', id: 'x', title: '保留标题', url: 'https://x/old.pdf' })
    consumeWorkbenchDeclaration({ type: 'file', id: 'x', url: 'https://x/new.pdf' }, 'success')
    expect(currentWorkbench()?.title).toBe('保留标题')
    expect(currentWorkbench()?.url).toBe('https://x/new.pdf')
    expect(workbenchState.stack).toHaveLength(1)
  })

  it('url-only file previews switch instead of staying on the previous file', () => {
    // 早前生成 docx 没有 document_id/id，只带 url：keys 都是 `file:` 时
    // 第二份文档不会切换（2026-11-02 真实走查）。
    consumeWorkbenchDeclaration({ type: 'file', url: 'https://x/a.docx', name: 'a.docx' }, 'success')
    consumeWorkbenchDeclaration({ type: 'file', url: 'https://x/b.docx', name: 'b.docx' }, 'success')
    expect(currentWorkbench()?.url).toBe('https://x/b.docx')
  })

  it('different panel declaration switches the panel', () => {
    openWorkbench({ type: 'file', id: 'x', title: '文件' })
    consumeWorkbenchDeclaration({ type: 'video_draft', id: 'd9' }, 'success')
    expect(currentWorkbench()?.type).toBe('video_draft')
    expect(currentWorkbench()?.id).toBe('d9')
  })

  it('declaration carries preview fields through', () => {
    consumeWorkbenchDeclaration(
      { type: 'image', document_id: 'doc-1', url: 'https://x/a.png', name: 'a.png', extension: 'png' },
      'success',
    )
    expect(currentWorkbench()?.document_id).toBe('doc-1')
    expect(currentWorkbench()?.url).toBe('https://x/a.png')
    expect(currentWorkbench()?.extension).toBe('png')
  })

  it('opens the browser session panel with its device binding', () => {
    // 浏览器自动化工具声明 browser_session：工作台不再只服务出片草稿，
    // 并把会话绑定的设备带到面板（面板经后端读取同一设备上的页面截图）。
    consumeWorkbenchDeclaration(
      {
        type: 'browser_session',
        id: 'conv-1',
        title: '登录页',
        url: 'https://example.com/login',
        device_id: 'dev-1',
      },
      'success',
    )
    expect(currentWorkbench()?.type).toBe('browser_session')
    expect(currentWorkbench()?.id).toBe('conv-1')
    expect(currentWorkbench()?.device_id).toBe('dev-1')
  })

  it('keeps independent stacks per conversation and restores on switch', () => {
    switchWorkbenchScope('conv-a')
    openWorkbench({ type: 'video_draft', id: 'd-a' })

    switchWorkbenchScope('conv-b')
    expect(workbenchState.open).toBe(false)
    expect(currentWorkbench()).toBeNull()

    openWorkbench({ type: 'file', id: 'f-b' })
    expect(currentWorkbench()?.id).toBe('f-b')

    switchWorkbenchScope('conv-a')
    expect(workbenchState.open).toBe(true)
    expect(currentWorkbench()?.id).toBe('d-a')
  })

  it('promotes the pending new-conversation scope to the created conversation id', () => {
    switchWorkbenchScope(WORKBENCH_NEW_CONVERSATION_SCOPE)
    // 临时作用域没有真实会话 id：首页不能显示「本会话草稿」入口
    expect(workbenchState.conversationId).toBe('')
    openWorkbench({ type: 'video_draft', id: 'd-new' })

    promoteNewConversationWorkbench('conv-created')
    expect(currentWorkbench()?.id).toBe('d-new')
    expect(workbenchState.conversationId).toBe('conv-created')

    // 临时作用域已清空：再新建会话时不会带出上一轮的内容
    switchWorkbenchScope(WORKBENCH_NEW_CONVERSATION_SCOPE)
    expect(workbenchState.open).toBe(false)
    expect(currentWorkbench()).toBeNull()
  })

  it('drops the pending scope when switching to an existing conversation instead of creating one', () => {
    switchWorkbenchScope(WORKBENCH_NEW_CONVERSATION_SCOPE)
    openWorkbench({ type: 'file', id: 'f-new' })

    // 用户手动切到历史会话：新会话的临时内容不能带过去，也不能留给下一个新会话
    switchWorkbenchScope('conv-history')
    expect(workbenchState.open).toBe(false)

    switchWorkbenchScope(WORKBENCH_NEW_CONVERSATION_SCOPE)
    expect(workbenchState.open).toBe(false)
    expect(currentWorkbench()).toBeNull()
  })

  it('ignores declarations belonging to another conversation', () => {
    switchWorkbenchScope('conv-a')
    consumeWorkbenchDeclaration(
      { type: 'video_draft', id: 'd-other' },
      'success',
      'conv-b',
    )
    expect(workbenchState.open).toBe(false)
  })

  it('keeps the global (non-conversation) scope separate from conversation scopes', () => {
    switchWorkbenchScope('conv-a')
    openWorkbench({ type: 'video_draft', id: 'd-a' })

    switchWorkbenchScope(WORKBENCH_GLOBAL_SCOPE)
    expect(workbenchState.open).toBe(false)
    openWorkbench({ type: 'file', id: 'f-global' })

    switchWorkbenchScope('conv-a')
    expect(currentWorkbench()?.id).toBe('d-a')
  })
})
