const { Tray, Menu, nativeImage } = require('electron')
const { resolveTrayIconPath } = require('./tray-icon')

/**
 * 托盘：常驻入口 + 形态切换（完整面板 ↔ 组件，互斥）。
 *
 * 菜单在每次右键前重建——勾选项必须反映主进程当前 `app_mode`，
 * 否则切换后托盘仍显示旧勾选（两处状态不一致）。
 */
function createTray({
  onShow,
  onQuit,
  getStatus,
  onCheckUpdates,
  getAppMode,
  onSwitchMode,
  onReplayTutorial,
}) {
  const iconPath = resolveTrayIconPath(__dirname)
  const icon = nativeImage.createFromPath(iconPath)
  if (icon.isEmpty()) {
    // 空图标不会抛错，只会在任务栏右下角留一个看不见的占位——必须显式告警，
    // 否则「托盘里找不到钰见我」只能靠用户反馈才能发现。
    console.error(`[desktop] 托盘图标缺失或不可读：${iconPath}`)
  }
  const tray = new Tray(icon.isEmpty() ? nativeImage.createEmpty() : icon)
  tray.setToolTip('钰见我')

  const currentMode = () => (typeof getAppMode === 'function' ? getAppMode() : 'full')

  const buildMenu = () => {
    const status = (getStatus && getStatus()) || {}
    const runningNames = Object.keys(status).filter((name) => status[name])
    const label = runningNames.length
      ? `本机服务：${runningNames.join('/')} 运行中`
      : `本机服务：未运行`
    const mode = currentMode()
    return Menu.buildFromTemplate([
      { label: '显示钰见我', click: onShow },
      { type: 'separator' },
      // 两种形态二选一（互斥）：勾选即当前显示的窗口
      {
        label: '显示完整面板',
        type: 'radio',
        checked: mode === 'full',
        click: () => onSwitchMode && onSwitchMode('full'),
      },
      {
        label: '显示组件',
        type: 'radio',
        checked: mode === 'widget',
        click: () => onSwitchMode && onSwitchMode('widget'),
      },
      { type: 'separator' },
      { label: '重新播放新手教程', click: () => onReplayTutorial && onReplayTutorial() },
      { type: 'separator' },
      { label, enabled: false },
      { type: 'separator' },
      { label: '检查更新', click: () => onCheckUpdates && onCheckUpdates() },
      { label: '退出', click: onQuit },
    ])
  }

  const applyMenu = () => tray.setContextMenu(buildMenu())
  applyMenu()
  tray.on('right-click', applyMenu)
  tray.on('click', onShow)
  return tray
}

module.exports = { createTray }
