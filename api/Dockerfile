# 使用 Python3.12 版本作为基础镜像（3.13 部分依赖如 pipreqs/unstructured 尚未完全兼容）
ARG PYTHON_IMAGE=python:3.12-slim-bookworm

# 官方 Node 24（glibc 变体）。本架构统一 Node 24；详见下方说明。
ARG NODE_IMAGE=node:24-bookworm-slim

# ---- 阶段一：官方 Node 运行时（只用于拷贝二进制，不增加最终镜像体积）----
# 为什么不 `apt-get install nodejs`：Debian bookworm 仓库里是 Node 18（已于 2025-04 EOL），
# 而 npx 类 MCP stdio server 需要更新版本；且本架构统一 Node 24。
# 为什么用 bookworm-slim 而不是 alpine：alpine 的 node 链接 musl（libc.musl-x86_64.so.1），
# 拷进本 Debian(glibc) 镜像会因缺 ld-musl 起不来。libc 必须与并入的镜像一致。
FROM ${NODE_IMAGE} AS node

FROM ${PYTHON_IMAGE} AS base

# 设置 shell 为 bash（可选）
SHELL ["/bin/bash", "-c"]

# 设置工作目录
WORKDIR /app/api

# 安装系统依赖（包括 curl 用于下载 tiktoken 文件）
# 注意：Node 不在这里装——见文件头的阶段一说明（统一 Node 24，glibc）。
#
# fontconfig + 字体：视频字幕烧录（KB-P4 video_subtitle）依赖 ffmpeg 的 `subtitles`
# 滤镜（libass），而 libass 需要 fontconfig 配置与至少一套可用字体。
# **slim 镜像两者都没有**，缺了不会报错退出，而是**静默不渲染字幕**
# （实测：退出码 0、无异常，但画面与源帧逐像素相同）。
# 故这里显式安装 fontconfig + DejaVu 字体，避免该静默失效。
# **必须同时装中文字体（fonts-noto-cjk）**：只有 DejaVu 时 libass 找不到汉字字形，
# 会把每个汉字渲染成"豆腐块"（□）——退出码仍为 0、字幕条位置正确但内容不可读。
# 2026-10-13 实测：小钰产出的抄经短视频字幕整条方块化，根因即本镜像缺中文字体
# （渲染镜像 Dockerfile.render 早已装 fonts-noto-cjk，业务 worker 未装）。
RUN apt-get update && apt-get install -y --no-install-recommends \
        libmagic1 curl tzdata ffmpeg \
        fontconfig fonts-dejavu-core fonts-noto-cjk \
        libglib2.0-0 libnss3 libnspr4 libdbus-1-3 libatk1.0-0         libatomic1 \
        libatk-bridge2.0-0 libcups2 libdrm2 libxkbcommon0 libxcomposite1 \
        libxdamage1 libxfixes3 libxrandr2 libgbm1 libpango-1.0-0 \
        libcairo2 libasound2 libatspi2.0-0 \
    && fc-cache -f \
    && rm -rf /var/lib/apt/lists/*

# 运行时必需资产统一放 /opt，与 /root/.cache（pip 缓存，构建末清理）解耦：
# - PLAYWRIGHT_BROWSERS_PATH：Scrapling 的 Chromium（默认装到 /root/.cache/ms-playwright，会被下面的 rm 误删）
# - TIKTOKEN_CACHE_DIR：tiktoken 编码缓存（默认在 /tmp/data-gym-cache；旧版误预下载到
#   /root/.cache/tiktoken，位置与文件名（应为 url 的 sha1）均不符，从未生效）
ENV PLAYWRIGHT_BROWSERS_PATH=/opt/ms-playwright \
    TIKTOKEN_CACHE_DIR=/opt/tiktoken

# 复制 requirements 并安装依赖（仅清理 pip 缓存，不再误伤 /opt 下的必需资产）
COPY requirements.txt .
RUN pip install --upgrade pip -i https://pypi.tuna.tsinghua.edu.cn/simple && \
    pip install -r requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple && \
    rm -rf /root/.cache

# 预热 tiktoken 编码缓存（tiktoken 自身按 TIKTOKEN_CACHE_DIR + url 的 sha1 键名写入）
RUN python -c "import tiktoken; tiktoken.get_encoding('cl100k_base')"

# Scrapling 的 DynamicFetcher 需要 Chromium（按 PLAYWRIGHT_BROWSERS_PATH 装到 /opt/ms-playwright）；
# stealthy_fetch 的 Camoufox 刻意不装（见 spec §7）
RUN python -m playwright install chromium


# 复制代码文件
COPY . .

# ---- Node 24 运行时：从阶段一拷入 /usr/local（优先于 /usr/bin），供 npx 类 MCP stdio server 使用 ----
# 放在 COPY 之后是刻意的：Node 版本变更只需重建最后这几层，不必重跑 pip install。
COPY --from=node /usr/local/bin/node /usr/local/bin/node
COPY --from=node /usr/local/lib/node_modules/npm /usr/local/lib/node_modules/npm
RUN set -eux; \
    ln -sf /usr/local/lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm; \
    ln -sf /usr/local/lib/node_modules/npm/bin/npx-cli.js /usr/local/bin/npx; \
    node --version; npm --version; npx --version; \
    node -e 'const v=process.versions.node.split(".").map(Number); if(v[0]<22){console.error("需要 Node >= 22（npx 类 MCP stdio server 依赖）"); process.exit(1)}'

# ---- 百炼 CLI（`bl`）：CLI 工具域（source_type=cli）依赖的 stdio 子进程 ----
# cli_provider.command=`bl`，由 McpStdioClient 以子进程方式执行；凭证经 provider.env
# 加密注入（见 cli_service.build_mcp_shaped_bindings）。版本与宿主机保持同源。
RUN npm install -g bailian-cli@2.0.1 --registry=https://registry.npmmirror.com \
    && bl --version

# ---- 开源 MCP 本地收录（mcp_provider.transport=stdio，平台内执行）----
# 策略见 docs/prd/extensibility-design.md §3.2.2：有开源包就本地收录，不依赖远端托管。
# 必须在构建期预装：运行时 `npx -y` 首次下载会撞 MCP 握手超时（2026-11-23 实测）。
RUN npm install -g @upstash/context7-mcp@4.7.3 deepwiki-mcp@0.0.6 \
        @antv/mcp-server-chart@0.9.10 \
        @modelcontextprotocol/server-sequential-thinking@2.2.0 \
        --registry=https://registry.npmmirror.com \
    && node --version

# 设置镜像级固定环境变量（业务配置通过 env_file/.env 注入）
ENV NLTK_DATA=/app/api/internal/core/unstructured/nltk_data \
    TZ=Asia/Shanghai

RUN ln -snf /usr/share/zoneinfo/${TZ} /etc/localtime && echo ${TZ} > /etc/timezone

# 启动脚本
COPY docker/entrypoint.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh

EXPOSE 5001

ENTRYPOINT ["/bin/bash", "/entrypoint.sh"]
