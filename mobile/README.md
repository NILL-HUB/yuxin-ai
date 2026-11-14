# 钰见我 手机 App

基于 Capacitor 封装现有 Vue3 Web UI。**定位：Android 被控端**（本机 GUI 自动化需要无障碍/截图/前台服务，必须打包）。

遥控端（对话/任务/审批/产物/设备列表）走 **H5/PWA**，iOS 用户同样走 H5——iOS 无跨 App GUI 自动化能力且分发受限，不做原生产品。

## 开发

```bash
cd ui && npm install && npm run build
cd ../mobile && npm install
npm run sync
```

## 运行

```bash
cd mobile
npm run android
```

## 能力说明

- 语音输入/朗读复用 Web 端 `audioToText` / TTS 接口。
- 图片上传、知识库、A2A、工作流等能力直接复用 `ui/`。
- 本机文件回收站/计算机控制/唤醒词属于桌面端能力，移动端按平台沙箱裁剪，
  不开放本地 Worker。
