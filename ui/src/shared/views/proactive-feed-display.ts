/**
 * 主动动态的展示映射（单一权威）。
 *
 * 桌面审批页与移动审批页共用同一份 kind → i18n key 映射，避免两端各写一套后
 * 新增类型只更新一侧，出现「桌面显示中文、手机显示英文枚举」的漂移。
 */
export const PROACTIVE_KIND_I18N_KEYS: Record<string, string> = {
  schedule_result: 'scheduleResult',
  task_failed: 'taskFailed',
  insight: 'insight',
  system: 'system',
  goal_stalled: 'goalStalled',
  quota_low: 'quotaLow',
  device_offline: 'deviceOffline',
  membership_expiring: 'membershipExpiring',
  storage_quota: 'storageQuota',
  storage_recycle_auto_purge: 'storageRecycleAutoPurge',
  document_failed: 'documentFailed',
  user_model_suggestion: 'userModelSuggestion',
  proactivity: 'proactivity',
}

/** 返回 `approvals.proactiveFeed.kinds.*` 下的键；未知类型返回空串。 */
export const proactiveKindI18nKey = (kind: string): string =>
  PROACTIVE_KIND_I18N_KEYS[String(kind || '').trim()] || ''
