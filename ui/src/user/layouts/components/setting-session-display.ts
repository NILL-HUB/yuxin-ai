import { formatTimestampLong } from '@/shared/utils/time-formatter'
import { type AccountSessionItem } from '@/shared/models/account'

export type SessionMetaItem = {
  label: string
  value: string
}

type Translate = (key: string) => string

const formatTime = (timestamp: number | undefined, t: Translate) => {
  return formatTimestampLong(timestamp) || t('common.status.noRecord')
}

export const buildSessionMetaItems = (
  session: Pick<AccountSessionItem, 'legacy' | 'created_at' | 'last_active_at' | 'expires_at'>,
  t: Translate,
): SessionMetaItem[] => {
  if (session.legacy) {
    return [
      {
        label: t('settings.sessionMeta.credentialType'),
        value: t('settings.sessionMeta.legacyCredentialType'),
      },
      {
        label: t('settings.sessionMeta.lastLoginTime'),
        value: formatTime(session.created_at, t),
      },
      {
        label: t('settings.sessionMeta.sessionExpiresAt'),
        value: t('settings.sessionMeta.legacySessionUnsupported'),
      },
    ]
  }

  return [
    {
      label: t('settings.sessionMeta.firstLoginTime'),
      value: formatTime(session.created_at, t),
    },
    {
      label: t('settings.sessionMeta.lastActiveTime'),
      value: formatTime(session.last_active_at, t),
    },
    {
      label: t('settings.sessionMeta.sessionExpiresAt'),
      value: formatTime(session.expires_at, t),
    },
  ]
}


/**
 * 登录会话的细粒度设备信息（浏览器/系统/机型/客户端类型）。
 *
 * 后端已把 UA 解析成结构化字段；这里只负责按语言拼标签，缺字段就不显示，
 * 不把 UA 原文塞回用户面前（原文在卡片底部另有小字可查）。
 */
export const buildSessionDeviceItems = (
  session: Pick<
    AccountSessionItem,
    'client_kind' | 'browser' | 'os' | 'device_model'
  >,
  t: Translate,
): SessionMetaItem[] => {
  const items: SessionMetaItem[] = []
  const kind = String(session.client_kind || '')
  if (kind) {
    // 未知枚举值兜底到 unknown，避免拼接出不存在的字典键
    const knownKind = ['desktop', 'mobile', 'tablet', 'web'].includes(kind) ? kind : 'unknown'
    items.push({
      label: t('settings.sessionDevice.clientKind'),
      value: t(`settings.sessionDevice.kinds.${knownKind}`),
    })
  }
  const browserName = String(session.browser?.name || '').trim()
  if (browserName) {
    const version = String(session.browser?.version || '').trim()
    items.push({
      label: t('settings.sessionDevice.browser'),
      value: version ? `${browserName} ${version}` : browserName,
    })
  }
  const osName = String(session.os?.name || '').trim()
  if (osName) {
    const version = String(session.os?.version || '').trim()
    items.push({
      label: t('settings.sessionDevice.os'),
      value: version ? `${osName} ${version}` : osName,
    })
  }
  const model = String(session.device_model || '').trim()
  if (model) {
    items.push({ label: t('settings.sessionDevice.model'), value: model })
  }
  return items
}
