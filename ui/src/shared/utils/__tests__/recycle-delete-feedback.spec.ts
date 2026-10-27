import { beforeEach, describe, expect, it, vi } from 'vitest'

const mocks = vi.hoisted(() => ({
  warning: vi.fn(),
  info: vi.fn(),
}))

vi.mock('@arco-design/web-vue', () => ({
  Message: { warning: mocks.warning, info: mocks.info },
}))

import { notifyRecycleDeleteReceipt } from '../recycle-delete-feedback'

const t = (key: string, values?: Record<string, unknown>) =>
  values ? `${key}:${JSON.stringify(values)}` : key

describe('notifyRecycleDeleteReceipt', () => {
  beforeEach(() => {
    mocks.warning.mockReset()
    mocks.info.mockReset()
  })

  it('warns when the item was too large and purged immediately', () => {
    notifyRecycleDeleteReceipt(t, { oversize_purged: true })

    expect(mocks.warning).toHaveBeenCalledWith('userRecycleBin.oversizePurged')
    expect(mocks.info).not.toHaveBeenCalled()
  })

  it('informs how many old items were auto-purged to make room', () => {
    notifyRecycleDeleteReceipt(t, { auto_purged_count: 3 })

    expect(mocks.info).toHaveBeenCalledWith(
      'userRecycleBin.autoPurgedToMakeRoom:{"count":3}',
    )
    expect(mocks.warning).not.toHaveBeenCalled()
  })

  it('stays silent for a normal delete', () => {
    notifyRecycleDeleteReceipt(t, { size_bytes: 1024 })

    expect(mocks.warning).not.toHaveBeenCalled()
    expect(mocks.info).not.toHaveBeenCalled()
  })
})
