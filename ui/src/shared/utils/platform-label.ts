/**
 * 设备平台标签（单一权威）。
 *
 * 为什么不在各页面直接显示 `device.platform`：桌面端上报的是 Node 的
 * `process.platform`，Windows 显示为裸 `win32`——用户看到「win32」会以为是
 * 32 位系统（2026-11-24 用户反馈）。这里把上报值映射成面向用户的语义标签；
 * 具体文案由 i18n 负责（zh/en 两套）。
 *
 * 关于位数：桌面客户端仅发布 64 位构建（Electron 早已停止 32 位分发），
 * 因此 `win32` 统一显示「Windows 64 位」；精确位数与系统版本由设备上报的
 * `arch` / `os_name` / `os_version` 展示（见 `desktopDeviceSummary`），
 * 本映射只作为缺字段时的兜底。
 */
export const platformI18nKey = (platform?: string): string => {
  const value = String(platform || '').trim().toLowerCase()
  if (!value) return 'common.platform.unknown'
  if (value === 'win32' || value === 'win64' || value === 'windows') {
    return 'common.platform.windows64'
  }
  if (value === 'darwin' || value === 'macos' || value === 'mac' || value === 'osx') {
    return 'common.platform.macos'
  }
  if (value === 'linux') return 'common.platform.linux'
  if (value === 'android') return 'common.platform.android'
  if (value === 'ios' || value === 'iphone' || value === 'ipad') return 'common.platform.ios'
  // 旧版手机 App 只上报 platform=mobile（os_name 为空）：给一个可读兜底，
  // 不再显示「未知平台」。字段修复后的新版本会走 android/ios 分支。
  if (value === 'mobile') return 'common.platform.mobile'
  return 'common.platform.unknown'
}


/** 桌面设备摘要：优先用注册上报的系统明细，缺失时回退 platform 语义标签。 */
export const desktopDeviceSummary = (
  device: {
    platform?: string
    os_name?: string
    os_version?: string
    arch?: string
    client_version?: string
  },
  t: (key: string) => string,
): string => {
  const osName = String(device.os_name || '').trim()
  if (!osName) return t(platformI18nKey(device.platform))
  const osLine = [osName, String(device.os_version || '').trim()]
    .filter(Boolean)
    .join(' ')
  const parts = [
    osLine,
    String(device.arch || '').trim(),
    device.client_version ? `v${String(device.client_version).trim()}` : '',
  ].filter(Boolean)
  return parts.join(' · ')
}
