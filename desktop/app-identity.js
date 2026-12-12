'use strict'

/**
 * 桌面端应用身份（单一权威，2026-12-13）。
 *
 * 为什么要按构建区分：
 * - 生产版 appId = ai.yujianwo.desktop，安装包快捷方式、通知、任务栏分组都用它；
 * - 开发版 dist:dev 的 appId = ai.yujianwo.desktop.dev，但 main.js 之前硬编码成
 *   生产 AUMID，Windows 会去找同名/旧快捷方式，结果任务栏显示成旧 Electron 图标、
 *   进程组显示 Electron。
 *
 * 判定依据：exe 名或 app 名里带 dev，或未打包运行（npm start / electron .）。
 * userDataDirName 必须保持历史值，避免改名后登录态/device-id 丢失。
 */

const DEV_APP_ID = 'ai.yujianwo.desktop.dev'
const PROD_APP_ID = 'ai.yujianwo.desktop'
const DEV_DISPLAY_NAME = '钰见我 Dev'
const PROD_DISPLAY_NAME = '钰见我'
const DEV_USER_DATA_DIR = 'yujianwo-desktop-dev'
const PROD_USER_DATA_DIR = 'yujianwo-desktop'

const DEV_MARKER = /(^|[\s_.-])dev($|[\s_.-])/i

function resolveAppIdentity({ appName = '', exeName = '', packaged = true } = {}) {
  const isDev =
    !packaged || DEV_MARKER.test(String(appName || '')) || DEV_MARKER.test(String(exeName || ''))
  return {
    isDev,
    displayName: isDev ? DEV_DISPLAY_NAME : PROD_DISPLAY_NAME,
    aumid: isDev ? DEV_APP_ID : PROD_APP_ID,
    userDataDirName: isDev ? DEV_USER_DATA_DIR : PROD_USER_DATA_DIR,
  }
}

module.exports = {
  resolveAppIdentity,
  DEV_APP_ID,
  PROD_APP_ID,
  DEV_DISPLAY_NAME,
  PROD_DISPLAY_NAME,
  DEV_USER_DATA_DIR,
  PROD_USER_DATA_DIR,
}
