const { Tray, Menu, nativeImage } = require('electron')
const { resolveTrayIconPath } = require('./tray-icon')

function createTray({ onShow, onQuit, getStatus, onCheckUpdates }) {
  const iconPath = resolveTrayIconPath(__dirname)
  const icon = nativeImage.createFromPath(iconPath)
  if (icon.isEmpty()) {
    // 空图标不会抛错，只会在任务栏右下角留一个看不见的占位——必须显式告警，
    // 否则「托盘里找不到钰见我」只能靠用户反馈才能发现。
    console.error(`[desktop] 托盘图标缺失或不可读：${iconPath}`)
  }
  const tray = new Tray(icon.isEmpty() ? nativeImage.createEmpty() : icon)
  tray.setToolTip('钰见我')

  const buildMenu = () => {
    const status = (getStatus && getStatus()) || {}
    const runningNames = Object.keys(status).filter((name) => status[name])
    const label = runningNames.length
      ? `本机服务：${runningNames.join('/')} 运行中`
      : '本机服务：未运行'
    return Menu.buildFromTemplate([
      { label: '显示钰见我', click: onShow },
      { type: 'separator' },
      { label, enabled: false },
      { type: 'separator' },
      { label: '检查更新', click: () => onCheckUpdates && onCheckUpdates() },
      { label: '退出', click: onQuit },
    ])
  }

  tray.setContextMenu(buildMenu())
  tray.on('click', onShow)
  return tray
}

module.exports = { createTray }
