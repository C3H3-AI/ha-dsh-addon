'use strict';

/**
 * DeepSeek Harness add-on - stable bridge API.
 *
 * Exposes a small, version-stable HTTP API that the `deepseek_harness` HA
 * custom_component depends on. The custom_component NEVER talks to DSH's
 * volatile RC internals directly; it only calls this contract:
 *
 *   POST /api/session { message, session? }  -> { text, sessionId }
 *   GET  /api/status                          -> { online, ... }
 *   POST /api/restart                         -> { ok }
 *   GET  /api/update/status                   -> { current, latest, next, ... }
 *   POST /api/update  { channel }             -> { ok, version }
 *
 * The conversation path is the multi-turn session relay (path A): it talks to
 * the running web profile's Typert Remote RPC surface at 127.0.0.1:3081 over
 * plain HTTP POST /api/<endpoint> (workspace.list, session.create,
 * session.list, session.history, session.prompt), so the HA conversation keeps
 * real memory across turns. The returned `sessionId` is used as the HA
 * conversation_id.
 *
 * Sessions are created with (or adopted into) a workspace, because DSH renders
 * its session tree grouped by workspace: an unregistered session never shows in
 * the DSH UI.
 */

const http = require('http');
const crypto = require('crypto');
const { spawn, execFile } = require('child_process');
const fs = require('fs');
const path = require('path');

const PORT = parseInt(process.env.DSH_API_PORT || '3082', 10);
const DSH_BIN =
  process.env.DSH_BIN ||
  '/usr/local/lib/node_modules/@deepseek-ai/dsh/lib/bin.js';
// DSH web profile port. Env-overridable so the contract tests can point the
// bridge at a mock DSH RPC server (see tests/mock_dsh_web.js).
const DSH_WEB_PORT = parseInt(process.env.DSH_WEB_PORT || '3081', 10);
// 共享密钥鉴权：由 run.sh 从 addon 配置 (api_token) 注入。
// 未配置时对写操作 fail-closed（401），防止容器网络内未授权调用触发 DSH 代码执行。
const API_TOKEN = process.env.DSH_API_TOKEN || '';
// 异步长任务：POST /api/session {async:true} 立即返回 accepted，
// 真正的中继在后台跑（默认 15 分钟），结果留在内存里，
// 由 GET /api/session/result?sessionId=... 拉取。同步路径仍是 120s，不变。
const ASYNC_TIMEOUT_MS = parseInt(process.env.DSH_ASYNC_TIMEOUT_MS || '900000', 10);
const ASYNC_RESULT_TTL_MS = 2 * 60 * 60 * 1000;
const ASYNC_RESULT_MAX = 100;
const asyncResults = new Map();
// 一键更新相关。路径可用环境变量覆盖，便于契约测试指向临时目录
// （生产环境不设这些变量，走 /data 下的固定路径）。
const VENDOR_DIR = process.env.DSH_VENDOR_DIR || '/data/dsh/vendor';
const VENDOR_TMP = process.env.DSH_VENDOR_TMP || '/data/dsh/vendor.tmp';
const VENDOR_DSH_BIN = path.join(VENDOR_DIR, 'node_modules/@deepseek-ai/dsh/lib/bin.js');
const NPM_REGISTRY = process.env.DSH_NPM_REGISTRY || 'https://registry.npmmirror.com';
// 备用源：npmmirror 在海外/不可达时回退官方 npmjs 重试一次（issue #9 后续反馈）。
const NPM_FALLBACK_REGISTRY = 'https://registry.npmjs.org';

// 完整性校验与 run.sh 共用同一实现（/vendor_check.js 由 Dockerfile COPY 进来）。
// 本地开发/测试时回退到仓库内同目录的副本。
const VENDOR_CHECK_JS = fs.existsSync('/vendor_check.js')
  ? '/vendor_check.js'
  : path.join(__dirname, 'vendor_check.js');
const { checkVendor } = require(VENDOR_CHECK_JS);

// 安装期间的健康豁免标记：一键更新跑 npm install 时写下它，
// 供 healthcheck.sh 判断"容器不是死了，是在升级"。
const INSTALL_FLAG = process.env.DSH_INSTALL_FLAG || '/data/dsh/.installing';

// 常量时间比较，避免时序侧信道
function tokenMatches(header) {
  if (!API_TOKEN) return false;
  const expected = `Bearer ${API_TOKEN}`;
  if (typeof header !== 'string' || header.length !== expected.length) return false;
  let diff = 0;
  for (let i = 0; i < header.length; i++) diff |= header.charCodeAt(i) ^ expected.charCodeAt(i);
  return diff === 0;
}

// 幂等发送：同一响应只能写出一次。
// 避免 handleStatus/handleRestart 中多个回调（timeout+error / response+error）
// 竞态触发二次 writeHead 导致 ERR_HTTP_HEADERS_SENT 崩溃。
function sendJson(res, code, obj) {
  if (res.writableEnded) return; // 已发送过，忽略后续（先到先得）
  const body = JSON.stringify(obj);
  res.writeHead(code, {
    'Content-Type': 'application/json; charset=utf-8',
    'Content-Length': Buffer.byteLength(body),
  });
  res.end(body);
}

function readBody(req) {
  return new Promise((resolve, reject) => {
    let data = '';
    req.on('data', (c) => {
      data += c;
      if (data.length > 1e6) req.destroy();
    });
    req.on('end', () => resolve(data));
    req.on('error', reject);
  });
}


// ---- 多轮会话中继（path A：DSH web 的 Typert Remote RPC）----
// 直接向运行中的 web profile（127.0.0.1:3081）发起 session 类 RPC。
// 请求/响应包络与 DSH 浏览器客户端一致：
//   请求 {type:'client-request', rpcId, method, payload:{args:{request}}}
//   响应 {type:'server-response', rpcId, result:{ok, value|error}}
// 说明：走 loopback（127.0.0.1）通过 DSH 的 Host/Origin 围栏；DSH 0.1.2-rc+ 对
// 全部 API 强制 browser-session 认证（无 Cookie 返回 401）。Cookie 是 HMAC-SHA256
// 签名的 authority 绑定凭证，签名 secret 持久化在 $DSH_HOME/.credentials.yaml 的
// client-connection/browser-session 记录里。launch token 每次进程变化且 dsh-web-app
// 在 profile 加载慢/无头时可能不打印，因此这里直接读取持久化 secret 自行构造等价
// Cookie（权威性等同 token 交换产物，且跨进程重启有效）。
const DSH_WEB_ORIGIN = 'http://127.0.0.1:' + DSH_WEB_PORT;

function b64u(buf) {
  return Buffer.from(buf).toString('base64').replaceAll('+', '-').replaceAll('/', '_').replace(/=+$/u, '');
}

// 读取 DSH 持久化凭据中的 browser-session 签名 secret（base64url 32 字节）。
function readBrowserSessionSecret() {
  const credPath = process.env.DSH_CREDENTIALS_PATH || path.join(process.env.DSH_HOME || '/data/dsh', '.credentials.yaml');
  try {
    const text = fs.readFileSync(credPath, 'utf8');
    const m = text.match(/client-connection\/browser-session:[\s\S]*?secret:\s*([A-Za-z0-9_-]+)/);
    if (!m) return null;
    const secret = Buffer.from(m[1], 'base64url');
    if (secret.byteLength !== 32) return null;
    return secret;
  } catch {
    return null;
  }
}

// 用 secret 生成与 DSH browser-auth 完全一致的签名 Cookie（name 与 payload 均绑定 authority）。
function makeDshCookie(secret) {
  const authority = '127.0.0.1:' + DSH_WEB_PORT;
  const name = 'dsh-auth-' + b64u(crypto.createHash('sha256').update(authority).digest());
  const now = Date.now();
  const body = b64u(Buffer.from(JSON.stringify({
    version: 1,
    authority,
    issuedAt: now,
    expiresAt: now + 30 * 24 * 60 * 60 * 1000,
  }), 'utf8'));
  const sig = b64u(crypto.createHmac('sha256', secret).update(body).digest());
  return name + '=' + 'v1.' + body + '.' + sig;
}

// DSH browser-session cookie。优先取 run.sh 换取的（兼容旧流程），否则自生成。
// 惰性获取：新装机器首次启动时 DSH 尚未写出 .credentials.yaml（profile 初始化
// 在 bridge 启动之后），启动时一次性计算会得到空 Cookie 且整进程 401。
// 改为按需计算 + 失效重试：secret 一旦出现即自动恢复，无需重启 addon。
let cachedBridgeCookie = process.env.DSH_BRIDGE_COOKIE || '';
let warnedNoSecret = false;
function getBridgeCookie() {
  if (cachedBridgeCookie) return cachedBridgeCookie;
  const secret = readBrowserSessionSecret();
  if (secret) {
    cachedBridgeCookie = makeDshCookie(secret);
    console.log('[DSH Addon] browser-session cookie generated from persisted secret');
    return cachedBridgeCookie;
  }
  if (!warnedNoSecret) {
    warnedNoSecret = true;
    console.warn('[DSH Addon] WARNING: browser-session secret not available yet (will retry on next RPC)');
  }
  return '';
}
function invalidateBridgeCookie() {
  if (cachedBridgeCookie) {
    cachedBridgeCookie = '';
    console.warn('[DSH Addon] bridge cookie invalidated (upstream 401), will regenerate from secret');
  }
}

// 单次 DSH web RPC 调用。rpcId 可选，供 session.prompt 用作文本流关联键。
// DSH 0.1.2-rc+: endpoint 改为 <ns>/<method>（点转斜杠），payload 包装为
// { args: { <argName>: <原参数> } }。绝大多数方法参数名是 request，
// session.list 等个别方法是 _request（argName 覆盖）。
// 401 时自动作废 Cookie 重取一次再试（覆盖 secret 轮换/首次启动未就绪）。
async function dshRpc(method, payload, rpcId, argName = 'request') {
  const wireMethod = method.replace(/\./g, '/');
  const doCall = async () => {
    const headers = { 'content-type': 'application/json' };
    const cookie = getBridgeCookie();
    if (cookie) headers['cookie'] = cookie;
    return fetch(DSH_WEB_ORIGIN + '/api/' + wireMethod, {
      method: 'POST',
      headers,
      body: JSON.stringify({
        type: 'client-request',
        rpcId: rpcId || 'dsh-bridge-' + Date.now() + '-' + Math.random().toString(36).slice(2, 8),
        method: wireMethod,
        payload: { args: { [argName]: payload } },
      }),
      signal: AbortSignal.timeout(30_000),
    });
  };
  let res = await doCall();
  if (res.status === 401) {
    invalidateBridgeCookie();
    res = await doCall();
  }
  if (!res.ok) {
    throw new Error('DSH web ' + wireMethod + ' 返回 HTTP ' + res.status);
  }
  const body = await res.json();
  if (body?.result?.ok !== true) {
    const err = body?.result?.error ?? {};
    const e = new Error((err.message || '未知错误'));
    e.code = err.code || 'rpc-failed';
    e.details = err.details || {};
    throw e;
  }
  return body.result.value;
}

// 取会话当前最新事件 seq（session.list 的 projections.asOfSeq）。
// DSH 0.1.2-rc+: session/page 是 backwards page，throughSeq 必须传已知最新 seq 才能
// 读到该 seq 及之前的事件；throughSeq=-1 恒返回空。因此用 session.list（参数名 _request）
// 拿最新 asOfSeq 作为 page 的 throughSeq。
async function sessionAsOfSeq(sessionId) {
  const list = await dshRpc('session.list', {}, null, '_request');
  const items = list?.items ?? [];
  const it = items.find((s) => s.sessionId === sessionId);
  return it?.projections?.asOfSeq ?? -1;
}

// 取一个会话的历史事件基线 seq（避免把历史助手消息误当本次回复）
async function sessionBaselineSeq(sessionId) {
  return sessionAsOfSeq(sessionId);
}

// 挑选或创建会话：
// - 给了 sessionId 且仍存在 -> 沿用（同一 HA 对话的多轮）。
// - 否则（新对话 / 旧 id 已失效）-> 新建会话。
// 注意：不再复用"最近活跃的其它会话"。此前复用会把新的 HA 对话追加到
// 一个已经很长的历史会话里（累计上万事件 / 十万级 token），导致每次
// 请求都重放巨大上下文，触发 LLM provider 限流（"请求太频繁，AI 服务限流中"）。
// DSH 0.1.2-rc+: workspace 不再暴露 list RPC（改为 follow stream），无法在创建
// 前枚举工作区，直接无参创建（会话功能不受影响，仅不预挂到 workspace 树）。
async function resolveSession(sessionId) {
  if (typeof sessionId === 'string' && sessionId) {
    try {
      await sessionBaselineSeq(sessionId);
      return sessionId; // 存在则沿用
    } catch {
      // session-not-found 或已失效 -> 落到新建
    }
  }
  const created = await dshRpc('session.create', {});
  return created.sessionId;
}

// DSH 0.1.2-rc+ 移除了 workspace.list RPC（改为 follow stream），旧版
// ensureWorkspaceRegistered / sessionCreatePayload（依赖 workspace.list 枚举工作区
// 并把会话预挂到 workspace 树）已不可用。会话改由 session.create 无参创建，
// 功能不受影响，仅不预挂 workspace 树（DSH UI 按工作区分组展示时可能不显示）。

// 从一条会话事件里抽取助手文本（assistant/message 的 content 中的 text 段）
function assistantText(ev) {
  return (ev?.data?.message?.content ?? [])
    .filter((p) => p.type === 'text' && typeof p.text === 'string')
    .map((p) => p.text)
    .join('\n')
    .trim();
}

// 从任意事件 data 里尽力提取可读文本（0.1.2-rc+ 兜底，避免回复为空）
function extractAnyText(data) {
  if (!data || typeof data !== 'object') return '';
  const walk = (node, out) => {
    if (typeof node === 'string') { out.push(node); return; }
    if (!node || typeof node !== 'object') return;
    if (typeof node.text === 'string' && node.text) out.push(node.text);
    if (Array.isArray(node.content)) { for (const c of node.content) walk(c, out); return; }
    for (const v of Object.values(node)) { if (typeof v !== 'object') continue; walk(v, out); if (out.length > 200) return; }
  };
  const out = [];
  walk(data, out);
  return out.join('\n').trim();
}

// 多轮中继：prompt 后轮询 session.page，按 promptRpcId 关联并累计助手文本，
// 到 turn/end 结束。超时抛错。
async function relaySession(message, sessionId, timeoutMs = 120_000) {
  const baselineSeq = await sessionBaselineSeq(sessionId);
  const promptRpcId = 'dsh-bridge-prompt-' + Date.now() + '-' + Math.random().toString(36).slice(2, 8);

  await dshRpc('session.prompt', {
    requestId: promptRpcId,
    sessionId,
    mode: 'queue',
    content: [{ type: 'text', text: message }],
    clientTimeZone: 'Asia/Shanghai',
  }, promptRpcId);

  const tracker = {
    promptRpcId,
    promptSeen: false,
    lastSeq: baselineSeq,
    openTurn: null,
    targetTurn: null,
    stepText: new Map(),
    finished: false,
    text: '',
  };
  const deadline = Date.now() + timeoutMs;
  let lastFetchedAsOf = baselineSeq;
  while (Date.now() < deadline && !tracker.finished) {
    await sleep(400);
    let hist;
    try {
      // session/page 是 backwards page：throughSeq 必须是最新 seq 才能读到事件。
      // 每次轮询先用 session.list 取最新 asOfSeq，再拉 throughSeq=asOfSeq 的页。
      const freshAsOf = await sessionAsOfSeq(sessionId);
      if (freshAsOf <= lastFetchedAsOf) continue; // 无新事件
      lastFetchedAsOf = freshAsOf;
      hist = await dshRpc('session.page', {
        address: { kind: 'session', sessionId },
        throughSeq: freshAsOf,
        maxMessages: 100,
      });
    } catch (e) {
      // 轮询瞬时失败则继续，直到超时
      continue;
    }
    const events = (hist.records ?? [])
      .map((r) => r.event)
      .filter(Boolean)
      .sort((a, b) => (a.seq ?? -1) - (b.seq ?? -1));
    for (const ev of events) {
      const seq = ev.seq ?? -1;
      if (seq <= tracker.lastSeq) continue;
      tracker.lastSeq = seq;
      // DSH 0.1.2-rc+ 事件流没有 user/message：用户消息在 agent/inbox/spliced 的
      // inserted[]（source.rpcId 关联 prompt）。turn/start 出现在 spliced 之后。
      if (ev.type === 'agent/inbox/spliced') {
        const inserted = ev.data?.inserted ?? [];
        if (inserted.some((m) => m?.source?.kind === 'user' && m.source?.rpcId === tracker.promptRpcId)) {
          tracker.promptSeen = true;
        }
        continue;
      }
      if (ev.type === 'turn/start') {
        tracker.openTurn = ev.data?.turn ?? null;
        if (tracker.promptSeen) tracker.targetTurn = tracker.openTurn;
        continue;
      }
      if (tracker.targetTurn === null) continue;
      if (ev.type === 'turn/end' && ev.data?.turn === tracker.targetTurn) {
        tracker.finished = true;
        break;
      }
      if (ev.data?.turn !== tracker.targetTurn) continue;
      if (ev.type === 'assistant/chunk' && ev.data?.chunk?.type === 'text-delta') {
        const step = ev.data?.step ?? 0;
        const idx = ev.data.chunk.index ?? 0;
        const key = step + ':' + idx;
        tracker.stepText.set(key, (tracker.stepText.get(key) ?? '') + ev.data.chunk.text);
        const text = [...tracker.stepText.entries()]
          .filter(([k]) => k.startsWith(step + ':'))
          .sort(([a], [b]) => Number(a.split(':')[1]) - Number(b.split(':')[1]))
          .map(([, v]) => v)
          .join('\n')
          .trim();
        if (text && text !== tracker.text) tracker.text = text;
      } else if (ev.type === 'assistant/message') {
        const t = assistantText(ev) || extractAnyText(ev.data);
        if (t && t !== tracker.text) tracker.text = t;
      } else if (ev.type === 'assistant/delta') {
        // 0.1.2-rc+ 可能用别的 assistant 事件承载文本；保守兜底
        const t = extractAnyText(ev.data);
        if (t && t !== tracker.text) tracker.text = t;
      }
    }
  }
  if (!tracker.finished) {
    throw new Error('DSH 会话回复超时（' + Math.round(timeoutMs / 1000) + 's）');
  }
  return tracker.text;
}

function sleep(ms) {
  return new Promise((r) => setTimeout(r, ms));
}

let sessionRelayInFlight = false;
// 同一会话同一时间只允许一个中继在跑：异步任务登记在此，避免同会话并发 prompt/page。
const asyncRelays = new Map();

function pruneAsyncResults() {
  const cutoff = Date.now() - ASYNC_RESULT_TTL_MS;
  for (const [key, val] of asyncResults) {
    if (val.updatedAt < cutoff) asyncResults.delete(key);
  }
  while (asyncResults.size > ASYNC_RESULT_MAX) {
    const oldest = asyncResults.keys().next().value;
    asyncResults.delete(oldest);
  }
}

async function handleSession(req, res) {
  let acquiredSyncLock = false;
  try {
    const raw = await readBody(req);
    const body = raw ? JSON.parse(raw) : {};
    const message = (body.message || '').toString();
    if (!message) {
      sendJson(res, 400, { text: '缺少 message 字段', sessionId: null });
      return;
    }
    const sessionId = await resolveSession(body.session);
    const isAsync = body.async === true;
    if (isAsync) {
      // 异步：立刻返回，后台跑。不占同步单飞锁，避免长任务把面板/微信全堵死。
      // 但同一会话必须仍然串行：该会话已有中继在跑时拒绝，防止同会话并发 prompt/page。
      if (sessionRelayInFlight || asyncRelays.has(sessionId)) {
        sendJson(res, 429, { text: 'DSH 正在处理上一条会话请求，请稍后再试', sessionId });
        return;
      }
      asyncResults.set(sessionId, { status: 'pending', text: '', error: null, updatedAt: Date.now() });
      const job = relaySession(message, sessionId, ASYNC_TIMEOUT_MS)
        .then((text) => {
          asyncResults.set(sessionId, { status: 'done', text, error: null, updatedAt: Date.now() });
        })
        .catch((e) => {
          asyncResults.set(sessionId, { status: 'error', text: '', error: e.message, updatedAt: Date.now() });
        })
        .finally(() => {
          asyncRelays.delete(sessionId);
          pruneAsyncResults();
        });
      asyncRelays.set(sessionId, job);
      sendJson(res, 202, { accepted: true, async: true, sessionId });
      return;
    }
    if (sessionRelayInFlight) {
      sendJson(res, 429, { text: 'DSH 正在处理上一条会话请求，请稍后再试', sessionId: null });
      return;
    }
    if (asyncRelays.has(sessionId)) {
      sendJson(res, 429, { text: 'DSH 正在处理上一条会话请求，请稍后再试', sessionId });
      return;
    }
    sessionRelayInFlight = true;
    acquiredSyncLock = true;
    const text = await relaySession(message, sessionId);
    sendJson(res, 200, { text, sessionId });
  } catch (e) {
    sendJson(res, 502, { text: 'DSH 会话调用失败: ' + e.message, sessionId: null });
  } finally {
    if (acquiredSyncLock) sessionRelayInFlight = false;
  }
}


function handleStatus(req, res) {
  const probe = http.request(
    {
      hostname: '127.0.0.1',
      port: DSH_WEB_PORT,
      path: '/',
      method: 'GET',
      timeout: 2000,
    },
    (p) => {
      p.resume();
      sendJson(res, 200, {
        online: true,
        dsh: 'web reachable',
        bridge: 'ok',
        note: 'headless available',
      });
    }
  );
  probe.on('error', () =>
    sendJson(res, 200, { online: false, dsh: 'web unreachable' })
  );
  probe.on('timeout', () => {
    probe.destroy();
    sendJson(res, 200, { online: false, dsh: 'web timeout' });
  });
  probe.end();
}

// 触发 Supervisor 重启 addon（fire-and-forget，不需要响应对象）
function triggerRestart() {
  const token = process.env.SUPERVISOR_TOKEN;
  const slug = process.env.SUPERVISOR_ADDON_SLUG || 'deepseek_harness';
  if (!token) {
    console.error('[DSH Addon] restart skipped: no SUPERVISOR_TOKEN');
    return;
  }
  const r = http.request(
    {
      hostname: 'supervisor',
      port: 80,
      path: `/addons/${slug}/restart`,
      method: 'POST',
      headers: { Authorization: `Bearer ${token}` },
    },
    (p) => {
      p.resume();
      console.log('[DSH Addon] restart triggered');
    }
  );
  r.on('error', (e) => console.error('[DSH Addon] restart error:', e.message));
  r.end();
}

function handleRestart(req, res) {
  const token = process.env.SUPERVISOR_TOKEN;
  const slug = process.env.SUPERVISOR_ADDON_SLUG || 'deepseek_harness';
  if (!token) {
    sendJson(res, 500, { ok: false, error: '缺少 SUPERVISOR_TOKEN' });
    return;
  }
  const r = http.request(
    {
      hostname: 'supervisor',
      port: 80,
      path: `/addons/${slug}/restart`,
      method: 'POST',
      headers: { Authorization: `Bearer ${token}` },
    },
    (p) => {
      p.resume();
      sendJson(res, 200, { ok: true });
    }
  );
  r.on('error', (e) => sendJson(res, 502, { ok: false, error: e.message }));
  r.end();
}

// ---- 一键更新（DESIGN.md §8）----
// 读取当前 DSH 版本（vendor 优先，否则镜像内置）
function currentDshVersion() {
  const pkgJson = path.join(path.dirname(DSH_BIN), '..', 'package.json');
  try {
    return JSON.parse(fs.readFileSync(pkgJson, 'utf-8')).version || 'unknown';
  } catch {
    return 'unknown';
  }
}

// npm view dist-tags（latest / next），带超时
function npmDistTags() {
  return new Promise((resolve) => {
    execFile(
      'npm',
      ['view', '@deepseek-ai/dsh', 'dist-tags', '--json', '--registry', NPM_REGISTRY],
      { timeout: 20000, maxBuffer: 4 * 1024 * 1024 },
      (err, stdout) => {
        if (err) return resolve(null);
        try {
          resolve(JSON.parse(stdout));
        } catch {
          resolve(null);
        }
      }
    );
  });
}

async function handleUpdateStatus(req, res) {
  const [tags, vendorExists] = await Promise.all([
    npmDistTags(),
    fs.existsSync(VENDOR_DSH_BIN),
  ]);
  sendJson(res, 200, {
    ok: true,
    current: currentDshVersion(),
    usingVendor: vendorExists,
    latest: tags?.latest ?? null,
    next: tags?.next ?? null,
    registry: NPM_REGISTRY,
    registryReachable: tags !== null,
  });
}

// POST /api/update { channel: "latest"|"next" }
async function handleUpdate(req, res) {
  let channel = 'next';
  try {
    const raw = await readBody(req);
    const body = raw ? JSON.parse(raw) : {};
    if (body.channel === 'latest' || body.channel === 'next') channel = body.channel;
  } catch {
    // 默认 next
  }

  // 避免并发更新
  if (updateInFlight) {
    sendJson(res, 429, { ok: false, error: '更新已在进行中' });
    return;
  }
  updateInFlight = true;

  // 后台执行，先回 202 让前端轮询 status
  sendJson(res, 202, { ok: true, message: `开始更新到 ${channel}，完成后容器将重启` });
  runUpdate(channel).catch((e) => console.error('[DSH Addon] update failed:', e.message));
}

let updateInFlight = false;
let updateResult = null;

// 后台更新：npm install 到 vendor.tmp → **完整性校验** → 原子改名 → 重启容器
async function runUpdate(channel) {
  const marker = path.join(VENDOR_DIR, '.updated');
  updateResult = { status: 'installing', channel, at: new Date().toISOString() };
  // 写下"升级中"标记：healthcheck/run.sh 据此区分"在装包"与"真挂了"，
  // 避免 Supervisor watchdog 在 npm install 期间重启容器把安装打断。
  try {
    fs.writeFileSync(INSTALL_FLAG, JSON.stringify({
      channel, pid: process.pid, at: new Date().toISOString(),
    }));
  } catch (e) {
    console.error('[DSH Addon] cannot write install flag:', e.message);
  }
  try {
    // 1. 清理残留 tmp
    fs.rmSync(VENDOR_TMP, { recursive: true, force: true });
    fs.mkdirSync(VENDOR_TMP, { recursive: true });

    // 2. npm install 到 vendor.tmp（npmmirror 国内源）
    //    nice -n 19：把装包压到最低 CPU 优先级，保证 3080 在 10 分钟安装期间
    //    仍能响应健康探测（否则探测超时 → watchdog 重启 → 安装被杀）。
    //
    //    测试缝：DSH_TEST_INSTALL_SCRIPT 指向一个脚本时改跑它（模拟安装成功/
    //    半截中断），使"切换前校验"这条关键路径能在 CI 里被真实覆盖 ——
    //    生产环境不设该变量，永远走 npm。
    const installCmd = process.env.DSH_TEST_INSTALL_SCRIPT;
    await new Promise((resolve, reject) => {
      if (installCmd) {
        execFile(installCmd, [VENDOR_TMP, channel], { timeout: 60 * 1000 },
          (err, stdout, stderr) => {
            if (err) reject(new Error('test install failed: ' + (stderr || err.message).slice(0, 300)));
            else resolve();
          });
        return;
      }
      // 源回退：先试配置的源（默认 npmmirror），失败后换官方 npmjs 重试一次
      // （issue #9 后续反馈：海外网络访问国内镜像会超时）。
      const registries = [NPM_REGISTRY];
      if (NPM_REGISTRY !== NPM_FALLBACK_REGISTRY) registries.push(NPM_FALLBACK_REGISTRY);
      const tryRegistry = (idx) => {
        if (idx >= registries.length) {
          reject(new Error('npm install 失败: 所有源均不可用（' + registries.join(', ') + '）'));
          return;
        }
        const registry = registries[idx];
        execFile(
          'nice',
          [
            '-n', '19',
            'npm',
            'install', `@deepseek-ai/dsh@${channel}`,
            '--prefix', VENDOR_TMP,
            '--registry', registry,
            '--no-audit', '--no-fund',
          ],
          { timeout: 20 * 60 * 1000, maxBuffer: 16 * 1024 * 1024 },
          (err, stdout, stderr) => {
            if (err) {
              console.error(`[DSH Addon] npm install from ${registry} failed:`, stderr.slice(0, 500));
              if (idx + 1 < registries.length) {
                fs.rmSync(VENDOR_TMP, { recursive: true, force: true });
                fs.mkdirSync(VENDOR_TMP, { recursive: true });
                tryRegistry(idx + 1);
              } else {
                reject(new Error('npm install 失败: ' + (stderr || err.message).slice(0, 300)));
              }
            } else {
              resolve();
            }
          }
        );
      };
      tryRegistry(0);
    });

    // 3. 校验 vendor.tmp 里 DSH 存在 + **依赖图完整**
    const tmpBin = path.join(VENDOR_TMP, 'node_modules/@deepseek-ai/dsh/lib/bin.js');
    if (!fs.existsSync(tmpBin)) throw new Error('安装成功但未找到 DSH bin');

    // ⚠️ 切换前必须校验（旧实现只查 bin.js 存在即切换）：
    // 被 watchdog 打断的 npm install 会留下 bin.js 已落盘、传递依赖缺失的
    // 半截目录；若直接换上，容器下次启动即 ERR_MODULE_NOT_FOUND → 崩溃循环。
    const check = checkVendor(VENDOR_TMP);
    if (!check.ok) {
      const detail = check.reason || `缺失依赖 ${check.missing.length} 个: ${check.missing.slice(0, 5).join(', ')}`;
      throw new Error('新版本依赖不完整，已放弃切换（旧版本保持可用）: ' + detail);
    }

    // 4. 原子切换：旧 vendor 备份为 vendor.old，tmp 改名为 vendor
    fs.rmSync(VENDOR_DIR + '.old', { recursive: true, force: true });
    if (fs.existsSync(VENDOR_DIR)) fs.renameSync(VENDOR_DIR, VENDOR_DIR + '.old');
    fs.renameSync(VENDOR_TMP, VENDOR_DIR);

    // 5. 写更新标记（run.sh 据此提示"已由一键更新安装"）
    fs.writeFileSync(marker, JSON.stringify({
      channel, at: new Date().toISOString(),
      version: JSON.parse(fs.readFileSync(path.join(path.dirname(VENDOR_DSH_BIN), '..', 'package.json'), 'utf-8')).version,
    }, null, 2));

    updateResult = { status: 'done', channel, at: new Date().toISOString() };

    // 6. 重启 addon（异步，稍等让 202 响应先发出）
    setTimeout(() => {
      triggerRestart();
      updateInFlight = false;
    }, 1500);
  } catch (e) {
    updateResult = { status: 'error', channel, error: e.message, at: new Date().toISOString() };
    updateInFlight = false; // 失败则释放锁，允许重试
    // 清掉失败残留的 vendor.tmp：半截的包树在 HA 上要占几百 MB，
    // 且下次启动 run.sh 也会先删它；留着只会浪费磁盘、误导排查。
    try { fs.rmSync(VENDOR_TMP, { recursive: true, force: true }); } catch {}
  } finally {
    // 无论成败都清掉"升级中"标记 —— 否则容器会永远以为自己还在升级，
    // watchdog 的健康豁免长期生效，真崩溃时反而不重启。
    try { fs.rmSync(INSTALL_FLAG, { force: true }); } catch {}
  }
}

// 更新状态查询（供前端轮询）
function handleUpdateResult(req, res) {
  sendJson(res, 200, updateResult || { status: 'idle' });
}

// ---- 会话列表（集成服务 deepseek_harness.list_sessions 用）----
// 只读、需 token；返回精简字段，避免把 projections/history 全量暴露出去。
async function handleSessions(req, res) {
  try {
    const list = await dshRpc('session.list', {}, null, '_request');
    const items = Array.isArray(list?.items) ? list.items : [];
    const sessions = items.map((it) => ({
      sessionId: it.sessionId,
      title: it?.projections?.values?.title ?? null,
      asOfSeq: it?.projections?.asOfSeq ?? null,
      updatedAt: it.updatedAt ?? null,
      running: Boolean(it.running),
      cwd: it.cwd ?? null,
    }));
    sendJson(res, 200, { sessions });
  } catch (e) {
    sendJson(res, 502, { sessions: [], error: e.message });
  }
}

function handleSessionResult(req, res) {
  let sessionId = '';
  try {
    sessionId = new URL(req.url, 'http://localhost').searchParams.get('sessionId') || '';
  } catch (e) {
    sessionId = '';
  }
  if (!sessionId) {
    sendJson(res, 400, { error: '缺少 sessionId' });
    return;
  }
  const item = asyncResults.get(sessionId);
  if (!item) {
    sendJson(res, 404, { status: 'unknown', sessionId });
    return;
  }
  sendJson(res, 200, item);
}

const server = http.createServer((req, res) => {
  // 只读端点免鉴权：状态查询、更新状态、更新结果
  if (req.method === 'GET' && req.url === '/api/status') return handleStatus(req, res);
  if (req.method === 'GET' && req.url === '/api/update/status') return handleUpdateStatus(req, res);
  if (req.method === 'GET' && req.url === '/api/update/result') return handleUpdateResult(req, res);
  // 写操作必须带 token（fail-closed）
  if (!tokenMatches(req.headers['authorization'])) {
    sendJson(res, 401, {
      error: '未授权：缺少或错误的 API token（Authorization: Bearer <api_token>）',
      hint: '请在 addon 配置中设置 api_token，并在 deepseek_harness 集成中填入相同值',
    });
    return;
  }
  if (req.method === 'POST' && req.url === '/api/update') return handleUpdate(req, res);
  if (req.method === 'POST' && req.url === '/api/session') return handleSession(req, res);
  if (req.method === 'POST' && req.url === '/api/restart') return handleRestart(req, res);
  if (req.method === 'GET' && req.url === '/api/sessions') return handleSessions(req, res);
  if (req.method === 'GET' && req.url.startsWith('/api/session/result')) return handleSessionResult(req, res);
  sendJson(res, 404, { error: 'not found' });
});

server.listen(PORT, '0.0.0.0', () => {
  console.log('[DSH Addon] Bridge API listening on 0.0.0.0:' + PORT);
});
