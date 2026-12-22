# Spec 22 — 外部 Agent Provider 运行时与多协议接入（参考 t3code）

> 状态：**Approved（已确认，待按 Phase 1–4 实施）**
>
> 对应 OpenSpec 变更：`openspec/changes/add-external-agent-providers/`
>
> 阶段 1 的 Provider 通过 FastAPI 配置。本机 Windows 上，Claude CLI 的 AgentHub sandbox 会话保留受控文件工具和 MCP 工具，终端工具停用。Codex 的 Ask 模式默认只读，Auto 和 Full 模式启用原生 workspace-write。两种工作区模式均保留原生审批回调。Codex 原生请求只接受审批决定，审批面板以只读方式展示其参数。
>
> 参考实现：`D:\project\t3code`（`apps/server/src/provider/`、`apps/server/src/orchestration-v2/Adapters/`、`packages/provider-*`、`packages/effect-acp`、`packages/effect-codex-app-server`）

---

## 1. 背景与目标

当前 AgentHub 的 L2 适配器层（`backend/app/adapters/`）仅支持：
- `CustomAgentAdapter`：直接调用 OpenAI Chat Completions 兼容 HTTP API 并自驱 tool loop；
- `ClaudeCodeAdapter`：直接调用 Python `anthropic` Messages API（并非真实 `claude` CLI / Claude Agent SDK）；
- `CodexAdapter`：未实现的 stub（直接抛 `NotImplementedError`）；
- `MockAdapter`：测试用假适配器。

因此，AgentHub 目前无法像 `t3code` 那样调用用户本机已安装或托管安装的外部 Coding Agent 运行时（Codex、Claude Code、Cursor、OpenCode、Pi、Muse、Antigravity、Fx、Kiro，以及整个 ACP Registry 生态下的 Gemini CLI / GitHub Copilot / Devin / Kimi / Factory Droid / Mistral Vibe 等）。

本规格的目标是在**严格遵守 AgentHub 五层架构（CLAUDE.md §3.1）与安全红线（CLAUDE.md §5）**的前提下，完整复刻 `t3code` 的外部 Agent 调用能力，并让所有外部 Agent 无缝融入 AgentHub 的 IM 单聊/群聊、Orchestrator `delegate_task` 编排、HITL 审批、`ask_user` 提问、Artifact 产物预览与部署、以及 Workspace 沙箱体系。

### 核心目标

1. **100% 覆盖 t3code 全部 10 类内置 Provider Driver**：
   - `codex`（OpenAI Codex）
   - `claude-code-cli`（Claude Code 真实 CLI / Agent SDK；兼容保留纯 API 模式或平滑切换）
   - `cursor`（Cursor Agent）
   - `opencode`（OpenCode）
   - `pi`（Pi Coding Agent）
   - `muse`（Muse Code）
   - `antigravity`（Antigravity CLI via ACP）
   - `fx`（Fx CLI via ACP）
   - `kiro`（Kiro CLI via ACP）
   - `workbuddy`（WorkBuddy Code CLI `codebuddy --acp`）。优先使用自定义路径，再查 PATH，最后查 `<dataDir>/tools/workbuddy/node_modules/.bin/codebuddy`。默认复用 CLI 登录态，独立密钥通过 `CODEBUDDY_API_KEY` 注入隔离目录下的进程。桌面应用不作为 CLI 使用。
   - `deepseek-harness`（DeepSeek Harness `dsh --profile acp` via ACP）
   - `acp-registry`（Agent Client Protocol Registry 动态生态 + 自定义 ACP CLI）
2. **统一 Provider 生命周期**：支持多实例配置（同一驱动多个账号/Profile）、健康检查与版本升级提示、认证状态与登录流、动态模型目录与选项（thinking/effort/mode）、Skills / Slash Commands 发现、用量限额读取。
3. **统一会话与轮次控制**：支持 Native Thread 创建与持久化续聊（resume）、活跃轮次插话（steer）、中止（interrupt）、压缩（compact）、回滚（rollback）、分叉（fork），以及跨 Provider 切换时的上下文交接（handoff）。
4. **无缝接入 AgentHub 原生能力**：
   - 外部 Agent 的权限请求 → 映射到 AgentHub Spec 18 HITL 审批网关（`ask` / `auto` / `full`）；
   - 外部 Agent 的用户输入/表单请求（elicitation / `AskUserQuestion`）→ 映射到 AgentHub `ask_user` 弹窗；
   - 注入 AgentHub 本地 MCP Server → 外部 Agent 可直接调用 `write_artifact` / `deploy_artifact` / `deploy_workspace` / `ask_user` / `delegate_task`，产出预览卡片并参与群聊编排；
   - 外部 Agent 的子 Agent（subagent）活动与终端输出 → 规范化为 `StreamEvent` 推至前端展示。

---

## 2. 完整 Provider 能力矩阵（对标 t3code）

| # | Driver Kind | 对标 t3code 模块 | 底层通信协议 | 后端传输实现 | 多实例 | Native Resume | Steer | Fork / Rollback | Compact | MCP 注入 | 审批 / Elicitation | 子 Agent 投影 | 用量读取 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | `codex` | `CodexDriver` + `CodexAdapterV2` + `effect-codex-app-server` | `codex app-server` JSON-RPC 2.0 over stdio | 原生 Python `CodexAppServerClient` | ✅ | ✅ | ✅ | ✅ / ✅ | ✅ | ✅ | ✅ / ✅ | ✅ | ✅ |
| 2 | `claude-code-cli` | `ClaudeDriver` + `ClaudeAdapterV2` | `@anthropic-ai/claude-agent-sdk` / `claude` CLI stream-json stdio | Node SDK Bridge（或原生 Python `claude-agent-sdk`） | ✅ | ✅ | ✅ | ✅ / — | ✅ | ✅ | ✅ (`canUseTool`) / ✅ (`AskUserQuestion`) | ✅ | ✅ |
| 3 | `cursor` | `@t3tools/provider-cursor` | `@cursor/sdk`（本地 Cursor Agent CLI） | Node SDK Bridge | ✅ | ✅ | ✅ | — / ✅ | — | ✅ | ✅ / ✅ | ✅ | ✅ |
| 4 | `opencode` | `@t3tools/provider-opencode` | `opencode serve` 本地 HTTP REST + SSE（v2 优先，v1 兼容） | 原生 Python `OpenCodeHttpClient` | ✅ | ✅ | — | ✅ / — | ✅ | ✅ | ✅ / ✅ | ✅ | ✅ |
| 5 | `pi` | `@t3tools/provider-pi` | `pi --mode rpc` LF-delimited JSONL over stdio | 原生 Python `PiRpcClient` | ✅ | ✅ | ✅ | — / — | ✅ | ✅（扩展注入） | ✅ / ✅ | ✅ | ✅ |
| 6 | `muse` | `@t3tools/provider-muse` | `@muse-code/sdk`（MSP JSON-RPC over stdio） | Node SDK Bridge | ✅ | ✅ | ✅ | — / — | ✅ | ✅ | ✅ / ✅ | ✅ | ✅ |
| 7 | `antigravity` | `AntigravityDriver` + `AntigravityAdapterV2` + `provider-acp` | ACP（Agent Client Protocol）JSON-RPC 2.0 over stdio | 原生 Python `AcpClient` + Antigravity Flavor | ✅ | ✅ | — | — / — | — | ✅（MCP over ACP） | ✅ / ✅ | ✅ | ✅ |
| 8 | `fx` | `@t3tools/provider-fx` + `provider-acp` | ACP JSON-RPC 2.0 over stdio + `fx.steer` 扩展 | 原生 Python `AcpClient` + Fx Flavor | ✅ | ✅ | ✅ | — / — | — | ✅ | ✅ / ✅ | ✅ | — |
| 9 | `kiro` | `@t3tools/provider-kiro` + `provider-acp` | ACP JSON-RPC 2.0 over stdio + `_session/steer` / `_kiro/session/compact` | 原生 Python `AcpClient` + Kiro Flavor | ✅ | ✅ | ✅ | ✅ / — | ✅ | ✅ | ✅ / ✅ | ✅ | — |
| 10 | `deepseek-harness` | AgentHub 扩展（共享 `provider-acp` 引擎） | `dsh --profile acp` ACP JSON-RPC 2.0 over stdio（`DSH_HOME` 隔离） | 原生 Python `AcpClient` | ✅ | ✅（按能力协商） | 按能力 | 按能力 | 按能力 | ✅ | ✅ / ✅ | ✅ | — |
| 11 | `workbuddy` | AgentHub 扩展 | `codebuddy --acp` stdio | 原生 Python `AcpClient` | ✅ | 按能力 | 按能力 | 按能力 | 按能力 | 按能力 | 按能力 | 按能力 | — |
| 12 | `acp-registry` | `@t3tools/provider-acp-registry` + `provider-acp` | ACP Registry 索引 + 托管安装（`npx@exact`/`uvx@exact`/SHA-256 归档）+ 自定义 ACP CLI | 原生 Python `AcpClient` + Registry Manager + 厂商 Flavor | ✅ | ✅（按能力协商） | 按能力 | 按能力 | 按能力 | ✅ | ✅ / ✅ | ✅（含 Claude/Copilot/Devin 等） | — |

> 注：`acp-registry` 除通用 ACP 协议外，复刻 t3code 内置的厂商兼容 Flavor（`claude-acp`、`copilot-acp`、`devin-acp`、`droid-acp`、`kimi-acp`、`omp-acp`、`opencode-acp`、`mistral-vibe` 等），并允许用户直接搜索安装 ACP Registry（`https://cdn.agentclientprotocol.com/registry/v1/latest/registry.json`）中的任意 Agent（如 Gemini CLI、GitHub Copilot、Devin 等）或手动填写自定义 ACP 命令。

---

## 3. 五层架构映射（遵守 CLAUDE.md §3.1）

```
L5 UI（具体前端交互与界面效果待后续另行定义）
         ↑↓  REST API + SSE (/api/stream)
L4 State + Transport（Zustand + Immer + stream-provider.tsx）
         ↑↓
L3 Application Services（backend/app/）
   ├─ ProviderInstanceManager（配置读取、探针缓存、认证流、维护升级、ACP Registry 安装器）
   ├─ ExternalSessionManager（管理长生命周期/按会话复用的子进程池、空闲回收、进程组清理）
   ├─ AgentRunner（统一调度 L2 Adapter，持久化 provider_sessions / messages / artifacts，路由审批与信号）
   ├─ HitlApprovalService & PendingQuestion（Spec 18 统一审批网关与 ask_user）
   └─ AgentHubLocalMcpServer（向外部 Agent 暴露白名单 AgentHub 工具：artifact/deploy/ask_user/delegate_task）
         ↑↓  AgentPlatformAdapter.stream(inp, abort_event) → AsyncIterator[StreamEvent]
L2 Agent Platform Adapters（backend/app/adapters/external/）
   ├─ ExternalProviderAdapter（统一门面，按 provider_instance.driver_kind 分发到具体 Driver）
   ├─ 原生 Python 协议客户端：
   │    ├─ codex_app_server.py       （JSON-RPC 2.0 stdio）
   │    ├─ acp_client.py             （共享 ACP JSON-RPC 2.0 stdio + 4 个 Flavor）
   │    ├─ opencode_client.py        （HTTP REST + SSE）
   │    └─ pi_rpc_client.py          （LF-JSONL stdio）
   └─ Node.js SDK Bridge（scripts/provider-bridge/，NDJSON over stdio）：
        ├─ claude-agent-sdk worker   （@anthropic-ai/claude-agent-sdk）
        ├─ cursor-sdk worker         （@cursor/sdk）
        └─ muse-sdk worker           （@muse-code/sdk）
         ↑↓
L1 Persistence（SQLite + 文件系统）
   ├─ provider_instances 表（多实例配置）
   ├─ provider_sessions 表（会话/Agent 与外部 native_thread_id 映射）
   ├─ agents 表（新增 provider_instance_id、provider_options_json）
   └─ .agenthub-data/providers/<instance_id>/（隔离 home、托管二进制、日志缓存）
```

### 架构边界铁律

1. **L2 Adapter / Node Bridge 绝不直接写 SQLite 或发 SSE**：所有持久化（如 `native_thread_id` 更新、Artifact 创建、审批落库）均通过 L2 产出标准 `StreamEvent` 或回调 L3 注入的受控 handler 完成。
2. **双引擎策略（Native Python 优先 + Node SDK Bridge 兜底）**：
   - 底层协议开放且标准化的运行时（Codex `app-server`、ACP 家族、OpenCode HTTP+SSE、Pi JSONL RPC）由 Python `asyncio` 原生实现，减少进程跳数与依赖体积。
   - 仅提供官方 Node.js SDK 且内部协议私有/高频变更的运行时（`@cursor/sdk`、`@muse-code/sdk`，以及 `@anthropic-ai/claude-agent-sdk`）通过统一、轻量、无状态的 Node.js Bridge Worker（`scripts/provider-bridge/`）接入，复用 AgentHub 已要求的 Node.js ≥ 20 运行环境。
3. **向后兼容**：
   - 现有 `custom`（DeepSeek / OpenAI / 火山方舟 / OpenAI-compatible）、`mock`、`claude-code`（纯 Python Anthropic Messages API）完全保留不被破坏。
   - 原 `codex` stub 升级为真实 `codex` 外部 Provider Driver（调用 `codex app-server`）。
   - 新增 `claude-code-cli`（或允许 `claude-code` 在 Agent 配置中切换 `runtime: 'api' | 'cli'`，详见 §11 待确认决策）。

---

## 4. 核心抽象与接口契约

### 4.1 ProviderDriver 抽象（L3/L2 协作）

对标 `t3code` 的 `ProviderDriver` + `ProviderAdapterV2`，每个外部 Driver 实现以下接口：

```python
class ExternalProviderDriver(Protocol):
    driver_kind: ProviderDriverKind  # 'codex' | 'claude-code-cli' | 'cursor' | 'opencode' | 'pi' | 'muse' | 'antigravity' | 'fx' | 'kiro' | 'acp-registry'
    display_name: str
    supports_multiple_instances: bool

    async def probe(self, instance: ProviderInstanceConfig, cwd: str | None = None) -> ProviderSnapshot: ...
    async def get_capabilities(self, instance: ProviderInstanceConfig) -> ProviderCapabilities: ...
    async def open_session(self, req: OpenSessionRequest) -> ExternalSessionRuntime: ...
    async def start_auth(self, instance: ProviderInstanceConfig, method: str | None = None) -> AuthFlowStartResult: ...
    async def complete_auth(self, instance: ProviderInstanceConfig, payload: dict[str, Any]) -> AuthFlowStatus: ...
    async def read_usage_limits(self, instance: ProviderInstanceConfig) -> ProviderUsageLimits | None: ...
```

### 4.2 ExternalSessionRuntime（对标 `ProviderAdapterV2SessionRuntime`）

```python
class ExternalSessionRuntime(Protocol):
    instance_id: str
    driver_kind: ProviderDriverKind
    session_id: str

    async def ensure_thread(self, req: EnsureThreadRequest) -> NativeThreadHandle: ...
    async def resume_thread(self, handle: NativeThreadHandle, policy: RuntimePolicy) -> NativeThreadHandle: ...
    async def start_turn(self, req: TurnRequest) -> AsyncIterator[ProviderRuntimeEvent]: ...
    async def steer_turn(self, native_thread_id: str, text: str, attachments: list[AdapterAttachment]) -> bool: ...
    async def interrupt_turn(self, native_thread_id: str, native_turn_id: str | None = None) -> None: ...
    async def respond_runtime_request(self, request_id: str, response: RuntimeRequestResponse) -> None: ...
    async def compact_thread(self, native_thread_id: str) -> None: ...
    async def rollback_thread(self, native_thread_id: str, target_turn_id: str) -> None: ...
    async def fork_thread(self, native_thread_id: str, target_turn_id: str | None = None) -> NativeThreadHandle: ...
    async def close(self) -> None: ...
```

### 4.3 ProviderCapabilities（能力声明）

每个 Driver 声明自己的能力布尔矩阵，前端与 L3 按能力动态启用/隐藏交互，避免硬编码厂商名：

```typescript
export interface ProviderCapabilities {
  sessions: {
    supportsModelSwitchInSession: boolean
    supportsRuntimeModeSwitchInSession: boolean
    supportsProviderHandoff: boolean
    canResumeAfterRestart: boolean
  }
  threads: {
    canResumeThread: boolean
    canForkThread: boolean
    canRollbackThread: boolean
    canCompactThread: boolean
  }
  turns: {
    supportsActiveSteering: boolean
    activeSteeringAcceptsAttachments: boolean
    supportsInterrupt: boolean
  }
  tools: {
    supportsMcpInjection: boolean
    supportsApprovalBridge: boolean
    supportsUserQuestions: boolean
  }
  subagents: {
    supportsSubagents: boolean
    emitsSubagentLifecycle: boolean
  }
}
```

### 4.4 ProviderSnapshot（健康与目录快照）

```typescript
export interface ProviderSnapshot {
  instanceId: string
  driverKind: ProviderDriverKind
  displayName: string
  enabled: boolean
  status: 'ready' | 'unauthenticated' | 'not_installed' | 'incompatible' | 'error' | 'probing'
  statusMessage?: string
  binaryPath?: string
  installedVersion?: string
  latestVersion?: string
  auth?: {
    authenticated: boolean
    accountLabel?: string
    authMethods: Array<{ id: string; label: string; kind: 'oauth' | 'api_key' | 'cli_login' | 'device_code' }>
  }
  models: Array<{
    id: string
    name: string
    contextWindow?: number
    supportsVision?: boolean
    supportsReasoning?: boolean
    effortLevels?: string[]
    isDefault?: boolean
  }>
  skills?: Array<{ name: string; description?: string; source: 'user' | 'workspace' | 'builtin' }>
  slashCommands?: Array<{ name: string; description?: string }>
  capabilities: ProviderCapabilities
  checkedAt: number
}
```

---

## 5. 各 Provider 协议细节设计

### 5.1 Codex (`codex`)

- **启动命令**：`<binaryPath|codex> app-server`（支持附加 `launchArgs`），通过 stdio 进行 JSON-RPC 2.0 双向通信。
- **环境与目录隔离**：
  - 默认模式（`inherit_user`）：以只读 shadow home 方式仅复制用户 `~/.codex/auth.json` 到 `.agenthub-data/providers/<instanceId>/codex-home/shadow/`，`CODEX_HOME` 与 `CODEX_SQLITE_HOME` 仍指向该托管目录，既支持开箱即用复用已登录的 ChatGPT Plus/Pro 账号，又不读外部 `config.toml`（如 CC Switch）且不污染本机 Codex 会话历史（遵守 `CLAUDE.md §5.4`）。
  - 隔离模式（`isolated`，或实例单独填写 `apiKey` 时自动启用）：`CODEX_HOME` 与 `CODEX_SQLITE_HOME` 指向 `.agenthub-data/providers/<instanceId>/codex-home/isolated/`，完全隔离凭据，适用于多账号或纯 API Key 场景。
- **协议映射**：
  - `initialize` → 协商版本、客户端能力与 MCP Server 列表；
  - `thread/start` / `thread/resume` / `thread/fork` / `thread/rollback` / `thread/compact`；
  - `turn/start` / `turn/steer` / `turn/interrupt`；
  - 服务端请求（Server → Client）：文件写盘/命令执行审批 → 路由到 `HitlApprovalService`；MCP Elicitation / 用户提问 → 路由到 `PendingQuestion`（`ask_user`）；
  - 通知流：`item/agentMessage/delta` → `text.append`；`item/reasoning/*` → `thinking.append`；`item/commandExecution/*` & `item/fileChange/*` & `item/mcpToolCall/*` → `tool.call` + `tool.output.delta` + `tool.result`；`thread/tokenUsage/updated` → `run.usage`。
- **Base URL 校验**：自定义 `apiBaseUrl` 时校验兼容 Codex Responses 协议，拒绝已知的 Chat Completions-only 域名（如 `api.deepseek.com`）并提示改用 `custom` adapter。

### 5.2 Claude Code (`claude-code-cli`)

- **运行方式**：通过 Node SDK Bridge 调用 `@anthropic-ai/claude-agent-sdk` 的 `query()`，驱动本机 `claude` CLI（支持用户自定义 `binaryPath`、环境变量与 `CLAUDE_CONFIG_DIR` 隔离/继承开关）。
- **复用本机登录态**：Claude Code CLI 在探测和每次运行前读取用户 `settings.json` 的 `env`，仅继承 Anthropic 认证、服务地址和模型映射。独立隔离、显式密钥或单独指定连接配置时跳过继承。自定义地址要求 HTTPS 或本机 HTTP，并须配套认证。继承的密钥不写入 AgentHub 数据库。CC Switch 切换后，运行器按新配置选择进程与会话，打开工作流模型菜单会重新探测。节点显式指定的模型仍优先。
- **协议映射**：
  - `permissionMode` 与 AgentHub 审批模式映射：
    - `ask` → `default` + `canUseTool` 回调挂起至 `HitlApprovalService`；
    - `auto` → `acceptEdits` + 对高危 Bash/写盘走 `canUseTool` → `HitlApprovalService`（Auto-LLM 审核）；
    - `full` → `bypassPermissions`（仅在 `local` 模式且用户显式选择 `full` 时允许，黑名单仍作为硬底线校验）。
  - `AskUserQuestion` 工具拦截 → 转发至 AgentHub `PendingQuestion` 弹窗，返回结构化答案。
  - `mcpServers` 注入 AgentHub Local MCP Server（暴露 `write_artifact`、`deploy_artifact`、`deploy_workspace`、`delegate_task`）。
  - `resume: native_thread_id` 实现跨轮次续聊；`forkSession` 实现分叉；`AbortController` 实现中止；流式 `SDKAssistantMessage` / `stream_event` 映射为 `text.append`、`thinking.append`、`tool.call`、`tool.result`；`SDKResultMessage` 产出精确 token/cache 用量。
  - Subagent（Task / Agent tool）消息映射为 `provider.subagent.*` 事件。

### 5.3 共享 ACP 引擎 (`antigravity` / `fx` / `kiro` / `acp-registry`)

参考 `t3code` 的 `packages/effect-acp` + `packages/provider-acp`，在 Python 后端实现一套通用 **ACP（Agent Client Protocol）JSON-RPC 2.0 over stdio** 客户端：

- **标准握手与会话**：`initialize` → `authenticate`（按需）→ `session/new` 或 `session/load` → `session/prompt` / `session/cancel` / `session/set_mode` / `session/set_config_option`。
- **Client 回调能力**：
  - `session/request_permission` → 接入 `HitlApprovalService`（按 `ask`/`auto`/`full` 与策略决定自动批准或挂起等人工审批）；
  - `fs/read_text_file`、`fs/write_text_file` → **必须经过 AgentHub `LocalSandbox` 路径安全与沙箱配额校验**；
  - `terminal/create`、`terminal/output`、`terminal/wait_for_exit`、`terminal/kill`、`terminal/release` → 接入 AgentHub `CommandScope` 与双平台命令黑名单；
  - `session/update` 通知：`agent_message_chunk`、`agent_thought_chunk`、`tool_call`、`tool_call_update`、`plan`、`available_commands_update`、`current_mode_update`、`config_option_update` → 翻译为 AgentHub `StreamEvent`。
- **MCP over ACP**：通过 `session/new` 的 `mcpServers` 字段（支持 stdio / HTTP 传输）注入 AgentHub Local MCP Server。
- **四个 Flavor 扩展**：
  - **Antigravity**：支持 profile 目录管理、OAuth/API Key 认证、思考等级与模式配置、托管 CLI 下载与版本校验、子任务投影。
  - **Fx**：支持 `fx.steer` 活跃插话、effort/model config option、子 Agent `run`/`message` 投影。
  - **Kiro**：支持 `_session/steer`、`_kiro/session/compact`、`_meta.kiro.messageId` 轮次分叉、autopilot/agent/effort config option。
  - **ACP Registry**：
    - 拉取并缓存官方 Registry 索引（`https://cdn.agentclientprotocol.com/registry/v1/latest/registry.json`，5 分钟 TTL，上限 1MB）；
    - 支持三种分发方式的托管准备（prepare）与卸载（uninstall）：
      1. `npx`（必须精确版本号，如 `pkg@1.2.3`）
      2. `uvx`（必须精确版本号）
      3. 平台归档（`tar`/`zip`，强制校验 SHA-256，解压至 `.agenthub-data/providers/acp-managed/<agentId>/<version>/`）
    - 支持用户直接填写自定义 ACP 命令 + 参数 + 环境变量；
    - 内置 `claude-acp` / `copilot-acp` / `devin-acp` / `droid-acp` / `kimi-acp` / `omp-acp` / `opencode-acp` / `mistral-vibe` 的兼容修正逻辑。

阶段 2 的后端配置使用以下字段和端点。

- ACP Registry 实例使用 `config.acpAgentId` 和 `config.acpVersion` 绑定已准备的版本，或使用 `config.acpCommand`、`config.launchArgs` 和实例 `env` 启动自定义 CLI。
- `POST /api/providers/acp-registry/prepare` 接受 `agentId`、可选 `version` 和 `distribution`。归档在准备时下载并校验。npm 和 uv 包在首次运行时由固定版本启动器获取，缓存位于该托管版本目录。卸载使用 `DELETE /api/providers/acp-registry/uninstall?agentId=…&version=…`。
- Antigravity 可使用本机 `agy`、自定义 `config.binaryPath`，或使用 `POST /api/providers/antigravity/prepare` 准备的 `config.acpVersion`。`GET /api/providers/antigravity/release` 返回可用版本，托管安装校验厂商清单的 SHA-512。
- Antigravity 的 CLI 登录与 ACP 运行使用同一实例 profile。用量查询把该 profile 的 OAuth 凭据放入独立 CLI 命令所需的临时目录，并在查询结束后清理。
- ACP 进程随单轮 MCP 凭据一起回收。下一轮按协商能力使用已有原生会话 ID 恢复。有原生扩展声明时启用对应操作。

### 5.4 OpenCode (`opencode`)

- **运行方式**：按 workspace/实例拉起或复用 `opencode serve --port <ephemeral>` 本地服务（由 `OpenCodeServerLedger` 管理进程与端口归属，退出时回收）。
- **协议**：原生 Python `httpx` 调用 OpenCode HTTP API + 订阅 `/event` SSE 流（优先 v2 端点，自动探测回退 v1）。
- **能力映射**：
  - 会话创建/续聊/分叉/压缩/中止（`POST /session/:id/prompt_async`、`/abort`、`/fork`、`/summarize`）；
  - 权限请求事件 `permission.asked` → `HitlApprovalService` → `POST /permission/:id/reply`；
  - 问题请求事件 `question.asked` → `PendingQuestion`（`ask_user`）→ `POST /question/:id/reply`；
  - MCP Server 配置通过 OpenCode config/env 注入。

### 5.5 Pi (`pi`)

- **运行方式**：原生 Python `asyncio.create_subprocess_exec` 启动 `<binaryPath|pi> --mode rpc`（严格按 `\n` 拆帧，避免 Unicode 行分隔符破坏 JSON）。
- **能力映射**：
  - `get_available_models` 动态获取 `provider/modelId` 列表；
  - `prompt` / `steer` / `abort` / `compact` RPC 命令；
  - 通过临时扩展脚本注入 AgentHub MCP 工具与文件变更钩子（参考 `t3code` `packages/provider-pi/src/server/mcpInjection.ts`）；
  - 解析 `PI_SUBAGENT_ASYNC_JSON:` 前缀投影子 Agent 活动。

### 5.6 Cursor (`cursor`) 与 Muse (`muse`)

- **运行方式**：通过统一 **Node.js SDK Bridge**（`scripts/provider-bridge/`）分别封装 `@cursor/sdk` 与 `@muse-code/sdk`（`spawnMspConnection`）。
- **Cursor**：支持模型选择、workspace MCP Server 注入、Skills 发现（`@skill` / `/skill`）、权限审批、线程回滚、子 Agent 投影与限额错误识别。
- **Muse**：支持 MSP 协议会话与轮次控制、审批模式与权限配置、reasoning effort、Todo/Plan 进度、子 Agent 投影与用量读取。

---

## 6. Node.js SDK Bridge 协议设计

为避免在 FastAPI 中重复维护私有 SDK 协议，引入轻量级 **Node.js SDK Bridge**（`scripts/provider-bridge/`）：

- **通信协议**：单行 JSON-RPC 2.0（NDJSON over stdio），Python L2 作为 Client，Node Worker 作为 Server。
- **生命周期**：按需懒启动（未启用 Cursor / Muse / Claude CLI 时不启动任何 Node 子进程）；通过 `CommandScope` 绑定生命周期，支持优雅关闭与超时强杀。
- **核心 RPC 方法**：
  - `driver.probe(driverKind, config, cwd)` → `ProviderSnapshot`
  - `session.open(driverKind, config, cwd, mcpConfig)` → `{ sessionId, capabilities }`
  - `thread.ensure / resume / fork / rollback / compact`
  - `turn.start / steer / interrupt`
  - 反向请求（Node → Python）：`runtime.approvalRequest`、`runtime.userQuestion`
  - 单向通知（Node → Python）：`runtime.event`（直接映射为规范化事件，由 Python L2 翻译为 `StreamEvent`）
- **安全约束**：Node Bridge 不直接访问 AgentHub SQLite 数据库；所有凭据仅通过初始化 RPC 或受控环境变量传递，日志自动脱敏。

---

## 7. AgentHub 本地 MCP Server（让外部 Agent 使用 AgentHub 工具）

外部 Coding Agent（Codex、Claude Code、Cursor、ACP 等）本身自带文件读写与终端工具，但不天然认识 AgentHub 的产物卡片、部署流与群聊编排。

L3 新增 `AgentHubLocalMcpServer`（支持 stdio shim 与本机 loopback HTTP+SSE，绑定单次 run 作用域 token）：
- **白名单暴露工具**（仅暴露 AgentHub 专有能力，不与外部 Agent 自身文件/终端工具重复冲突）：
  1. `write_artifact` / `read_artifact`：让外部 Agent 产出可内联预览的 `web_app` / `document` / `ppt` / `diagram` / `image` Artifact；
  2. `deploy_artifact` / `deploy_workspace`：让外部 Agent 触发 AgentHub 本地静态发布或预览部署；
  3. `ask_user`：当外部 Agent 无原生提问协议时提供统一结构化提问；
  4. `delegate_task`（仅当该外部 Agent 担任群聊 Orchestrator / 主 Agent 且 `can_delegate=True` 时暴露）：允许外部 Agent（例如 Codex 或 Claude Code）担任群聊项目经理，向群里其他 Agent 委派子任务！
- **结果回流**：MCP 工具返回 `artifactId` 或 `DeployStatusRecord` 时，L2 统一产出 `artifact.create` / `deploy.status` 事件，复用 AgentHub 现有卡片渲染。

---

## 8. 数据模型与持久化变更（L1 SQLite）

### 8.1 新增 `provider_instances` 表

```sql
CREATE TABLE IF NOT EXISTS provider_instances (
    id TEXT PRIMARY KEY,                    -- pi_<nanoid>
    driver_kind TEXT NOT NULL,              -- 'codex' | 'claude-code-cli' | 'cursor' | ...
    display_name TEXT NOT NULL,
    accent_color TEXT,
    enabled INTEGER NOT NULL DEFAULT 1,
    config_json TEXT NOT NULL DEFAULT '{}', -- binaryPath, launchArgs, homeMode('isolated'|'inherit_user'), homePath, apiBaseUrl, acpAgentId, acpCommand, ...
    env_json TEXT NOT NULL DEFAULT '{}',    -- 自定义环境变量（脱敏展示）
    api_key TEXT,                           -- 实例级 API Key（可选）
    last_snapshot_json TEXT,                -- 最近一次探针快照缓存
    last_probed_at INTEGER,
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_provider_instances_kind ON provider_instances(driver_kind);
```

### 8.2 新增 `provider_sessions` 表

Spec 24 将会话绑定的唯一键扩展为 `(conversation_id, agent_id, provider_instance_id, session_scope_key)`。普通对话延续 `conversation` scope，工作流节点默认使用 `wf:<workflowRunId>:<nodeId>`。进程租约和复用缓存与数据库绑定使用相同 scope。

Bot 聊天与 Bot 群聊使用 `bot:<botId>` scope 隔离同一底层 Agent 承载的不同 Bot。`ExternalSessionManager._open` 将 `AdapterInput.bot_context`（`botId`、`revision`、`soulHash`、`memoryGranted`、`memoryHash`、`modelId`、`entryKind`）纳入 `continuation_key` 计算并在 `runtime_options_json._botDelivery` 记录送达版本；身份、模型、记忆正文或授权变化时自动断开旧原生线程并按入口历史新建线程，禁止复用携带旧授权或旧记忆的线程。

记录每个 `(conversation_id, agent_id)` 在外部 Provider 侧的原生会话句柄，实现多轮续聊、跨重启恢复、回滚与分叉：

```sql
CREATE TABLE IF NOT EXISTS provider_sessions (
    id TEXT PRIMARY KEY,                    -- ps_<nanoid>
    conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    agent_id TEXT NOT NULL REFERENCES agents(id) ON DELETE CASCADE,
    provider_instance_id TEXT NOT NULL REFERENCES provider_instances(id) ON DELETE CASCADE,
    driver_kind TEXT NOT NULL,
    continuation_key TEXT NOT NULL,         -- 账号/配置隔离键，变更时禁止错误复用旧会话
    native_thread_id TEXT NOT NULL,         -- Codex threadId / Claude session_id / ACP sessionId / OpenCode sessionId ...
    last_native_turn_id TEXT,
    model_id TEXT,
    runtime_options_json TEXT NOT NULL DEFAULT '{}', -- effort, mode, thinking 等
    workspace_cwd TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'active',  -- 'active' | 'archived' | 'invalidated'
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL,
    session_scope_key TEXT NOT NULL DEFAULT 'conversation',
    UNIQUE (conversation_id, agent_id, provider_instance_id, session_scope_key)
);
CREATE INDEX IF NOT EXISTS idx_provider_sessions_conv ON provider_sessions(conversation_id);
```

### 8.3 `agents` 表扩展列（向后兼容迁移）

- `provider_instance_id TEXT REFERENCES provider_instances(id) ON DELETE SET NULL`：当 `adapter_name = 'external'`（或指向具体外部 driver）时绑定对应 Provider 实例；
- `provider_options_json TEXT NOT NULL DEFAULT '{}'`：Agent 级别的默认选项（如 `reasoningEffort`、`interactionMode`、`acpMode`）。

### 8.4 `StreamEvent` 增量扩展（遵守 Spec 02）

现有事件（`message.start/end`、`part.start/delta`、`tool.call/result`、`tool.output.delta`、`tool.approval.pending/resolved`、`question.pending/resolved`、`artifact.create`、`deploy.status`、`run.usage`）全部复用，仅新增以下事件用于外部 Provider 特有状态：

- `provider.status.updated`：`{ instanceId, snapshot: ProviderSnapshot }`（探针/登录/安装状态变更实时推送）
- `provider.session.bound`：`{ conversationId, agentId, runId, providerInstanceId, driverKind, nativeThreadId }`（L2 通知 L3 持久化外部会话句柄，不越层写 DB）
- `provider.subagent.updated`：`{ conversationId, runId, subagentId, title, status: 'running'|'completed'|'failed'|'cancelled', summary? }`（外部 Agent 内部子任务状态卡片）
- `provider.plan.updated`：`{ conversationId, runId, steps: Array<{ id, title, status: 'pending'|'in_progress'|'completed'|'failed' }> }`（Codex / ACP / Muse / Claude 内部计划进度）

---

## 9. 安全与沙箱边界（CLAUDE.md §5 专项说明）

外部 Coding Agent 运行时是独立子进程，其内部工具执行模型与 AgentHub 内置 `LocalSandbox` 存在本质差异，必须在规格中明确安全边界：

1. **Workspace 路径校验（硬前置）**：
   - 无论何种模式，启动外部 Agent 前必须由 L3 校验 `effective_cwd`（`isPathSafe`），拒绝敏感系统目录（`~/.ssh`、`/etc`、`C:\Windows` 等）。
2. **Sandbox 模式 vs Local 模式策略**：
   - **Local 模式**：外部 Agent 直接以 `workspace.boundPath` 为 `cwd` 运行；通过各 Provider 原生审批钩子（Codex approvalPolicy、Claude `canUseTool`、ACP `request_permission`、OpenCode permission、Cursor/Muse approval）接入 AgentHub `ask` / `auto` / `full` 审批模式。
   - **Sandbox 模式**：外部 Agent 的 `cwd` 指向 `.agenthub-data/workspaces/<conv_id>/`。外部 CLI（如 Codex / Claude Code / Cursor 等）自行执行文件写入与命令时，无法被 AgentHub 应用层强制限制 100MB/1000 文件配额；凡支持原生只读/受限沙箱的 Provider（如 Codex `workspace-write`/`read-only`、ACP client `fs/*` & `terminal/*`），均自动开启最严格的 workspace 约束，**不在前端界面额外弹出提示**。
3. **环境变量脱敏**：
   - 遵循 `backend/app/services/env_policy.py`：剥离与当前 Provider 无关的宿主 API Key（例如启动 Codex 时不透传 `ANTHROPIC_API_KEY`、`DEEPSEEK_API_KEY` 等）。
   - 仅注入该 Provider 实例显式配置的 `env_json`、认证变量与系统运行必需变量（`PATH`、证书变量、`LANG` 等）。
4. **ACP Registry 托管安装安全**：
   - `npx` / `uvx` 包名必须带精确版本号（禁止 `@latest` 浮动执行）；
   - 二进制归档必须校验 SHA-256 并防 Zip-Slip / Tar 路径穿越；
   - 下载与安装过程受超时和最大字节数限制（参考 `t3code` `AcpRegistrySupport.ts`）。
5. **进程树清理**：
   - 所有外部 CLI 子进程与 Node Bridge Worker 均纳入 `CommandScope` 管理；run 中止、会话删除、或后端退出时，Windows 使用 `taskkill /T /F`（或 Job Object），POSIX 使用 `os.killpg`，杜绝僵尸进程。

---

## 10. 后端 REST API 设计（FastAPI）

- `GET /api/providers/drivers` — 列出全部内置 Driver 元数据与默认配置 schema
- `GET /api/providers/instances` — 列出已配置的 Provider 实例及缓存快照
- `POST /api/providers/instances` / `PATCH /api/providers/instances/{id}` / `DELETE /api/providers/instances/{id}` — 多实例 CRUD
- `POST /api/providers/instances/{id}/probe` — 立即触发健康/模型/技能探测（可传 `cwd`）
- `POST /api/providers/instances/{id}/auth/start` & `/auth/complete` — 启动/完成登录认证流（OAuth 回调 / Device Code / CLI 登录指引）
- `GET /api/providers/instances/{id}/usage` — 读取当前用量限额
- `GET /api/providers/acp-registry/search?q=...` — 搜索官方 ACP Registry
- `POST /api/providers/acp-registry/prepare` / `DELETE /api/providers/acp-registry/uninstall` — 托管安装/卸载 ACP Agent
- `POST /api/conversations/{id}/agents/{agentId}/session/compact|rollback|fork` — 触发外部会话压缩/回滚/分叉

> 前端交互与界面效果暂不纳入本文档，待后续按用户要求补充。

---

## 11. 已确认架构决策（CLAUDE.md §6.2）

以下 5 项决策均已确认并锁定：

1. **新增依赖**：允许在 `scripts/provider-bridge/` 引入 `@anthropic-ai/claude-agent-sdk`、`@cursor/sdk`、`@muse-code/sdk`（未安装对应 CLI 时优雅降级为 `not_installed`，不影响主服务启动）。Python 后端复用现有 `httpx` / `asyncio` / `pydantic` 实现 Codex、ACP、OpenCode、Pi 协议。
2. **Claude Code 既有 Adapter 定位（方案 A）**：保留现有 `claude-code`（纯 Python Anthropic Messages API），新增 `claude-code-cli` 作为外部 Claude Code CLI Provider，两者共存互不破坏现有配置。
3. **Provider 本机登录态默认值**：新建实例默认 `homeMode = 'inherit_user'`（开箱复用本机已登录 CLI 凭据；Codex 仅通过 shadow 目录复制 `auth.json`，继续隔离 `config.toml` 与会话），同时支持在实例设置里切换 `isolated`（或在填写实例级 `apiKey` 时自动隔离凭据）用于多账号与独立 Key 场景。
4. **Sandbox 模式下的外部 CLI 限制**：`sandbox` 模式下外部 CLI 自身工具无法强制执行 AgentHub 100MB/1000 文件配额，系统自动开启外部 Provider 原生 workspace 限制策略，**不在 UI 中额外展示提示**。
5. **分阶段交付节奏**：按 [tasks.md](../../openspec/changes/add-external-agent-providers/tasks.md) 的 4 个 Phase 推进：
   - **Phase 1**：L1/L3 基础骨架（`provider_instances` / `provider_sessions` / `ExternalSessionManager` / `AgentHubLocalMcpServer`）+ **Codex** + **Claude Code CLI**；
   - **Phase 2**：共享 **ACP 引擎** + **Antigravity** + **Fx** + **Kiro** + **ACP Registry**；
   - **Phase 3**：**OpenCode** + **Pi** + **Cursor** + **Muse**；
   - **Phase 4**：共享类型与全量测试验证（前端界面效果待后续另行定义）。
