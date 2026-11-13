# 后端开发模式：打开 DEV_RELOAD（API / Celery / Beat / 记忆 worker 改 .py 即生效）
# 与前端 docker/ui-dev.ps1 对称；切换只走本脚本，禁止再建第二个 dev 覆盖。
$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot

$services = @("llmops-api", "llmops-celery", "llmops-celery-memory", "llmops-celery-beat")
$profileArgs = @()
# 云端渲染 worker 是 profile 服务（默认关闭）；已启用时一并切换，避免模式不一致。
if (docker ps --format "{{.Names}}" | Select-String -Quiet "^llmops-render-worker$") {
    $services += "llmops-render-worker"
    $profileArgs = @("--profile", "cloud-render")
}

docker compose @profileArgs -f "$Root/docker/docker-compose.yaml" -f "$Root/docker/docker-compose.api-dev.yaml" up -d @services

# API 容器重建后 IP 会变化：UI 生产镜像内部 nginx 缓存旧上游，不重启 UI 会
# 让 3000 端口的 /api 返回 502（2026-11-14 实测）。重启 UI 只刷新代理，不重建镜像。
docker restart llmops-ui 2>$null | Out-Null

Write-Host ""
Write-Host "后端开发模式已启动（DEV_RELOAD=1）："
Write-Host "  API:  uvicorn --reload（强制单 worker）"
Write-Host "  Celery / Beat / 记忆 worker: watchfiles 托管，改 .py 自动重启"
Write-Host "  ⚠️ 长任务（视频渲染 / 数字人口播 / 批处理）验收前请先切生产：docker\api-prod.ps1"
Write-Host "  依赖或 entrypoint 变更仍需重建镜像：docker compose -f docker/docker-compose.yaml build llmops-api"
