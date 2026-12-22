# Spec 20 — 本地沙箱加固（阶段 1 / P0，参考 Deer-Flow）

> 本开发文档参考 **Deer-Flow** 的本地沙箱安全与并发细节（`env_policy.py`、`file_operation_lock.py`、`local_sandbox.py`、`tools.py`），结合 AgentHub 现有 L3 工具执行层与双平台安全契约（[Spec 11](./11-platform.md)、[Spec 18](./18-runtime-guardrails-and-hitl.md)、[Spec 19](./19-pause-stop-and-long-tools.md)），在不引入新第三方依赖、不修改 SQLite Schema、不破坏现有前端与 SSE 事件契约的前提下，完成本地 Workspace 沙箱的 P0 加固。

---

## 1. 背景与当前缺口

AgentHub 已在 L3 实现路径边界校验（`workspace_utils.py`）、双平台 Bash 黑名单（`security.py`）、`sandbox` 模式配额（`fs_service.py`）与进程树流式管理（`command_scope.py`）。对照 Deer-Flow 的本地沙箱实践，当前仍存在 4 个明确安全与健壮性缺口：

| 编号 | 当前代码现状 | 风险 / 问题 |
|---|---|---|
| **G1** | `backend/app/tools/command_scope.py` 启动子进程时仅过滤 `LANGFUSE_PUBLIC_KEY` / `LANGFUSE_SECRET_KEY` | 宿主机 `OPENAI_API_KEY`、`ANTHROPIC_API_KEY`、`DEEPSEEK_API_KEY`、`DATABASE_URL`、`GH_PAT`、`SSH_AUTH_SOCK` 等凭据全部暴露给 Agent 执行的 shell |
| **G2** | `backend/app/services/workspace_utils.py` 的 `is_path_within` / `resolve_safe_path` 仅用 `os.path.abspath` | 未解析符号链接（symlink）。Workspace 内存在指向 `~/.ssh`、`/etc` 等目录的 symlink 时，`fs_read` / `fs_write` / `fs_list` 可逃逸出 workspace |
| **G3** | `backend/app/services/fs_service.py` 直接 `Path(abs_path).write_bytes(data)` 且无路径锁、读文件未校验 `S_ISREG` | ① 群聊多 Agent 并发写同一文件存在竞态与配额错算；② 写入中断可能留下半截脏文件；③ POSIX 下读到 FIFO/设备文件会阻塞线程 |
| **G4** | `backend/app/services/security.py` 仅拦截破坏性命令，未拦截 `sandbox` 模式下 Bash 访问 workspace 外部路径 | Agent 可通过 `cat ~/.ssh/id_rsa`、`cd ../../..`、`type $env:USERPROFILE\.aws\credentials` 等命令绕过 `fs_read` 边界 |

---

## 2. 交付范围与非目标

### 2.1 交付清单（一期交付，零新依赖）

1. **Bash 子进程环境变量脱敏**：新增 `backend/app/services/env_policy.py`，在 `CommandProcess.start()` 中清洗继承自宿主机的敏感环境变量。
2. **统一 `realpath` Symlink 防护**：升级 `workspace_utils.py` 路径边界解析，确保 `fs_read`、`fs_write`、`fs_list`、`deploy_workspace`、`routers/fs.py` 与 `hitl_approval.py` 全部防符号链接逃逸。
3. **原子写入 + 路径级并发锁 + 常规文件校验**：升级 `fs_service.py`，写盘加按路径的轻量级 `WeakValueDictionary` 锁并走临时文件 `os.replace` 原子替换；读盘前置 `S_ISREG` 检查防 FIFO 挂死。
4. **`sandbox` 模式 Bash 路径逃逸拦截**：在 `security.py` 新增 `find_sandbox_escape_pattern()`，仅对 `workspace.mode == "sandbox"` 生效，接入 `_bash_handler` 与 `hitl_approval.baseline`。
5. **Spec 同步与自动化测试**：同步更新 `openspec/specs/platform-security/spec.md` 与 `docs/architecture/11-platform.md`，并补齐 `pytest` 单元测试。

### 2.2 非目标（明确不做）

- ❌ 不引入 Docker / K8s / E2B / Redis 等外部依赖（属于后续 P2 规划）。
- ❌ 不引入 `Sandbox` 抽象基类重构或新增 `fs_glob` / `fs_grep` 工具（属于 P1 规划）。
- ❌ 不改变 `local` 模式的 Bash 路径自由度（避免误杀真实项目开发命令）。
- ❌ 不修改数据库表结构、前端 UI 或 `StreamEvent` 协议。

---

## 3. 详细设计与实现规范

### 3.1 子项 1：Bash 子进程环境变量脱敏

#### 新增文件：`backend/app/services/env_policy.py`

参考 Deer-Flow `deerflow/sandbox/env_policy.py`，提供纯函数清洗策略：

```python
SECRET_NAME_PATTERNS: tuple[str, ...] = (
    "*KEY*",
    "*SECRET*",
    "*TOKEN*",
    "*PASS*",
    "*CREDENTIAL*",
    "*DSN*",
)

BLOCKED_EXACT_NAMES: frozenset[str] = frozenset({
    "DATABASE_URL",
    "DATABASE_URI",
    "REDIS_URL",
    "MONGODB_URI",
    "MONGO_URL",
    "AMQP_URL",
    "RABBITMQ_URL",
    "POSTGRES_URL",
    "POSTGRESQL_URL",
    "MYSQL_URL",
    "CLICKHOUSE_URL",
    "CONNECTION_STRING",
    "CONN_STR",
    "GH_PAT",
    "GITHUB_PAT",
    "MYSQL_PWD",
    "REDISCLI_AUTH",
    "REDIS_AUTH",
    "PGSERVICEFILE",
    "SSH_AUTH_SOCK",
})
```

**核心接口**：

- `is_blocked_env_name(name: str) -> bool`
  - 将 `name` 转大写后，先查 `BLOCKED_EXACT_NAMES`，再按 `fnmatch.fnmatchcase` 匹配 `SECRET_NAME_PATTERNS`。
  - 注意：`PATH`、`HOME`、`USERPROFILE`、`PWD`、`OLDPWD`、`TEMP`、`TMP`、`SystemRoot`、`COMSPEC`、`VIRTUAL_ENV`、`PYTHONPATH`、`LANG` 等基础系统变量均不命中上述规则，必须完整保留。
- `build_sandbox_env(base_env: Mapping[str, str] | None = None, injected: Mapping[str, str] | None = None) -> dict[str, str]`
  - 默认以 `os.environ` 为输入，剔除所有 `is_blocked_env_name(k) == True` 的键。
  - 若 `injected` 非空，校验键名符合 `^[A-Za-z_][A-Za-z0-9_]*$` 后覆盖写入（为后续显式注入预留安全契约）。

#### 接入点：`backend/app/tools/command_scope.py`

替换 `CommandProcess.start()` 中原有的硬编码过滤（第 128-129 行）：

```python
from app.services.env_policy import build_sandbox_env

env = build_sandbox_env()
```

> **策略约定**：`sandbox` 与 `local` 模式默认统一启用环境变量脱敏。本地项目如需读取项目密钥，应由项目自身加载 `.env` 文件，而不应从 AgentHub 宿主进程继承全局 API Key。

---

### 3.2 子项 2：文件系统防护升级（Symlink + 原子写 + 路径锁 + 常规文件校验）

#### 3.2.1 统一 `realpath` 边界校验：`backend/app/services/workspace_utils.py`

升级 `resolve_safe_path(workspace, target)`：

1. 先按现有逻辑基于 `cwd = get_effective_cwd(workspace)` 拼接 `candidate` 并做 `abspath` 初步判断（拦截明显 `../../`）。
2. 对 `cwd` 调用 `real_cwd = os.path.realpath(cwd)`。
3. 对 `candidate` 调用 `real_target = os.path.realpath(candidate)`：
   - Python 的 `os.path.realpath()` 会解析路径中所有已存在的符号链接段（即使末尾新文件名尚不存在，其父目录中的 symlink 也会被展开）。
4. 校验 `is_path_within(real_target, real_cwd)`：
   - 必须同时处理 Windows 大小写不敏感（`is_path_within` 已有 `IS_WINDOWS` 的 `.lower()` 分支）。
   - 若落点在 `real_cwd` 之外，返回 `None`（由 `assert_path_within_workspace` 抛出 `PermissionError`）。
5. 额外检查：如果 `target` 本身指向一个悬空符号链接（`os.path.islink(candidate)` 为真但目标不存在），且 `real_target` 指向外部，同样会被第 4 步拦截。

> **连带收益**：`fs_read`、`fs_write`、`fs_list`、`read_if_exists`、`deploy_workspace` 与 `routers/fs.py` 全部复用 `assert_path_within_workspace`，一处修复全链路生效；`hitl_approval.py` 中重复的 `realpath` 检查可保持兼容或简化。

#### 3.2.2 路径级并发锁 + 原子写入 + 常规文件校验：`backend/app/services/fs_service.py`

1. **轻量级路径锁**（参考 Deer-Flow `file_operation_lock.py`）：
   - 在 `fs_service.py` 内维护：
     ```python
     _FILE_LOCKS: weakref.WeakValueDictionary[str, threading.Lock] = weakref.WeakValueDictionary()
     _FILE_LOCKS_GUARD = threading.Lock()
     ```
   - `get_file_lock(real_path: str) -> threading.Lock`：使用规范化后的 `real_path`（Windows 下 `.lower()`）作为 key，无引用时 GC 自动回收，不泄漏内存。
   - **配额锁**：`sandbox` 模式下，同一 workspace 的「配额扫描 + 写盘」可按 `workspace["id"]` 加一把 workspace 级锁（同样用 `WeakValueDictionary`），防止两个并发 `fs_write` 同时通过 100MB/1000 文件校验导致配额击穿。

2. **原子写入**：
   - 在 `write_file_in_workspace()` 中，确保父目录存在后：
     1. 若目标已存在且不是常规文件（如目录、FIFO、设备文件），拒绝写入并抛出 `ValueError`。
     2. 在 `os.path.dirname(abs_path)` 下创建同目录临时文件（前缀 `.agenthub-tmp-`，确保与目标在同一文件系统以保证 `os.replace` 原子性）。
     3. 写入字节、`flush()`、关闭句柄后执行 `os.replace(tmp_path, abs_path)`。
     4. 若任意步骤异常，在 `except` 中 `suppress(OSError)` 删除残留临时文件后再抛出异常。
   - 保持现有 `_scan_workspace_usage` 忽略临时文件或因锁串行化不会统计残留临时文件。
   - 保持 `list_dir_in_workspace` 现有 `entry.name.startswith(".")` 规则，`.agenthub-tmp-*` 不会暴露给前端文件浏览器。

3. **常规文件校验（防 FIFO 阻塞）**：
   - 在 `read_file_in_workspace()` 与 `read_if_exists()` 中：
     - POSIX 下使用 `os.open(abs_path, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0))` 打开文件描述符，并用 `os.fstat(fd).st_mode` 校验 `stat.S_ISREG(mode)`：
       - 若是目录，抛出 `ValueError(f"Not a file: {target}")`（保持现有错误语义）。
       - 若非普通文件（FIFO / socket / char/block device），立即关闭 fd 并抛出 `ValueError(f"Not a regular file: {target}")`。
     - 通过同一个 fd 读取最多 `MAX_READ_BYTES + 1` 字节（避免 TOCTOU 竞态与大文件 OOM），超过 `MAX_READ_BYTES` 抛出原有超限错误。
     - Windows 下 `os.open` 无 `O_NONBLOCK`，同样走 `os.fstat(fd)` + `stat.S_ISREG` 校验即可。

---

### 3.3 子项 3：`sandbox` 模式 Bash 路径逃逸拦截

#### 扩展文件：`backend/app/services/security.py`

新增 `find_sandbox_escape_pattern(command: str, platform: Platform | None = None) -> tuple[str, str] | None`（返回 `(reason, matched_text)` 或 `None`）。

**触发条件**：仅当 `workspace.get("mode") == "sandbox"` 时调用；`workspace.get("mode") == "local"` 时**不调用**。

**拦截规则（双平台）**：

| 规则类别 | 匹配特征 | 说明 |
|---|---|---|
| **父目录穿越** | `(?:^|[\s"'=;/\\])(?:\.\.[/\\]|\.\.$|\.\.(?=[\s"'|;&]))` | 拦 `cd ..`、`cat ../secret`、`type ..\..\foo`；不误杀 `git diff a..b`、`echo "a...b"` |
| **Home / 用户目录展开** | 两平台匹配词首的裸 `~` 和波浪线路径；POSIX 还匹配指定用户名及 HOME 展开。Windows 匹配 HOME、USERPROFILE、APPDATA、LOCALAPPDATA、SystemRoot 的 PowerShell 展开（含花括号）与百分号展开 | Git 修订表达式中的波浪线放行 |
| **URI 协议绕过** | `\bfile://`（忽略大小写） | 拦 `curl file:///etc/passwd` 等 |
| **环境重绑逃逸（POSIX）** | `(?<!\$)\bPWD\s*=`, `\bCDPATH\s*=` | 拦通过改写 `PWD`/`CDPATH` 诱导相对路径跳出 workspace |
| **敏感/系统绝对路径** | POSIX 系统目录 /etc、/private、/proc、/sys、/root、/var/run、/Users、/home；Windows 任意盘符绝对路径（两种斜杠）、UNC 和设备路径；两平台的 .ssh、.aws、.kube、.gnupg | sandbox 命令使用工作区相对路径 |

> **防误杀约束**：
> - 明确放行常用命令中出现的合法符号，如 `...`（省略号）、`a..b`（git range）、`http://` / `https://` URL 中的 `/`、`/dev/null`（POSIX 常见丢弃输出用法）。
> - 错误提示需明确引导模型改正：
>   `Command blocked in sandbox mode ({reason}): only relative paths inside the workspace are allowed.`

#### 接入点：

1. `backend/app/tools/registry.py` — `_bash_handler()`：
   - 在 `ws = get_workspace_for_conversation(ctx.conversation_id)` 之后、HITL 审批之前：
     ```python
     if ws.get("mode") == "sandbox":
         escape = find_sandbox_escape_pattern(command)
         if escape is not None:
             reason, _ = escape
             return ToolResult(
                 False,
                 error=f"Command blocked in sandbox mode ({reason}): only paths inside the workspace are allowed.",
             )
     ```
2. `backend/app/services/hitl_approval.py` — `baseline()`：
   - 在 `name == "bash"` 分支中，`find_banned_pattern(command)` 之后同步加入相同的 `sandbox` 模式逃逸校验，确保审批前阶段即拦截，不会弹出无意义的审批卡。

---

## 4. 文件变更清单

| 操作 | 文件路径 | 变更摘要 |
|---|---|---|
| **新增** | `backend/app/services/env_policy.py` | 环境变量脱敏规则与 `build_sandbox_env()` |
| **修改** | `backend/app/tools/command_scope.py` | `CommandProcess.start()` 改用 `build_sandbox_env()` |
| **修改** | `backend/app/services/workspace_utils.py` | `resolve_safe_path()` 增加 `os.path.realpath` 防 symlink 逃逸 |
| **修改** | `backend/app/services/fs_service.py` | 路径/配额 `WeakValueDictionary` 锁、临时文件 `os.replace` 原子写、`fstat` + `S_ISREG` 常规文件读取 |
| **修改** | `backend/app/services/security.py` | 新增 `find_sandbox_escape_pattern()` 双平台规则 |
| **修改** | `backend/app/tools/registry.py` | `_bash_handler` 接入 `sandbox` 模式路径逃逸拦截 |
| **修改** | `backend/app/services/hitl_approval.py` | `baseline` 接入 `sandbox` 模式路径逃逸拦截 |
| **同步 Spec** | `openspec/specs/platform-security/spec.md` | 补充环境变量脱敏、symlink 防护、原子写、`sandbox` Bash 边界要求 |
| **同步 Spec** | `docs/architecture/11-platform.md` | 同步环境变量脱敏名单与 `sandbox` 路径逃逸规则表 |
| **新增测试** | `backend/tests/test_local_sandbox_hardening.py` | 覆盖全部 3 个子项与回归边界 |

---

## 5. 测试与验收计划

新增 `backend/tests/test_local_sandbox_hardening.py`，通过 `pytest backend/tests/test_local_sandbox_hardening.py` 与现有 `pytest backend/tests/test_bash_tool.py` 验证：

### 5.1 环境变量脱敏测试
- 含 `OPENAI_API_KEY`、`ANTHROPIC_API_KEY`、`MY_APP_SECRET`、`GITHUB_TOKEN`、`DB_PASS`、`DATABASE_URL`、`SSH_AUTH_SOCK`、`GH_PAT` 的环境被全部移除。
- `PATH`、`HOME`、`USERPROFILE`、`PWD`、`VIRTUAL_ENV`、`PYTHONPATH`、`TEMP` 完整保留。
- 实际拉起 `CommandProcess` 打印环境变量，确认子进程读不到被注入到宿主 `monkeypatch.setenv` 的假 `OPENAI_API_KEY`。
- 非法 `injected` 键名（如 `FOO;rm -rf /`）触发 `ValueError`。

### 5.2 文件系统安全与并发测试
- **Symlink 逃逸**：在 workspace 内创建指向 workspace 外目录/文件的 symlink（Windows 无 symlink 权限时用 `pytest.skip` 优雅跳过），验证：
  - `read_file_in_workspace` 抛出 `PermissionError`
  - `write_file_in_workspace` 抛出 `PermissionError`
  - `list_dir_in_workspace` 抛出 `PermissionError`
- **悬空 symlink 指向外部**：通过该 symlink 写入新文件时被 `PermissionError` 拦截。
- **原子写入**：模拟写入异常时，原文件内容完好且目录中无残留 `.agenthub-tmp-*` 文件。
- **并发写一致性**：多线程并发调用 `write_file_in_workspace` 写同一目标文件，最终内容必须是某一次完整写入（无交错撕裂）；`sandbox` 模式下并发写入多个大文件不击穿 100MB / 1000 文件配额。
- **常规文件校验**：POSIX 下对 `os.mkfifo` 创建的命名管道调用 `read_file_in_workspace`，立即返回 `ValueError` 而不阻塞超时。

### 5.3 `sandbox` 模式 Bash 逃逸测试
- `sandbox` 模式下拦截：`cd ..`、`cat ../a.txt`、`cat ~/.ssh/id_rsa`、`cat $HOME/.aws/credentials`、`curl file:///etc/passwd`、`type $env:USERPROFILE\.ssh\id_rsa`、`type C:\Windows\win.ini`。
- `sandbox` 模式下放行：`echo hi`、`ls src/`、`python script.py > /dev/null 2>&1`、`git log HEAD~1..HEAD`、`echo "a...b"`。
- `local` 模式下：`cat ../README.md`、`cd .. && ls` **不被拦截**（保持现有本地开发体验）。
- 审批前置：`hitl_approval.baseline(conv_id, "bash", {"command": "cat ~/.ssh/id_rsa"})` 在 `sandbox` 模式下直接抛 `ValueError`，不进入审批流。

---

## 6. 建议的实施顺序（小步提交）

遵循 `CLAUDE.md §7.2`（一个 commit 一件事，spec 与代码分离）：

1. `spec(platform-security): document P0 local sandbox hardening contracts`
   - 更新 `openspec/specs/platform-security/spec.md` 与 `docs/architecture/11-platform.md`
2. `feat(security): scrub secret env vars from bash subprocesses`
   - 新增 `env_policy.py`，接入 `command_scope.py` + 单测
3. `feat(workspace): enforce realpath symlink checks, atomic writes and file locks`
   - 升级 `workspace_utils.py` 与 `fs_service.py` + 单测
4. `feat(security): block bash workspace path escapes in sandbox mode`
   - 升级 `security.py`、`tools/registry.py`、`hitl_approval.py` + 单测

完成所有改动后运行全量校验：
- 后端：`pytest backend/tests/`
- 前端/全仓库类型与 lint：`pnpm typecheck`、`pnpm lint`
