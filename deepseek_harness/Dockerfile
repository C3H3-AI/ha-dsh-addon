ARG BUILD_VERSION="0.2.46"
ARG BUILD_ARCH="aarch64"
ARG BUILD_FROM="node:22-bookworm-slim"

# ============================================================
# 单阶段构建：使用 node:22-bookworm-slim（Debian 基础镜像）
# 不使用 Alpine（避免 node-pty 等原生模块的 musl/glibc 兼容性问题）
# 不使用 HA 基础镜像（避免 s6-overlay PID 1 限制）
# 配置通过 /data/options.json 读取（HA Supervisor 挂载）
# npm install 使用国内镜像源，避免低性能设备上超时
# build_from 由 build.yaml 传入，需在 FROM 之后才能在 LABEL/后续使用
# ============================================================
FROM ${BUILD_FROM}

# 重新声明 ARG 使其在构建阶段可用（预声明在 FROM 之前的 ARG 不在同一作用域）
ARG BUILD_VERSION
ARG BUILD_ARCH

# Labels
LABEL \
    io.hass.version="${BUILD_VERSION}" \
    io.hass.arch="${BUILD_ARCH}" \
    io.hass.type="addon" \
    io.hass.name="DeepSeek Harness" \
    io.hass.description="DeepSeek Harness Home Assistant 加载项 - 在 HA 中运行开源 AI Agent 框架，一切皆插件" \
    io.hass.url="https://github.com/C3H3-AI/ha-dsh-addon"

# 使用国内镜像源加速
RUN sed -i 's|deb.debian.org|mirrors.tuna.tsinghua.edu.cn|g' /etc/apt/sources.list.d/debian.sources 2>/dev/null || \
    sed -i 's|deb.debian.org|mirrors.tuna.tsinghua.edu.cn|g' /etc/apt/sources.list

# 安装运行时依赖
# ⚠️ ca-certificates 必须显式安装（2026-09-27 实测踩坑）：
# 缺了它 /etc/ssl/certs/ 是空的，容器内【所有 HTTPS 请求都失败】：
#   curl: error setting certificate file: /etc/ssl/certs/ca-certificates.crt
# 症状极具迷惑性 —— DNS 正常、TCP 能连（Trying/Connected 都打印了），
# 但 TLS 握手就断，npm/curl 全部 000，看起来像"容器没网"。
# ⚠️ 这里绝不能把 `|| true` 跟在 apt-get 链后面：bash 里 `A && B || true && C`
# 是左结合的——apt-get 失败会被 `|| true` 吞掉、整条 RUN 仍成功，镜像被
# 建成"没有 jq / curl / wget"的残废版，run.sh 第 17 行的 jq 直接 command
# not found，容器启动即崩溃循环（issue #9）。update-ca-certificates 必须
# 单独成一条 RUN，它的容错不能波及 apt-get。
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        bash \
        curl \
        wget \
        jq \
        python3 \
        build-essential \
        ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && mkdir -p /data/dsh

# 刷新 CA 证书（失败不致命，但独立于 apt 安装，避免掩盖 apt 失败）
RUN update-ca-certificates || true

ENV PATH="/usr/local/share/pnpm:/usr/local/bin:/root/.local/share/pnpm/bin:${PATH}"
RUN npm install -g pnpm \
    && pnpm config set global-bin-dir /usr/local/bin --global \
    && pnpm config set registry https://registry.npmmirror.com --global

# 镜像内置 DSH（离线兜底版）。
# ⚠️ 通道统一（2026-09-27 修订）：此处原为 @latest，而 run.sh 首装与
# api_server.js 一键更新默认走 next，三处不一致导致"装完即最新"的承诺落空
# （latest 曾停在 0.1.5-rc.3，而 next 已是 0.1.7-rc.2）。现统一为 @next。
# 可用构建参数 DSH_CHANNEL 覆盖（build.yaml 可传），保持与 run.sh 一致。
ARG DSH_CHANNEL=next
RUN npm install -g "@deepseek-ai/dsh@${DSH_CHANNEL}" \
    && ln -sf /usr/local/lib/node_modules/@deepseek-ai/dsh/lib/bin.js /usr/local/bin/dsh \
    && rm -f /usr/local/lib/node_modules/.package-lock.json 2>/dev/null

RUN rm -rf /data/dsh/vendor /data/dsh/vendor.tmp /data/dsh/vendor.old \
    && npm cache clean --force 2>/dev/null || true

COPY run.sh /run.sh
COPY proxy.js /proxy.js
COPY api_server.js /api_server.js
COPY vendor_check.js /vendor_check.js
COPY healthcheck.sh /healthcheck.sh
RUN chmod a+x /run.sh /healthcheck.sh

# 拷贝 HA 自定义集成（custom_components）
# 容器启动时 run.sh 会复制到 /config/custom_components/，实现 addon 自带集成
COPY custom_components/ /custom_components/

# ── healthcheck 只验证"服务在监听"，不验证 HTTP 状态码 ──
# 原因（2026-09-27 实测）：DSH 的 Web UI（3081）与桥接 API（3082）都要求认证，
# 裸请求一律 401；wget 遇 401 退出码非 0，于是 healthcheck 永远失败
# （FailingStreak 累积到 132），容器被标成 unhealthy —— 但服务其实完全正常。
#
# ⚠️ 必须用 bash，不能用 sh：本镜像的 /bin/sh 是 dash，它【不支持 /dev/tcp】
#    （报 "cannot create /dev/tcp/...: Directory nonexistent"），
#    那样探针会永远失败 —— 这正是第一版修复踩到的坑。
# 用 curl 探 TCP 端口最稳（镜像里已有 curl）：
# 探 3080（HTTP proxy → Web UI）：curl 的连接成功即视为健康。
# 用 \`|| exit 1\` 而非判断状态码：401/200/302 都说明服务在监听，
# 只有【连不上】（000）才是真的挂了。
#
# ⚠️ 容差为何调大（2026-09-27 二次踩坑）：一键更新会在容器内跑 npm install
#    （522 个包 / 低功耗 ARM 上约 10 分钟），期间 CPU 被吃满，3080 可能连续
#    几个探测周期无响应。旧参数（interval 30s × retries 3 ≈ 90s）会在此期间
#    把容器判为 unhealthy → Supervisor watchdog 重启容器 → **npm install 被杀**
#    → 留下半截 vendor.tmp，更新永远失败。
#    现放宽到 interval 30s / timeout 15s / retries 6（≈3 分钟连续失败才重启），
#    并配合 install 侧 `nice -n 19`（见 api_server.js）保住 UI 响应。
HEALTHCHECK --interval=30s --timeout=15s --start-period=120s --retries=6 \
    CMD ["/healthcheck.sh"]

WORKDIR /config
CMD [ "/run.sh" ]
