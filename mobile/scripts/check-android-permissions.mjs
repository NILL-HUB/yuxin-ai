#!/usr/bin/env node
/**
 * Android 权限守卫：防止「前端用了某个能力、Manifest 却没声明对应权限」再次发生。
 *
 * ## 为什么需要（2026-12-11 事故）
 *
 * 语音输入（`js-audio-recorder` → `getUserMedia({audio})`）上线后，Manifest 一直
 * **没有** `RECORD_AUDIO`。Android 的规则是**未声明即拒绝且不弹窗**，所以用户看到
 * 的是「点语音提示无权限、也不弹授权框」——排查成本很高。
 *
 * Capacitor 6 的 `BridgeWebChromeClient` 会把 WebView 的 `AUDIO_CAPTURE` /
 * `VIDEO_CAPTURE` 转成运行时权限请求，但它**只负责申请，不能替你声明**。
 *
 * ## 用法
 *
 *   node mobile/scripts/check-android-permissions.mjs
 *
 * `mobile/scripts/release.sh` 在构建前调用；失败即中止发布。
 * 新增「需要危险权限」的前端能力时，两处一起改：Manifest 声明 + 本清单登记。
 */
import { readFileSync } from 'node:fs'
import { dirname, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

const here = dirname(fileURLToPath(import.meta.url))
const manifestPath = resolve(here, '../android/app/src/main/AndroidManifest.xml')

/** 必需权限：能力 → Android 权限（与前端实现一一对应，改动时同步本表） */
const REQUIRED = [
  { permission: 'android.permission.INTERNET', reason: '所有网络请求（Web UI 走 https://localhost 调 API）' },
  { permission: 'android.permission.ACCESS_NETWORK_STATE', reason: '网络状态判断（离线提示）' },
  { permission: 'android.permission.RECORD_AUDIO', reason: '按住说话 / 声纹录入（js-audio-recorder → getUserMedia）' },
  { permission: 'android.permission.CAMERA', reason: '扫一扫（@capacitor-mlkit/barcode-scanning）' },
  { permission: 'android.permission.POST_NOTIFICATIONS', reason: '推送通知（@capacitor/push-notifications，Android 13+）' },
  { permission: 'android.permission.WAKE_LOCK', reason: '推送到达时唤醒设备（FCM）' },
  { permission: 'android.permission.VIBRATE', reason: '轻震动反馈（Normal 权限，安装即生效）' },
]

let manifest = ''
try {
  manifest = readFileSync(manifestPath, 'utf8')
} catch (error) {
  console.error(`[check-android-permissions] 读不到 Manifest：${manifestPath}\n${error.message}`)
  process.exit(1)
}

const missing = REQUIRED.filter(({ permission }) => !manifest.includes(`"${permission}"`))

if (missing.length > 0) {
  console.error('[check-android-permissions] AndroidManifest.xml 缺少必需权限：')
  for (const item of missing) {
    console.error(`  ✗ ${item.permission}  —— ${item.reason}`)
  }
  console.error(
    '\n修复：在 mobile/android/app/src/main/AndroidManifest.xml 的 <!-- Permissions --> 段补上声明；\n'
    + '危险权限（RECORD_AUDIO / CAMERA / POST_NOTIFICATIONS）还需在\n'
    + 'ui/src/shared/utils/app-permissions.ts 的 alias 列表里登记，首次进入 App 会自动集中申请。',
  )
  process.exit(1)
}

console.log(`[check-android-permissions] OK：${REQUIRED.length} 项必需权限均已声明`)
