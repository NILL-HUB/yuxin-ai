'use strict'

const path = require('node:path')

// 桌面端图标资源的**唯一路径权威**：tray.js / main.js / 打包守卫都从这里取，
// 避免各处各写一份相对路径（历史缺陷：tray.js 引用 tray-icon.png，但文件从未
// 入库、build.files 也未登记，安装版托盘 API 拿到空图 → 右下角是个空白占位）。
const ASSETS_DIR_NAME = 'assets'
const TRAY_ICON_RELATIVE_PATH = path.join(ASSETS_DIR_NAME, 'tray-icon.png')
const APP_ICON_RELATIVE_PATH = path.join(ASSETS_DIR_NAME, 'app-icon.png')

function resolveTrayIconPath(baseDir) {
  return path.join(baseDir, TRAY_ICON_RELATIVE_PATH)
}

function resolveAppIconPath(baseDir) {
  return path.join(baseDir, APP_ICON_RELATIVE_PATH)
}

module.exports = {
  ASSETS_DIR_NAME,
  TRAY_ICON_RELATIVE_PATH,
  APP_ICON_RELATIVE_PATH,
  resolveTrayIconPath,
  resolveAppIconPath,
}
