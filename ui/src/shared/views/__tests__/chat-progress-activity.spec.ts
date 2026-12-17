import { describe, expect, it } from 'vitest'

import {
  buildRunActivity,
  formatRunDuration,
  type ProgressEntry,
} from '@/shared/views/chat-progress'

const entry = (
  payload: Record<string, unknown>,
  position = 0,
): ProgressEntry => ({
  key: `k-${position}`,
  position,
  payload: {
    event_id: `e-${position}`,
    ...payload,
  } as ProgressEntry['payload'],
})

const thoughtEntry = (text: string, position = 0) =>
  entry(
    {
      stage: 'thought',
      status: 'running',
      narration: { kind: 'thought', status: 'running', text },
    },
    position,
  )

const toolEntry = (status: string, position = 1) =>
  entry(
    {
      stage: 'tool',
      status,
      tool_label: '联网搜索',
      narration: { kind: 'tool', status, tool_label: '联网搜索' },
    },
    position,
  )

const zh = (key: string) =>
  ({
    'chat.duration.hours': '小时',
    'chat.duration.minutes': '分钟',
    'chat.duration.seconds': '秒',
  })[key] ?? key

describe('chat-progress activity', () => {
  it('buildRunActivity：进行中 / 停止 / 失败 / 完成', () => {
    const entries = [toolEntry('success', 0), toolEntry('error', 1)]

    expect(buildRunActivity(entries, { loading: true }).status).toBe('running')
    expect(buildRunActivity(entries, { stopped: true }).status).toBe('stopped')
    expect(buildRunActivity(entries, { loading: false }).status).toBe('failed')
    expect(
      buildRunActivity([toolEntry('success', 0)], { loading: false }).status,
    ).toBe('completed')
  })

  it('buildRunActivity：用时/步数/摘要（最终回答优先）', () => {
    const activity = buildRunActivity(
      [toolEntry('success', 0), thoughtEntry('过程摘要', 1)],
      { loading: false, latency: 83, summary: '任务完成，已生成周报' },
    )

    expect(activity.durationSeconds).toBe(83)
    expect(activity.stepCount).toBe(1)
    expect(activity.toolCount).toBe(1)
    expect(activity.summary).toBe('任务完成，已生成周报')
  })

  it('无最终摘要时回落到最后一条叙述摘要', () => {
    const activity = buildRunActivity([thoughtEntry('最后一句过程', 0)], {
      loading: false,
    })
    expect(activity.summary).toBe('最后一句过程')
  })

  it('formatRunDuration 按小时/分钟/秒拼接', () => {
    expect(formatRunDuration(12, zh)).toBe('12秒')
    expect(formatRunDuration(83, zh)).toBe('1分钟 23秒')
    expect(formatRunDuration(3723, zh)).toBe('1小时 2分钟 3秒')
    expect(formatRunDuration(0, zh)).toBe('0秒')
  })
})
