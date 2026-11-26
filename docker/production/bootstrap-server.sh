#!/usr/bin/env bash
# 生产服务器初始化（腾讯云 CVM / 任意 Ubuntu 22.04+ 或 Debian 12+）。
#
# 幂等：可重复执行。做四件事：Docker + compose 插件、swap（小内存机型）、
# 防火墙（仅 22/80/443）、时区与必要工具。**不修改 SSH 端口与 root 登录策略**
# （避免把自己锁在门外；如需加固请人工确认后再做）。
#
# 用法：sudo bash docker/production/bootstrap-server.sh
set -euo pipefail

if [ "$(id -u)" -ne 0 ]; then
  echo "请用 sudo 执行" >&2
  exit 1
fi

echo "== 1/5 基础包 =="
export DEBIAN_FRONTEND=noninteractive
apt-get update -y
apt-get install -y ca-certificates curl gnupg openssl rsync ufw htop jq

echo "== 2/5 Docker =="
if ! command -v docker >/dev/null 2>&1; then
  install -m 0755 -d /etc/apt/keyrings
  curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc || \
    curl -fsSL https://download.docker.com/linux/debian/gpg -o /etc/apt/keyrings/docker.asc
  chmod a+r /etc/apt/keyrings/docker.asc
  . /etc/os-release
  echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/${ID} ${VERSION_CODENAME} stable" \
    > /etc/apt/sources.list.d/docker.list
  apt-get update -y
  apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
fi
systemctl enable --now docker
docker compose version

echo "== 3/5 swap（<8G 内存时补 4G，避免 build 阶段 OOM）=="
MEM_MB=$(awk '/MemTotal/ {print int($2/1024)}' /proc/meminfo)
# 4C4G 机型：镜像构建（pip/npm）与 neo4j 需要额外余量，统一给 8G swap
if [ "$MEM_MB" -lt 8000 ]; then
  SWAP_GB=8
  if [ ! -f /swapfile ]; then
    fallocate -l "${SWAP_GB}G" /swapfile || dd if=/dev/zero of=/swapfile bs=1M count=$((SWAP_GB * 1024))
    chmod 600 /swapfile
    mkswap /swapfile
    swapon /swapfile
    grep -q '^/swapfile' /etc/fstab || echo '/swapfile none swap sw 0 0' >> /etc/fstab
    sysctl -w vm.swappiness=10
    echo "已添加 ${SWAP_GB}G swap（当前内存 ${MEM_MB}MB）"
  else
    echo "swapfile 已存在，跳过"
  fi
else
  echo "内存 ${MEM_MB}MB，跳过 swap"
fi

echo "== 4/5 防火墙（22/80/443）=="
ufw allow 22/tcp
ufw allow 80/tcp
ufw allow 443/tcp
# 内部服务端口全部绑定 127.0.0.1，无需额外放行
yes | ufw enable || true
ufw status

echo "== 5/5 时区 =="
timedatectl set-timezone Asia/Shanghai || true
date

cat <<'EOF'

完成。接下来：
  1) 把仓库放到 /opt/openagent（git clone 或 rsync）
  2) sudo bash docker/production/gen-production-env.sh --domain <域名> --server-ip <公网IP>
  3) 证书放 docker/nginx/ssl/
  4) sudo bash docker/production/deploy.sh

注意：腾讯云安全组也要放行 22/80/443（ufw 只是系统内防火墙）。
EOF
