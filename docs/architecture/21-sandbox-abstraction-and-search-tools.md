# Spec 21 — 极简 Sandbox 抽象与文件分段读 / 原生搜索工具（阶段 2 / P1，参考 Deer-Flow）

> 本开发文档承接 [Spec 20](./20-local-sandbox-hardening.md)（阶段 1 本地沙箱加固），参考 **Deer-Flow** 的 `Sandbox` / `SandboxProvider` 契约、`read_file_contract.py` 行切分策略与 `search.py` 忽略/搜索实现，在 AgentHub L3 层抽出一套**极简、零云端冗余**的沙箱抽象，并补齐 `fs_read` 分段行读、`fs_list` 深度列举与原生只读工具 `fs_glob` / `fs_grep`。

---

## 1. 背景与当前缺口

阶段 1（Spec 20）已完成本地沙箱的环境变量脱敏、symlink/junction 边界校验、原子写、并发配额锁与 `sandbox` 模式 Bash 路径逃逸拦截。但当前工具层仍有 3 个明确短板：

| 编号 | 当前代码现状 | 带来的问题 |
|---|---|---|
| **G1** | `backend/app/tools/registry.py` 直接调用 `fs_service` 与 `CommandProcess`，没有统一的沙箱执行抽象 | 后续阶段 3 接入可选本地 Docker 容器沙箱时，每个文件/命令工具都要散落写 `if mode == "docker"` 分支，难以维护 |
| **G2** | `fs_read`（`fs_service.py:73-94`）只支持整文件读取并在 50,000 字符处硬截断；`fs_list` 固定深度 1 | ① 大文件（如 1000+ 行源码）无法按行区间精准读取，既浪费上下文又丢尾部；② 探查深层目录需要多轮 `fs_list` |
| **G3** | `WORKSPACE_TOOL_NAMES` 缺少原生的 `fs_glob` 与 `fs_grep` | Agent 找文件/搜代码只能调 `bash` 跑 `find`/`grep` 或 PowerShell `Get-ChildItem`/`Select-String`：跨平台语法易出错、不会自动过滤 `node_modules`/`.git`、且容易触发审批或逃逸规则 |

---

## 2. 交付范围与非目标

### 2.1 交付清单（零新第三方依赖，不改 DB Schema）

1. **极简 `Sandbox` / `SandboxProvider` 抽象层（`backend/app/sandbox/`）**：
   - 定义 `Sandbox` 抽象基类与 `SandboxProvider` 接口；
   - 实现默认 `LocalSandbox` 与 `LocalSandboxProvider`，底层复用阶段 1 加固后的 `fs_service.py`、`workspace_utils.py` 与 `CommandProcess`；
   - `tools/registry.py` 中的 `fs_list`、`fs_read`、`fs_write`、`fs_glob`、`fs_grep`、`bash` 统一经由 `Sandbox` 执行（HITL 审批与命令策略校验仍保留在 L3 工具/审批层）。
2. **`fs_read` 分段行读 + `fs_list` 可选深度**：
   - `fs_read` 新增可选参数 `startLine`、`endLine`（1-indexed，闭区间），返回 `totalLines`、`startLine`、`endLine`；不传参数时 100% 向后兼容；
   - `fs_list` 新增可选参数 `maxDepth`（默认 `1`，范围 `1..3`），保持不传参时行为完全兼容。
3. **新增只读工具 `fs_glob` 与 `fs_grep`**：
   - 内置 `REPO_IGNORE_PATTERNS` 噪声目录过滤（预编译 `frozenset` + 单条合并正则）、1MB 单文件跳过、`\x00` 二进制跳过、防 symlink/junction 逃逸与循环目录；
   - 注册到 `tool_registry`（`replay_policy="safe"`），加入 `WORKSPACE_TOOL_NAMES`，并在 `db/bootstrap.py` 为老库已有内置 Agent 平滑补齐；
   - 前端自建 Agent 工具清单（`agent-builder-config.ts`）同步登记 `fs_glob` / `fs_grep`。
4. **Spec 同步与自动化测试**：
   - 同步更新 `openspec/specs/tools/spec.md`、`docs/architecture/07-tools.md`、`CLAUDE.md`；
   - 新增 `backend/tests/test_sandbox_tools.py` 覆盖抽象层、分段读、深度列举与搜索边界。

### 2.2 非目标（明确不做）

- ❌ 不引入 Docker / K8s / 云沙箱 Provider 实现（留待阶段 3，本阶段只铺好接口）。
- ❌ 不照搬 Deer-Flow 的 `lark_cli_broker`、`skill_view`、`prewarm`、`network_policy_events`、`redis ownership` 或 `/mnt/user-data` 虚拟路径映射。
- ❌ 不修改 SQLite 表结构、`StreamEvent` 协议或前端消息渲染结构（现有 `MessageParts` 已通用渲染任意 `tool_use` 卡片）。
- ❌ 不在 `Sandbox` 内混入 HITL 审批逻辑（审批、黑名单、逃逸拦截仍属 `hitl_approval.py` / `tools/registry.py`）。

---

## 3. 详细设计与实现规范

### 3.1 模块 A：极简 `Sandbox` 抽象层（`backend/app/sandbox/`）

目录结构（按 `CLAUDE.md §4.1` 保持克制，不建无意义子目录）：

```text
backend/app/sandbox/
├── __init__.py       # 暴露 Sandbox, SandboxProvider, get_sandbox_provider, get_sandbox_for_workspace
├── base.py           # Sandbox 与 SandboxProvider 抽象契约
├── local.py          # LocalSandbox 与 LocalSandboxProvider
└── search.py         # 行切分工具 + 忽略规则 + 本地 glob / grep 实现
```

#### `backend/app/sandbox/base.py`

```python
from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

from app.tools.types import ToolContext, ToolResult


class Sandbox(ABC):
    """Minimal workspace execution boundary shared by local and future container providers."""

    @abstractmethod
    def read_file(
        self,
        path: str,
        *,
        start_line: int | None = None,
        end_line: int | None = None,
    ) -> dict[str, Any]:
        ...

    @abstractmethod
    def write_file(self, path: str, content: str) -> dict[str, Any]:
        ...

    @abstractmethod
    def list_dir(self, path: str = "", *, max_depth: int = 1) -> dict[str, Any]:
        ...

    @abstractmethod
    def glob(self, pattern: str, path: str = "", *, max_results: int = 200) -> dict[str, Any]:
        ...

    @abstractmethod
    def grep(
        self,
        pattern: str,
        path: str = "",
        *,
        include: str | None = None,
        literal: bool = False,
        case_sensitive: bool = True,
        max_results: int = 100,
    ) -> dict[str, Any]:
        ...

    @abstractmethod
    async def execute_command(
        self,
        command: str,
        *,
        timeout: float,
        ctx: ToolContext,
    ) -> ToolResult:
        ...


class SandboxProvider(ABC):
    """Lifecycle and resolution boundary for workspace sandboxes."""

    @abstractmethod
    def acquire(self, workspace: dict[str, Any]) -> Sandbox:
        ...

    def release(self, conversation_id: str) -> None:
        return None
```

#### `backend/app/sandbox/local.py`

- `LocalSandbox(workspace: dict[str, Any])`：
  - `read_file(...)` → 委托 `fs_service.read_file_in_workspace(self.workspace, path, start_line=start_line, end_line=end_line)`
  - `write_file(...)` → 委托 `fs_service.write_file_in_workspace(self.workspace, path, content)`
  - `list_dir(...)` → 委托 `fs_service.list_dir_in_workspace(self.workspace, path, max_depth=max_depth)`
  - `glob(...)` → 委托 `sandbox.search.glob_in_workspace(self.workspace, ...)`
  - `grep(...)` → 委托 `sandbox.search.grep_in_workspace(self.workspace, ...)`
  - `execute_command(command, *, timeout, ctx)` → 复用现有 `CommandProcess(command, get_effective_cwd(self.workspace), timeout, ctx)`，保持流式输出、0.1s 急停、转后台与 Langfuse `ctx.observation` 埋点完全不变。
- `LocalSandboxProvider`：
  - `acquire(workspace)` 直接构造并返回 `LocalSandbox(workspace)`（无常驻进程，零内存占用）。
  - `release(conversation_id)` 为 no-op（预留给阶段 3 容器回收）。

#### `backend/app/sandbox/__init__.py`

提供单一入口函数供 L3 调用：

```python
_default_provider: SandboxProvider = LocalSandboxProvider()

def get_sandbox_provider() -> SandboxProvider:
    return _default_provider

def get_sandbox_for_workspace(workspace: dict[str, Any]) -> Sandbox:
    return _default_provider.acquire(workspace)
```

---

### 3.2 模块 B：`fs_read` 分段行读 & `fs_list` 深度列举

#### 3.2.1 行切分契约：`backend/app/sandbox/search.py`（参考 DeerFlow `read_file_contract.py`）

实现 2 个纯函数（不依赖 `str.splitlines()`，避免 `\f`、`\v`、`\u2028` 等字符错位行号）：

- `count_file_lines(content: str) -> int`
  - 空字符串返回 `0`；否则返回 `content.count("\n") + (0 if content.endswith("\n") else 1)`。
- `slice_file_lines(content: str, start_line: int | None = None, end_line: int | None = None) -> tuple[str, int, int, int]`
  - 输入 `content` 已做 `\r\n` / `\r` → `\n` 归一化。
  - 参数校验：
    - 拒绝 `bool`（Python 中 `isinstance(True, int)` 为真，须显式拒绝）。
    - `start_line is not None and start_line < 1` → `ValueError("startLine must be >= 1")`
    - `end_line is not None and end_line < 1` → `ValueError("endLine must be >= 1")`
    - 两者都提供且 `end_line < start_line` → `ValueError("endLine must be >= startLine")`
  - 计算 `total_lines = count_file_lines(content)`：
    - 空文件返回 `("", 0, 0, 0)`。
    - `effective_start = start_line or 1`，若 `effective_start > total_lines` 返回 `("", total_lines, effective_start, min(end_line or total_lines, total_lines))`（不报错，避免 Agent 猜行数翻页时中断）。
    - `effective_end = min(end_line or total_lines, total_lines)`，切片返回对应行拼回的字符串及 `(sliced, total_lines, effective_start, effective_end)`。

#### 3.2.2 升级 `fs_service.read_file_in_workspace()`

签名扩展为：
```python
def read_file_in_workspace(
    workspace: dict[str, Any],
    target: str,
    *,
    start_line: int | None = None,
    end_line: int | None = None,
) -> dict[str, Any]:
```

- 保持原有 `assert_path_within_workspace` + `_read_regular_file`（常规文件 + 1MB 有界读取）。
- 归一化换行后，若传入 `start_line` 或 `end_line`，先调用 `slice_file_lines` 截取目标区间，再对截取后的文本应用 `MAX_READ_CHARS`（50,000 字符）截断。
- 返回体在原有字段（`path`、`absolutePath`、`cwd`、`size`、`content`、`truncated`）基础上**新增** `totalLines`、`startLine`、`endLine`（前端 `routers/fs.py` 与现有调用方完全兼容）。

#### 3.2.3 升级 `fs_service.list_dir_in_workspace()`

签名扩展为：
```python
def list_dir_in_workspace(
    workspace: dict[str, Any],
    target: str = "",
    *,
    max_depth: int = 1,
) -> dict[str, Any]:
```

- `max_depth` 校验：非 `bool` 的整数，夹紧或校验在 `1..3`（超出范围抛 `ValueError("maxDepth must be between 1 and 3")`）。
- `max_depth == 1` 时返回格式与当前 **100% 一致**（`entries` 内仍为 `{"name", "isDirectory", "size?"}`，不破坏前端文件浏览器 `FileExplorerPanel`）。
- `max_depth > 1` 时：
  - 仅在递归子目录时复用 `REPO_IGNORE_PATTERNS` 跳过 `.git` / `node_modules` / `__pycache__` 等噪声目录；
  - 跳过符号链接/Windows Junction 目录（`os.path.normcase(os.path.realpath(child)) != os.path.normcase(child)`），防止循环与越界；
  - 子项 `name` 使用相对于 `target` 的 POSIX 路径（如 `src/app.py`），总条目上限 `500` 条，超出时在返回体附带 `"truncated": True`。

---

### 3.3 模块 C：原生搜索工具 `fs_glob` 与 `fs_grep`（`backend/app/sandbox/search.py`）

参考 Deer-Flow `deerflow/sandbox/search.py`，实现两个纯本地、跨平台、安全的搜索函数：

#### 3.3.1 共享忽略规则与安全遍历

- `REPO_IGNORE_PATTERNS`：
  ```python
  REPO_IGNORE_PATTERNS: tuple[str, ...] = (
      ".git", ".svn", ".hg", "node_modules", "__pycache__", ".venv", "venv",
      ".tox", ".nox", ".eggs", "*.egg-info", "site-packages", "dist", "build",
      ".next", ".nuxt", ".output", ".turbo", "target", "out", ".idea", ".vscode",
      "*.swp", "*.swo", "*~", ".DS_Store", "Thumbs.db", "desktop.ini",
      ".coverage", "coverage", ".nyc_output", "htmlcov",
      ".pytest_cache", ".mypy_cache", ".ruff_cache", ".agenthub-tmp-*",
  )
  ```
  - 预编译为 `exact: frozenset[str]`（经 `os.path.normcase`）+ 单条合并 `glob_re: re.Pattern[str]`，O(1) 过滤每个目录项。
  - 若用户在 `pattern` 或 `path` 中显式指明了被忽略目录名（例如 `path="dist"` 或 `pattern="dist/**/*.js"`），允许进入该显式起点，但继续过滤其下级噪声目录（如 `.git`、`node_modules`）。
- **安全遍历生成器 `_iter_workspace_files(workspace, base_rel_path)`**：
  1. 用 `assert_path_within_workspace(workspace, base_rel_path)` 解析搜索起点 `real_start` 与 `real_root = os.path.realpath(get_effective_cwd(workspace))`。
  2. 支持起点本身就是单个文件（主要用于 `fs_grep(pattern, path="src/app.py")`）。
  3. 目录遍历使用显式栈 + `visited: set[str]`，对每个子项：
     - 用 `os.path.realpath` 校验落点在 `real_root` 内；
     - 目录项若为 symlink 或 Windows junction（`os.path.normcase(real_child) != os.path.normcase(child)`），跳过不递归（防死循环与越界）；
     - 文件项若为外部 symlink，跳过；
     - 跳过 `entry.name.startswith(".agenthub-tmp-")`。
  4. 按 POSIX 相对路径排序输出，保证跨平台结果确定性。

#### 3.3.2 `glob_in_workspace()` → 工具 `fs_glob`

- **函数签名**：
  `glob_in_workspace(workspace, pattern: str, path: str = "", *, max_results: int = 200) -> dict[str, Any]`
- **参数校验**：
  - `pattern` 必须非空字符串，去除首尾空白；若含 `..` 路径段或以 `/`、盘符开头，拒绝并抛 `ValueError("pattern must be a relative glob inside the workspace")`。
  - `max_results` 夹紧在 `1..1000`（默认 `200`）。
- **匹配规则**：
  - 统一将 `pattern` 中的 `\` 转为 `/`，支持 `**` 跨层匹配（兼容 Python `PurePosixPath` / 自写轻量 `**` 正则转换，确保 `**/*.py` 能同时匹配根目录的 `a.py` 与深层的 `src/b.py`）。
- **返回结构**：
  ```json
  {
    "pattern": "**/*.py",
    "path": "backend",
    "matches": ["backend/app/main.py", "backend/app/config.py"],
    "count": 2,
    "truncated": false
  }
  ```

#### 3.3.3 `grep_in_workspace()` → 工具 `fs_grep`

- **函数签名**：
  ```python
  def grep_in_workspace(
      workspace: dict[str, Any],
      pattern: str,
      path: str = "",
      *,
      include: str | None = None,
      literal: bool = False,
      case_sensitive: bool = True,
      max_results: int = 100,
  ) -> dict[str, Any]:
  ```
- **参数校验**：
  - `pattern` 必须非空字符串；`literal=True` 时执行 `re.escape(pattern)`；非法正则捕获 `re.error` 并抛 `ValueError(f"Invalid regex pattern: {exc}")`。
  - `max_results` 夹紧在 `1..500`（默认 `100`）。
- **单文件保护**：
  - 仅读取 `stat.S_ISREG` 常规文件（复用阶段 1 防 FIFO 原则）；
  - 单文件超过 `MAX_GREP_FILE_BYTES = 1_048_576`（1MB）自动跳过；
  - 读入前 8192 字节检测 `b"\x00"`，命中则判定为二进制文件跳过；
  - `include` 的单段模式（如 `*.py`）按文件名过滤。多段模式支持相对搜索目录或工作区的路径；指定单文件 `path="src/a.py"` 时也可以使用 `include="src/*.py"`。
- **匹配与截断**：
  - 按 `\n` 逐行扫描（1-indexed `lineNumber`），单行文本去掉 `\r` 后截断至 `200` 字符（超长行加 `...`）。
  - 最多返回 `max_results` 条。发现下一条匹配时停止扫描并设 `truncated: True`；命中数恰好等于上限时返回 `False`。
- **返回结构**：
  ```json
  {
    "pattern": "build_sandbox_env",
    "path": "backend",
    "matches": [
      {"path": "backend/app/tools/command_scope.py", "lineNumber": 17, "line": "from app.services.env_policy import build_sandbox_env"}
    ],
    "count": 1,
    "truncated": false
  }
  ```

---

### 3.4 工具注册、内置 Agent 同步与前端配置

文件工具调用中，可选参数的 JSON `null` 与省略该参数等效。其他值仍按原有类型和范围处理。glob 模式去除 `.` 路径段后必须至少包含一段。

1. **`backend/app/tools/types.py`**：
   - 将 `"fs_glob"`、`"fs_grep"` 加入 `WORKSPACE_TOOL_NAMES`。
2. **`backend/app/tools/registry.py`**：
   - `_fs_list_handler`、`_fs_read_handler`、`_fs_write_handler`、`_bash_handler` 改为通过 `get_sandbox_for_workspace(ws)` 调用 `LocalSandbox`（`_fs_write_handler` 的 Review 审批与 `_bash_handler` 的黑名单 / 逃逸拦截 / 关键命令审批顺序保持完全不变）。
   - `fs_read` schema 新增可选属性 `startLine`（integer）、`endLine`（integer）。
   - `fs_list` schema 新增可选属性 `maxDepth`（integer）。
   - 新增 `_fs_glob_handler` 与 `_fs_grep_handler`，注册为 `ToolDefinition(..., replay_policy="safe")`：
     - `fs_glob`：`pattern`（required）、`path`、`maxResults`
     - `fs_grep`：`pattern`（required）、`path`、`include`、`literal`、`caseSensitive`、`maxResults`
3. **`backend/app/db/bootstrap.py`**：
   - 沿用第 326–331 行对 `list_background_tasks` / `cancel_background_task` 的做法：启动时扫描 `is_builtin = 1` 的 Agent，若其 `tool_names` 包含 `"fs_read"` 或 `"fs_list"`，自动补齐 `"fs_glob"` 与 `"fs_grep"`（保持幂等去重）。
4. **前端自建 Agent 配置**（`src/shared/agent-builder-config.ts` 或对应位置）：
   - 在可选工具清单与 `label` / `desc` 映射中补充 `fs_glob`（`按模式找文件`）与 `fs_grep`（`搜索文件内容`），并在代码型预设模板中默认勾选。

---

## 4. 文件变更清单

| 操作 | 文件路径 | 变更摘要 |
|---|---|---|
| **新增** | `backend/app/sandbox/__init__.py` | 暴露 `Sandbox` / `SandboxProvider` / `get_sandbox_for_workspace` |
| **新增** | `backend/app/sandbox/base.py` | 极简 `Sandbox` 与 `SandboxProvider` 抽象基类 |
| **新增** | `backend/app/sandbox/local.py` | `LocalSandbox` 与 `LocalSandboxProvider` |
| **新增** | `backend/app/sandbox/search.py` | 行切分、`REPO_IGNORE_PATTERNS`、`glob_in_workspace`、`grep_in_workspace` |
| **修改** | `backend/app/services/fs_service.py` | `read_file_in_workspace` 支持 `start_line`/`end_line`；`list_dir_in_workspace` 支持 `max_depth` |
| **修改** | `backend/app/tools/types.py` | `WORKSPACE_TOOL_NAMES` 增加 `fs_glob`、`fs_grep` |
| **修改** | `backend/app/tools/registry.py` | 工具经由 `get_sandbox_for_workspace` 执行；注册 `fs_glob` / `fs_grep`；扩展 `fs_read` / `fs_list` schema |
| **修改** | `backend/app/db/bootstrap.py` | 为已有内置 Agent 自动补齐 `fs_glob`、`fs_grep` |
| **修改** | `src/shared/agent-builder-config.ts` | 自建 Agent 工具面板登记 `fs_glob`、`fs_grep` |
| **同步 Spec** | `openspec/specs/tools/spec.md`、`docs/architecture/07-tools.md`、`CLAUDE.md` | 补充 `Sandbox` 抽象层、`fs_read` 分段读、`fs_list` 深度及 `fs_glob`/`fs_grep` 契约 |
| **新增测试** | `backend/tests/test_sandbox_tools.py` | 覆盖全部新增能力与边界用例 |

---

## 5. 测试与验收计划

新增 `backend/tests/test_sandbox_tools.py`，运行 `pytest backend/tests/test_sandbox_tools.py` 与全量 `backend/tests/`：

### 5.1 `Sandbox` 抽象与向后兼容
- `get_sandbox_for_workspace(ws)` 返回 `LocalSandbox`，通过 `tool_registry.execute` 调用 `fs_list` / `fs_read` / `fs_write` / `bash` 与阶段 1 行为 100% 一致（含 Review 审批、sandbox 配额、env 脱敏、逃逸拦截）。

### 5.2 `fs_read` 分段读 & `fs_list` 深度
- 不传 `startLine`/`endLine`：返回全文 + 准确的 `totalLines` / `startLine=1` / `endLine=totalLines`。
- 传 `startLine=2, endLine=4`：仅返回第 2–4 行，CRLF 文件行号准确，`\f` / `\u2028` 不错位行号。
- `startLine > totalLines`：返回空串与正确 `totalLines`，不抛异常。
- 非法参数（`startLine=0`、`endLine < startLine`、`startLine=True`）：返回 `ToolResult(ok=False)`。
- `fs_list(maxDepth=2)`：递归列出二级文件且跳过 `node_modules` / `.git`；`maxDepth=1` 返回结构与旧版完全一致；`maxDepth=4` 返回错误。

### 5.3 `fs_glob` 与 `fs_grep`
- `fs_glob("**/*.py")` 同时匹配根目录与嵌套目录，自动忽略 `node_modules` / `.git` / `__pycache__` / `.agenthub-tmp-*`。
- `fs_glob` 拒绝 `../**` 或绝对路径 pattern；超过 `maxResults` 返回 `truncated=True`。
- `fs_grep` 覆盖：正则匹配、大小写开关、`literal=True` 搜索含 `.*[]()` 的代码、`include="*.py"` 过滤、指定单文件 `path="a.py"`、超长行截断至 200 字符、非法正则返回 `ToolResult(ok=False)`。
- 大文件（>1MB）与二进制文件（含 `\x00`）被安全跳过；外部 symlink 与 Windows directory junction 绝不被穿透或泄露内容。
- `tool_registry.replay_policy("fs_glob") == "safe"`、`replay_policy("fs_grep") == "safe"`。
- 老库升级测试：`bootstrap_database` 对已有含 `fs_read` 的内置 Agent 自动补齐 `fs_glob` 与 `fs_grep`，且重复执行幂等。

---

## 6. 建议的实施顺序（小步提交）

遵循 `CLAUDE.md §7.2`（spec 与代码分离、一个 commit 一件事）：

1. `spec(tools): document sandbox abstraction, ranged fs_read, and fs_glob/fs_grep`
   - 更新 `openspec/specs/tools/spec.md`、`docs/architecture/07-tools.md`、`CLAUDE.md`
2. `feat(sandbox): add minimal Sandbox/LocalSandbox abstraction and ranged fs_read`
   - 新增 `backend/app/sandbox/`（`base.py`、`local.py`、`__init__.py`）与 `search.py` 行切分；升级 `fs_service.py` + 单测
3. `feat(tools): add fs_glob and fs_grep tools and wire Sandbox in tool registry`
   - 完成 `search.py` 的 glob/grep；改造 `registry.py`、`types.py`、`db/bootstrap.py`；前端 `agent-builder-config.ts` 同步登记 + 单测

完成所有改动后运行全量校验：
- 后端：`pytest backend/tests/`
- 前端/全仓库：`pnpm typecheck`、`pnpm lint`
