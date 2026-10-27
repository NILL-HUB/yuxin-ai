import { Message } from '@arco-design/web-vue'

/** 删除接口回执（知识库/文档/文件中心共用）。 */
export type RecycleDeleteReceipt = {
  deleted?: boolean
  oversize_purged?: boolean
  size_bytes?: number
  auto_purged_count?: number
  auto_purged_bytes?: number
}

type Translate = (key: string, values?: Record<string, unknown>) => string

/**
 * 删除成功后的补充提示：
 * - `oversize_purged`：单条超过账号回收站上限，内容已被直接永久删除（不可恢复）；
 * - `auto_purged_count > 0`：为腾出回收站空间，系统自动清理了若干最旧条目。
 *
 * 普通删除不额外提示，避免每次删除都多一个 toast。
 */
export const notifyRecycleDeleteReceipt = (
  t: Translate,
  receipt?: RecycleDeleteReceipt | null,
): void => {
  if (!receipt) return
  if (receipt.oversize_purged) {
    Message.warning(t('userRecycleBin.oversizePurged'))
    return
  }
  const autoPurged = Number(receipt.auto_purged_count || 0)
  if (autoPurged > 0) {
    Message.info(t('userRecycleBin.autoPurgedToMakeRoom', { count: autoPurged }))
  }
}
