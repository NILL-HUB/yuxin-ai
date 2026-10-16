/**
 * 工作台作业面注册表：`type → 组件`。
 *
 * 新增作业面（图文卡片 / 发布实时画面 / 多文件对照等）只在本表加一项 +
 * 补一个 panel 组件——**容器（WorkbenchPanel）不改**。
 */
import type { Component } from 'vue'

export type WorkbenchPanelDef = {
  /** 顶栏默认标题的 i18n 键（payload.title 优先） */
  titleKey: string
  component: () => Promise<{ default: Component }>
}

export const WORKBENCH_PANELS: Record<string, WorkbenchPanelDef> = {
  video_draft: {
    titleKey: 'workbench.panels.videoDraft',
    component: () => import('./panels/VideoDraftPanel.vue'),
  },
  // 工作台首页（常驻入口的落点）：最近草稿列表——无作业面可恢复时打开
  video_draft_list: {
    titleKey: 'workbench.panels.videoDraftList',
    component: () => import('./panels/VideoDraftListPanel.vue'),
  },
  file: {
    titleKey: 'workbench.panels.file',
    component: () => import('./panels/FileWorkbenchPanel.vue'),
  },
  image: {
    titleKey: 'workbench.panels.image',
    component: () => import('./panels/ImageViewPanel.vue'),
  },
  image_edit: {
    titleKey: 'workbench.panels.imageEdit',
    component: () => import('./panels/ImageEditPanel.vue'),
  },
}
