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
  closeWorkbench,
  consumeWorkbenchDeclaration,
  currentWorkbench,
  currentWorkbenchKey,
  openWorkbench,
  openWorkbenchHome,
  pushWorkbench,
  workbenchBack,
  workbenchState,
} from '../workbench'

describe('workbench store', () => {
  beforeEach(() => {
    closeWorkbench()
    workbenchState.stack = []
  })

  it('home entry opens the drafts list without any payload', () => {
    // 常驻浮标：无内存态作业面时打开「我的草稿」列表（入口永远可达——
    // 2026-10-16 用户实测反馈：此前刷新页面后连入口都不存在）
    expect(currentWorkbench()).toBeNull()
    openWorkbenchHome()
    expect(workbenchState.open).toBe(true)
    expect(currentWorkbench()?.type).toBe('video_draft_list')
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
    expect(currentWorkbench()?.type).toBe('video_draft_list')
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
})
