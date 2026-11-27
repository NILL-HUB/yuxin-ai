#!/usr/bin/env bash
# 生成生产用 api/.env（强随机密钥 + 生产默认值）。
#
# 用法（在仓库根目录执行）：
#   bash docker/production/gen-production-env.sh --domain example.com --server-ip 1.2.3.4
#
# 行为：
#   - 从 api/.env.example 复制一份，替换所有弱默认/占位值；
#   - JWT / DB / Redis 密码 / worker token 用 openssl 强随机生成；
#   - 不覆盖已存在的 api/.env（需显式 --force）；
#   - 只打印「写入了哪些键」，不打印密钥值（避免泄漏到终端历史/日志）。
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
ENV_FILE="$ROOT/api/.env"
EXAMPLE="$ROOT/api/.env.example"

DOMAIN=""
SERVER_IP=""
FORCE=0
while [ $# -gt 0 ]; do
  case "$1" in
    --domain) DOMAIN="${2:-}"; shift 2 ;;
    --server-ip) SERVER_IP="${2:-}"; shift 2 ;;
    --force) FORCE=1; shift ;;
    *) echo "未知参数: $1" >&2; exit 2 ;;
  esac
done

if [ -z "$DOMAIN" ] || [ -z "$SERVER_IP" ]; then
  echo "用法: $0 --domain <域名> --server-ip <公网IP> [--force]" >&2
  exit 2
fi

if [ -f "$ENV_FILE" ] && [ "$FORCE" -ne 1 ]; then
  echo "ERROR: $ENV_FILE 已存在；如确认覆盖请加 --force（现有密钥会被替换）" >&2
  exit 1
fi

gen() { openssl rand -hex "${1:-24}"; }

JWT_SECRET="$(gen 32)"
PG_PASSWORD="$(gen 20)"
REDIS_PASSWORD="$(gen 20)"
BROWSER_TOKEN="$(gen 20)"
COMPUTER_TOKEN="$(gen 20)"
# Fernet 密钥（迁移 encrypt_historical_tool_credentials 与运行时模型 KEY 加解密都需要）
MODEL_KEY_ENCRYPTION="$(openssl rand -base64 32 | tr '+/' '-_')"

cp "$EXAMPLE" "$ENV_FILE"

# 用 python 做精确替换（避免 sed 在含 / 和 & 的密码上出错）
PY_BIN="$(command -v python3 || command -v python)"
"$PY_BIN" - "$ENV_FILE" "$DOMAIN" "$SERVER_IP" "$JWT_SECRET" "$PG_PASSWORD" "$REDIS_PASSWORD" "$BROWSER_TOKEN" "$COMPUTER_TOKEN" "$MODEL_KEY_ENCRYPTION" <<'PY'
import pathlib
import sys

path, domain, server_ip, jwt, pg, redis_pw, browser_tok, computer_tok, model_key = sys.argv[1:10]
import os as _os
pg_user = _os.environ.get("PG_USER_FOR_URI", "postgres")
p = pathlib.Path(path)
lines = p.read_text(encoding="utf-8").splitlines()
out, touched = [], []
replacements = {
    "JWT_SECRET_KEY": jwt,
    "POSTGRES_PASSWORD": pg,
    "REDIS_PASSWORD": redis_pw,
    "BROWSER_AUTOMATION_TOKEN": browser_tok,
    "COMPUTER_CONTROL_TOKEN": computer_tok,
    "MODEL_KEY_ENCRYPTION_KEY": model_key,
    "SERVICE_IP": server_ip,
    # 生产由外层 nginx 同源代理 /api，前端不再直连 5001
    "VITE_API_PREFIX": "/api",
    # URI 里的密码必须与 POSTGRES_PASSWORD 一致、host 用 compose 服务名：
    # 曾有部署只改了 POSTGRES_PASSWORD，任何读 URI 的脚本都认证失败（2026-11-27 实测）
    "SQLALCHEMY_DATABASE_URI": (
        f"postgresql://{pg_user}:{pg}@llmops-db:5432/llmops?client_encoding=utf8"
    ),
}
for line in lines:
    key = line.split("=", 1)[0] if "=" in line and not line.lstrip().startswith("#") else ""
    if key in replacements:
        out.append(f"{key}={replacements[key]}")
        touched.append(key)
    else:
        out.append(line)
p.write_text("\n".join(out) + "\n", encoding="utf-8")
print("wrote: " + ", ".join(touched))
print(f"domain(用于 NGINX_DOMAIN_NAME): {domain}")
PY

# compose 的 ${VAR} 插值只读 docker/.env（不是 api/.env）：
# worker token 必须写这里，否则 browser/computer worker 会以「未配置」fail-fast 退出。
# NEO4J_AUTH 也走 compose 插值（只读 docker/.env），漏了会用默认弱密码
NEO4J_PASSWORD_VALUE="$(grep -E '^NEO4J_PASSWORD=' "$ENV_FILE" | cut -d= -f2-)"
cat > "$ROOT/docker/.env" <<DOCKERENV
NGINX_DOMAIN_NAME=$DOMAIN
IMAGE_VERSION=1.0.0
BROWSER_AUTOMATION_TOKEN=$BROWSER_TOKEN
COMPUTER_CONTROL_TOKEN=$COMPUTER_TOKEN
NEO4J_USER=neo4j
NEO4J_PASSWORD=$NEO4J_PASSWORD_VALUE
DOCKERENV

# 桌面端更新源目录（nginx 挂载为 /desktop-updates）
mkdir -p "$ROOT/desktop-updates"

cat <<EOF

已生成 $ENV_FILE
下一步（服务器上）：
  1. 把仓库放到 /opt/openagent（git clone 或 scp）
  2. 将 SSL 证书放到 docker/nginx/ssl/（cert.pem / key.pem，或改 compose 里的 NGINX_SSL_* ）
  3. 在 docker/.env 里设置 NGINX_DOMAIN_NAME=$DOMAIN
  4. bash docker/production/deploy.sh

注意：api/.env 含密钥，禁止提交/上传到任何仓库或工单。
EOF
