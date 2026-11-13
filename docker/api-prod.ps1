# 后端生产模式：显式关闭 DEV_RELOAD（多 worker、进程稳定，改代码不再自动重启）
# 与前端 docker/ui-prod.ps1 对称；切回生产只走本脚本。
$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot

$services = @("llmops-api", "llmops-celery", "llmops-celery-memory", "llmops-celery-beat")
$profileArgs = @()
if (docker ps --format "{{.Names}}" | Select-String -Quiet "^llmops-render-worker$") {
    $services += "llmops-render-worker"
    $profileArgs = @("--profile", "cloud-render")
}

docker compose @profileArgs -f "$Root/docker/docker-compose.yaml" -f "$Root/docker/docker-compose.api-prod.yaml" up -d @services

# API 容器重建后 IP 会变化：UI 生产镜像内部 nginx 缓存旧上游，不重启 UI 会
# 让 3000 端口的 /api 返回 502（2026-11-14 实测）。重启 UI 只刷新代理，不重建镜像。
docker restart llmops-ui 2>$null | Out-Null

Write-Host ""
Write-Host "后端生产模式已启用（DEV_RELOAD=0）："
Write-Host "  API:  uvicorn 多 worker（ASGI_WORKER_AMOUNT，默认 2）"
Write-Host "  Celery / Beat / 记忆 worker: 无 watchfiles 托管，进程不随代码变更重启"
Write-Host "  改代码后需重启对应容器才生效；继续开发请运行 docker\api-dev.ps1"
