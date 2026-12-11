'use strict'

/**
 * 电脑接管覆盖层的 preload（极简）。
 *
 * 为什么不用 desktop/preload.js：那个 preload 暴露的是主应用能力面
 * （凭证、设备、更新、浏览器…），覆盖层只需要「收动作轨迹 / 收接管状态 /
 * 点停止 / 切换状态条是否可点」四件事。最小暴露面 = 最小风险。
 */

const { contextBridge, ipcRenderer } = require('electron')

contextBridge.exposeInMainWorld('computerOverlay', {
  /** 已渲染就绪：主进程据此补发最近一次动作/状态（避免窗口初始化竞态丢首帧） */
  ready: () => ipcRenderer.send('computer:overlay-ready'),

  /** 订阅动作轨迹：{ action, label, x, y, foreground, step, ok } */
  onActivity: (callback) => {
    if (typeof callback !== 'function') return () => {}
    const listener = (_event, payload) => callback(payload)
    ipcRenderer.on('computer:activity', listener)
    return () => ipcRenderer.removeListener('computer:activity', listener)
  },

  /** 订阅状态：{ mode, active }（active=当前是否有前台动作在执行） */
  onState: (callback) => {
    if (typeof callback !== 'function') return () => {}
    const listener = (_event, payload) => callback(payload)
    ipcRenderer.on('computer:foreground-state', listener)
    return () => ipcRenderer.removeListener('computer:foreground-state', listener)
  },

  /** 停止本次前台操作（状态条上的按钮）：立即结束 GUI 会话并收掉覆盖层 */
  stop: () => ipcRenderer.send('computer:gui-stop'),

  /**
   * 切换状态条区域是否接收鼠标。
   *
   * 覆盖层默认全屏点击穿透（不能让用户点不到底下的窗口）；
   * 只有指针进入状态条区域时才临时接收鼠标，让「停止接管」可点。
   */
  setBarInteractive: (interactive) =>
    ipcRenderer.send('computer:overlay-bar-interactive', Boolean(interactive)),
})
