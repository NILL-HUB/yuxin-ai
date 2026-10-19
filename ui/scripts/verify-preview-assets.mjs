/**
 * 文档预览资产的构建期校验（单一权威）。
 *
 * 背景：中文 PDF 渲染需要 pdf.js 的字符映射表（cmaps）与标准字体。此前 `@vue-office/pdf`
 * 默认从 `https://unpkg.com/pdfjs-dist@3.1.81/` 拉取——离线/国内生产环境拉不到会表现为
 * 「PDF 空白或中文缺字」，只能上线后手工补资产（"本地环境适配"）。
 *
 * 现方案：资产**随仓库持久化**在 `ui/public/pdfjs/`（来源 pdfjs-dist@3.1.81，Apache-2.0，
 * 见该目录 SOURCE.txt / LICENSE），`vite build` 会原样复制进产物；`FilePreviewPanel` 把
 * `staticFileUrl` 指向本站 `${BASE_URL}pdfjs/`。本脚本在 build/serve 前校验资产完整，
 * **缺失直接失败**——不让构建产出"能打开但中文乱码"的镜像。
 *
 * 升级 pdf.js 资产：按 SOURCE.txt 的版本下载对应 pdfjs-dist 包，覆盖 cmaps/ 与
 * standard_fonts/，同步更新 SOURCE.txt 与本文件中的期望数量即可。
 */
import { existsSync, readdirSync, statSync } from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

const scriptDir = path.dirname(fileURLToPath(import.meta.url))
const uiRoot = path.resolve(scriptDir, '..')
const assetsRoot = path.join(uiRoot, 'public', 'pdfjs')

// 与 pdfjs-dist@3.1.81 的资产数量对齐；升级版本时同步修改。
const EXPECTED = {
  cmaps: 169,
  standard_fonts: 20,
}

const fail = (message) => {
  console.error(`[preview-assets] ${message}`)
  process.exit(1)
}

if (!existsSync(assetsRoot)) {
  fail(
    '缺少 ui/public/pdfjs/ 目录。中文 PDF 预览依赖它（cmaps + standard_fonts）；' +
      '请从仓库恢复该目录（见 SOURCE.txt），不要依赖运行时 CDN。',
  )
}

for (const [dir, expected] of Object.entries(EXPECTED)) {
  const full = path.join(assetsRoot, dir)
  if (!existsSync(full) || !statSync(full).isDirectory()) {
    fail(`缺少 ui/public/pdfjs/${dir}/（中文 PDF 预览会缺字或空白）`)
  }
  const count = readdirSync(full).length
  if (count !== expected) {
    fail(
      `ui/public/pdfjs/${dir}/ 文件数为 ${count}，期望 ${expected}。` +
        `资产不完整（可能被误删或升级未同步），请按 SOURCE.txt 恢复。`,
    )
  }
}

for (const required of ['Adobe-GB1-UCS2.bcmap']) {
  if (!existsSync(path.join(assetsRoot, 'cmaps', required))) {
    fail(`缺少 cmaps/${required}（中文 PDF 字符映射的兜底文件）`)
  }
}

if (!existsSync(path.join(assetsRoot, 'LICENSE'))) {
  fail('缺少 ui/public/pdfjs/LICENSE（pdfjs-dist Apache-2.0 许可声明）')
}

console.log('[preview-assets] 校验通过（cmaps/standard_fonts 完整，随产物发布，无运行时 CDN 依赖）')
