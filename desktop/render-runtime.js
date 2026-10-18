'use strict'

const fs = require('node:fs')
const path = require('node:path')

// HyperFrames CLI 需要「node + cli.js」两段式调用，而服务端 HYPERFRAMES_CLI_BIN
// 只接受单个可执行文件路径，故必须生成 shim 把 Electron 的 Node 包在中间。
// 运行时二进制随安装包分发（见 §0.5.2），路径位于 resources/render-runtime/。
// 详见 docs/superpowers/plans/2026-09-18-local-first-render-offload.md §0.5.1。

function _shimFileName() {
  return process.platform === 'win32' ? 'hyperframes.cmd' : 'hyperframes'
}

function resolveRuntimePaths({ env, resourcesDir }) {
  const pick = (key) => String((env && env[key]) || '').trim()
  // 运行时目录：默认随包分发（resources/render-runtime/，见 §0.5.2）；
  // HYPERFRAMES_RUNTIME_DIR 可覆盖为任意目录——dev 模式（npm run dev）指向
  // desktop/vendor/render-runtime/，与打包共用**同一份**运行时（单一权威），
  // 避免"dev 缺运行时 → 手动往 Electron resources 塞副本"的治标做法
  //（历史缺口：安装包因源缺失只含 ffmpeg/ffprobe，dev 又读不到打包路径）。
  const runtimeDirOverride = pick('HYPERFRAMES_RUNTIME_DIR')
  const runtimeDir = runtimeDirOverride
    ? path.resolve(runtimeDirOverride)
    : path.join(resourcesDir, 'render-runtime')
  const withExe = (name) =>
    process.platform === 'win32' ? `${name}.exe` : name
  return {
    runtimeDir,
    cliJsPath: path.join(runtimeDir, 'node_modules', 'hyperframes', 'dist', 'cli.js'),
    browserPath: pick('HYPERFRAMES_BROWSER_PATH') ||
      path.join(runtimeDir, withExe('chrome-headless-shell')),
    ffmpegPath: pick('HYPERFRAMES_FFMPEG_PATH') ||
      path.join(runtimeDir, withExe('ffmpeg')),
    ffprobePath: pick('HYPERFRAMES_FFPROBE_PATH') ||
      path.join(runtimeDir, withExe('ffprobe')),
  }
}

function ensureCliShim({ electronPath, cliJsPath, targetDir }) {
  fs.mkdirSync(targetDir, { recursive: true })
  const shimPath = path.join(targetDir, _shimFileName())
  if (process.platform === 'win32') {
    const content = [
      '@echo off',
      'set ELECTRON_RUN_AS_NODE=1',
      `"${electronPath}" "${cliJsPath}" %*`,
      '',
    ].join('\r\n')
    fs.writeFileSync(shimPath, content, 'utf-8')
  } else {
    const content = [
      '#!/bin/sh',
      'export ELECTRON_RUN_AS_NODE=1',
      `exec "${electronPath}" "${cliJsPath}" "$@"`,
      '',
    ].join('\n')
    fs.writeFileSync(shimPath, content, 'utf-8')
    fs.chmodSync(shimPath, 0o755)
  }
  return shimPath
}

/**
 * 把随包分发的运行时目录挂到 PATH **前部**，供本机命令直接调用包内自带工具。
 *
 * 为什么不只是渲染内部的事：`ffmpeg/ffprobe` 随包分发，但**本机终端**（os_terminal）
 * 的 PATH 里没有它们——2026-10-19 实测：小钰出片后想用 ffprobe 自检成片，
 * 连续多次 `where/which ffprobe` 全部失败，撞到工具迭代上限中断、自检未完成。
 * 运行时目录是唯一权威来源（resolveRuntimePaths 已解析），此处把它接进 PATH，
 * 任何本机命令（含未来新增的随包 CLI）都自动可见，无需逐个写死路径。
 *
 * @param {object} args
 * @param {object} args.env        基准环境（通常是 process.env）
 * @param {string} args.runtimeDir 运行时目录（resolveRuntimePaths().runtimeDir）
 * @returns {{PATH: string}} 只含需覆盖的键，交由调用方展开合并
 */
function withRuntimeOnPath({ env, runtimeDir }) {
  const current = String((env && env.PATH) || '')
  const dir = String(runtimeDir || '').trim()
  if (!dir) return { PATH: current }
  const parts = current.split(path.delimiter).filter(Boolean)
  // 幂等：已在 PATH 中（dev 反复重启等）不重复前置
  if (parts.some((part) => path.resolve(part) === path.resolve(dir))) {
    return { PATH: current }
  }
  return { PATH: [dir, ...parts].join(path.delimiter) }
}

module.exports = { resolveRuntimePaths, ensureCliShim, withRuntimeOnPath, _shimFileName }
