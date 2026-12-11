# 用户常驻工作区基础镜像（P1，2026-12-10）
#
# 由 `agent-host` daemon 以「只读根 + 持久卷 /work」方式启动，纯 headless、
# 无图形界面（Manus 泄露的工具集同样零 GUI 工具）。
#
# 构建：
#   docker build -f api/docker/agent-workspace.Dockerfile -t yujianwo/agent-workspace:latest api/docker
#
# 里面装什么，决定 Agent 能干什么：
#   - python3.12 + pip（数据分析、脚本）
#   - node 20 + npm（网页工具、构建）
#   - git / ripgrep / jq / curl / unzip / tar / ffmpeg（下载-处理-上传这条链）
#   - playwright chromium（P2：浏览器与 shell 同容器，文件可互通）
#
# 不装：sudo、docker CLI、ssh、图形栈。容器 --cap-drop=ALL + 只读根，
# 装 sudo 也没意义，反而会误导模型去尝试提权。

FROM ubuntu:24.04

ENV DEBIAN_FRONTEND=noninteractive \
    LANG=C.UTF-8 \
    LC_ALL=C.UTF-8 \
    PYTHONUNBUFFERED=1 \
    # 让 pip / npm 的安装前缀默认落到持久卷（daemon 还会用 -e 显式覆盖一次）
    HOME=/work \
    PYTHONUSERBASE=/work/.local \
    PIP_USER=1 \
    PIP_CACHE_DIR=/work/.cache/pip \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    NPM_CONFIG_PREFIX=/work/.npm-global \
    NPM_CONFIG_UPDATE_NOTIFIER=false \
    PLAYWRIGHT_BROWSERS_PATH=/opt/ms-playwright \
    PATH=/work/.npm-global/bin:/work/.local/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        ca-certificates \
        curl \
        wget \
        git \
        jq \
        ripgrep \
        unzip \
        zip \
        tar \
        xz-utils \
        file \
        less \
        vim-tiny \
        procps \
        python3 \
        python3-pip \
        python3-venv \
        ffmpeg \
        fonts-noto-cjk \
        libnss3 \
        libnspr4 \
        libatk1.0-0 \
        libatk-bridge2.0-0 \
        libcups2 \
        libdrm2 \
        libxkbcommon0 \
        libxcomposite1 \
        libxdamage1 \
        libxfixes3 \
        libxrandr2 \
        libgbm1 \
        libasound2t64 \
    && rm -rf /var/lib/apt/lists/*

# Node 20（Ubuntu 24.04 自带 nodejs 18；这里用 NodeSource 装 20）
RUN curl -fsSL https://deb.nodesource.com/setup_20.x | bash - \
    && apt-get install -y --no-install-recommends nodejs \
    && rm -rf /var/lib/apt/lists/* \
    && node --version && npm --version

# Playwright + Chromium（headless）。P2 起浏览器与 shell 同容器：
# shell 下载的文件可直接被浏览器上传，登录 profile 落在 /work/.browser-profile。
# 版本必须与 api/requirements-workers.txt 保持一致（2026-12-11：此前 1.49.1
# 与云端 1.55.0 漂移，locator/下载行为不一致，排障时容易误判）。
RUN pip3 install --no-cache-dir --break-system-packages playwright==1.55.0 \
    && PLAYWRIGHT_BROWSERS_PATH=/opt/ms-playwright \
       playwright install --with-deps chromium \
    && rm -rf /var/lib/apt/lists/* /root/.cache

# P2（2026-12-10）：容器内常驻浏览器桥。shell 与浏览器共享 /work，
# 于是「shell 下载 → 浏览器上传」天然成立（Manus 的工具集形态）。
# 桥只监听 127.0.0.1，主项目经 daemon 的 exec 通道调用，不开端口映射。
COPY agent_workspace_browser.py /opt/agent-tools/agent_workspace_browser.py
# 会话策略（只读/域名白名单）与 P0 worker 共用同一实现，禁止在桥里复制一份。
COPY browser_policy.py /opt/agent-tools/browser_policy.py

# 工作卷挂载点。daemon 以 -v <host>/ws/<id>:/work 覆盖它。
RUN mkdir -p /work /opt/ms-playwright /opt/agent-tools \
    && chmod 1777 /work

WORKDIR /work

# 先拉起浏览器桥（后台），再常驻；具体命令仍由 daemon 的 `docker exec` 注入。
# 桥启动失败不影响容器可用（browser_action 会自动降级到 P0 云端浏览器）。
CMD ["sh", "-c", "python3 /opt/agent-tools/agent_workspace_browser.py >> /tmp/browser-bridge.log 2>&1 & exec sleep infinity"]
