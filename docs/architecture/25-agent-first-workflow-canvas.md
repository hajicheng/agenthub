# 25 · Agent-First 无限画布编排、节点级模型/推理程度配置与全局工作流复用

> **Status**：Implemented（Phase A–C 已落地）
> **前置规格**：[`24-workflow-orchestration.md`](./24-workflow-orchestration.md)（Phase 0–3 已落地）、[`22-external-agent-providers.md`](./22-external-agent-providers.md)、[`10-agent-builder.md`](./10-agent-builder.md)
> **架构约定**：严格遵循 [`CLAUDE.md`](../../CLAUDE.md) 五层分层、安全护栏与单向数据流

---

## 1. 背景、定位与范围边界

### 1.1 问题背景

Spec 24 已完成后端 DAG 编排引擎（`WorkflowEngine`）、全站 WebSocket 通信、单步调试、Worktree 隔离、人工审批、本地脚本、循环与子工作流等核心执行能力。但当前画布交互仍偏向传统节点编排器（Dify / n8n 风格）：

1. **交互心智错位**：右键画布弹出的是 8 种抽象节点类型（开始触发、Agent 执行、条件分支、输出汇总……），而非用户本机已安装的 Coding Agent；每次放一个 Agent 都要先放通用 `Agent 执行` 节点，再去右侧面板选 Agent。
2. **无法按节点定制模型与推理程度**：同一个本机 Agent（如 Codex、Claude Code）在不同环节需要不同配置——例如「架构设计 / Code Review」节点用 `gpt-5.4` + `high`，「快速写单测 / 格式化」节点用 `gpt-5.4-mini` + `low`。当前只能在全局 Agent 层面配置，节点级不支持覆盖 `modelId` 与 `reasoningEffort`。
3. **强制 `start` / `output` 拖慢编排**：只想让 `Claude Code → Codex → DSH` 串联协作，却必须额外放置并连接 `start` 和 `output` 节点才能运行。
4. **新建对话与工作流脱节**：用户编排好一套主力多 Agent 流水线后，每次新建对话都需要手动再绑定一次，缺少「全局默认编排 + 新建对话自动复用」闭环。

### 1.2 核心定位

把 AgentHub 编排画布重构为 **Agent-First 无限画布**：

- **画布主角是本机外部 Agent**：右键直接列出全部本机 Coding Agent（带品牌 SVG Logo），点一下即在画布落卡；节点卡片本身保持极简清爽。
- **MVLand 风格底部弹出配置浮层**：点击选中某个 Agent 节点后，在节点正下方弹出悬浮编辑面板（含任务指令输入框 + 模型选择胶囊 + 推理/思考程度胶囊 + 单步运行按钮），无需为每种模型+程度组合重复创建多个 Agent。
- **零样板直连即跑**：支持纯 Agent 节点直接连线（`A → B → C` 或扇出/扇入）并立即运行，不再强制放置 `start` / `output`（同时 100% 向下兼容已有工作流）。
- **全局编排库 + 全局默认编排 + 新建对话即复用**：编排保存在全局库中，支持设为「全局默认编排」；新建对话默认复用该编排，同时保持每次会话的 Workspace 与原生 CLI 线程完全隔离。

### 1.3 本期明确不做（Out of Scope）

| 暂不做项 | 原因与预留方式 |
|---|---|
| **内置 / 自建 LLM Agent 进入右键菜单** | 本期聚焦本机外部 Agent 编排；内置/自建 Agent 留作后续拓展分组，已有含内置 Agent 的工作流保持 100% 兼容可运行。 |
| **改造底部工具条（`workflow-toolbelt.tsx`）** | 保持现有工具条不动，避免干扰既有缩放/视角/撤销重做操作习惯。 |
| **新增第三方前端画布/状态库依赖** | 继续复用现有 `@xyflow/react`、`zustand`、`zod`、`lucide-react` 与 shadcn/ui。 |
| **工作流模板市场 / 多人协同编辑** | 后续独立规格规划。 |

---

## 2. 本机外部 Agent 目录与绑定模型

### 2.1 何为「本机外部 Agent」

对齐 [`backend/app/services/provider_instances.py`](../../backend/app/services/provider_instances.py) 中的 `DriverKind`，本期右键画布菜单仅展示 **本地外部 Provider 驱动** 对应的 Agent：

```ts
export const EXTERNAL_DRIVER_KINDS = [
  'codex',
  'claude-code-cli',
  'workbuddy',
  'deepseek-harness',
  'opencode',
  'cursor',
  'pi',
  'muse',
  'antigravity',
  'fx',
  'kiro',
  'acp-registry',
] as const
```

> 过滤规则：
> - **包含**：已启用的 `provider_instances`（`enabled = true`），以及已绑定外部驱动的 `agents`（`providerInstanceId != null` 或 `adapterName` 属于 `EXTERNAL_DRIVER_KINDS`）。
> - **排除（本期）**：`isBuiltin = true` 的内置角色（如 `ag_orchestrator`、`ag_designer`）和 `adapterName in ('custom', 'mock', 'claude-code')` 的自建/内置 Agent。

### 2.2 `provider_instance` 与 `agent` 的零摩擦绑定策略

当前系统中，用户在「Provider 设置」里配置好了 Codex / Claude Code / DSH 等 `provider_instances`，但不一定为每个实例都手动创建了对应的 `agents` 行；另一方面，后端执行引擎（`WorkflowEngine` / `AgentRunner` / `provider_sessions`）需要有效的 `agent_id` 外键。

**设计决策：画布右键展示统一「本机外部 Agent 目录」，点击未绑定 `agent` 行的实例时自动按需落库（幂等 `ensure-agent`）**：

1. **目录合并规则**（在 WS `init` 快照的 `externalCatalog` 与 REST `GET /api/providers` 中提供）：
   - 对每个 `enabled = true` 的 `provider_instance`：
     - 若存在已绑定该 `provider_instance_id` 的 `agents` 记录，关联显示（若一个实例被多个自定义名字的外部 Agent 引用，则全部列出，标注其所属实例与驱动类型）。
     - 若尚无任何 `agents` 记录绑定该实例，仍作为可选项出现在右键菜单中（`agentId: null, providerInstanceId: instance.id`）。
2. **落卡时自动绑定**：
   - 若菜单项已有 `agentId`：直接创建 `kind: 'agent'` 节点，填入 `agentId`、`providerInstanceId`、默认 `modelId` 与默认 `providerOptions`。
   - 若菜单项尚无 `agentId`：前端调用新接口 `POST /api/providers/{instance_id}/ensure-agent`（幂等，按 `provider_instance_id` 查找首个外部 Agent；若无则自动创建一个对应名称、头像、`adapter_name = 'external'`、`provider_instance_id = instance_id` 的 Agent 行并返回），随后落卡。
   - **好处**：用户装好本机 CLI 并完成 Provider 探测后，打开画布右键就能直接拖出 Codex / Claude Code / DSH 卡片，无需先去 Agent 管理页重复建档；且一个 Codex Agent 可在画布放 N 张卡，每张卡独立配模型与推理程度。

---

## 3. 节点级运行时配置（模型、推理程度与驱动选项）

### 3.1 数据结构扩展

#### 前端 Schema（[`src/lib/workflow-model.ts`](../../src/lib/workflow-model.ts)）

在 `WorkflowNodeData` 与 `workflowNodeDataSchema` 中为 `kind === 'agent'` 新增以下**可选**覆盖字段（不填时回退到 Agent / Provider 默认值，100% 向下兼容旧图）：

```ts
export interface WorkflowNodeProviderOptions {
  /** 推理 / 思考程度，如 'off' | 'minimal' | 'low' | 'medium' | 'high' | 'xhigh' | 'max' */
  reasoningEffort?: string | null
  /** ACP / 驱动交互模式（如 'code' | 'plan' | 'ask' 等，依 provider configOptions 动态提供） */
  interactionMode?: string | null
  /** 透传给 ACP session/set_config_option 的其他动态选项（key 为 configId） */
  acpConfig?: Record<string, string>
}

export interface WorkflowNodeData extends Record<string, unknown> {
  // ...既有字段保持不变
  agentId?: string | null
  /** 冗余记录绑定的 provider 实例 ID，便于快速匹配 providerSnapshots 与 UI 渲染 */
  providerInstanceId?: string | null
  /** 节点级模型覆盖；为空/null 时沿用 Agent 默认 modelId 或 Provider 默认模型 */
  modelId?: string | null
  /** 节点级运行时参数覆盖（与 agent.providerOptions 浅合并，节点级优先） */
  providerOptions?: WorkflowNodeProviderOptions | null
  /** 节点级审批模式覆盖；为空/null 时继承当前会话 conversations.approval_mode */
  approvalMode?: 'ask' | 'auto' | 'full' | null
}
```

#### 后端 Pydantic Schema（[`backend/app/workflow/graph_validator.py`](../../backend/app/workflow/graph_validator.py)）

```python
class NodeProviderOptions(BaseModel):
    model_config = ConfigDict(extra='forbid')
    reasoningEffort: str | None = Field(default=None, max_length=64)
    interactionMode: str | None = Field(default=None, max_length=64)
    acpConfig: dict[str, str] = Field(default_factory=dict)

class NodeData(BaseModel):
    # ...既有字段保持不变
    providerInstanceId: str | None = Field(default=None, max_length=128)
    modelId: str | None = Field(default=None, max_length=200)
    providerOptions: NodeProviderOptions | None = None
    approvalMode: Literal['ask', 'auto', 'full'] | None = None
```

校验规则（`Plan.__init__`）：
- 非 `agent` 节点若设置了 `modelId`、`providerOptions`、`approvalMode` 或 `providerInstanceId`，抛出明确 `ValueError`。
- `acpConfig` 键数量上限 16，键值均限制长度 ≤ 128，防止异常大 payload 注入。

### 3.2 各外部驱动的模型与推理程度能力矩阵

经核查现有驱动代码，各驱动对 `model` 与 `reasoningEffort` 的**探测（Probe）**与**执行透传（Runtime）**现状及本期补齐清单如下：

| 驱动 (`driverKind`) | 模型探测 | 推理程度探测 (`effortLevels`) | 运行时透传状态 | 本期改动 |
|---|---|---|---|---|
| **Codex** (`codex`) | `model/list`（已有） | `drivers.py:114` 当前未提取 `supportedReasoningEfforts` | `adapter.py:155` 已传 `turn/start.effort` | 在 `CodexDriver.probe` 中提取 `supportedReasoningEfforts`（映射为 `effortLevels`）与 `defaultReasoningEffort`；若返回缺失，按推理模型兜底 `['low', 'medium', 'high', 'xhigh']`。 |
| **Claude Code CLI** (`claude-code-cli`) | `q.supportedModels()`（已有） | `worker.mjs:99` 当前仅返回 `id/name` | `adapter.py:169` + `worker.mjs:55` 已传 `options.effort` | 在 `worker.mjs` `driver.probe` 中透传 SDK 返回的 `supportedEffortLevels` / `supportsEffort`；若 SDK 未显式返回，对支持推理的 Claude 模型提供标准档位 `['low', 'medium', 'high', 'max']`。 |
| **ACP 驱动** (`workbuddy` / `deepseek-harness` / `antigravity` / `fx` / `kiro` / `acp-registry`) | `availableModels` 或 `configOptions[category=model]`（已有） | `acp.py:147` 已返回 `configOptions` | `acp.py:211-225` 已将 `reasoningEffort` 映射到 `thought_level` / `thinking` / `effort` / `reasoning_effort` / `effortLevel` / `thoughtLevel` | 1) 在 `AcpDriver.probe` 从 `configOptions` 中解析并回填到 `models[*].effortLevels`（或顶层默认选项）便于统一渲染；<br>2) `AcpSessionRuntime.configure` 补充透传 `options.get("acpConfig")` 中的额外 `configId -> value`（仅限当前 `state.configOptions` 声明的合法 ID）。 |
| **Pi** (`pi`) | `get_available_models`（已有） | `pi.py:434` 已探测 `supportsReasoning` | `pi.py:486-488` 已调 `set_thinking_level` | 当 `supportsReasoning=True` 时，在 `PiDriver.probe` 中填充 `effortLevels: ['off', 'minimal', 'low', 'medium', 'high', 'xhigh']`。 |
| **Muse** (`muse`) | `models/list`（已有） | `muse-worker.mjs:221` 已探测 `supportsReasoning` | `muse-worker.mjs:189` 已传 `reasoningEffort` | 若 `models/list` 返回 `effortLevels` 则直透；否则 `supportsReasoning=true` 时兜底 `['low', 'medium', 'high']`。 |
| **OpenCode** (`opencode`) | `/config/providers`（已有） | 视 OpenCode 模型元数据 `variants` / `reasoning` | `opencode.py:554` 尚未透传 `variant` | 若模型支持 `variants` 或 `reasoningEffort`，在 `prompt_async` 中按 OpenCode API 传递 `variant`；不支持时安全忽略。 |
| **Cursor** (`cursor`) | `cursor.listModels()`（已有） | 视 `@cursor/sdk` 返回 | `cursor-worker.mjs:156` 传 `model` | 能力驱动：若 probe 返回 `effortLevels` 则展示并透传，否则前端隐藏程度下拉框，不显示无效配置。 |

> **关键原则（能力驱动 + 允许手填兜底）**：
> - 前端优先读取 `providerSnapshot.models` 及其 `effortLevels` 和 `configOptions` 渲染下拉框。
> - 当某个本地 CLI 尚未探测（`lastSnapshot == null`）或未返回列表时，模型允许自由输入/留空（表示跟随 CLI 默认），推理程度提供「跟随默认」选项及一键「探测能力」按钮，避免因未 probe 阻塞编排。

### 3.3 后端运行时覆盖链路（关键数据流与线程隔离）

为保证节点级覆盖**安全、可审计、不串线程、不污染全局 Agent 配置**，后端执行链路调整如下：

```mermaid
flowchart LR
  N["WorkflowNodeData<br/>(modelId / providerOptions / approvalMode)"] --> E["WorkflowEngine._execute<br/>写入 input_snapshot_json"]
  E --> R["AgentRunner._execute_simple_run<br/>合并覆盖到 AdapterInput"]
  R --> S["ExternalSessionManager._open<br/>用 inp.provider_options 计算 continuation_key"]
  S --> D["ExternalProviderAdapter<br/>透传 model / effort / approvalMode / acpConfig"]
```

具体改动点：

1. **[`backend/app/workflow/workflow_engine.py`](../../backend/app/workflow/workflow_engine.py) (`_execute`)**：
   - 在写入 `workflow_node_runs.input_snapshot_json` 的 `snapshot` 中增加：
     - `modelId`: `node.data.modelId`（仅非空时）
     - `providerOptions`: `node.data.providerOptions.model_dump(exclude_none=True)`（仅非空时）
     - `approvalMode`: `node.data.approvalMode`（仅非空时）
   - **Fallback 隔离**：当主节点失败触发 `fallbackAgentId` 时，`repo.switch_agent` 必须**清除**主节点的 `modelId`、`providerOptions`、`approvalMode` 覆盖（避免把 Codex 的 `gpt-5` 传给 Claude Code 兜底 Agent）。
2. **[`backend/app/runner/agent_runner.py`](../../backend/app/runner/agent_runner.py) (`_execute_simple_run`)**：
   - 读取 `workflow`（来自 `workflow_node_runs.input_snapshot_json`）：
     - 若 `workflow.get("modelId")` 非空，覆盖 `inp.model_id = workflow["modelId"]`。
     - 合并 `provider_options`：
       ```python
       base_opts = dict(agent.get("providerOptions") or {})
       node_opts = workflow.get("providerOptions") if isinstance(workflow, dict) else None
       if isinstance(node_opts, dict):
           merged = {**base_opts, **{k: v for k, v in node_opts.items() if v is not None}}
           if isinstance(base_opts.get("acpConfig"), dict) and isinstance(node_opts.get("acpConfig"), dict):
               merged["acpConfig"] = {**base_opts["acpConfig"], **node_opts["acpConfig"]}
           inp.provider_options = merged
       else:
           inp.provider_options = base_opts
       ```
     - 若 `workflow.get("approvalMode") in ("ask", "auto", "full")`，覆盖 `inp.approval_mode = workflow["approvalMode"]`。（注：既有安全护栏不变——在 `sandbox` 模式下，各驱动仍强制禁止危险无沙箱提权，如 `worker.mjs:51-53` 的 `!p.sandbox` 约束继续生效。）
3. **[`backend/app/services/external_sessions.py`](../../backend/app/services/external_sessions.py) (`_open` line 80–83)**：
   - **必须修复**：将 `continuation_key` 的计算来源从 `agent.get("providerOptions")` 改为 **`inp.provider_options`**！
   - 否则当同一 Agent 在节点 1 使用 `low`、节点 2 使用 `high`（或用户单步调试修改了节点 `reasoningEffort`）时，会错误命中旧 `continuation_key` 或复用错误配置的进程/会话。
4. **`threadMode = 'reuse'` 约束提示**：
   - 若节点 B 显式配置了 `threadMode: 'reuse'` 且 `reuseFromNodeId = A`，而 B 修改了与 A 不同的 `modelId` / `reasoningEffort`：
     - 对支持会话内切换模型/推理程度的驱动（Codex `turn/start` 每轮可带 `effort`、OpenCode、Pi、Muse、ACP `set_config_option`），按实际 `continuation_key` 行为自动重新建链或切换；前端检查器在检测到 B 复用 A 但切换了模型时给出温和提示「切换模型可能开启新的底层会话线程」。

---

## 4. 纯 Agent 直连执行语义（放开强制 `start` / `output`）

### 4.1 校验规则升级（[`backend/app/workflow/graph_validator.py`](../../backend/app/workflow/graph_validator.py)）

保持对含 `start` / `output` 的存量工作流 **100% 向下兼容**，同时放开纯 Agent 编排限制：

| 场景 | 校验与入口/出口判定规则 |
|---|---|
| 空画布（`len(graph.nodes) == 0`） | 报错：`Workflow graph has no nodes`。 |
| 图中包含 ≥ 1 个 `start` 节点（兼容旧图） | `entry_nodes = {所有 start 节点}`；`start` 节点仍禁止有前驱；其余节点必须能从 `entry_nodes` 可达。 |
| 图中 **无 `start` 节点**（Agent-First 新图） | `entry_nodes = {所有前向入度为 0 的节点}`（不含 `loop` 的 `repeat` 回边）；由于前置拓扑排序已保证无非受控环，有限非空 DAG 必然存在 ≥ 1 个入度为 0 的节点，且所有节点均从 `entry_nodes` 可达。支持多入口节点同时并行启动！ |
| 图中包含 ≥ 1 个 `output` 节点（兼容旧图） | `terminal_nodes = {所有 output 节点}`；按原有逻辑执行 `output` 节点写最终消息或 Artifact。 |
| 图中 **无 `output` 节点**（Agent-First 新图） | `terminal_nodes = {所有前向出度为 0 的节点}`（不含 `loop` 的 `repeat` 回边）；允许直接运行，不报 `Workflow requires start and output nodes`。 |
| `single_node` 单节点调试 | 保持原逻辑：仅校验目标节点本身（无需整图有入口/出口）。 |

### 4.2 执行与上下文传递行为（[`backend/app/workflow/workflow_engine.py`](../../backend/app/workflow/workflow_engine.py)）

1. **入口 Agent 接收用户输入**：
   - 当无 `start` 节点时，入口 Agent 节点的 `incoming` 为空，`upstream` 为 `[]`，`input_data` 为本次触发的运行输入（如 `{"text": "帮我重构登录模块并补充测试"}`）。
   - [`render_prompt`](../../backend/app/workflow/template_eval.py) 已有机制：若节点 `prompt` 未显式写 `{{input.text}}` 且 `upstream` 为空，会自动把 `input_data` 附加上下文注入给该 Agent（需在单元测试中显式验证「空 prompt + 纯 Agent 入口节点」与「自定义角色 prompt + 纯 Agent 入口节点」都能收到 `input.text`）。
2. **中间与下游 Agent 上下文传递**：
   - `Claude Code → Codex`：Codex 节点自动收到上游 Claude Code 的输出（通过 `upstream` 注入或 `{{<nodeId>.text}}` 模板变量），继续在同一个 Workspace（或独立 Worktree）工作。
3. **无 `output` 节点时的结果交付与子工作流聚合**：
   - 每个 Agent 节点在执行时本身就会把完整回复消息与产物（Artifact）写入当前执行会话（`conversation_id`），因此会话聊天流天然可见每一步 Agent 的交付，无需再强塞一个重复的 `output` 节点。
   - **子工作流（`sub_workflow`）适配**：修改 [`workflow_engine.py:590`](../../backend/app/workflow/workflow_engine.py#L590)：
     ```python
     out_ids = [n['id'] for n in child_snap.get('nodes', ()) if (n.get('data') or {}).get('kind') == 'output']
     if not out_ids:
         # 纯 Agent 子工作流：取前向出度为 0 的终结节点输出
         sources = {e['source'] for e in child_snap.get('edges', ()) if e.get('sourceHandle') != 'repeat'}
         out_ids = [n['id'] for n in child_snap.get('nodes', ()) if n['id'] not in sources]
     ```
     这样纯 Agent 编排也可以被其他工作流作为 `sub_workflow` 复用。
4. **新建工作流默认画布**：
   - 新建空白工作流时不再强塞 5 个抽象模板节点（`需求输入 → 条件 → 前后端 → 输出`），改为提供**干净画布 + 居中轻提示**（「右键画布选择本机 Agent 开始编排」+ 快速插入常用本机 Agent 的一行 chips），避免用户每次建图都要先删一堆模板节点。

---

## 5. 全局工作流复用与新建对话闭环

### 5.1 架构决策：全局编排库 + 全局默认编排 + 会话级复用

针对「新建对话是否需要重新编排」的问题，确定采用以下模型：

- **工作流定义（`workflows` 表）属于全局资源**：一次编排，所有对话共享复用。
- **全局默认编排（`app_settings.default_workflow_id`）**：用户可在画布顶栏或工作流列表将任意一条工作流标记为「设为全局默认」；同一时间最多 1 条全局默认工作流（也可取消默认）。
- **新建对话自动预选全局默认编排**：打开 [`NewConversationDialog`](../../src/components/new-conversation-dialog.tsx) 时，自动预选当前全局默认工作流，用户可直接点「创建对话」立即使用，也可在下拉框切换为：
  - 全局默认工作流（带「默认」标签）
  - 其他已保存的工作流
  - **不使用编排（普通对话）**
- **单会话微调机制（Copy-on-Fork）**：在会话内点击打开关联工作流时，提示该工作流被全局复用（展示当前引用会话数或提示「修改将同步影响所有使用该编排的会话」），并提供一键 **「复制为当前会话副本」** 按钮：复制出一份独立工作流并自动改绑当前会话，不影响全局模板。

### 5.2 并发与隔离保证

多个对话同时复用同一个 `workflow_id` 并发运行时，隔离边界完全由 Spec 24 已落地的隔离键保障：

| 隔离维度 | 机制 | 结论 |
|---|---|---|
| **运行实例与上下文** | 每次触发创建独立 `workflow_runs.id`，`context_json` 与 `workflow_node_runs` 按 `workflow_run_id` 隔离 | 互不覆盖 |
| **Workspace 文件系统** | 每个对话拥有独立 `workspaces`（沙箱目录或用户绑定的本地项目目录）；引擎写锁按 `realpath(workspace_path)` 粒度隔离 | 不同项目/沙箱对话完全并行 |
| **外部 CLI 原生线程** | `provider_sessions` 唯一键 `(conversation_id, agent_id, provider_instance_id, session_scope_key)`，其中 `session_scope_key = "wf:{run_id}:{scope_node_id}"` | 绝不串上下文 |
| **全局并发上限** | `app_settings.workflow_agent_limit`（默认 3）通过 `WorkflowEngine._agent_slot` 统一节流 | 保护本机 CPU/内存与 API 限流 |

### 5.3 数据库与 API 增量

1. **SQLite 迁移（[`backend/app/db/bootstrap.py`](../../backend/app/db/bootstrap.py)）**：
   ```sql
   ALTER TABLE app_settings ADD COLUMN default_workflow_id TEXT REFERENCES workflows(id) ON DELETE SET NULL;
   ```
   > `ON DELETE SET NULL` 保证删除默认工作流时自动清空默认引用，不产生悬空 ID。
2. **Settings API（[`backend/app/services/settings_service.py`](../../backend/app/services/settings_service.py) & `routers/settings.py`）**：
   - `GET /api/settings` 返回 `defaultWorkflowId: string | null`。
   - `PATCH /api/settings` 允许更新 `defaultWorkflowId`（校验非空时该 workflow 必须存在，否则 400）。
3. **Workflow API（[`backend/app/routers/workflows.py`](../../backend/app/routers/workflows.py)）**：
   - `GET /api/workflows` 返回的每个 workflow 附带 `isDefault: boolean`（根据 `app_settings.default_workflow_id` 计算）。
   - 新增 `PUT /api/workflows/{workflow_id}/default`（设为全局默认）与 `DELETE /api/workflows/default`（取消全局默认），幂等返回 `{ defaultWorkflowId }`。
   - 新增 `POST /api/workflows/{workflow_id}/duplicate`：可选 body `{ name?, bindConversationId? }`，复制工作流（重置 `webhook_token` / `last_scheduled_at`），若传 `bindConversationId` 则在同事务内绑定该会话，返回新工作流。
4. **Provider Ensure-Agent API（[`backend/app/routers/providers.py`](../../backend/app/routers/providers.py)）**：
   - 新增 `POST /api/providers/{instance_id}/ensure-agent`：若已存在 `provider_instance_id = instance_id` 的外部 Agent 则直接返回，否则创建标准外部 Agent 行并返回 `{ agent }`（状态码 200）。
5. **Create Conversation API（[`backend/app/routers/conversations.py`](../../backend/app/routers/conversations.py)）**：
   - `POST /api/conversations` 扩展接收可选字段 `workflowId?: string | null`：
     - 当传入非空 `workflowId` 时，验证该工作流存在；若前端未传 `agentIds` 或传空数组，自动从工作流中提取引用的 `agentIds`（按 `_collect_agents` 逻辑，至少确保包含工作流内 Agent，并自动决定 `mode = 'group' if len(agents) > 1 else 'single'`）。
     - 将 `workflow_id` 持久化到 `conversations.workflow_id`。
6. **Workflow WS `init` 快照扩展（[`backend/app/workflow/ws_hub.py`](../../backend/app/workflow/ws_hub.py)）**：
   - `availableAgents` 补充字段：`avatar`, `modelId`, `providerOptions`, `isBuiltin`。
   - `providerSnapshots` 补充字段：`driverKind`, `displayName`, `accentColor`, `enabled`, `snapshot`。
   - 顶层补充 `defaultWorkflowId: string | null`。

---

## 6. 无限画布 UI 与交互规格（参考 MVLand 风格）

> 设计原则：延续现有深色画布基调（`#0c0c10` 点阵画布、`#141418` 节点、`#18181d/96` 悬浮层），**不动 `workflow-toolbelt.tsx`**。参考 `mvland-web` 的无限画布交互范式：**右键直出简洁列表（无搜索框）→ 节点卡片本身克制清爽 → 选中节点后在正下方弹出悬浮配置与指令面板**。

### 6.1 本机 Agent Logo 统一组件（`ProviderLogo`）

复用项目已有的 [`public/icons/skills/`](../../public/icons/skills/) 品牌 SVG 资产（参考 [`src/components/skills/TargetIcon.tsx`](../../src/components/skills/TargetIcon.tsx)），抽离可复用的 `<ProviderLogo driverKind={...} acpAgentId={...} size={...} forceDark />`：

| 驱动 / 供应商 | 资产路径 | 深色画布反色 |
|---|---|---|
| `codex` | `/icons/skills/codex.svg` | 是（`invert`） |
| `claude-code-cli` | `/icons/skills/claude.svg` | 否 |
| `workbuddy` | `/icons/skills/workbuddy.svg` | 否 |
| `deepseek-harness` | `/icons/skills/deepseek-harness.svg` | 否 |
| `opencode` | `/icons/skills/opencode.svg` | 否 |
| `cursor` | `/icons/skills/cursor.svg` | 是（`invert`） |
| `pi` | `/icons/skills/pi.svg` | 否 |
| `antigravity` | `/icons/skills/antigravity.svg` | 否 |
| `kiro` | `/icons/skills/kiro.svg` | 是（`invert`） |
| `acp-registry`（按 `acpAgentId` 匹配） | `copilot.svg` / `gemini.svg` / `windsurf.svg` / `hermes.png` / 兜底 `Terminal` | 按资产配置 |
| `muse` / `fx` / 其他未知驱动 | 品牌色圆角徽章 + 清晰单色图标兜底 | — |

> 注意：工作流画布固定为深色背景，即使主应用处于浅色主题，画布内的 monochrome SVG（Codex / Cursor / Kiro）也必须传入 `forceDark` 强制应用 `invert`，避免深底黑图标看不清。

### 6.2 右键画布菜单（[`workflow-context-menu.tsx`](../../src/components/workflow/workflow-context-menu.tsx)）

打开方式：在画布空白处右键点击（保留自动视口边界防溢出定位），**不加搜索框**，直接列出全部本机外部 Agent（带 Logo）：

```text
┌────────────────────────────────────┐
│  添加 Agent                         │
│  [Codex Logo]  Codex            ●  │
│  [Claude Logo] Claude Code      ●  │
│  [DSH Logo]    DeepSeek Harness ●  │
│  [OpenC Logo]  OpenCode         ○  │
│  [Cursor Logo] Cursor           ○  │
│  [Pi Logo]     Pi               ●  │
│  ...（展示全部已启用的本机外部 Agent）│
├────────────────────────────────────┤
│  ▸ 更多节点（条件 / 审批 / 脚本…）   │
├────────────────────────────────────┤
│  ⊞ 自动整理画布                     │
│  ⊡ 自适应视图                       │
└────────────────────────────────────┘
```

交互细节：
1. **无搜索输入框**：列表直观展示全部本机外部 Agent，每行仅保留 **`[Brand Logo]` + `名称` + 右侧极简状态点**（`ready` 绿点、`unauthenticated` 琥珀点、`not_installed` / 未探测 灰点），视觉紧凑干练。
2. **仅展示本机外部 Agent**：排除内置/自建 Agent；若本机尚未配置任何外部 Provider，展示一行引导项「前往配置本机 Agent」跳转设置页。
3. **点击即落卡**：
   - 若已关联 `agentId`：立即在鼠标所在画布坐标生成 `agent` 节点卡片，默认选中该节点（选中后自动在下方弹出 MVLand 风格配置浮层，方便立即写任务、选模型与推理程度）。
   - 若尚未关联 `agentId`：调用 `POST /api/providers/{instanceId}/ensure-agent` 拿到 `agentId` 后落卡并选中。
   - 若该 Provider 处于 `unauthenticated` / `not_installed`：仍允许先落卡编排，卡片上显示轻量橙色提示点，不打断编排节奏。
4. **二级折叠菜单「更多节点」**：默认收起，hover / 点击展开 7 个流程控制节点（条件分支 `condition`、人工审批关卡 `human_gate`、本地脚本 `script`、闭环循环 `loop`、子工作流 `sub_workflow`、开始触发 `start`、输出汇总 `output`）。

### 6.3 极简 Agent 节点卡片 + 下方弹出悬浮配置面板（参考 MVLand `EditPanel`）

参考 `mvland-web` 的 `FlowImageNode` + `GenerationEditPanelHost`（[`ViewportPortal` / `FlowNodePanelAnchor`]）设计，**将「展示态卡片」与「编辑态底部浮层」分离**：

```text
   [Codex Logo] Codex                              ← 节点上方轻量标题行（双击可重命名）
  ┌──────────────────────────────────────────┐
  │                                          │
 ○│  审查架构方案，完成后端 API 并跑通单测…    │○    ← 左右圆点 Handle；卡片本体克制清爽
  │                                          │
  │  gpt-5.4 · high          ● 已完成 14.2s  │     ← 底部只读摘要行（当前模型/程度 + 状态）
  └──────────────────────────────────────────┘
                      │ (选中节点后自动弹出，拖拽时自动隐藏)
                      ▼
  ┌──────────────────────────────────────────────────────┐
  │ 描述该 Agent 要执行的任务，输入 {{ 可引用上游输出。     │
  │                                                      │
  │                                                   0  │
  │                                                      │
  │ [ gpt-5.4 ▾ ]  [ high ▾ ]  [ 审批:继承 ▾ ]      [ ↑ ] │
  └──────────────────────────────────────────────────────┘
```

#### A. 节点卡片本体（[`workflow-node.tsx`](../../src/components/workflow/workflow-node.tsx)）

未选中与选中时均保持视觉干净，不在卡片内部堆叠表单下拉框：
1. **顶部标题区**：品牌 `<ProviderLogo />` + 节点标题（双击可就地重命名）+ hover/选中时右上角极简操作（复制 / 删除 / 打开高级设置）。
2. **卡片主体**：
   - 静止态：展示任务指令摘要（最多 3 行截断；未填写时显示淡色占位「点击配置任务与模型…」）。
   - 运行态：边框出现脉冲呼吸光环 + 入口连线流光动画（[`workflow-edge.tsx`](../../src/components/workflow/workflow-edge.tsx)），主体区域实时滚动展示最新输出/工具调用摘要（取自 `logs[node.id]`）。
   - 审批挂起态（`waiting_approval`）：琥珀色光环 + 卡片底部就地展示「⚠ 等待审批：`命令/工具摘要` · `[拒绝]` `[批准继续]`」，无需切出画布。
   - 失败/过期态：`failed` 红色边框 + 错误单行提示；`stale` 灰色斜纹提示上游已重跑。
3. **卡片底部元信息行**：左侧极简只读文本展示当前生效的 `模型 · 推理程度`（如 `gpt-5.4 · high`，若使用默认则展示 `默认模型`），右侧显示运行状态与耗时/Token（如 `14.2s · 3.8k`）。

#### B. 选中节点下方弹出浮层（新增 `workflow-node-edit-dock.tsx`）

参考 MVLand `GenerationEditPanelHost` + `FlowNodePanelAnchor` 实现机制：

1. **挂载与定位机制**：
   - 挂载在 React Flow 画布内（使用 `@xyflow/react` 的 `<ViewportPortal>` 或 `<NodeToolbar position={Position.Bottom} align="center" offset={14} />`；优先采用视口投影锚点 + `nodrag nopan nowheel` + 高 `z-index`，确保缩放画布时浮层字体与下拉菜单始终保持 1:1 清晰像素，不被其他节点遮挡）。
   - **单选展示，多选/拖拽隐藏**：仅当画布当前恰好选中 1 个 `agent` 节点且未处于拖拽节点状态时弹出；点击画布空白处或按 `Esc` 收起。
   - 浮层内所有交互阻止冒泡到画布 pane（`onPointerDown={(e) => e.stopPropagation()}`），防止在浮层内点下拉或选文字时误触发取消选中。
2. **浮层内部结构（复刻 MVLand 视觉质感）**：
   - 深色圆角面板（`w-[440px] max-w-[90vw] rounded-2xl border border-white/12 bg-[#16161a]/96 p-3 shadow-[0_20px_56px_rgba(0,0,0,0.75)] backdrop-blur-2xl`）。
   - **上半区 · 任务指令输入框**：无多余标签的沉浸式多行 `<textarea>`（placeholder：「描述该 Agent 要执行的任务。输入 `{{` 可引用上游节点输出。」），右下角轻字数提示；300ms 防抖同步 `updateNodeData(id, { prompt })`。
   - **下半区 · 胶囊控制栏（Bottom Pill Bar）**：
     - **模型选择胶囊**（圆角药丸按钮，如 `gpt-5.4 ▾`）：点击向上/向下弹出模型列表 Popover，展示对应 `providerSnapshot.models`（含「默认（继承 Agent）」项，未探测时支持手动输入模型 ID 或一键触发 Probe）。
     - **推理程度选择胶囊**（圆角药丸按钮，如 `high ▾`）：动态读取所选模型/驱动的 `effortLevels`（如 `low` / `medium` / `high` / `xhigh` / `max` +「默认」）；若当前驱动/模型不支持推理程度则自动隐藏，不占空间。
     - **运行模式紧凑胶囊**（如 `审批: 继承 ▾` 或 ACP 交互模式胶囊，按需显示，点击切换 `ask / auto / full` 或 `worktree` 隔离）。
     - **右侧圆形提交/运行按钮**（`size-8 rounded-full bg-white text-black` 带 `ArrowUp` 图标，复刻 MVLand 右下角主按钮）：点击立即以 `node.run` 单步运行当前 Agent 节点；该节点运行中时切换为停止按钮（`Square` 图标）。

### 6.4 右侧检查器退居「高级设置与日志抽屉」（[`workflow-node-inspector.tsx`](../../src/components/workflow/workflow-node-inspector.tsx)）

由于 Agent 节点的日常 80% 配置（任务指令、模型、推理程度、单步运行）已全部收敛到节点下方弹出浮层：

- **点击 Agent 节点默认只弹出下方浮层，不再自动弹出右侧大侧栏挡住画布**！
- 用户可在节点顶部快捷栏或下方浮层点击「⚙ 高级 / 日志」图标，按需展开右侧抽屉查看：
  - 切换绑定外部 Agent & 手动刷新探测（Probe）
  - ACP 动态 `configOptions`（`acpConfig`）、`allowTools`、`workspaceStrategy`（共享 / Git Worktree）、`threadMode`（独立 / 复用上游节点线程）、`timeoutSeconds`、`outputSchema`（JSON Schema 强校验）、`fallbackAgentId`
  - 完整流式日志、Steering 运行中纠偏输入与 Worktree Diff 合并面板
- 点击非 Agent 流程控制节点（`condition` / `human_gate` / `script` / `loop` / `sub_workflow` / `start` / `output`）时，保持原有右侧检查器展开以配置表达式/脚本/选项。

### 6.5 画布顶栏与工作流切换（[`workflow-editor.tsx`](../../src/components/workflow/workflow-editor.tsx)）

在现有顶部栏增量支持：
1. **设为全局默认开关**：星标/「默认编排」切换按钮，点击调用 `PUT /api/workflows/{id}/default` 或 `DELETE /api/workflows/default`。
2. **复制为独立副本**：当从某会话进入全局工作流时，展示「当前为全局复用编排 · 复制为本会话副本」操作按钮。
3. **运行按钮零样板体验**：若画布中只有 Agent 卡片而无 `start` 节点，点击「运行」直接弹出轻量任务输入框即可触发，无需先放 `start` 节点。

### 6.6 新建对话弹窗（[`new-conversation-dialog.tsx`](../../src/components/new-conversation-dialog.tsx)）

在新建对话弹窗中增加「工作流编排」选择区（位于标题/工作区附近，清晰简洁）：

- **选项列表**：
  1. 若存在全局默认工作流：**默认选中** `★ <默认工作流名称>（全局默认）`
  2. 其他已保存工作流列表
  3. `不使用编排（普通对话）`
- **交互联动**：
  - 选中某工作流时，下方展示一条紧凑链路预览条（带 Logo，如 `[Claude] Claude Code (high) → [Codex] Codex (medium)`），并自动关联该工作流的参与 Agent，用户无需再手动勾选一堆 Agent；若想调整编排，提供「在画布中编辑」跳转链接。
  - 切换为「不使用编排（普通对话）」时，完全保留原有的单聊/群聊 Agent 多选体验，零破坏。
- **进入会话后的触发体验**：
  - 会话已绑定 `workflowId` 时，会话顶栏的 [`ConversationWorkflow`](../../src/components/workflow/conversation-workflow.tsx) 按钮显示已绑定工作流名称与快捷运行入口，且在聊天输入框输入 `/workflow <任务>` 即可直接按该编排执行。
  - 可用 `/workflow <名称或 ID> -- <任务>` 显式指定其他编排。以引号开头时，引号内精确匹配已保存编排的名称或 ID 也可指定编排，其余引号文本保留在当前编排的任务中。

---

## 7. 变更文件清单与分阶段实施计划

为确保改动节奏清晰、每阶段都可独立测试验收，建议拆分为 **3 个阶段**：

### Phase A：后端能力与契约升级（模型/程度透传 + 纯 Agent 执行 + 全局默认工作流）

1. **驱动 Probe 与参数透传补齐**：
   - [`backend/app/adapters/external/drivers.py`](../../backend/app/adapters/external/drivers.py)：`CodexDriver.probe` 提取 `effortLevels`（带合理兜底）。
   - [`scripts/provider-bridge/worker.mjs`](../../scripts/provider-bridge/worker.mjs)：Claude Code CLI `driver.probe` 补充 `effortLevels`。
   - [`backend/app/adapters/external/acp.py`](../../backend/app/adapters/external/acp.py)：`AcpDriver.probe` 从 `configOptions` 提取 `effortLevels`；`AcpSessionRuntime.configure` 透传 `acpConfig`。
   - [`backend/app/adapters/external/pi.py`](../../backend/app/adapters/external/pi.py) & [`scripts/provider-bridge/muse-worker.mjs`](../../scripts/provider-bridge/muse-worker.mjs)：基于 `supportsReasoning` 补齐 `effortLevels`。
   - [`backend/app/adapters/external/opencode.py`](../../backend/app/adapters/external/opencode.py)：按能力透传 `variant` / `reasoningEffort`。
2. **节点级覆盖与线程隔离修复**：
   - [`backend/app/workflow/graph_validator.py`](../../backend/app/workflow/graph_validator.py)：`NodeData` 新增 `providerInstanceId` / `modelId` / `providerOptions` / `approvalMode`；放开无 `start`/`output` 的纯 Agent DAG 校验。
   - [`backend/app/workflow/workflow_engine.py`](../../backend/app/workflow/workflow_engine.py)：写入节点覆盖到 `input_snapshot_json`；fallback 清除主节点覆盖；纯 Agent 子工作流输出聚合。
   - [`backend/app/runner/agent_runner.py`](../../backend/app/runner/agent_runner.py)：在 `_execute_simple_run` 应用 `modelId`、`providerOptions`、`approvalMode` 覆盖。
   - [`backend/app/services/external_sessions.py`](../../backend/app/services/external_sessions.py)：`continuation_key` 改用 `inp.provider_options`（修复节点级参数覆盖不区分线程的隐患）。
3. **全局默认编排与自动绑定 API**：
   - [`backend/app/db/bootstrap.py`](../../backend/app/db/bootstrap.py)：`app_settings.default_workflow_id`。
   - [`backend/app/services/settings_service.py`](../../backend/app/services/settings_service.py) & `routers/settings.py`、`routers/workflows.py`、`routers/providers.py`、`routers/conversations.py`：默认工作流读写、复制副本、`ensure-agent`、`POST /api/conversations` 支持 `workflowId`。
   - [`backend/app/workflow/ws_hub.py`](../../backend/app/workflow/ws_hub.py)：扩展 `init` 快照字段。

### Phase B：Agent-First 无限画布交互（Logo 右键菜单 + 极简卡片 + MVLand 风格下方弹出面板）

> 严格约束：**不修改 `src/components/workflow/workflow-toolbelt.tsx`**；**不把内置/自建 Agent 放入右键菜单**；**右键菜单不放搜索框**。

1. [`src/lib/workflow-model.ts`](../../src/lib/workflow-model.ts) & [`src/stores/workflow-store.ts`](../../src/stores/workflow-store.ts) & [`src/lib/ws/workflow-ws-service.ts`](../../src/lib/ws/workflow-ws-service.ts)：
   - 同步新 Zod 字段、`externalCatalog` 派生选择器、`defaultWorkflowId`、空画布默认模板、调用 `ensure-agent` / `set-default` / `duplicate` 的方法、控制右侧高级抽屉按需开关的 `inspectorOpen` 状态。
2. 新增 `src/components/workflow/provider-logo.tsx`（复用 `public/icons/skills/*.svg` 与深色反色规则）。
3. [`src/components/workflow/workflow-context-menu.tsx`](../../src/components/workflow/workflow-context-menu.tsx)：
   - 重构为「全部本机外部 Agent 列表（带品牌 Logo + 状态点，无搜索框）+ 折叠的更多节点二级菜单 + 整理画布/自适应视图」。
4. [`src/components/workflow/workflow-node.tsx`](../../src/components/workflow/workflow-node.tsx) & 新增 `src/components/workflow/workflow-node-edit-dock.tsx` & [`src/components/workflow/workflow-edge.tsx`](../../src/components/workflow/workflow-edge.tsx) & [`src/components/workflow/workflow-canvas.css`](../../src/components/workflow/workflow-canvas.css)：
   - 极简 Agent 卡片（顶部 Logo + 名称、主体摘要/实时运行预览、底部 `模型 · 程度` 只读标签与耗时/状态、审批挂起就地操作条）。
   - 参考 MVLand `GenerationEditPanelHost` 实现 `WorkflowNodeEditDock`：单选 Agent 节点时在节点正下方弹出悬浮面板（沉浸式任务 Prompt 输入框 + 模型胶囊 + 推理程度胶囊 + 审批模式胶囊 + 右侧圆形运行按钮），拖拽节点时自动隐藏。
5. [`src/components/workflow/workflow-node-inspector.tsx`](../../src/components/workflow/workflow-node-inspector.tsx) & [`src/components/workflow/workflow-editor.tsx`](../../src/components/workflow/workflow-editor.tsx)：
   - Agent 节点默认不自动弹右侧大侧栏，改由「高级 / 日志」按钮按需展开；同步节点级模型/推理程度/ACP 配置/审批模式字段；顶栏增加「全局默认」星标与「复制为本会话副本」。

### Phase C：新建对话全局复用与端到端联调测试

1. [`src/components/new-conversation-dialog.tsx`](../../src/components/new-conversation-dialog.tsx) & [`src/lib/api.ts`](../../src/lib/api.ts)：
   - 接入全局默认工作流预选、工作流链路预览、自动填充关联 Agent、切换为「不使用编排（普通对话）」。
2. [`src/components/workflow/conversation-workflow.tsx`](../../src/components/workflow/conversation-workflow.tsx)：
   - 展示当前会话绑定编排及全局复用提示，提供「打开画布」「复制为副本」快捷入口。
3. 补齐前后端单测与回归验证（见 §8）。

---

## 8. 验收标准与测试清单

### 8.1 后端自动化测试（`pytest`）

1. **纯 Agent 直连校验与执行**：
   - 无 `start`/`output` 的单 Agent 节点、链式 `A → B → C`、扇出并行 `A → (B, C) → D` 均可校验通过并成功运行。
   - 入口 Agent 正确收到 `input.text`；下游 Agent 正确收到上游文本与产物。
   - 纯 Agent 工作流作为 `sub_workflow` 被父流调用时，能正确聚合出度为 0 的终结节点输出。
   - 存量含 `start`/`output`、`condition`、`loop`、`human_gate`、`script` 的所有 42 个已有测试 100% 继续通过。
2. **节点级模型与推理程度覆盖**：
   - 同一 `agentId` 在节点 1 配 `modelId: 'gpt-5', reasoningEffort: 'low'`、节点 2 配 `modelId: 'gpt-5', reasoningEffort: 'high'`，验证传入 Adapter 的 `inp.model_id` 与 `inp.provider_options['reasoningEffort']` 严格对应各节点配置，且不修改数据库 `agents` 表原始值。
   - 验证 `ExternalSessionManager` 为不同 `reasoningEffort` 计算出不同的 `continuation_key`。
   - 验证触发 `fallbackAgentId` 时，主节点的 `modelId`/`providerOptions` 覆盖会被清除，不错误透传给兜底 Agent。
   - 验证非 `agent` 节点携带 `modelId`/`providerOptions` 时校验拒绝。
3. **全局默认编排与自动绑定**：
   - `PUT /api/workflows/{id}/default` 与 `DELETE /api/workflows/default` 正常更新 `app_settings.default_workflow_id`，删除默认工作流时自动置空。
   - `POST /api/providers/{instance_id}/ensure-agent` 连续调用两次幂等返回同一个外部 Agent ID。
   - `POST /api/conversations` 传入 `workflowId` 时自动绑定并推导 `agentIds`；两条并发对话复用同一 `workflowId` 执行时 Workspace 与 `provider_sessions` 完全隔离。
   - `POST /api/workflows/{id}/duplicate` 复制副本并重置 `webhook_token`，可选绑定指定会话。

### 8.2 前端自动化测试（`vitest` + `typecheck` + `lint`）

1. `workflowNodeDataSchema` 正确解析/校验新增 `providerInstanceId`、`modelId`、`providerOptions`、`approvalMode`，并兼容不含新字段的旧持久化 JSON。
2. 右键菜单直接渲染全部本机外部 Agent（带品牌 SVG Logo、无搜索框、过滤内置/自建 Agent），且「更多节点」二级菜单展开正常。
3. 选中单个 Agent 节点时在节点正下方弹出 `WorkflowNodeEditDock`，可编辑 Prompt、切换模型/推理程度胶囊并触发单步运行；拖拽节点或取消选中时自动隐藏；无 `effortLevels` 的驱动不显示无效推理程度胶囊；选中 Agent 节点默认不弹出右侧大检查器。
4. `NewConversationDialog` 在存在全局默认工作流时自动预选，且允许一键切换为「不使用编排」。
5. `workflow-toolbelt.tsx` 保持零改动（`git diff` 确认）。
6. `pnpm lint`、`pnpm typecheck`、`pnpm vitest run` 与后端 `pytest` 全部 0 错通过。
