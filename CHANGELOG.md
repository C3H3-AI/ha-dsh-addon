# Changelog

本 addon 的版本变更记录。格式遵循 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.0.0/)，版本号遵循 [语义化版本](https://semver.org/lang/zh-CN/)。

## [0.2.49] - 2026-12-18（含集成 0.2.14）

### 改进（集成 0.2.14）
- **版本传感器启动竞态**：`DSHUpdateInfoCoordinator` 首次刷新失败（addon 重启后 web 还没就绪、npm view 超时）不再让整个 config entry setup 报错；失败时退回空快照并按 **1 分钟** 短间隔重试，直到 `/api/update/status` 恢复正常，再回到 10 分钟节奏。之前这种情况进度传感器会 unavailable 直到下一个 10 分钟轮询。
- **DSH 正忙的错误更友好**：桥接在已有请求处理中时返回 429，`chat_session` 现在抛 `DSHBusyError`，Assist 回复改为「DeepSeek Harness 正忙，请稍后再试。」；`deepseek_harness.ask` 服务返回里加 `busy: true` 标记，方便自动化区分忙与其它故障。
- **新增 `diagnostics.py`**：支持 HA 的「下载诊断」，输出脱敏后的 config entry 数据 + 两个 coordinator 快照（token/secret/password/key 类字段一律打成 `**REDACTED**`）。

### 版本
- addon 0.2.48 → 0.2.49（本体无变化，带集成 0.2.14）
- 集成 0.2.13 → 0.2.14

## [0.2.48] - 2026-12-18（含集成 0.2.13）

### 修复
- **镜像构建不再硬编码 tuna apt 源**（issue #9 后续反馈：海外网络访问 mirrors.tuna.tsinghua.edu.cn 超时，0.2.46/0.2.47 构建阶段直接失败）。现在：
  - apt 源默认 deb.debian.org（Fastly 全球 CDN）；构建时用 `--build-arg DEBIAN_MIRROR=mirrors.tuna.tsinghua.edu.cn` 可切国内镜像。
  - 指定的镜像不可达时，apt-get update 失败后自动回退官方源重试一次，不会再卡死构建。
  - npm 源同样改为可配置：默认 registry.npmjs.org；`--build-arg BUILD_NPM_REGISTRY=https://registry.npmmirror.com` 切国内镜像；pnpm / DSH 安装失败时各自回退官方 npmjs 重试一次。
  - 运行时 run.sh 首装与 api_server.js 一键更新的 npm 源也同样支持回退（npmmirror 到 npmjs），避免海外用户运行时更新失败。
- 版本 0.2.47 到 0.2.48。

## [0.2.47] - 2026-12-18（含集成 0.2.13）

### 修复
- **补上仓库根目录 hacs.json**：HACS 要求仓库根有 hacs.json 才能在安装/升级时识别；之前只有 custom_components/deepseek_harness/hacs.json，导致 HACS 升级 v0.2.46 时报 missing the hacs.json file required for installation。内容与集成目录下一致。
- 版本 0.2.46 → 0.2.47（内容与 0.2.46 相同 + 根 hacs.json）。

## [0.2.46] - 2026-12-18（含集成 0.2.13）

### 修复
- **addon 重启把 HACS 装的集成打回旧版**：un.sh 的启动部署每次 m -rf /config/custom_components/deepseek_harness 再拷镜像内嵌副本——镜像内嵌是 0.2.8，会把 HACS 装的 0.2.11/0.2.12 覆盖掉。现在先比较 const.py 的 VERSION：只有镜像版 >= 已装版（或目标不存在）才部署，已装版更新则跳过并打日志。

### 优化
- **轮询合并**：sensor.runtime_status 与 binary_sensor.dsh_reachable 原来各自每 30 秒调一次 /api/status（同一请求发两遍）。现改为共用一个 DataUpdateCoordinator（每 30 秒一次 status + 一次 update_result 给所有实体读），新增 DSHStatusCoordinator / DSHUpdateInfoCoordinator（coordinator.py）。
- **新增 sensor.dsh_version**：显示当前 DSH 版本，属性含 latest / next / using_vendor / registry_reachable；/api/update/status 单独 10 分钟轮询（npm view 不跑 30 秒节奏）。
- **服务翻译**：	ranslations/en.json / zh-Hans.json 补上 services 段（ask / new_session / list_sessions 及字段），中文界面不再显示英文服务名。
## 集成 0.2.12（随 addon 0.2.44 发布，无独立 addon 版本）

### 修复
- **诊断实体 `available` 永远为真**：`DSHClient.status()` / `update_result()` 遇到桥接不可达只返回 `{online: false}` / `{status: unknown}`，两处实体却用 `"online" in status` 判断可用性，导致桥接挂掉时实体仍显示为「可用」。现在响应新增 `reachable` 布尔（HTTP 200 才为真），`sensor.runtime_status`、`binary_sensor.dsh_reachable`、`binary_sensor.update_in_progress` 均以 `reachable` 作为 `available`。
- **config_flow 拿默认 hostname 连不上**：第三方仓库下 addon slug 带前缀（如 `059194bb_deepseek_harness`，真实 hostname `059194bb-deepseek-harness`），config flow 用默认值 `deepseek_harness` 必然 `cannot_connect`。现在 host 留空时用 Supervisor 自动探测；用默认值连不上时也会回退到探测到的真实 hostname 并写回配置。
- **CI 的 py_compile 漏了新增文件**：补上 `binary_sensor.py`、`button.py`、`entity_privacy.py`。

### 变更
- **`GET /api/sessions` 桥接端点**：需 Bearer token，返回精简会话列表（sessionId / title / asOfSeq / updatedAt / running / cwd），让 `deepseek_harness.list_sessions` 服务真正有数据（此前返回空列表）。
- **服务支持返回值**：`ask` / `list_sessions` 注册 `supports_response=OPTIONAL`，自动化里可用 `response_variable` 取回复；不取响应时仍兼容原调用方式。
- **文档修正**：README 徽章与双轨版本行、CODE_WIKI 集成版本更新为 0.2.12；顶部 README 桥接 API 表按实际路由重写（`/api/update/status`、`/api/update/result` 为只读放行，删除已不存在的 `/api/chat`）；集成 README 更新为 `update_in_progress` 已接、列出 `/api/sessions`，并去掉本地部署专属的 MCP「已停用」过时提示。
- 集成版本 0.2.11 → **0.2.12**（`const.py` / `manifest.json` 及内嵌副本同步）。

## [0.2.45] - 2026-12-18

### 修复

- **`|| true` 吞掉 apt-get 失败，导致镜像缺 jq/curl（issue #9）**：`RUN apt-get update && apt-get install ... && update-ca-certificates 2>/dev/null || true && rm -rf ...` 在 bash 中左结合，`|| true` 本是想容忍 `update-ca-certificates` 的失败，但 apt-get 失败时同样被它吞掉，整条 RUN 仍返回 0，于是镜像被建成**没有 jq / curl / wget 的残废版**——`run.sh` 第 17 行 `jq: command not found`，容器启动即崩溃循环（issue 里 `/run.sh: line 739: curl: command not found` 是同一原因的下一个症状）。现把 `update-ca-certificates` 拆成独立 RUN，apt-get 失败会让构建直接失败，不再静默产出坏镜像。

### 集成

- 集成版本 `0.2.12`（诊断实体 `reachable`、`/api/sessions` 端点、config_flow host 自动探测），随本 tag 发布。
## [0.2.44] - 2026-09-27

### 修复

- **vendor 完整性检查漏查传递依赖（崩溃循环的真正根因）**：旧实现只遍历 `@deepseek-ai/dsh` 自己的顶层 `dependencies`（当时 81 个），传递依赖一个都不查。真实故障是 execa 的传递依赖 `is-plain-obj` 缺失，DSH 启动即 `ERR_MODULE_NOT_FOUND` → 进程退出 → Supervisor watchdog 反复拉起 → **崩溃循环**；而每次启动自检都打印 `vendor DSH integrity OK (deps: 81)`——体检报告一路绿灯、故障却真实存在，排查因此被误导很久。现改为递归扫描 `node_modules` 树下（含嵌套）**每一个**已安装包，逐个校验其声明的运行时依赖能否从该包自身位置解析；任何一层缺失即判损坏。`peerDependencies` / `optionalDependencies` 不计入（npm 不保证安装，计入会误报）。逻辑抽到 `vendor_check.js`，由 `run.sh` 与 `api_server.js` **共用同一实现**，避免两处漂移。实测对 HA 上真实的 523 个包树判定完整；移走一个被 127 个包依赖的包后，级联检出 126 条缺失。
- **一键更新会被 watchdog 中途杀死（更新永远失败）**：`npm install` 在低功耗 ARM 上约 10 分钟，期间 CPU 吃满、3080 可能连续数分钟无响应，旧的 healthcheck 参数（`interval 30s × retries 3` ≈ 90s）会把容器判为 unhealthy → Supervisor 重启容器 → **npm install 被杀**，只留下半截 `vendor.tmp`，版本永远升不上去（用户侧表现为"点了更新，结果没变化甚至服务挂了"）。现采取三重措施：① 安装期间写 `/data/dsh/.installing` 标记，`healthcheck.sh` 据此**直接豁免**（标记同时设 30 分钟上限，避免失败残留永久关掉自愈）；② 健康探测容差放宽到 `interval 30s / timeout 15s / retries 6`（≈3 分钟连续失败才重启）；③ 安装进程以 `nice -n 19` 最低优先级运行，保住 UI 响应。
- **半截安装会被当作"安装成功"换上（容器随即崩溃循环）**：旧实现只检查 `vendor.tmp` 里 `bin.js` 存在就做原子切换，而被中断的 npm install 恰恰会留下「`bin.js` 已落盘、传递依赖缺失」的半截目录，换上后下次启动即崩。现在**切换前必须通过完整依赖图校验**，不通过则放弃切换、抛错并保留旧版本，同时清掉几百 MB 的失败残留。

### 变更

- **更新通道统一为单一事实源**：此前三处不一致——`run.sh` 首装用 `latest`（第 85 行注释却写 `@next`）、`Dockerfile` 内置装 `@latest`、`api_server.js` 一键更新默认 `next`。后果是首次安装拿到 `latest`（当时停在 0.1.5-rc.3），而"检查更新"提示 `next` 已有 0.1.7-rc.2，两边对不上，"装完即最新"的承诺落空。现统一由 `DSH_CHANNEL`（默认 `next`，符合 DESIGN.md §9.5）决定，`run.sh` 与 `Dockerfile` 一致，可用环境变量/构建参数覆盖。
- **vendor 损坏时先尝试回滚再回退内置版**：旧实现发现损坏直接 `rm -rf vendor`（丢掉唯一可用的回滚版本）。现在若 `vendor.old` 完整则先回滚，两者都不可用才回退镜像内置版。

### 测试

- 新增 `tests/test_vendor_check.js`（11 项断言）：覆盖真实故障形态（顶层依赖齐全、传递依赖缺失必须判损坏）、嵌套 `node_modules` 解析语义、`optional`/`peer` 不误报、无入口文件的包不算缺失、空/不存在目录不抛异常。
- 新增 `tests/test_update_path.js`（15 项断言）：用可注入的假 npm（`DSH_TEST_INSTALL_SCRIPT`）驱动真实 `POST /api/update`，证明半截安装被拒绝且**旧 vendor 保持可用**、完整安装正常切换并留 `vendor.old` 备份、安装标记按时清除、`healthcheck.sh` 在安装期间豁免且陈旧标记后恢复自愈。
- CI 增加 `vendor_check.js` / `run.sh` / `healthcheck.sh` 语法检查与上述两组测试。

## [0.2.43] - 2026-09-06

### 修复

- **isLoopback 改写仍未到达浏览器（真实取包路径）**：用户控制台日志显示带指纹的聚合包 "preloaded but not used"——模块系统实际按内联 `__DSH_BOOT__` 图 JSON 里的 per-module URL（`"url":"...&rev=55f...-N"`，共 49 条）取包，而非 href/src 属性指向的聚合 URL。0.2.42 的指纹只加在 href/src 上，图 URL 不变 → 浏览器继续命中缓存旧包 → memory 后端 → "settings are unavailable in this browser" / 弹窗语言重置。现对图 JSON 的 "url" 形式同样追加 `&px=N`（普通 &、rev 含 -N 后缀），指纹剥离兼容任意历史版本（`&px=<digits>`）。实测 dsh-client-connection 的 per-module URL 返回内容含 `isLoopback: true`。

## [0.2.42] - 2026-09-06

### 修复

- **聚合包改写对老访客不生效（浏览器缓存）**：0.2.41 的 isLoopback 改写按内容生效，但聚合包 URL（含 rev）不变且响应无可缓存校验头，浏览器继续沿用缓存里的旧（未改写）包，用户侧症状不变。现给 HTML 里的 bundler URL 追加缓存指纹参数 `&px=<PROXY_BUNDLE_FIX_REV>`（代理转发前剥离，DSH 仍只认原始 rev）：代理改写行为变化时递增该常量，URL 随之变化，浏览器自动拉取新包，无需用户强刷。

## [0.2.41] - 2026-09-06

### 修复

- **Ingress 下设置不持久 / "settings are unavailable in this browser"（根因）**：DSH 0.1.2-rc.1 起全部插件 client.js 经 `/plugins/??` 聚合包下发，此前针对独立路径 `dsh-client-connection/client.js` 的 isLoopback 改写从未命中；且 rc.1 的计算形态已变为 `isLoopback: transport?.ownsHost === true || pageLocation === void 0 || isLoopbackHostname(pageLocation.hostname)`（HTML 注入的 hostname 补丁在该判定路径上不生效）。isLoopback=false 时设置持久化后端退化为 "memory"：弹窗状态/语言每次刷新重置，设置型功能（如加载提供方目录）报 "settings are unavailable in this browser"。
  - 修复：`proxy.js` 对 `/plugins/??` 聚合包与独立路径都做 isLoopback 改写，覆盖 rc.1 新形态与旧形态；聚合包只做精确替换（4MB+ 代码不做宽泛兜底，避免误伤其他插件），未命中时输出上游模式变化告警。实测聚合包内 `isLoopback: true` 替换成功，设置持久化恢复 "host" 后端。

## [0.2.40] - 2026-09-05

### 修复

- **桥接 Cookie 惰性获取（新装首启动）**：新装机器首次启动时 DSH 的 `.credentials.yaml`（browser-session 签名 secret）在 bridge 启动之后才生成，`api_server.js` 启动时一次性计算 Cookie 会得到空值且整进程 401（HA 对话中继失效，直到手动重启 addon）。改为按需计算 + 401 自动作废重取，secret 一就绪即自动恢复，无需重启。
- **HA Ingress 下插件加载失败 "HTML did not preload"（第二根因）**：HA Supervisor ingress（aiohttp/yarl）转发请求时会重新编码查询串——DSH 插件打包器 URL 的形态是 `/plugins/??文件列表&rev=x`，其空值键被补 `=` 变成 `/plugins/??...client.js=&rev=...`，破坏 DSH 对该路径的精确匹配 → 404 → 插件 bootstrap 脚本（含 `dsh-client-modules`）加载失败，浏览器报 `client-modules: HTML did not preload ...`。此前该问题在 ingress 模拟（URL 原样转发）下无法复现，只有经真实 Supervisor ingress 才触发。
  - 修复：`proxy.js` 对含 `/plugins/??` 且带 `=&rev=` 的请求路径规范化还原（`=&rev=` → `&rev=`），HTTP 与 WebSocket upgrade 两条路径都处理。实测被改坏形态的 bootstrap 与 4.3MB 完整插件 bundle 均恢复 200。
- **WebUI 401 "dsh web authentication required"（根因）**：DSH 0.1.2-rc.1 对全部 API 强制 browser-session 认证，浏览器经 HA Ingress 打开 WebUI 时天然不带 launch token，`proxy.js` 转发请求也不注入任何认证 Cookie，DSH 一律返回 401（`dsh web authentication required; reopen the URL printed by dsh web`）。
  - 修复：`proxy.js` 新增 browser-session Cookie 自动获取与注入——从持久化签名 secret（`$DSH_HOME/.credentials.yaml` 的 `client-connection/browser-session` 记录）用 HMAC-SHA256 自行构造 authority 绑定 Cookie（与 `api_server.js` 同算法，跨进程重启有效、不依赖 `dsh-web.log` 里 launch token 的打印时机），注入到全部转发的 HTTP 请求与 WebSocket upgrade；上游 401 时自动作废缓存、下次请求用新 secret 重新生成；浏览器自带的 `dsh-auth-*`（属于外部域，对 3081 authority 无效）会被剥离避免干扰。
  - `run.sh` 的 `hasFix()` 增加 `injectDshCookie` 标记，确保 `proxy.fixed.js` 基线机制能把带 Cookie 注入的版本正确恢复到 `/proxy.js`（否则镜像内置旧版因"已有 Ingress 修复标记"而被跳过，修复无法落地）。
  - 实测：ingress 模拟请求 `GET /` 200（HTML 正确注入 base/前缀重写脚本）、`POST /api/settings/mutate` 200（RPC 认证通过）。
- 部署提示：修复随镜像重建生效（`ha addons rebuild`）。热修路径为容器内 `/proxy.js` + `/data/dsh/proxy.fixed.js`（持久化）+ 杀掉 proxy 进程由自愈循环拉起。

## [0.2.39] - 2026-09-05

### 修复

- **ingress 502 / Web UI 打不开（根因）**：DSH web 按 `Accept-Encoding` 协商返回 gzip 响应（响应带 `vary: Accept-Encoding`），而 addon 的 `proxy.js` 需要缓冲并改写 HTML/JS 响应体——它不解压 gzip，导致：
  1. 改写在压缩二进制上必然失败（`<head>` 注入、ingress 前缀重写、isLoopback 改写全部失效）；
  2. 响应带着 `content-encoding: gzip` + 错误的 `content-length` 回传，Supervisor ingress 解码失败（日志 `Can not decode content-encoding: gzip`）→ `Ingress error: 400` → 浏览器 502，HA 界面显示"应用似乎尚未准备就绪"。
  - 修复：`proxy.js` 转发请求时剥离 `Accept-Encoding`，强制 DSH web 返回未压缩响应，恢复 ingress 下 Web UI 正常加载。实测直连 `Accept-Encoding: identity` 时响应无 gzip 头，协商行为确认。

## [0.2.38] - 2026-09-05

### 修复

- **会话中继适配 DSH 0.1.2-rc.1 事件流**：
  - `session/page` 是 backwards page，`throughSeq=-1` 恒返回空事件。`relaySession` 每次轮询先用 `session.list`（参数名 `_request`）取最新 `projections.asOfSeq` 作为 `throughSeq`，恢复 HA 对话的事件拉取。
  - 0.1.2-rc+ 事件流不再有 `user/message`：用户消息内嵌在 `agent/inbox/spliced` 的 `inserted[]`（`source.rpcId` 关联 prompt）。中继改为在 `spliced` 里标记 prompt 已见、在随后的 `turn/start` 绑定 `targetTurn`，修复回复文本缺失/错乱。
  - 新增 `extractAnyText` 兜底提取（`assistant/message`、`assistant/delta` 等事件 `data` 任意结构），避免回复为空。

## [0.2.37] - 2026-09-05

### 修复

- **凭据环境变量注入**：DSH 的 `.credentials.yaml` `refs` 块（`HAPROXY_API_KEY` / `DSH_FEISHU_APP_SECRET_*` 等）本应由 dsh-shell-env 自动注入进程环境，但实测 DSH 0.1.2-rc.1 在 profile 未完全初始化/容器重建重装后**不注入**，导致 llm-pi-ai 的 haproxy provider（`apiKeyEnv: HAPROXY_API_KEY`）读不到 key → 请求无认证头 → 上游 401 → LLM 调用报 `Cannot read properties of undefined (reading 'length')`。现于 `run.sh` 启动 DSH 前从 `.credentials.yaml` 提取 `refs` 块并 `export`（兜底，不依赖 DSH 注入机制）。
- **启动提速**：launch token 轮询从 90 秒缩短到 10 秒——主认证路径已是 api_server.js 读取持久化 secret 自生成 Cookie，token 仅在可解析时作为兼容兜底。

## [0.2.36] - 2026-09-04

### 修复

- **适配 DSH 0.1.2-rc.1 协议破坏性变更**：0.1.2 将 Web API 从 `<ns>.<method>`（点分）改为 `<ns>/<method>`（斜杠），payload 从直接参数改为 `{ args: { request: {...} } }`，`session.history` 更名为 `session/page`（分页式），`workspace.list` 被移除（改为 follow stream），`session.prompt` 新增必填 `requestId`。旧版 bridge 按 0.1.1 契约调用一律 404，导致 HA 对话（conversation agent）在 DSH 升级后失效。现按新契约重写 `dshRpc`（端点斜杠 + args 包装）、`sessionBaselineSeq`/轮询改用 `session/page`、`prompt` 补 `requestId`、移除依赖 `workspace.list` 的会话预挂逻辑。

- **browser-session Cookie 改为自生成**：实测 DSH 0.1.2-rc.1 在 profile 加载慢/无头时**不打印** launch token URL（`announceReady` 依赖 `loader.await()`），run.sh 从日志解析 token 的方案不可靠。改为 `api_server.js` 启动时直接读取持久化签名 secret（`$DSH_HOME/.credentials.yaml` 的 `client-connection/browser-session`），用 HMAC-SHA256 自行构造与 DSH 完全一致的 authority 绑定 Cookie（等价于 token 交换产物，且跨进程重启有效）。`run.sh` 的 token 轮询保留为兜底（env 优先）。

## \[0.2.35] - 2026-09-04

### 修复

- **launch token 提取改为轮询等待**：0.2.34 的 token 解析在"端口就绪"检测后立即执行，但 `dsh-web-app` 要等 profile/loader 完全加载后才打印 `dsh web: http://127.0.0.1:3081/?token=...`（`announceReady` 依赖 `loader.await()`），导致 grep 时 token 尚未写出、`DSH_BRIDGE_COOKIE` 为空、bridge 的 `session.*` RPC 仍 401。现改为最多等待 90 秒、每 2 秒轮询一次日志，正则放宽为 `[?&]token=` 并 `tr -d '\r'` 清理 CR；仍未取到时输出日志末尾 40 行辅助定位。

- **Cookie 交换不再跟随重定向**：`/?token=...` 返回 303 + `set-cookie`，curl 不保存 cookie，跟随 303 无意义，改为单次请求直接读取 303 响应头。

## \[0.2.34] - 2026-09-04

### 修复

- **DSH 0.1.2-rc+ 强制浏览器会话认证**：DSH 新版 Web Host 对全部 API（含 `session.*` / `settings.*` RPC）强制 browser-session 认证，无有效 Cookie 一律 401，导致 HA 对话（conversation agent）与配对禁用全部失效。现于 `run.sh` 启动时从 DSH 启动日志解析 launch token，经 `GET /?token=...` 换取绑定 authority 的签名 Cookie（Max-Age=30 天），导出为 `DSH_BRIDGE_COOKIE`；`api_server.js` 的 `dshRpc` 随请求携带该 Cookie，恢复 HA 会话中继链路。

- **就绪探测兼容 401**：`run.sh` 的 Web UI 就绪探测改用 curl 按任意 HTTP 状态码判定（此前 `wget` 遇 401 视为失败反复重试，会拖慢整个启动）。

## \[0.2.33] - 2026-09-04

### 新增

- **首次启动自动安装最新版（方案 A）**：新客户首次启动自动 `npm install @deepseek-ai/dsh@latest` 到持久化 `/data/dsh/vendor`，让新装即用稳定通道最新版；失败静默回退镜像内置版（离线兜底），下次启动自动重试。`run.sh` 新增 `install_dsh_vendor()` / `vendor_integrity_ok()`，与一键更新同源（npmmirror + vendor.tmp 原子切换）。

### 变更

- **内置版默认通道** **`@next`** **→** **`@latest`**：Dockerfile 与首次自动安装均改走稳定通道（当前 `latest`/`next` 同指 `0.1.2-rc.1`）；手动一键更新保持 `next` 默认、可选 `latest`。

### 修复

- **按钮 202 契约**：`trigger_update()` 接受 200/202，修复“更新 DSH”按钮误报失败（桥接层成功返回 202，后台异步执行）。

- **按钮国际化**：`button` 平台改用 `translation_key`（en/zh-Hans 生效，英文界面不再显示中文硬编码名）；更新按钮成功后即时推送 `last_update_version`。

- **补齐 icon.png**：发布源集成目录补上 manifest 声明的 `icon.png`。

## \[0.2.32] - 2026-08-30

### 新增

- **HA 界面控制按钮**：新增 `button` 平台，把 addon 桥接层早已实现但无人调用的
  `POST /api/restart` 与 `POST /api/update` 暴露为 HA 按钮实体
  （“重启 DSH” / “更新 DSH”），无需 curl 即可在 UI 与自动化中触发。
  `dsh_client` 新增 `update_status()` 与 `trigger_update(channel)`。

### 变更

- **移除** **`/api/chat`** **headless 死代码**：该端点经 `dsh --profile headless`
  一次性调用（无记忆），自会话中继上线后集成已不再使用。删除 `runHeadless()`、
  `handleChat()`、`chatInFlight`、`CHAT_TIMEOUT_MS`、路由及 `DSHClient.chat()`。

- **契约测试迁移到** **`/api/session`**：新增 `tests/mock_dsh_web.js`（mock DSH web
  profile，含完整 turn 生命周期），`DSH_WEB_PORT` 改为可经环境变量覆盖。
  12 项断言通过：status 公开、session 鉴权 401（缺/错 token）、多轮回复、
  conversation\_id 复用、空消息 400、单飞锁 429。

## \[0.2.31] - 2026-08-29

### 新增

- **多轮会话中继** **`POST /api/session`（path A）**：addon 桥接层直接对接 DSH web profile（127.0.0.1:3081）的
  Typert Remote RPC（`session.create` / `session.list` / `session.history` / `session.prompt`，
  走 `POST /api/<endpoint>`）。`sessionId` 作为 HA 的 `conversation_id`，跨轮保留真实会话上下文。
  集成侧 `conversation.py` 改用 `chat_session()`，`dsh_client.py` 新增该方法。

### 修复

- **限流（"请求太频繁，AI 服务限流中"）**：新对话（无 conversation\_id）此前会复用"最近活跃的其它会话"，
  导致所有 HA 对话被追加进同一个臃肿会话（实测 22 轮 / \~105K token / 4.15M cache-read token），
  每次请求重放巨大上下文触发 LLM provider 限流。现改为：conversation\_id 存在则沿用，否则一律新建会话。

- **HA 对话在 DSH UI 里看不到**：DSH 的会话树按 workspace 分组渲染，而此前用 `session.create({})`
  建的会话未注册到任何 workspace（游离会话），因此 UI 不显示。沿用 dsh-im 的
  `adoptRegisteredWorkspaceSession` 思路修复：

  - `sessionCreatePayload()`：经 `workspace.list` 取 `workspaceId`，带它创建会话；

  - `ensureWorkspaceRegistered(id)`：对游离的既有会话，用
    `session.create({ workspaceId, sessionId })` 补认领（幂等）。

- **`conversation.py`** **HA 2026.x 兼容性**：HA 2026.8 移除了 `conversation.result()` 辅助函数，
  改为返回 `conversation.ConversationResult(...)`（dataclass），否则调用返回 500。

- 维护人 `@duola` → `@C3H3-AI`；集成 README 仓库地址修正。

## \[0.2.30] - 2026-08-29

### 新增

- **多轮会话中继（path A）— 新增** **`POST /api/session`**：addon 桥接 API 直接对接 DSH web 的 Typert Remote RPC 面（`session.create` / `session.list` / `session.history` / `session.prompt`，走 127.0.0.1:3081 的 `/api/<endpoint>`）。HA 对话跨轮保留真实上下文：`sessionId` 作为 HA 的 `conversation_id`，回复通过轮询 `session.history` 按 `rpcId` 关联并累计 `assistant/chunk` 文本，`turn/end` 时返回。

- **集成改用** **`chat_session`**：`conversation.py` 通过 `/api/session` 走多轮会话，首次调用返回 `sessionId` 作为后续轮次 conversation\_id；`dsh_client.py` 新增 `chat_session(message, session_id)`。

- **`_detect_addon_host`**：集成启动时经 Supervisor API 自动探测真实 addon hostname，解决第三方仓库 slug 前缀不一致导致的默认主机名解析失败。

### 修复

- **`manifest.json`** **维护人** **`@duola`** **→** **`@C3H3-AI`**；集成版本 0.2.1，支持 UI 重新配置（`reconfigure`）。

## \[0.2.29] - 2026-08-29

### 移除

- **proxy.js — 移除** **`mobileCss`** **移动端 CSS 注入**：移动端适配改由 `dsh-mobile-fix` 插件负责，代理不再注入移动端样式，避免与插件冲突。

- **proxy.js — 移除** **`updateUiScript`** **一键更新 UI 注入**：不再往 DSH 设置页面注入版本/更新按钮。

## \[0.2.28] - 2026-08-27

### 修复

- **proxy.js — React 创建的** **`<iframe>`** **加载失败**：`dsh-mcp-connector` 的 iframe 由 React/JSX 创建，其 `src` 通过 `Element.setAttribute("src", ...)` 设置，**不会触发** `HTMLIFrameElement.prototype.src` 的 setter。此前只 hook 了 src setter，导致 React 创建的 iframe 仍以不带 Ingress 前缀的绝对路径加载而返回 404。

  - 现新增 hook `Element.prototype.setAttribute`：当以 `src` 属性设置时同样补上 Ingress 前缀，彻底修复 MCP 连接器页面 404 的问题。

## \[0.2.27] - 2026-08-27

### 修复

- **proxy.js — HA Ingress 下的动态资源加载**：修复在 HA Ingress 反向代理下，多个插件动态注入的资源因绝对路径不带 Ingress 前缀而加载失败的问题。

  - `dsh-mcp-connector` 的 iframe 页面（`/mcp-connector/ui/`）此前会返回 404；现已通过 hook `HTMLIFrameElement` 的 `src` 补上 Ingress 前缀。

  - `dsh-better-sidebar` 的懒加载 chunk（`/sidebar/bundle/*.js`）此前返回 403/404；现已通过 hook `HTMLScriptElement` 的 `src` 补上 Ingress 前缀。

- **proxy.js — WebSocket 连接**：`rewrite()` 的跨源判断由"比较完整 origin"改为"只比较 host（hostname:port）"，避免 `wss://` 与页面 `https://` 因协议不同被误判为跨源而跳过前缀补写，从而修复终端等 WebSocket 连接失败（如 1006）的问题。

- **proxy.js — query 参数保留**：URL 重写时保留 `?query` 参数，避免带查询串的请求丢失参数。

### 改进

- **run.sh — 启动自愈**：每次启动 addon 时自动检测并修复 `proxy.js`（幂等）。即使容器重建后 `proxy.js` 被镜像还原成旧版，也能自动恢复为包含 HA Ingress 修复的正确版本，避免上述问题复发。

### 文档

- **addon 描述与首页链接**：`config.yaml` 与 `Dockerfile` 中 addon 的描述改为"DeepSeek Harness Home Assistant 加载项"，"更多详情"链接指向本 addon 仓库，便于使用者查看源码与使用说明。

## \[0.2.26]

- 初始/上一正式版本。见仓库历史提交记录。

<br />
