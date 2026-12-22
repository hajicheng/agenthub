# AgentHub 对话 UI 重构与图片多模态全链路开发文档

> **文档目的**：系统性优化 AgentHub 当前略显拥挤、割裂的对话界面（L5 UI + 必要 L4 状态），并彻底打通「前端图片上传/粘贴/拖拽 → 预览/灯箱 → 后端存储与压缩 → 全 Adapter / 外部 Provider / 子 Agent / Workflow 多模态识图」完整闭环。
>
> **参考项目**：
> - **T3 Code**（`D:\project\t3code`）：克制的编辑室级视觉语言、去气泡化阅读栏、安静的 WorkLog 活动流、悬浮毛玻璃 Composer 与吸附式 Banner 栈、内联非阻塞 `ask_user`、客户端图片预压缩与多图拼图灯箱。
> - **Ekko Studio**（`https://github.com/EKKOLearnAI/ekko-studio`）：多 Agent 群聊紧凑身份头与点击头像 `@Agent`、实时思考流光与计时器、丝滑工具组折叠、上下文占用细进度条、粘贴截图自动命名与统一多模态格式转换。
>
> **实施原则**：
> 1. 严格遵守 `CLAUDE.md` 五层架构与 `openspec/specs/frontend/spec.md` 契约，不破坏现有 `StreamEvent` / `MessagePart` 协议与 E2E 选择器；
> 2. **Phase 0 ~ Phase 3 零新增第三方依赖**（完全基于项目现有 Next.js 16 + React 19 + Tailwind CSS v4 + `@base-ui/react` + Lucide + Shiki + Zustand 实现）；
> 3. **先修通图片多模态全链路与视觉基础骨架，再逐模块替换高感知区域**，每个 Phase 独立可编译、可验证、可回滚。

---

## 1. 现状痛点诊断与设计原则

### 1.1 AgentHub 对话 UI 现状问题（基于当前源码）

| 区域 | 涉及文件 | 核心痛点 |
|---|---|---|
| **整体阅读流与视觉层次** | `src/components/message-list.tsx`<br>`src/components/message-item.tsx`<br>`src/app/globals.css` | 1. **无阅读栏宽度约束**：`MessageList` 全宽 `p-4` 平铺，宽屏下文字横跨 1400px+，眼球扫描距离过长。<br>2. **卡片套卡片套卡片**：Agent 消息外层套 `rounded-lg border bg-card` 气泡，内部再套 `ToolUsePart` 彩色 `Card` → `TerminalPreviewBlock` 黑框 → `DispatchPlanCard` `Card` → `ArtifactRefPart` `Card`，嵌套 3~4 层描边。<br>3. **用户/Agent 视觉区分弱**：用户消息重复渲染「我」头像与名字，蓝边淡蓝底与 Agent 卡片过于相似。<br>4. **色板与硬编码割裂**：多处硬编码 `#3370FF`（与 `globals.css` 的 `--primary: #1b4ed8/#346bf1` 冲突）；暗色模式 `--background: #0f0f10`、`--card: #111111`、`--border: #191919` 层次黏连发灰。 |
| **思考与工具调用** | `src/components/message-parts.tsx` | 1. **喧宾夺主**：`ThinkingPart` 用虚线灰框 + 斜体大块展示；`ToolUsePart`/`ToolCluster` 使用高饱和红/绿/黄边框与背景填充，一轮 6~8 次工具调用后满屏色块，淹没正文。<br>2. **缺少运行态生命感**：运行中仅头像加 `ring-2` + 12px `Loader2`，缺少语义动词进度、实时计时与流光反馈。 |
| **顶部栏（Header）** | `src/components/chat-panel.tsx` | 右侧平铺 10+ 个同级控件（后台任务、长文本审批下拉、权限图标、文件树、产物库、文件库、目录、工作流、添加 Agent、Token 徽章、连接状态），靠 `max-w-[65%] overflow-x-auto` 硬塞横向滚动，毫无信息优先级；顶部与滚动列表间为生硬实线分割。 |
| **输入区（Composer）与审批条** | `src/components/message-input.tsx`<br>`src/components/RuntimeControls.tsx`<br>`src/components/pending-writes-panel.tsx`<br>`src/components/pending-bash-commands-panel.tsx`<br>`src/components/ask-user-question-dialog.tsx` | 1. **老式单行硬挤**：`Textarea` 与附件、编排、队列、暂停、回滚、中止、发送按钮挤在同一行，贴底通栏。<br>2. **底部“五彩三明治”**：4 个独立面板（`PendingBashCommandsPanel`、`PendingWritesPanel`、`RuntimeNotices`、`RuntimeQueue`）各自带独立底色与边框垂直堆叠，同时出现时吃掉半个屏幕。<br>3. **`ask_user` 强阻塞居中弹窗**：无法关闭且遮挡全部聊天上下文，用户回答问题时看不到 Agent 刚才的分析和代码。 |
| **长对话交互与排版细节** | `src/components/message-list.tsx`<br>`src/components/message-item.tsx`<br>`src/components/markdown.tsx`<br>`src/components/code-block.tsx` | 1. 缺少「回到底部」悬浮按钮与宽屏时间线小地图。<br>2. 消息工具栏缺少最常用的**「一键复制整条消息」**，且 `invisible group-hover:visible` 在每条消息下方制造 20px 永久空洞。<br>3. 空态仅一行灰字；代码块缺少自动换行开关；Markdown 标题与段落节奏偏紧。 |

### 1.2 AgentHub 图片上传与 Agent 对话多模态断点审计（源码级实证）

当前用户感觉“不能上传图片、图片和 Agent 对话未打通”，经全栈代码排查，存在 **8 处真实断点**：

| # | 断点位置 | 问题根因 | 影响 |
|---|---|---|---|
| **B1** | `src/components/message-input.tsx:503-522, 989` | **无粘贴截图（`onPaste`）与拖拽上传（`onDrop`）**；且上传失败时 `catch` 仅 `console.error`，**完全吞掉错误不提示用户**。 | 用户 Ctrl+V / 拖图无响应；点回形针上传报错时“点了没反应”。 |
| **B2** | `backend/app/adapters/claude_code_adapter.py:111` | **致命 Bug**：`anthropic_messages()`（L38-42）虽实现了 `image_url → anthropic base64` 转换，但 `stream()` 调用 `run_model_loop(..., inp.prompt, ...)` 时**只传了纯字符串 `inp.prompt`**，未构建多模态 content 数组！ | 内置 `ClaudeCodeAdapter` 永远收不到用户首轮发的图片。 |
| **B3** | `backend/app/adapters/custom_adapter.py:53`<br>`backend/app/runner/model_loop.py:41` | 用户**只发图片不打字**时，`prompt` 仅含占位符或为空字符串；Anthropic API 遇到空 `text` block 直接返回 `400`。 | 纯图消息失败或语义缺失。 |
| **B4** | `backend/app/services/conversation_context.py:25-26` | `build_history_for()` 将所有历史 `image_attachment` 压扁成纯文本 `[Attachment att_xxx: foo.png]`。 | 第 2 轮追问图片细节时，内置 Agent 完全失明。 |
| **B5** | `backend/app/services/agent_service.py:74`<br>`backend/app/services/attachment_service.py:22,60`<br>`backend/app/adapters/external/adapter.py:143-195` | 1. `agent_service.py` 默认 `supportsVision = False`（创建/外部 Agent 易漏开）。<br>2. `.svg` 被归类为 `kind='image'`，直传 Claude/OpenAI 触发 `400 unsupported media_type`；大图（>5MB）未压缩直接 base64 超限。<br>3. `local` 模式会话中附件存放在 `.agenthub-data/workspaces/<conv>/uploads/`（不在 `boundPath` 内），外部 CLI 沙箱（如 Claude CLI `blockReadsOutsideWorkingDirectories`）无法读取。<br>4. 运行中插话（`turn/steer` / `turn.steer`）只传 `text`，丢弃随行图片。 | 外部 Provider（Codex / Claude CLI / ACP / OpenCode / Pi / Cursor / Muse）经常看不到图或报 400。 |
| **B6** | `backend/app/services/provider_mcp.py:25` | `AgentHubLocalMcpServer.TOOLS` **未暴露 `read_attachment`**，且 `read_attachment` 未返回 MCP 原生 `image` content block。 | 外部 Provider 在后续轮次无法通过 MCP 回看历史图片附件。 |
| **B7** | `backend/app/runner/agent_runner.py:792` | `if override_prompt is None:` 才加载 `trigger_msg["parts"]` 中的 `attachments`。 | 群聊 **Orchestrator 委派子 Agent** 及 **Workflow 节点**（均带 `override_prompt`）永远拿不到上游图片附件！ |
| **B8** | `next.config.ts` | Next.js 16 代理转发 multipart 上传存在默认 body 上限（10MB），与 FastAPI `MAX_FILE_SIZE = 20MB` 不一致；前端也未做客户端压缩。 | 较大原图/高清截图在代理层 413 被拦截。 |

### 1.3 融合设计六大原则（T3 Code × Ekko Studio × AgentHub）

1. **内容为主角，过程退为安静日志**：Agent 正文直接铺在居中阅读栏（无外层边框气泡）；思考与工具调用降级为 T3 Code 风格的紧凑单行 `WorkLog`，仅出错时标红，运行中用微流光（shimmer）+ 计时器表达生命感。
2. **一右一左、一实一虚的对话节奏**：用户消息采用右对齐无边框柔色圆角胶囊（`rounded-2xl bg-message`），去掉冗余「我」头像与姓名；Agent 消息左对齐无气泡铺开，视觉主次瞬间拉开。
3. **保留并升华“多 Agent IM”特色**：不照搬 T3 Code 隐藏发言者的单 Agent 做法——单聊用极简 20px 身份头（连续同 Agent 合并），群聊参考 Ekko Studio 用 22px 紧凑身份头 + 角色标签 + **点击头像快速 `@Agent`**。
4. **底部单一视觉重心（Floating Composer + Attached Stack）**：居中悬浮毛玻璃输入卡与阅读栏等宽；所有审批、排队、护栏、待答问题全部收口为从输入框顶部无缝生长的吸附式卡片，彻底消灭五彩横条和阻塞弹窗。
5. **图片是一等公民，全链路闭环**：支持「选图 + Ctrl+V 贴图 + 整区拖拽」、客户端自动压缩规范化、站内 Lightbox 放大、后端跨所有内置 Adapter / 外部 Provider / MCP / 子任务 / Workflow 无缝识图。
6. **渐进式无破坏交付**：所有 `data-testid`、E2E 断言、WebSocket 事件和 OpenSpec 契约保持 100% 向后兼容。

---

## 2. 分阶段实施路线图

| 阶段 | 优先级 | 核心交付 | 解决的核心痛点 | 改动范围 |
|---|---|---|---|---|
| **Phase 0（先做）** | **P0** | **图片多模态全链路打通（前端三通道入图 + 客户端压缩 + 后端 8 处断点全修复）** | 彻底解决“不能贴/拖图片、上传静默失败、Claude/历史轮次/外部 Provider/子 Agent 看不到图” | 前端 4 文件 + 后端 11 文件 + `next.config.ts` |
| **Phase 1** | **P0** | **设计 Token 体系 + 去气泡化对话阅读流 + 排版升级** | 解决宽屏松散、卡片嵌套过重、暗色发灰、硬编码 `#3370FF`、缺少复制按钮与消息内画廊灯箱 | `globals.css` + `message-list.tsx` + `message-item.tsx` + `markdown.tsx` + `code-block.tsx` + `attachment-chip.tsx` |
| **Phase 2** | **P0** | **思考与工具调用 WorkLog 化 + 委派卡瘦身** | 消灭满屏红绿黄工具卡片与虚线思考框，引入流光运行态、实时计时器、平滑展开与语义动词摘要 | `message-parts.tsx` 拆分为 `chat/work-log/*` + `dispatch-plan-card.tsx` + `bash-live-output.tsx` |
| **Phase 3** | **P1** | **顶栏极简收口 + 悬浮毛玻璃 Composer + 统一吸附 Banner 栈 + 内联 `ask_user`** | 解决顶栏 10+ 按钮横向挤爆、底部五彩三明治横条、老式单行输入框、`ask_user` 弹窗遮上下文 | `chat-panel.tsx` + `message-input.tsx` 拆分为 `chat/composer/*` + 统一 `ComposerBannerStack` + `AskUserBannerCard` |
| **Phase 4** | **P2** | **长对话体验与精致打磨（回底胶囊、左侧 Minimap、空态 Draft Hero、输入框拖拽增高）** | 补齐长对话回溯定位、沉浸式开场体验与桌面级微交互细节 | `chat/timeline/*` 新增纯 UI 组件 |

> **零新增依赖保证**：Phase 0 ~ Phase 4 的全部核心设计均可直接基于现有 `package.json` 依赖完成（`@base-ui/react`、`lucide-react`、`shiki`、`react-markdown`、`remark-gfm`、`zustand`、`immer`、`tw-animate-css`）。若后续超长会话（>500 条消息）出现滚动掉帧，再单独评估引入 `@tanstack/react-virtual`（见 §10 待确认决策）。

---

## 3. 设计系统与视觉 Token 升级（Phase 1 底座）

改造 `src/app/globals.css`，参考 T3 Code 的中性质感与透明层级设计，建立对话专用语义 Token，并**全局清理硬编码 `#3370FF`**（统一走 `--primary`）。

### 3.1 语义 Token 对照规范

```css
:root {
  --workspace-topbar-height: 48px;
  --chat-content-max-width: 46rem;       /* 736px 黄金阅读栏宽度，消息流与悬浮 Composer 严格对齐 */
  --chat-gutter: 1rem;
  --glass-blur: 14px;
  --glass-opacity: 82%;
  --glass-saturation: 1.12;

  /* Light：极浅暖白画布 + 柔灰用户气泡 + 精细冷灰描边 */
  --background: #fcfcfd;                 /* 比纯白更柔和的阅读画布 */
  --foreground: #18181b;
  --card: #ffffff;
  --surface-raised: #ffffff;
  --message-surface: #f1f2f5;            /* 用户右对齐气泡底色（无边框，靠微差立起） */
  --message-foreground: #18181b;
  --secondary-label: #52525b;            /* WorkLog 工具行文字 */
  --icon-muted: #71717a;                 /* WorkLog 图标默认色 */
  --border: #e4e4e7;
  --border-subtle: rgb(0 0 0 / 7%);      /* 悬浮卡、吸附 Banner 细描边 */
  --primary: #2563eb;                    /* 统一品牌主色，取代散落的 #3370FF */
  --primary-foreground: #ffffff;
  --sidebar: #f4f4f6;
  --shadow-composer: 0 2px 10px -2px rgb(0 0 0 / 6%), 0 1px 2px rgb(0 0 0 / 4%);
}

.dark {
  /* Dark：深邃近黑画布 + 微透白边 + 明确三层抬升（canvas < surface-raised < message-surface） */
  --background: #0a0a0b;
  --foreground: #f4f4f5;
  --card: #111113;
  --surface-raised: #141417;             /* 悬浮 Composer 与吸附 Banner 表面 */
  --message-surface: #1c1d21;            /* 用户消息气泡，比 Composer 再亮一阶 */
  --message-foreground: #f4f4f5;
  --secondary-label: #a1a1aa;
  --icon-muted: #71717a;
  --border: rgb(255 255 255 / 8%);       /* 透明白边替代死黑 #191919 */
  --border-subtle: rgb(255 255 255 / 6%);
  --primary: #3b82f6;
  --primary-foreground: #ffffff;
  --sidebar: #060607;
  --shadow-composer: 0 16px 36px -18px rgb(0 0 0 / 80%), inset 0 1px rgb(255 255 255 / 5%);
}
```

### 3.2 新增 Tailwind v4 工具类与关键帧（参考 T3 Code & Ekko Studio）

在 `src/app/globals.css` 新增以下可复用微效（全部遵守 `prefers-reduced-motion: reduce`）：

1. **`surface-glass`**：用于悬浮 Composer、吸附 Banner、回底按钮的毛玻璃层（`background: color-mix(in srgb, var(--surface-raised) var(--glass-opacity), transparent); backdrop-filter: blur(var(--glass-blur)) saturate(var(--glass-saturation));`），带 `@supports not (backdrop-filter)` 降级。
2. **`topbar-scroll-fade`**：消息滚区顶部 20px 渐隐遮罩（`-webkit-mask-image` / `mask-image` 保留右侧滚动条不透明），彻底消除顶栏下方硬线。
3. **`live-tool-shine`**：运行中思考/工具摘要文字的微流光扫光动画（`2.2s linear infinite`，使用 `background-clip: text` 驱动，替代刺眼黄框与到处转圈的 Spinner）。
4. **`accordion-expand`**：基于 CSS Grid `grid-template-rows: 0fr → 1fr`（参考 Ekko Studio `ToolRunSummary.vue`），让工具组与思考块展开/收起具备 200ms 丝滑过渡且零布局抖动。
5. **图标默认线宽微调**：`:where(svg.lucide[stroke-width="2"]) { stroke-width: 1.75; }`（参考 T3 Code `index.css:1771`，视觉更细腻轻盈）。

---

## 4. 模块 A：对话空间与消息时间线重构（Phase 1）

### 4.1 居中阅读栏与滚动空间布局

改造 `src/components/message-list.tsx`：

```
┌──────────────────────────────────────────────────────────────────────┐
│ Header (48px, 极简顶栏)                                               │
├──────────────────────────────────────────────────────────────────────┤
│ [PinnedMessagesBar: 如有 Pin，极简紧凑条，居中对齐 46rem]               │
│ ┌─ Scroll Container (topbar-scroll-fade) ──────────────────────────┐ │
│ │  [左侧留白 ≥72px 时显示 TimelineMinimap (Phase 4)]                │ │
│ │                                                                  │ │
│ │          ┌─────── .chat-content-lane (max-w-[46rem]) ────────┐   │ │
│ │          │                                                   │   │ │
│ │          │  User Message (右对齐柔色圆角泡，无头像无边框)       │   │ │
│ │          │                                                   │   │ │
│ │          │  Agent Header (单聊 20px / 群聊 22px 紧凑行)       │   │ │
│ │          │  WorkLog (安静单行思考/工具流，无彩色卡框)          │   │ │
│ │          │  Assistant Markdown (直接铺画布，无气泡框)         │   │ │
│ │          │  ArtifactRef / Deploy (精致轻量横卡)               │   │ │
│ │          │  Meta 行 (时间 · token · 复制/引用/Pin/重生成)     │   │ │
│ │          │                                                   │   │ │
│ │          │  [底部留白 = composerHeight + 24px，由 ResizeObserver]│ │
│ │          └───────────────────────────────────────────────────┘   │ │
│ └──────────────────────────────────────────────────────────────────┘ │
│            [悬浮 ScrollToEndButton (非底部时浮现)]                     │
│            ┌─── Attached Banners (审批/ask_user/排队/报错) ────┐      │
│            ├─── Floating Composer Card (max-w-[46rem]) ───────┤      │
│            └──────────────────────────────────────────────────┘      │
└──────────────────────────────────────────────────────────────────────┘
```

- **动态底部内边距（`composerInset`）**：参考 T3 Code `MessagesTimeline.tsx` 的 `TimelineListFooter`，用 `ResizeObserver` 监听底部悬浮 Composer 容器总高度（含吸附 Banner），将高度写入 CSS 变量 `--composer-inset`，消息列表底部保留 `calc(var(--composer-inset) + 16px)` 透明留白，使最后一条消息完整露在 Composer 上方，且滚动时消息可从毛玻璃输入框下方丝滑穿行。
- **连续消息智能分组（Message Grouping）**：
  - 在 `MessageList` 计算相邻消息关系：`groupedWithPrev` / `groupedWithNext`（同角色、同 `agentId`、间隔 ≤ 5 分钟、无中间系统消息）。
  - 连续的用户消息：紧贴排列（`gap-1`），相邻圆角由 `rounded-2xl` 收窄为 `rounded-tr-md` / `rounded-br-md`（T3 Code `TimelineUserMessageRow.tsx:1000-1001`）。
  - 连续同 Agent 消息（如多轮 tool turn 产生的连续 assistant 消息）：隐藏重复的 Agent 头像与姓名头，合并为连贯视觉段落。

### 4.2 用户消息重构（右对齐、无边框、支持多图拼图）

改造 `src/components/message-item.tsx`（拆出 `UserMessageRow`）：

1. **去掉冗余「我」头像与姓名栏**：右对齐位置本身就是最强角色信号；保留屏幕阅读器 `sr-only` 标题。
2. **气泡样式**：
   - `max-w-[82%] rounded-2xl bg-message px-3.5 py-2.5 text-message-foreground`（无边框、无阴影，依赖 `--message-surface` 与画布的细腻色差）。
   - 若消息**仅包含图片**（无文字），去掉外层气泡底色，直接展示圆角图片/拼图，视觉更通透（参考 T3 Code `standaloneMedia`）。
3. **多图拼图布局（参考 T3 Code `TimelineUserMessageRow.tsx:785-888`）**：
   - 1 张图：自适应宽高比，限高 `max-h-64 max-w-sm rounded-2xl`，带内描边 `ring-1 ring-inset ring-black/8 dark:ring-white/10`（防深色截图与黑底融为一体）。
   - 2 张图：2 列等高 `grid-cols-2 gap-1 rounded-2xl overflow-hidden`。
   - 3 张图：左 1 大（`row-span-2`）+ 右 2 小（`grid-cols-[3fr_2fr]`）。
   - 4+ 张图：2 列网格，单数最后一张横跨 2 列，最多展示 4 张（第 4 张叠 `+N` 角标，点击进入灯箱可左右翻看全部）。
4. **轻量底部 Meta & 操作行**：
   - 紧贴气泡右下角，高度紧凑（`h-6`），默认仅弱显示时间（`text-[11px] text-muted-foreground/60 tabular-nums`），hover 或 `focus-within` 时平滑显现操作图标按钮（`opacity-0 group-hover:opacity-100 transition-opacity`，触屏设备常驻）：
     - **复制正文**（新增，带 1.2s 对勾反馈）
     - 引用回复 / Pin / 编辑重发（最新用户消息）/ 撤回（最新用户消息）。
   - 彻底告别旧版 `invisible group-hover:visible` 制造的突兀空洞。

### 4.3 Agent 消息重构（去气泡化 + 单/群聊身份差异化）

拆出 `AssistantMessageRow`：

1. **全面去气泡框**：
   - 正常状态：`min-w-0 w-full` 直接铺在 `46rem` 阅读栏内，**移除 `rounded-lg border bg-card px-3 py-2` 和 `max-w-[80%]`**。
   - 仅异常状态（`status === 'error'`）渲染轻量左竖线或淡红告警块（`rounded-xl border border-destructive/25 bg-destructive/5 px-3.5 py-2.5`）；`status === 'aborted'` 在 Meta 行显示紧凑胶囊「已中止」，不给整条回答刷灰底。
2. **单聊 vs 群聊身份头差异化（融合 Ekko Studio `GroupMessageItem.vue`）**：
   - **单聊模式**：紧凑身份行（20px `AgentAvatar` + `text-xs font-medium text-foreground/85` 名称 + 可选模型短标，如 `claude-sonnet-4`）；连续同 Agent 片段自动省略。
   - **群聊模式**：清晰身份行（22px `AgentAvatar` + 名称 + 若为 Orchestrator 显示精简「主控」微标 + 一句话角色副标）；**支持点击头像或名字快速在输入框插入 `@Agent名 `**（保留原有 `AgentInfoPopover` 在右键或 info 按钮触发，避免误触）。
3. **底部 Meta & 操作行**：
   - 左对齐紧贴正文下方：`复制`（新增，复制纯文本/Markdown）· `引用回复` · `Pin` · `重新生成`（最新 Agent 消息，保留 `title` 含「重新生成」兼容 E2E）· 时间戳 · Token 用量（点击或 hover 查看拆分，不挤在头部）。
4. **保留选区改写/提问契约**：正文容器保留 `data-selection-target="message"` 与 `data-selection-label`，`SelectionPopover` 同步升级样式（去掉 `#3370FF`，改为 `surface-glass` 胶囊浮条）。

### 4.4 Markdown 与代码块排版精修

改造 `src/components/markdown.tsx` 和 `src/components/code-block.tsx`（参考 T3 Code `index.css:1921-2200` & `MarkdownCodeBlock.tsx`）：

- **阅读排版节奏**：
  - 正文 `text-[14.5px] leading-[1.7]`（中英文混排最舒适行高），段间距 `my-2.5`，首尾元素 `first:mt-0 last:mb-0`。
  - 标题拉开层次：`h1` `mt-5 mb-2 text-lg font-semibold tracking-tight`、`h2` `mt-4 mb-1.5 text-base font-semibold`、`h3` `mt-3.5 mb-1 text-[14.5px] font-semibold`。
  - 行内代码：`rounded-[5px] bg-muted/80 px-1.5 py-0.5 font-mono text-[0.86em] border border-border/50`。
  - 表格：圆角外框 `rounded-lg border border-border/70 overflow-hidden`，表头浅底 `bg-muted/40`，单元格 `px-3 py-2`，支持横向滚动不撑破阅读栏。
  - 引用块：左竖线 `border-l-2 border-foreground/20 pl-3.5 text-foreground/80`（去掉刺眼斜体，中文斜体可读性差）。
- **代码块（`CodeBlock`）升级**：
  - 容器改用中性语义色 `rounded-xl border border-border/70 bg-muted/35 dark:bg-white/[0.03]`，去掉与主题脱节的硬编码 `#f6f8fa` / `#0d1117`。
  - 顶栏常驻极轻操作按钮（不再仅 hover 才显示，照顾触屏与可发现性）：**语言名 / 可选文件名**（左）+ **自动换行切换（`WrapText`）** + **一键复制**（右）。

---

## 5. 模块 B：思考与工具调用 WorkLog 化（Phase 2）

这是视觉“去臭”提升最大的一刀：将 `src/components/message-parts.tsx`（当前 1114 行巨石文件）拆分为清晰的 `src/components/chat/work-log/` 模块。

### 5.1 设计对比：旧卡片 vs 新 WorkLog

| 元素 | 旧实现（`message-parts.tsx`） | 新实现（借鉴 T3 Code `WorkLog` + Ekko Studio `LiveReasoningStatus`） |
|---|---|---|
| **单条工具调用** | 整块带红/绿/黄边框与底色的 `Card`，高度 36px+，只显示工具通用中文名（如「读取文件 · 已完成」），看不到操作对象 | **无边框无底色单行日志（`min-h-6`）**：`[16px 图标] [语义动词 + 关键目标，如 "读取 src/components/chat-panel.tsx"] [耗时/状态]`；hover 显示微浅灰底 `hover:bg-accent/50 rounded-md`；仅失败时图标标红；点击平滑展开入参/返回。 |
| **连续多工具调用** | 带彩色大框的 `ToolCluster` 卡片，标题拼超长「成功 4：读取文件×3 · 搜索×1」 | **单行安静折叠头**：`[图标] 已执行 5 项操作（读取 3 · 搜索 1 · 命令 1）[▾]`，点击通过 `grid-template-rows` 丝滑展开为缩进列表；列表超过 18rem 时内部滚动并带上下 `scroll-fade`。 |
| **运行中状态** | 黄色边框卡 + `Loader2` 旋转 | 文字与图标应用 **`live-tool-shine` 扫光动效** + 右侧 `tabular-nums` 实时计时（如 `0:08`），不制造色块噪音。 |
| **思考过程（`thinking`）** | 虚线大框 + 大写「思考」+ 斜体截断 | **流式思考中**：单行安静显示 `[Brain 图标] 思考中 · 0:06`（带流光）+ 单行横向平滑跟随的最新思考预览条（借鉴 Ekko Studio `LiveReasoningStatus`）；**完成后**：自动收口为单行 `[Brain 图标] 已思考 6s [▾]`，点击平滑展开左侧带细竖线的安静文本区（`border-l-2 border-border/60 pl-3 text-xs text-muted-foreground`）。 |
| **Bash 命令与实时日志** | 套在彩色工具卡里的黑色 `TerminalPreviewBlock` + 下方再挂一个 `BashLiveOutput` 框 | 统一为简洁 `CommandLogRow`：单行展示 `$ <command>` + 退出码徽标（`exit 0` 弱灰，非 0 标红）+ 耗时 + 操作按钮（「转后台」「完整日志」「复制」）；运行中自动展开紧凑日志视口（保留 `data-testid="live-tool-output"`），结束后默认折叠为摘要行（失败时保持展开）。 |

### 5.2 工具语义摘要提取器（新增纯函数 `src/lib/tool-summary.ts`）

参考 T3 Code `TimelineWorkEntryRow.logic.ts`，按 `toolName` 和 `args` 提取人类可读的一行摘要（可单元测试）：

| `toolName` | 运行中摘要 | 完成摘要 | 图标（Lucide） |
|---|---|---|---|
| `fs_read` | 正在读取 `path` | 读取 `path`（可选行范围 `L10-80`） | `FileText` |
| `fs_write` | 正在写入 `path` | 写入 `path` | `FilePenLine` |
| `fs_list` | 正在浏览 `path` | 浏览 `path` | `FolderOpen` |
| `fs_glob` / `fs_grep` | 正在搜索 `pattern` | 搜索 `pattern`（命中 N 条） | `Search` |
| `bash` | 正在执行 `<cmd 前 60 字>` | 执行 `<cmd 前 60 字>` | `Terminal` |
| `write_artifact` / `read_artifact` | 正在创建/读取产物 `title` | 创建/读取产物 `title` | `Layers` |
| `read_attachment` | 正在读取附件 `fileName` | 读取附件 `fileName` | `Paperclip` |
| `list_agent_runs` / `read_agent_output` / `wait_agent_run` | 正在查看/等待 Agent 输出 | 查看/等待 Agent 输出 | `GitBranch` |
| `send_to_agent` | 正在联系 `<agent>` | 已发送消息给 `<agent>` | `MessageSquareShare` |
| 其他 / MCP 工具 | 正在调用 `<displayName>` | 调用 `<displayName>` | `Wrench` |

### 5.3 Orchestrator 委派卡（`DispatchPlanCard`）与产物卡（`ArtifactRefPart`）瘦身

- **`DispatchPlanCard`（保留 `data-testid="delegation-card"`）**：
  - 从厚重 `Card` 改为轻量缩进任务条（`rounded-xl border border-border/70 bg-card/50`），头部一行展示：`[子 Agent 20px 头像] [Agent 名] [单行任务摘要] [状态微标 / 耗时]`；
  - 待审批态：底部紧跟清晰操作栏（「批准」「要求修改」「拒绝」）；
  - 子 Run 过程：使用同一套安静的 `WorkLog` 折叠展示，不再出现卡片套三层卡片。
- **`ArtifactRefPart` & `DeployStatusPart`**：
  - 统一为精致的 52px 高度横条卡片（`rounded-xl border border-border/70 bg-card/70 hover:bg-accent/40`）：左侧 36px 图标槽 + 中间标题与版本元信息 + 右侧「预览 / 打开 URL / 复制」幽灵图标按钮；遵循 `openspec/specs/frontend/spec.md` 一键打开与复制要求。

---

## 6. 模块 C：顶栏降噪、悬浮 Composer 与统一吸附 Banner 栈（Phase 3）

### 6.1 顶栏（`ChatPanel` Header）控件收口方案

将 `src/components/chat-panel.tsx` 右侧 10+ 个平级控件按频率做减法，消除横向滚动条拥挤感：

| 位置 | 保留 / 收纳方案 | 视觉形态 |
|---|---|---|
| **左侧（身份区）** | 侧栏展开键（收起时）+ 移动端汉堡 + **紧凑参与者叠层头像**（24px）+ **会话标题**（支持双击就地重命名，参考 T3 Code `ChatHeader.tsx`）+ 本地工作区微标（如 `local · agenthub`） | 极简面包屑风格，去掉多余第二行「单聊 · 1 位 Agent」（改为 hover 标题或成员胶囊查看） |
| **右侧高频区（最多 4 组）** | 1. **后台任务胶囊**（仅存在活跃/近期后台任务时显示，带数量微点）<br>2. **右侧工作面板切换组（Segmented 图标）**：文件树 / 产物库（含数量角标）<br>3. **工作流绑定按钮**（仅绑定或打开编排时突出）<br>4. **会话详情 / 更多菜单（`···` / `SlidersHorizontal` Popover）** | 固定高度 `h-8`，统一 `ghost` 幽灵图标按钮，视觉呼吸感大幅提升 |
| **收纳进「会话详情 Popover」的低频项** | - Token 用量明细 + Context 窗口进度 + 手动压缩（原 `UsageBadge`）<br>- 对话目录 & 收藏筛选（原 `ConversationOutline`；宽屏同时由左侧 Minimap 覆盖）<br>- 会话文件库（原 `FileLibraryDialog` 入口）<br>- 添加 Agent（原 `UserPlus`；群聊也可从头像叠层 `+` 触发）<br>- 工具权限授权管理 & Token 预算（原 `SlidersHorizontal` 弹窗）<br>- 导出会话 / 清空历史 | 点击一个入口即可统筹全局状态，不再把所有功能全裸摆在顶栏 |
| **连接状态（兼容 E2E）** | 正常连接时显示极轻状态胶囊（6px 绿点 + `text-[11px] text-muted-foreground` 的 `已连接`，**必须保留精确文本 `已连接`** 以通过 `e2e/chat.spec.ts:84`）；断开时高亮琥珀/红点并附「重连中」提示 | 兼顾视觉克制与 E2E 稳定性 |
| **工具审批模式（下移至 Composer）** | 将原顶栏超长的「逐项询问 / Ask ▼」下拉移至**悬浮 Composer 左下角紧凑胶囊**（参考 T3 Code `ComposerFooterModeControls`），仅显示盾牌图标 + 短标签（`Ask` / `Auto` / `Full`，`Full` 标红），与用户发消息的决策动作就近绑定！ | 顶栏瞬间减少 140px 宽度占用，权限与发送强关联 |

### 6.2 悬浮毛玻璃 Composer（参考 T3 Code `ComposerSurface` + Ekko Studio `ChatInput`）

将 `src/components/message-input.tsx`（1138 行）拆分为 `src/components/chat/composer/`：
- `ComposerSurface.tsx`（外层悬浮壳、毛玻璃、细描边、拖拽覆盖层）
- `ComposerBannerStack.tsx`（顶部吸附 Banner 栈）
- `ComposerAttachmentStrip.tsx`（图片缩略图 + 文件芯片 + 上传中/失败重试状态）
- `ComposerFooterBar.tsx`（左右分离控制栏）
- `ComposerPrimaryActions.tsx`（情境主操作按钮）
- `useComposerAttachmentIntake.ts`（选图 / 粘贴 / 拖拽 / 压缩 / 上传状态机）

**结构布局（与消息流同宽 `max-w-[46rem] mx-auto`）**：

```
  ┌─────────── Attached Banner Stack (略窄 inset-x-3，底边无缝压在主卡上) ───────────┐
  │ 1. 护栏提示 / 错误告警 (Guardrail / Error)                                      │
  │ 2. 待审批队列 (PendingWrite / PendingBash / ToolApproval，统一折叠+一键批准)       │
  │ 3. 待答问题 (AskUserBannerCard，内联单题/多题切换 + 1-9 数字快捷键)               │
  │ 4. 运行状态 & 排队消息 (Paused/Resume + Queued Items 可拖拽排序/编辑)             │
  └─────────────────────────────────────────────────────────────────────────────────┘
┌─────────────────────── Composer Main Card (rounded-2xl, surface-glass) ────────────┐
│ [可选：顶部 3px 上下文微进度条（仅 ctx > 60% 时柔和显现，参考 Ekko Studio）]         │
│ [可选：回复引用芯片 QuotedChip / 选区改写芯片 PendingQuoteChip]                     │
│ [可选：待发送图片缩略图条 + 文件芯片条（点击可灯箱预览，悬浮右上角 × 删除）]          │
│                                                                                    │
│  在此输入消息，Enter 发送，Shift+Enter 换行，支持粘贴或拖入图片…                      │
│  (无内框线透明 Textarea，自动增高 44px ~ 220px，顶部支持可选拖拽调高握把)             │
│                                                                                    │
│  [📎 添加] [🛡 Ask ▾] [🔀 编排 ▾] [⚡ 插话/排队 ▾]             [⏸] [⏹]  ( ↑ 发送 )  │
└────────────────────────────────────────────────────────────────────────────────────┘
```

- **情境化右侧主按钮（参考 T3 Code `ComposerPrimaryActions.tsx`）**：
  - **空闲态**：单个 `size-8 rounded-full bg-primary text-primary-foreground` 圆形上箭头发送按钮（有内容时高亮，空内容弱化）。
  - **运行态**：
    - 输入框为空时：主位置显示醒目圆形红色停止按钮（`data-testid="composer-abort"`）+ 左侧轻量幽灵「暂停」图标键（可回滚时附「回滚」微按钮）；
    - 输入框有内容时：同时显示「插话 / 排队发送」胶囊按钮（根据当前 `queueMode` 显示图标与短标签）+ 停止按钮，保持点击目标不乱跳。
  - **待审批委派修改态**：主按钮切换为「提交修改意见」胶囊。
- **反连点防误触（Stop Guard）**：点击停止进入 `stopping` 后，按钮显示加载态并禁用，结束后设 500ms 点击保护窗（参考 T3 Code `STOP_LANDED_CLICK_GUARD_MS`），避免连点停止误触发送。

### 6.3 统一吸附 Banner 栈（彻底消灭“五彩三明治”和阻塞 Modal）

借鉴 T3 Code `ComposerBanner.tsx` + `ComposerBannerStack.tsx` + `ComposerPendingUserInputPanel.tsx`：

1. **统一视觉容器 `ComposerBanner.Attachment`**：
   - 宽度为 `calc(100% - 1.5rem)` 居中对齐，圆角仅顶部 `rounded-t-2xl`，底部通过负边距 `-mb-4 pb-4` 压入悬浮 Composer 主卡背后，形成“卡片从输入框顶部抽屉式滑出”的一体感。
   - 连续多个 Banner 自动合并接缝（中间层取消顶部圆角，共用 1px 细分隔线），整体 `max-h-[38vh] overflow-y-auto`。
2. **四合一收编**：
   - **合并 `PendingWritesPanel`、`PendingBashCommandsPanel`、`RuntimeNotices`（`ToolApprovalCard`）** 为统一的 **`ComposerApprovalBanner`**：
     - 同一时间仅展开**当前第 1 条待审批项**，右上角显示 `1 / N` 计数与切换/展开全部，不再一次把 5 条审批撑满半屏！
     - 单行紧凑呈现：`[类型图标 + Agent 小头像] [写入 src/foo.ts (+12 -3) / 执行 rm ... ] [查看 Diff/详情] [拒绝] [批准]`。
     - 点击「查看 Diff」仍在中间区域打开 `PendingWriteDiffTab`（保留现有体验）；点击「详情与编辑」打开参数编辑弹窗。
   - **改造 `AskUserQuestionDialog` → `ComposerAskUserBanner`（内联非阻塞！）**：
     - 放弃全屏不可关闭 Modal！改为挂载在 `ComposerBannerStack` 中的可折叠内联问答卡片。
     - 特点：
       - 用户可自由滚动上方聊天记录查看 Agent 分析与代码后再作答；
       - 多问题采用分页切换（`1 / 3`），单选题点击选项后 200ms 自动跳下一题（参考 T3 Code `ComposerPendingUserInputPanel.tsx:133-148`）；
       - 支持 **键盘数字键 `1`~`9` 快速选选项**（输入框未聚焦时生效，每个选项右侧显示 `<kbd>1</kbd>` 提示）；
       - 「其他（自由填写）」直接复用下方 Composer 输入框或内联轻量输入，交互一气呵成；
       - 保留“已由主 Agent 代答”轻量 toast 提示。
   - **收编 `RuntimeQueue`**：合并为可折叠的 `待发送队列 (N)` 单行吸附条，展开后支持拖拽排序、编辑、取回草稿、恢复暂停运行。

---

## 7. 模块 D：图片上传交互与 Agent 多模态全链路打通（Phase 0 · 重点专项）

本模块彻底解决“不能上传图片”以及“图片传上去后 Agent 看不到/报错”的所有前后端断点。

### 7.1 端到端数据流全景

```
[用户操作：选图 / Ctrl+V 贴图 / 全区拖图]
        │
        ▼
L5 前端接入层 (useComposerAttachmentIntake.ts)
  1. 剪贴板文件规范化（clipboard-files.ts：生成 pasted-<ts>.png）
  2. MIME 补全与分类（空 MIME 按扩展名推断；SVG/BMP 等非位图或超限图按策略处理）
  3. 客户端 Canvas 预压缩（image-compression.ts：长边 ≤ 2048px，目标 ≤ 3.5MB，
     保留透明 PNG 或转 WebP/JPEG，动图 GIF 跳过重绘保帧）
  4. 即时生成 ObjectURL 本地预览缩略图 + 立即发起上传，失败显示显式错误 + 重试按钮
        │
        ▼ POST /api/conversations/{conv_id}/attachments (multipart/form-data)
Next.js Proxy (next.config.ts：proxyClientMaxBodySize 对齐 25MB)
        │
        ▼ FastAPI attachments.py → attachment_service.py
L1 存储层（双路径兼容）
  - 始终持久化至 <workspace.rootPath>/uploads/<att_id>.<ext>（SQLite 记录元信息 + 宽高）
  - 对 SVG 归类为 kind='file'（不误作多模态位图送给 LLM 导致 400）
  - 为外部 CLI 沙箱提供可读路径策略（见 §7.3.4）
        │
        ▼ POST /api/conversations/{conv_id}/messages (content + attachmentIds)
L3 AgentRunner + Context Builder
  - 触发消息构建 AdapterAttachment[]（解除 override_prompt 拦截，支持委派与 Workflow 透传！）
  - 历史上下文 build_history_for 支持近期 N 条含图消息多模态回填
        │
        ▼ L2 统一多模态转换层 (backend/app/adapters/multimodal.py)
  ├─ CustomAgentAdapter (OpenAI Chat Completions) → image_url data URI
  ├─ ClaudeCodeAdapter (Anthropic Messages API)   → source.base64 (修复 L111 丢图 bug!)
  ├─ Codex (app-server)                           → input: [{type:'localImage', path}] (+ steer 带图)
  ├─ Claude CLI (worker.mjs)                      → content: [{type:'image', source:base64}] (+ steer 带图)
  ├─ Cursor / Muse (cursor/muse-worker.mjs)       → base64 image block
  ├─ ACP (Antigravity / Kiro / Fx / Registry)     → capabilities.image ? base64 : 沙箱可读路径 + MCP read_attachment
  ├─ OpenCode                                     → file part (data URI / file URI)
  ├─ Pi                                           → images: [{type:'image', data, mimeType}]
  └─ Local MCP (provider_mcp.py)                  → 暴露 read_attachment，对图片返回 MCP image content block!
```

### 7.2 前端图片交互与预压缩规范

#### A. 三通道入图（`src/components/chat/composer/use-composer-attachment-intake.ts`）
1. **点击按钮选图/选文件**：保留 `<input type="file" multiple>`；可提供「上传图片 / 文件」菜单或直接点击回形针（`accept` 不做过度限制，方便同时选图与文档）。
2. **剪贴板粘贴图片（`onPaste`）**：
   - 在 Composer `Textarea`（以及聊天主区域聚焦时）监听 `paste` 事件；
   - 参考 Ekko Studio `clipboard-files.ts`：优先从 `e.clipboardData.items` 提取 `kind === 'file'` 的项，若无则回退 `e.clipboardData.files`；
   - 对图片项若文件名缺失或为通用 `image.png`，自动重命名为 `pasted-<timestamp>[-idx].<ext>`；
   - 若剪贴板同时包含图片和无意义 HTML 富文本，阻止默认粘贴仅入图；若包含纯文本则允许正常粘贴。
3. **全聊天区拖拽上传（Drag & Drop）**：
   - 在 `ChatPanel` 主体容器监听 `dragenter` / `dragover` / `dragleave` / `drop`（使用 `dragCounter` 防子元素触发闪烁，参考 Ekko Studio `ChatInput.vue`）；
   - 仅当 `dataTransfer.types` 包含 `Files` 时激活全区虚线毛玻璃覆盖层（参考 T3 Code `WorkspaceFileDropOverlay.tsx`：「释放即可添加图片或文件」）；
   - 避开 `RuntimeQueue` 内部排序拖拽（检查 `application/x-agenthub-queue-item`）。

#### B. 客户端图片规范化与压缩（新增 `src/lib/image-compression.ts`）
参考 T3 Code `imageCompression.ts` 与 `composerAttachmentFiles.ts`：
- **允许作为多模态图片发送的格式白名单**：`image/png`、`image/jpeg`、`image/webp`、`image/gif`。
- **空 MIME 补全**：当 `file.type` 为空或 `application/octet-stream` 时，按扩展名推断 MIME。
- **不支持直接识图的图片格式处理**：
  - `.svg`：作为普通文件附件上传（Agent 可读其 XML 源码），不标为位图送 Vision API；
  - `.bmp` / `.avif`：在浏览器端通过 Canvas 转为 `image/png` 或 `image/jpeg` 后再上传；
  - `.heic` / `.heif`：若当前浏览器原生支持 `createImageBitmap` 解码（macOS Safari/Electron），转码为 JPEG；否则提示明确错误“当前浏览器不支持 HEIC 解码，请转为 PNG/JPG 后上传”。
- **客户端压缩策略（零新增依赖，使用原生 `createImageBitmap` + `OffscreenCanvas` / `<canvas>`）**：
  - 常量：`MAX_IMAGE_EDGE = 2048`、`TARGET_MAX_IMAGE_BYTES = 3.5 * 1024 * 1024`（3.5 MB，经 base64 膨胀约 1.33× 后稳定落在 Claude 5MB 硬限制以内！）、`MAX_IMAGES_PER_MESSAGE = 5`。
  - 动图 GIF：不走 Canvas 重绘（防止丢失动画帧），仅校验体积 ≤ 5MB。
  - 静态大图：超过 `2048px` 或超过 `3.5MB` 时，按比例缩放长边至 `2048px`，依次尝试质量 `0.90 → 0.82 → 0.72`（有透明通道且体积允许则保留 PNG，否则导出 WebP/JPEG）。
  - **并发去重与状态反馈**：上传前立刻用 `URL.createObjectURL(file)` 渲染带上传进度微遮罩的缩略图；上传成功替换为正式 `AttachmentRow` 并释放 ObjectURL；**上传失败保留红色错误缩略图卡 + 错误原因 +「重试 / 移除」按钮，同时通过 `setSendError` 显式提示**（彻底解决 B1 静默吞错！）。

#### C. 站内图片灯箱（新增 `src/components/chat/image-lightbox.tsx`）
融合 T3 Code `ExpandedImagePreview.tsx` 与 Ekko Studio `ImagePreviewOverlay.vue`：
- Composer 缩略图与消息内图片点击均打开站内全屏暗幕灯箱（不跳新浏览器标签页）；
- 支持：`Esc` 关闭、点击空白背景关闭、多图左右箭头切换（`←`/`→`）、滚轮或按钮缩放（`100% / 适应屏幕`）、一键下载原图、一键复制图片到剪贴板（`ClipboardItem`）。

### 7.3 后端与全 Agent/Provider 多模态打通设计

#### 1. 统一多模态工具模块（新增 `backend/app/adapters/multimodal.py`）
消除目前 `custom_adapter.py`、`claude_code_adapter.py`、`model_loop.py`、`external/adapter.py`、`acp.py`、`pi.py` 各自手写一套编码逻辑的碎片化现状：

```python
VISION_SAFE_MIMES = frozenset({"image/png", "image/jpeg", "image/gif", "image/webp"})
MAX_IMAGES_PER_TURN = 5
MAX_IMAGE_BYTES_FOR_LLM = 5 * 1024 * 1024  # Anthropic base64 前安全阈值

def build_openai_user_content(prompt: str, images: list[AdapterAttachment], *, supports_vision: bool) -> str | list[dict[str, Any]]:
    """统一构造 OpenAI Chat Completions 兼容的 user content（供 Custom & ClaudeCode 共用）。"""
    # 1. 仅筛出 VISION_SAFE_MIMES 且文件可读且 <= MAX_IMAGE_BYTES_FOR_LLM 的图片（最多 5 张）
    # 2. 若有图片但 prompt 为空/纯空白，自动填充语义兜底文本："请查看我上传的图片。"
    #    防止 Anthropic/OpenAI 因空 text block 返回 400（修复 B3）
    # 3. 若不支持 vision 或图片被过滤，在 prompt 尾部附上明确降级提示：
    #    "[系统提示：用户附带了图片 <fileName> (attachmentId=<id>)，但当前模型/配置未开启直传识图，请视情况使用 read_attachment 或告知用户开启视觉支持]"
```

#### 2. 修复内置 `ClaudeCodeAdapter` 丢图致命 Bug（修复 B2）
修改 `backend/app/adapters/claude_code_adapter.py`：
- 在 `stream()` 中与 `CustomAgentAdapter` 一致，调用 `build_openai_user_content(inp.prompt, inp.attachments, supports_vision=inp.supports_vision)` 得到 `initial_content`，再传给 `run_model_loop(inp, abort_event, model_id, initial_content, ...)`；
- 校验 `anthropic_messages()`（L38-42）：确保空 `text` block 被过滤或有非空兜底，且仅允许 `VISION_SAFE_MIMES` 进入 `type: "image"`，避免 400 崩溃。

#### 3. 历史多轮看图支持（修复 B4）
修改 `backend/app/services/conversation_context.py`：
- `build_history_for()` 新增可选参数 `supports_vision: bool = False`、`max_history_images: int = 4`、`max_history_image_turns: int = 3`；
- 从最近的历史消息向前扫描，对最近 `3` 条包含 `image_attachment` 的用户消息，在总图片数 ≤ `4` 且 `supports_vision=True` 时，调用 `build_openai_user_content` 保留真实多模态图片块（`content: list[dict]`），更早轮次保持轻量文本占位 `[Attachment att_xxx: foo.png]` 控制 Token 成本；
- 同步更新 `estimate_tokens()`：对 `content` 为 `list` 的消息，除文本外为每张 `image_url` 计入约 `1200` tokens 估算，避免多图把上下文撑爆；
- 在 `agent_runner.py` 调 `build_history_for()` 时传入 `supports_vision=effective_supports_vision`。

#### 4. `supportsVision` 智能默认与外部 Provider / 沙箱打通（修复 B5）
1. **智能视觉能力判定（`resolve_supports_vision(agent)`）**：
   - `agent_service.py` 创建 Agent 时默认 `supportsVision = True`（当前 `create-agent-dialog.tsx:86` 前端默认已是 `true`，但后端 `agent_service.py:74` 默认却是 `False`，导致 API/外部 Provider 创建的 Agent 静默关闭识图！）；
   - 在 `src/shared/model-registry.ts` / 后端增加模型视觉能力表兜底：外部 Provider（Codex / Claude CLI / Cursor / Muse / Antigravity / OpenCode / Pi）只要用户未显式关闭，默认视为支持图片（或结合探测到的 `capabilities.image` 判定）；
   - 前端当检测到当前会话目标 Agent `supportsVision === false` 且用户正在选/贴图片时，在 Composer 吸附区显示一条温和 `info` Banner：**「当前 Agent 未开启识图，图片将作为文件附件传递（可点击此处开启识图）」**，提供一键开启快捷操作！
2. **修复 SVG 误标为位图（`backend/app/services/attachment_service.py`）**：
   - 将 `kind = "image"` 判定收紧为**浏览器可渲染且主流多模态位图**（`image/png | image/jpeg | image/gif | image/webp | image/avif | image/bmp`），将 `.svg` 归类为 `kind = "file"`（或单独标注 `visionSupported: false` 仅在 UI 预览而不走 Vision base64 编码），防止传给 Claude/OpenAI 直接 400。
   - 上传时可选记录图片尺寸（纯标准库解析 PNG/JPEG/GIF/WebP 文件头拿 `width`/`height`，零依赖如 Pillow），方便前端防布局跳动（CLS=0）。
3. **解决 `local` 模式 & `worktree` 模式下外部 CLI 沙箱读不到图片（重要安全与可用性修复）**：
   - 对于需要传**本地文件路径**的外部 Provider（如 Codex `localImage`、OpenCode `file://`、降级路径模式）：
     - 若 `workspace.mode == 'local'` 或运行在 `worktree_path`，附件原本在 `.agenthub-data/workspaces/<conv>/uploads/` 不在 `cwd` 内；
     - **方案**：在 `ExternalProviderAdapter` 准备本轮附件时：
       - 支持 base64 直传的 Driver（Claude CLI `worker.mjs`、Cursor `cursor-worker.mjs`、Muse `muse-worker.mjs`、ACP、Pi）：直接由宿主机 Python/Node 进程读取绝对路径转 base64 注入协议消息，**不受 CLI 工作区读沙箱限制**（注意先校验 `is_path_within(abs_path, workspace.rootPath)` 防路径穿越）；
       - Codex `localImage` 需确保 Codex app-server 允许读取该路径（或在 Codex 沙箱 `writableRoots`/可读路径不足时，按需将图片镜像一份到 `<effective_cwd>/.agenthub-tmp/attachments/` 并在 turn 结束后清理，同时 `.gitignore` 忽略，或验证 Codex app-server 自身是否已在宿主机侧读取 `localImage`）；
       - OpenCode (`opencode.py:547`)：优先传 `data:<mime>;base64,<b64>` 替代脆弱的 Windows `file://` URI（兼容本地与远程 OpenCode 实例）。
4. **修复运行中插话（Steer）丢图**：
   - 扩展 `ExternalProviderAdapter` 的 `next_steer()` 回调，除 `text` 外一并返回随行的 `attachments`；
   - Codex `turn/steer`：`input: [{"type": "text", "text": text}, *local_images]`；
   - Claude CLI `worker.mjs` `turn.steer`：接收 `p.images` 并构建 `[{type:"text",...}, {type:"image", source:base64}]` 写入 `inputs` 流。

#### 5. 暴露 `read_attachment` 到 Local MCP 并支持返回图片块（修复 B6）
- 修改 `backend/app/services/provider_mcp.py`：
  - 将 `"read_attachment"` 加入 `TOOLS` 白名单；
  - 升级 `AgentHubLocalMcpServer.call()` 返回构造：当工具返回包含约定的 `_mcp_image`（`{mimeType, data}`）时，按 MCP 2025-03-26 规范输出混合 `content: [{"type": "text", ...}, {"type": "image", "mimeType": ..., "data": ...}]`！
- 修改 `backend/app/tools/registry.py` 的 `_read_attachment_handler`：
  - 对图片附件除返回元信息（`fileName`, `mimeType`, `size`, `absPath`）外，在大小 ≤ 5MB 且属于 `VISION_SAFE_MIMES` 时一并附带 `_mcp_image`（供 MCP 透出真图）；对内置 `model_loop.py` 的 `tool_message` 也支持在 Anthropic/OpenAI 允许时附带图片或明确说明。

#### 6. 群聊委派子 Agent & Workflow 节点透传图片（修复 B7）
- 修改 `backend/app/runner/agent_runner.py:791-806`：
  - 去掉 `if override_prompt is None:` 的一刀切限制！
  - 改为：
    1. 只要 `trigger_msg` 本身包含附件（例如用户直接触发 Workflow 节点，或主 Agent 委派子任务且显式指定 `attachmentIds` / 继承触发消息附件），均加载对应 `AdapterAttachment[]`；
    2. `delegate_task` 工具入参新增可选字段 `attachmentIds?: string[]`（默认若当前触发消息有图片且任务未显式排除，允许主 Agent 指定透传或自动附带引用说明）；
    3. `workflow/node_executors.py` 执行首个 Agent 节点时，将 `input_data["attachmentIds"]` 透传给 `start_workflow_node(..., attachment_ids=...)`，使绑定的工作流也能直接处理用户上传的截图与图片！

#### 7. Next.js 代理体量对齐（修复 B8）
- 修改 `next.config.ts`：配置 `experimental.proxyClientMaxBodySize: '25mb'`（Next.js 16 写法，动手前按 `AGENTS.md` 查 `node_modules/next/dist/docs/` 核实精确配置项名称），确保大于 10MB、小于后端 20MB 上限的附件不被代理层 413 误杀。

### 7.4 全 Adapter / Provider 图片支持验收矩阵

| 目标通道 | 首次发送带图 | 纯图无文字 | 多轮历史追问 | 运行中 Steer 带图 | 降级策略（无视觉/超大） |
|---|---|---|---|---|---|
| `CustomAgentAdapter` (OpenAI / DeepSeek / Ark / Compatible) | ✅ `image_url` base64 | ✅ 自动补语义提示 | ✅ 近期 3 轮 ≤4 张 | ✅ `model_loop` 已支持 | 文本占位 + `read_attachment` |
| `ClaudeCodeAdapter` (Anthropic SDK) | ✅ 修复 L111 丢图 | ✅ 非空文本兜底 | ✅ 近期 3 轮 ≤4 张 | ✅ `model_loop` | 文本占位 + `read_attachment` |
| Codex (`codex` app-server) | ✅ `localImage` | ✅ | ✅ 原生 thread | ✅ 补齐 `turn/steer` | 路径文本 + MCP `read_attachment` |
| Claude CLI (`claude-code-cli` worker.mjs) | ✅ base64 `image` | ✅ | ✅ 原生 session | ✅ 补齐 `turn.steer` | MCP `read_attachment` (含 image block) |
| Cursor / Muse (`*-worker.mjs`) | ✅ base64 `image` | ✅ | ✅ 原生 session | ⏳ 按驱动能力 | MCP `read_attachment` |
| ACP (`antigravity` / `kiro` / `fx` / Registry) | ✅ `promptCapabilities.image` base64 | ✅ | ✅ 原生 session | ⏳ 按驱动能力 | 路径文本 + MCP `read_attachment` |
| OpenCode (`opencode.py`) | ✅ 优先 data URI | ✅ | ✅ 原生 session | ⏳ | 路径文本 + MCP `read_attachment` |
| Pi (`pi.py`) | ✅ `images` base64 | ✅ | ✅ 原生 session | ⏳ | 路径文本 + MCP `read_attachment` |
| 群聊子 Agent 委派 & Workflow 节点 | ✅ 修复 B7 透传 | ✅ | ✅ | — | MCP `read_attachment` |

---

## 8. 模块 E：长对话体验与微交互打磨（Phase 4）

1. **悬浮回底胶囊（`ScrollToEndButton`，参考 T3 Code `TimelineOverlays.tsx`）**：
   - 当用户向上滚动离开底部 > 120px 时，在悬浮 Composer 正上方 10px 处居中淡入 `surface-glass` 胶囊：`[↓ 回到底部]`；
   - 若当前有 Agent 正在流式输出，动态附加状态摘要：`[↓ 回到底部 · 正在回复…]`；点击平滑滚动至底部并恢复自动跟随。
2. **左侧时间线小地图（`TimelineMinimap`，参考 T3 Code `TimelineMinimap.tsx`）**：
   - 仅当聊天区宽度 ≥ `920px`（两侧留白 ≥ `64px`）且用户提问轮次 ≥ `4` 轮时自动显现于左侧留白区；
   - 每轮对话映射为一条 2px 细短横线，当前视口内高亮，鼠标划过产生鱼眼放大效果并在右侧弹出毛玻璃预览卡片（显示用户提问 + Agent 回答摘要），点击瞬间平滑滚动并触发 `.message-glow` 高亮；
   - 收藏（☆）的消息横线带琥珀色微点，与 `ConversationOutline` 共享同一份数据源。
3. **空对话 Draft Hero 态（参考 T3 Code `DraftHeroHeadline` & Ekko Studio `NewChatPage`）**：
   - 会话消息数为 0 时，不再把孤零零的输入框贴在屏幕最底端、中间留一大片空白和一行灰字；
   - 改为垂直居中展示：参与者 Agent 头像与一句话介绍 + 工作区模式微标（Sandbox / Local 路径）+ **居中悬浮 Composer** + 3~4 个可点击快捷起手提示芯片；发出首条消息后，Composer 平滑过渡至底部悬浮位。
4. **Composer 顶部拖拽调高握把（参考 Ekko Studio `ChatInput.vue`）**：
   - 鼠标移至 Composer 顶边出现极细 32px×3px 拖拽指示条，支持向下/向上微调输入框高度（记忆于 `localStorage`），双击恢复自动增高。

---

## 9. 涉及文件变更清单

### 9.1 新增文件

| 文件路径 | 阶段 | 职责 |
|---|---|---|
| `backend/app/adapters/multimodal.py` | Phase 0 | 统一多模态内容构造、白名单 MIME/大小守卫、空文本兜底与降级提示 |
| `src/lib/clipboard-files.ts` | Phase 0 | 剪贴板图片/文件提取与自动时间戳命名 |
| `src/lib/image-compression.ts` | Phase 0 | 客户端图片 MIME 补全、Canvas 等比缩放（≤2048px）与质量压缩（≤3.5MB） |
| `src/components/chat/image-lightbox.tsx` | Phase 0/1 | 站内全屏图片灯箱（翻页、缩放、复制、下载、ESC 关闭） |
| `src/lib/tool-summary.ts` | Phase 2 | 工具调用语义动词与关键参数单行摘要纯函数（附 `tool-summary.test.ts`） |
| `src/components/chat/work-log/WorkLogRow.tsx` | Phase 2 | 安静无框活动流基础行、流光动效与可折叠详情容器 |
| `src/components/chat/work-log/WorkGroup.tsx` | Phase 2 | 连续工具组单行折叠头与带 scroll-fade 的平滑展开列表 |
| `src/components/chat/work-log/ThinkingRow.tsx` | Phase 2 | 流式单行滚动思考预览 + 实时计时器 + 折叠展开区 |
| `src/components/chat/work-log/CommandLogRow.tsx` | Phase 2 | Bash 命令与实时日志统一紧凑行 |
| `src/components/chat/composer/ComposerSurface.tsx` | Phase 3 | 悬浮毛玻璃卡片外壳与全区拖拽覆盖层 |
| `src/components/chat/composer/ComposerBanner.tsx` | Phase 3 | 统一顶部吸附式 Banner 原子组件 |
| `src/components/chat/composer/ComposerBannerStack.tsx` | Phase 3 | 收编审批、护栏、排队与内联 `ask_user` 的统一吸附栈 |
| `src/components/chat/composer/ComposerAskUserBanner.tsx` | Phase 3 | 内联非阻塞结构化问答卡片（分页 + `1`~`9` 快捷键） |
| `src/components/chat/composer/ComposerApprovalBanner.tsx` | Phase 3 | 统一 `fs_write` / `bash` / `tool_approval` 单项聚焦审批条 |
| `src/components/chat/composer/ComposerAttachmentStrip.tsx` | Phase 3 | 待发送图片缩略图条（含本地预览、上传进度、失败重试）与文件芯片 |
| `src/components/chat/composer/use-composer-attachment-intake.ts` | Phase 0/3 | 选图 / 粘贴 / 拖拽 / 压缩 / 上传状态机 Hook |
| `src/components/chat/timeline/ScrollToEndButton.tsx` | Phase 4 | 悬浮回底胶囊（带运行状态摘要） |
| `src/components/chat/timeline/TimelineMinimap.tsx` | Phase 4 | 宽屏左侧鱼眼时间线导航小地图 |
| `src/components/chat/timeline/EmptyConversationHero.tsx` | Phase 4 | 空会话居中 Hero 与快捷提示 |

### 9.2 重点改造文件

| 文件路径 | 阶段 | 改造要点 |
|---|---|---|
| `next.config.ts` | Phase 0 | 对齐代理上传体量上限 |
| `backend/app/services/attachment_service.py` | Phase 0 | SVG 不标为 vision 位图、补充图片宽高解析、校验安全 MIME |
| `backend/app/services/agent_service.py` | Phase 0 | 新建 Agent 默认 `supportsVision = True` |
| `backend/app/adapters/claude_code_adapter.py` | Phase 0 | 修复 L111 未传多模态图片块的致命 Bug |
| `backend/app/adapters/custom_adapter.py` | Phase 0 | 切换调用 `multimodal.py` 统一编码与空文本兜底 |
| `backend/app/services/conversation_context.py` | Phase 0 | 近期 N 轮含图消息自动回填多模态块 + 图片 token 预算估算 |
| `backend/app/runner/agent_runner.py` | Phase 0 | 解除 `override_prompt` 附件拦截，打通委派与 Workflow 图片透传；传递 `supports_vision` 给历史构建 |
| `backend/app/adapters/external/adapter.py` & `opencode.py` & `scripts/provider-bridge/worker.mjs` | Phase 0 | 补齐 `turn/steer` / `turn.steer` 带图、OpenCode data URI、沙箱可读路径保障 |
| `backend/app/services/provider_mcp.py` & `backend/app/tools/registry.py` | Phase 0 | 暴露 `read_attachment` 至 Local MCP 并支持返回 MCP `image` content block |
| `src/app/globals.css` | Phase 1 | 升级明暗双主题 Token、清理 `#3370FF`、新增 `surface-glass` / `topbar-scroll-fade` / `live-tool-shine` |
| `src/components/message-list.tsx` | Phase 1/4 | 居中 `46rem` 阅读栏、连续消息分组、动态 `composerInset`、回底按钮与 Minimap 挂载 |
| `src/components/message-item.tsx` | Phase 1 | 用户右对齐柔色气泡 + 多图拼图；Agent 去气泡铺画布 + 单/群聊紧凑身份头 + 轻量 Meta 行含一键复制 |
| `src/components/markdown.tsx` & `src/components/code-block.tsx` | Phase 1 | 排版呼吸感、中性代码块色板、自动换行开关与常驻复制键 |
| `src/components/message-parts.tsx` & `src/components/dispatch-plan-card.tsx` | Phase 2 | 切换至 `WorkLog` 活动流与瘦身委派/产物卡 |
| `src/components/chat-panel.tsx` & `src/components/message-input.tsx` | Phase 3 | 极简顶栏 + 会话详情 Popover + 悬浮毛玻璃 Composer + 统一吸附 Banner 栈 |

---

## 10. 契约兼容、安全边界与测试验收标准

### 10.1 必须保留的 DOM / E2E / OpenSpec 契约

- **E2E 选择器（不可破坏）**：
  - `[data-role="user" | "agent" | "system"]`、`[data-status="streaming" | "complete" | "error" | "aborted"]`
  - `id="message-<id>"`（引用跳转、目录跳转、`.message-glow` 依赖）
  - `data-selection-target="message"` & `data-selection-label`（`SelectionPopover` 选区提问依赖）
  - `data-testid="composer-input"`、`data-testid="composer-send"`、`data-testid="composer-abort"`、`data-testid="delegation-card"`、`data-testid="live-tool-output"`
  - Agent 消息操作栏保留 `title` 匹配 `/重新生成/` 的按钮
  - 顶栏连接状态保留精确文本 `已连接`（见 `e2e/chat.spec.ts:84`）
- **OpenSpec 契约（`openspec/specs/frontend/spec.md`）**：
  - Artifact 预览保持独立右侧面板，聊天区仅渲染引用卡片；
  - `web_app` 与 `deploy_status` 卡片保持一键打开与复制预览 URL；
  - Composer 保持暂停（pause）、停止中（stopping）、回滚（rollback）控制；
  - Bash 工具保持实时日志与「转后台运行」，且独立后台任务抽屉不受主聊天运行结束影响。

### 10.2 安全边界（针对图片多模态新增路径）

1. **路径穿越校验**：所有 `AdapterAttachment.abs_path` 与 `read_attachment` 在读盘编码 base64 前必须经 `is_path_within(abs_path, workspace["rootPath"])` 校验。
2. **SVG XSS 防护**：`.svg` 附件**禁止**以 `image/svg+xml` 内联脚本方式执行或当作 Vision 位图直传；下载响应头对 SVG 保持 `Content-Disposition: attachment` 与 `X-Content-Type-Options: nosniff`。
3. **内存与体积守卫**：后端 `multimodal.py` 强制校验单张 ≤ 5MB、单轮 ≤ 5 张、历史回填 ≤ 4 张，防止超大图片 base64 导致内存峰值或上游 API 413/400。
4. **日志脱敏**：Langfuse/观测日志禁止把整段 `data:image/...;base64,...` 写入 trace payload，统一替换为 `[image:<mimeType>,<bytes>B]`。

### 10.3 分层测试与验收清单

- **前端单元测试（Vitest：`pnpm test`）**：
  - `src/lib/clipboard-files.test.ts`：剪贴板多图提取、默认名重命名、非图文件透传；
  - `src/lib/image-compression.test.ts`：空 MIME 补全、SVG/HEIC 分类、尺寸缩放计算；
  - `src/lib/tool-summary.test.ts`：全部内置工具与未知 MCP 工具的运行态/完成态语义摘要；
  - 连续消息分组纯函数单测（单聊/群聊、时间间隔、系统消息打断）。
- **后端单元测试（Pytest：`pnpm backend:test`）**：
  - `test_multimodal.py`：验证 `ClaudeCodeAdapter` 首次带图消息实际生成 `type="image"` base64 block（回归 B2）；验证纯图无文字自动兜底非空 text（回归 B3）；验证 SVG 不被编码为位图；
  - `test_conversation_context_vision.py`：验证近期 3 轮历史图片回填与超限截断（回归 B4）；
  - `test_mcp_read_attachment.py`：验证 `AgentHubLocalMcpServer` 暴露 `read_attachment` 并对图片返回 MCP `image` content block（回归 B6）；
  - `test_delegation_workflow_attachments.py`：验证子任务与 Workflow 节点带 `override_prompt` 时仍能收到透传图片（回归 B7）。
- **端到端与人工视觉验收（`pnpm e2e` + `pnpm typecheck` + `pnpm lint`）**：
  - 现有 `e2e/chat.spec.ts` 与 `e2e/conversations.spec.ts` 全部通过；
  - 新增 `e2e/image-chat.spec.ts`：上传图片 / 粘贴截图 → 缩略图即时预览 → 发送纯图与图文消息 → 消息内点击灯箱放大 → Mock/真实 Agent 收到图片并正常回复；
  - 宽屏（1440px）、标准屏（1280px）、窄屏/移动端（390px）三断点 + 明/暗双主题视觉走查：无横向滚动条溢出、无卡片多层套框、无审批横条吃掉聊天区。

---

## 11. 动手前待确认的 4 个设计决策（遵循 `CLAUDE.md §6.2`）

按项目协作约定，开始写代码前建议先拍板以下细节：

1. **实施顺序确认**：是否按文档建议先执行 **Phase 0（图片上传与全链路打通）**，还是先做 **Phase 1~3（对话 UI 视觉大换血）** 再补图片？
2. **暗色模式画布偏好**：选择 **深邃近黑（`#0a0a0b`，偏 T3 Code 极客质感）**，还是保留接近当前的 **深石墨灰（`#111114`）**？
3. **群聊模式消息布局**：Agent 消息统一**左对齐去气泡化 + 22px 头像名称头**（融合 T3 Code & Ekko Studio，最干净），还是希望群聊保留极淡背景卡片区分不同 Agent？
4. **超长对话虚拟滚动（Phase 4 可选）**：目前 `MessageList` 直接全量渲染，Phase 0~3 保持零新增依赖；是否需要在 Phase 4 引入 `@tanstack/react-virtual` 做虚拟滚动？

---

*本文档基于 AgentHub 当前代码库、`D:\project\t3code` 与 `EKKOLearnAI/ekko-studio` 源码调研生成。确认上述决策后即可按 Phase 0 → Phase 4 逐步落地实施。*
