; 覆盖安装守卫：先结束后台进程再写文件。
;
; 背景（2026-11-20 用户实测）：旧客户端运行中时文件被占用，NSIS 静默安装
; 会「返回成功但没替换」——留下旧 exe + 半更新资源，双击无反应/启动即崩溃
; （退出码 0x80000003）。这里在安装初始化阶段强制结束进程树并等文件释放。
!macro customInit
  nsExec::Exec 'taskkill /F /IM "钰见我.exe" /T'
  Pop $0
  nsExec::Exec 'taskkill /F /IM "yujianwo-worker.exe" /T'
  Pop $0
  nsExec::Exec 'taskkill /F /IM "cua-driver.exe" /T'
  Pop $0
  nsExec::Exec 'taskkill /F /IM "cua-driver-uia.exe" /T'
  Pop $0
  nsExec::Exec 'taskkill /F /IM "cua-cursor-theme.exe" /T'
  Pop $0
  Sleep 1500
!macroend
