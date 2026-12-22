# Spec 23 — Skills 统一管理与多目标分发（参考 CC Switch）

> 状态：**已实现（Phase 1–3 完成）**
>
> 参考对标：CC Switch Skills 管理（SSOT 中心仓 + 多目标勾选矩阵 + 未纳管扫描导入 + 远程仓库发现与更新）
>
> 关联规格：`docs/architecture/11-platform.md`（双平台路径与命令）、`docs/architecture/22-external-agent-providers.md`（外部 Provider 实例与 home 隔离）

---

## 1. 背景与目标

当前用户本机通常同时使用多个 AI Coding 工具（Claude Code、Codex、Antigravity、Gemini CLI、Cursor、OpenCode、Kiro、Pi 等）以及 AgentHub 自身的内置 Agent。各工具的 `skills/` 目录分散在不同位置，维护 Skill 面临以下痛点：

- 同一份 `SKILL.md` 需要在多个工具目录间手工复制，修改后难以保持同步；
- 无法直观看到某个 Skill 在哪些工具中已启用、本机散落了哪些未纳管的 Skill；
- 缺少统一入口浏览外部 Skill 仓库、一键安装和检查更新；
- AgentHub 内置 Agent（`CustomAgentAdapter` / `ClaudeCodeAdapter`）尚无标准化的 Skill 挂载与按需加载机制。

### 核心目标

1. **SSOT 中心仓**：所有受管 Skill 统一存储于 `<dataDir>/skills/<slug>/`，作为唯一真相源。
2. **多目标矩阵分发**：在可视化矩阵中以勾选框（`Skill × Target`）一键启用/停用，自动将 Skill 同步到各目标工具目录（Windows 优先 Directory Junction，POSIX 优先 Symlink，不支持时降级为 Copy）。
3. **未纳管扫描与导入**：自动发现散落在各目标目录中的实体 Skill，顶部横幅提示并支持一键导入纳管或忽略。
4. **发现与检查更新**：支持配置 GitHub / Git 仓库源，提供「发现」Tab 浏览安装与「检查更新」批量升级。
5. **融合 AgentHub 生态**：同时覆盖本机全局 CLI 目录、AgentHub `provider_instances` 隔离 home 目录，以及 AgentHub 内置 Agent 的运行时渐进式注入（Phase 3）。

---

## 2. 五层架构映射（遵守 CLAUDE.md §3.1）

```text
L5 UI 组件（src/components/skills/）
   ├─ SkillsWorkspace.tsx            全宽管理主视图（顶栏 / Tab / 筛选 / 矩阵）
   ├─ SkillsMatrixTable.tsx          Skill × Target 勾选矩阵与列计数
   ├─ UnmanagedSkillsBanner.tsx      未纳管提示横幅 + 导入确认弹窗
   ├─ SkillDiscoverPanel.tsx         「发现」Tab 仓库浏览与一键安装
   ├─ AddSkillDialog.tsx             新建本地 / 导入本地目录 / Git URL 安装
   ├─ SkillEditorDrawer.tsx          SKILL.md 查看与编辑抽屉（CodeMirror / Markdown）
   └─ SkillReposDialog.tsx           远程仓库源管理弹窗
          ↑↓  REST API（/api/skills/*）
L4 State + Transport
   ├─ src/stores/skills-store.ts     Zustand + Immer（列表、矩阵乐观更新、筛选、未纳管状态）
   └─ src/lib/skills-api.ts          Typed API 客户端
          ↑↓
L3 Application Services（backend/app/）
   ├─ routers/skills.py              FastAPI 路由层（Pydantic 入参校验）
   ├─ services/skill_parser.py       SKILL.md frontmatter 解析、slug 校验、SHA-256 计算
   ├─ services/skill_targets.py      Target Registry（内置 CLI 默认路径 + 动态 Provider 实例）
   ├─ services/skill_sync.py         跨平台同步引擎（Junction / Symlink / Copy + 冲突检测）
   ├─ services/skill_service.py      CRUD、未纳管扫描、导入、忽略、批量切换
   ├─ services/skill_repo_service.py 远程仓库索引拉取、发现、安装、检查更新
   └─ services/skill_runtime.py      [Phase 3] 内置 Agent 渐进式 Skill 注入与 read_skill 工具
          ↑↓
L2 Adapters（Phase 3 透传）
   └─ agent_runner.py / tools/registry.py   挂载已启用 Skill 索引与 read_skill 只读工具
          ↑↓
L1 Persistence
   ├─ SQLite：skills / skill_deployments / skill_repos / skill_ignored_paths
   └─ 文件系统：<dataDir>/skills/<slug>/（SSOT） + 各目标工具 skills/ 目录
```

---

## 3. 目标注册表（Target Registry）

每个分发目标抽象为 `SkillTarget`，包含静态内置 CLI 目标与动态目标两类：

```python
class SkillTarget(BaseModel):
    id: str                           # 稳定唯一标识，如 "claude-code", "codex", "antigravity"
    name: str                         # 展示名称，如 "Claude Code"
    icon: str                         # 前端图标 key
    kind: Literal["local_cli", "provider_instance", "agenthub_builtin"]
    skillsDir: str | None             # 磁盘绝对路径；agenthub_builtin 为 None
    detected: bool                    # 宿主机是否检测到该工具目录/父目录
    enabledCount: int = 0             # 当前已启用的 Skill 数量（表头数字角标）
```

### 3.1 内置本机 CLI 目标清单（默认路径）

路径中的 `~` 在运行时由 `Path.home()` 展开；允许用户在高级设置中覆盖自定义路径。

| `id` | 名称 | 默认 Skills 目录 |
|---|---|---|
| `claude-code` | Claude Code | `~/.claude/skills` |
| `codex` | Codex | `~/.codex/skills` |
| `antigravity` | Antigravity | `~/.gemini/antigravity/skills`（兼容读取 `~/.gemini/config/skills`） |
| `gemini-cli` | Gemini CLI | `~/.gemini/skills` |
| `cursor` | Cursor | `~/.cursor/skills` |
| `opencode` | OpenCode | `~/.config/opencode/skills` |
| `kiro` | Kiro | `~/.kiro/skills` |
| `pi` | Pi | `~/.pi/agent/skills` |
| `windsurf` | Windsurf | `~/.codeium/windsurf/skills` |
| `copilot` | GitHub Copilot | `~/.copilot/skills` |
| `agenthub-builtin` | AgentHub 内置 | 无磁盘目录（运行时注入，Phase 3） |

### 3.2 动态 Provider 实例目标（衔接 Spec 22）

对于 `provider_instances` 表中 `homeMode == "isolated"` 且已启用的外部 Provider 实例（例如隔离模式的 Codex / Claude CLI），系统自动派生对应的目标项（`id = f"provider:{instance.id}"`），其 `skillsDir` 指向 `<dataDir>/providers/<instance.id>/.../skills`，保证隔离环境下同样可通过矩阵管理 Skills。

---

## 4. L1 持久化设计

### 4.1 磁盘 SSOT 目录规范

- 根目录：`<get_data_dir()>/skills/`
- 每个 Skill 独占一个子目录 `<slug>/`，必须包含 `SKILL.md`（大小写精确匹配，兼容读取 `skill.md` 并在导入时规范化）。
- `SKILL.md` Frontmatter 规范（YAML）：

```markdown
---
name: diagnosing-bugs
description: Diagnosis loop for hard bugs and performance regressions.
---

# Diagnosing Bugs
...
```

- 允许携带附属目录（`references/`、`scripts/`、`assets/`），整体作为原子目录参与同步与哈希计算。

### 4.2 SQLite Schema（`backend/app/db/bootstrap.py`）

沿用项目现有约定：`TEXT` 主键（带前缀如 `skl_`, `srp_`）、`INTEGER` 毫秒时间戳、`snake_case` 列名。

```sql
-- 1. 受管 Skill 主表（SSOT 元数据）
CREATE TABLE IF NOT EXISTS skills (
  id              TEXT PRIMARY KEY,              -- skl_<uuid>
  slug            TEXT NOT NULL UNIQUE,          -- 目录名，仅 [a-z0-9][a-z0-9-_]*
  name            TEXT NOT NULL,
  description     TEXT NOT NULL DEFAULT '',
  source_type     TEXT NOT NULL DEFAULT 'local', -- 'local' | 'git' | 'imported'
  repo_id         TEXT,                          -- 关联 skill_repos.id（可空）
  repo_url        TEXT,                          -- 来源仓库 URL（可空）
  repo_subpath    TEXT,                          -- 仓库内相对路径，如 skills/grill-me
  branch          TEXT,                          -- 跟踪分支
  commit_sha      TEXT,                          -- 当前本地对应 commit SHA
  remote_sha      TEXT,                          -- 上次检查更新发现的远端 SHA
  content_hash    TEXT NOT NULL,                 -- 目录内容 SHA-256，用于检测变更
  created_at      INTEGER NOT NULL,
  updated_at      INTEGER NOT NULL
);

-- 2. 分发矩阵表（Skill × Target）
CREATE TABLE IF NOT EXISTS skill_deployments (
  skill_id        TEXT NOT NULL REFERENCES skills(id) ON DELETE CASCADE,
  target_id       TEXT NOT NULL,                 -- 对应 SkillTarget.id
  enabled         INTEGER NOT NULL DEFAULT 1,    -- 0 | 1
  sync_mode       TEXT NOT NULL DEFAULT 'junction', -- 'symlink' | 'junction' | 'copy' | 'runtime'
  target_path     TEXT,                          -- 实际写入的目标绝对路径
  synced_hash     TEXT,                          -- 上次同步时的 content_hash
  sync_status     TEXT NOT NULL DEFAULT 'synced', -- 'synced' | 'drifted' | 'error'
  last_error      TEXT,
  updated_at      INTEGER NOT NULL,
  PRIMARY KEY (skill_id, target_id)
);

CREATE INDEX IF NOT EXISTS idx_skill_deployments_target
  ON skill_deployments(target_id, enabled);

-- 3. 远程 Skill 仓库源表（「发现」Tab）
CREATE TABLE IF NOT EXISTS skill_repos (
  id              TEXT PRIMARY KEY,              -- srp_<uuid>
  name            TEXT NOT NULL,
  repo_url        TEXT NOT NULL UNIQUE,          -- https://github.com/owner/repo
  branch          TEXT NOT NULL DEFAULT 'main',
  skills_root     TEXT NOT NULL DEFAULT '',      -- 仓库内扫描根路径，如 "skills" 或 ""
  enabled         INTEGER NOT NULL DEFAULT 1,
  cached_index_json TEXT,                        -- 缓存的远端 Skill 列表 JSON
  last_fetched_at INTEGER,
  created_at      INTEGER NOT NULL,
  updated_at      INTEGER NOT NULL
);

-- 4. 未纳管路径忽略表
CREATE TABLE IF NOT EXISTS skill_ignored_paths (
  target_id       TEXT NOT NULL,
  path_hash       TEXT NOT NULL,                 -- 归一化绝对路径的 SHA-256
  raw_path        TEXT NOT NULL,
  ignored_at      INTEGER NOT NULL,
  PRIMARY KEY (target_id, path_hash)
);
```

---

## 5. L3 后端核心服务与算法

### 5.1 解析与校验（`skill_parser.py`）

- **Slug 校验**：`SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")`，拒绝任何包含 `/`、`\`、`..` 或空字符的目录名。
- **Frontmatter 解析**：提取文件开头 `--- ... ---` 中的 `name`、`description`（使用 `yaml.safe_load` 或轻量键值解析器，不引入重依赖）；若缺少 `name` 回退为 `slug`，缺少 `description` 回退为正文首个非标题段落前 200 字。
- **内容哈希**：按相对路径排序遍历 Skill 目录（跳过 `.git`、`__pycache__`、`node_modules`），计算所有文件相对路径 + 字节内容的 SHA-256，用于判定是否发生漂移（`drifted`）。

### 5.2 跨平台同步引擎（`skill_sync.py`）

#### 启用（`deploy_skill(skill, target)`）
1. 确保 `target.skillsDir` 存在（`mkdir(parents=True, exist_ok=True)`）。
2. 目标路径 `dst = Path(target.skillsDir) / skill.slug`，校验 `dst.parent == Path(target.skillsDir).resolve()`。
3. **冲突处理**：
   - 若 `dst` 已是指向同一 SSOT 目录的合法链接 → 直接幂等返回 `synced`。
   - 若 `dst` 存在且是**非受管实体目录** → 返回 `409 Conflict`（前端提示用户先导入或选择覆盖，绝不静默覆盖用户手工文件）。
4. **链接/复制策略**：
   - **POSIX（macOS / Linux）**：`os.symlink(src, dst, target_is_directory=True)` → `sync_mode = "symlink"`。
   - **Windows**：
     1. 优先创建 **Directory Junction**（调用 `subprocess.run(["cmd", "/c", "mklink", "/J", str(dst), str(src)])` 或 `_winapi.CreateJunction`（Python 3.13+ 原生支持，本项目后端即为 Python 3.13！））。Junction **无需管理员权限**，且对所有 Node/Python/Go CLI 完全透明。
     2. 若因跨网络盘/非 NTFS 等原因失败，先尝试 `os.symlink`；再失败则降级为 `shutil.copytree(src, dst)`，记录 `sync_mode = "copy"` 与 `synced_hash = skill.content_hash`。
5. 写入/更新 `skill_deployments` 表。

#### 停用（`undeploy_skill(skill, target)`）
1. 校验 `dst` 处于 `target.skillsDir` 直接子级。
2. **安全移除**：
   - 若 `dst.is_symlink()` 或 Windows Junction（`dst.is_junction()`，Python 3.12+ 原生支持）：**仅移除链接本身**（`os.unlink(dst)` / `os.rmdir(dst)`），绝对不递归删除源目录。
   - 若为 `copy` 模式：先比对当前目录哈希与 `synced_hash`；若一致则 `shutil.rmtree(dst)`；若被外部修改且请求未传 `force=true`，返回 `409 Conflict` 提示用户确认（避免丢失本地修改）。
3. 更新 `skill_deployments.enabled = 0`（或删除部署记录）。

#### 内容修改后的重同步
- 当用户通过编辑器修改 SSOT 中的 `SKILL.md` 或拉取远端更新后：
  - `symlink` / `junction` 模式的部署自动生效，仅更新 `synced_hash`；
  - `copy` 模式的已启用部署自动触发覆写重同步。

### 5.3 未纳管扫描与导入（`skill_service.py`）

- **扫描算法** `scan_unmanaged()`:
  1. 遍历所有 `skillsDir` 存在的 `SkillTarget`。
  2. 列出 `skillsDir` 下一级子目录（忽略以 `.` 开头的隐藏目录）。
  3. 跳过以下目录：
     - 解析真实路径（`os.path.realpath`）后落在 SSOT 根目录下的（已纳管）；
     - 存在于 `skill_ignored_paths` 中的；
     - 目录内不存在 `SKILL.md` / `skill.md` 的。
  4. 解析每个未纳管目录的 `name`、`description`、文件数、来源 `target_id`、是否与现有 SSOT `slug` 冲突，返回列表。
- **导入算法** `import_unmanaged(items)`:
  - 支持两种模式：
    - `move_and_link`（默认，同 CC Switch）：将原目录原子移动/复制到 SSOT `<slug>/` → 写入 `skills` 表 → 在原目标位置创建指向 SSOT 的链接并写入 `skill_deployments(enabled=1)`。
    - `copy_only`：仅复制到 SSOT，不改原目录。
  - 若 `slug` 冲突，支持 `rename`（自动追加 `-2` 或用户指定新 slug）或 `overwrite`。

### 5.4 远程仓库发现与更新（`skill_repo_service.py`）

- **仓库索引拉取**：
  - 针对 GitHub 仓库优先使用 GitHub Contents / Git Trees API（`GET /repos/{owner}/{repo}/git/trees/{branch}?recursive=1`）定位所有 `**/SKILL.md` 路径，避免整库 clone；若遇限流或非 GitHub Git URL，则回退为 `git clone --depth=1 --filter=blob:none --sparse` 到临时目录读取并清理。
  - 安全限制：仅允许 `https://` 协议（拒绝 `file://`、`ext::` 等危险 Git 协议，防止命令注入）。
- **一键安装**：拉取目标子目录到临时目录 → 校验 `SKILL.md` 与 `slug` → 原子落盘至 SSOT → 记录 `repo_id`、`repo_url`、`repo_subpath`、`branch`、`commit_sha`。
- **检查更新（`check_updates`）**：
  - 按 `repo_url + branch` 分组，使用 `git ls-remote` 或 GitHub API 批量获取最新 `HEAD` SHA（或子路径最近一次 commit SHA），更新 `skills.remote_sha`。
  - 前端对比 `commit_sha != remote_sha` 展示「有更新」徽标，点击后拉取最新内容覆盖 SSOT 并刷新 `copy` 模式的目标部署。

### 5.5 内置 Agent 运行时注入（`skill_runtime.py`，Phase 3）

- 当某个 Skill 在 `agenthub-builtin` 目标启用时：
  1. `AgentRunner` 在构建系统提示词时，追加一段 `<available_skills>` 摘要列表（仅含 `slug`、`name`、`description`，单条约 30–50 tokens）。
  2. 注册内置只读工具 `read_skill(slug: str)`（走 L3 `tools/registry.py`），校验 `slug` 已启用且路径落在 SSOT 内后返回完整 `SKILL.md` 内容（支持读取附属 `references/` 文件）。
  3. 后续可扩展为在 Agent 配置表（`agents`）中按 Agent 粒度覆盖启用的 Skill 集合。

---

## 6. REST API 契约（`backend/app/routers/skills.py`）

所有接口由 Next.js 代理转发至 FastAPI，遵循项目统一 JSON 错误格式。

| 方法 | 路径 | 说明 |
|---|---|---|
| `GET` | `/api/skills` | 获取已安装 Skills、全部 Targets（含启用计数）及部署矩阵 |
| `POST` | `/api/skills` | 创建本地 Skill（`mode: "create" \| "import_dir" \| "install_git"`） |
| `GET` | `/api/skills/{id}` | 获取单个 Skill 详情、完整 `SKILL.md` 内容及目录文件树 |
| `PATCH` | `/api/skills/{id}` | 更新 `SKILL.md` 内容（自动重新解析 frontmatter 并重同步 `copy` 目标） |
| `DELETE` | `/api/skills/{id}` | 删除 Skill（先安全清理所有目标部署，再删除 SSOT 目录与 DB 记录） |
| `POST` | `/api/skills/{id}/targets/{target_id}` | 切换单个矩阵格 `{ "enabled": true \| false, "force": false }` |
| `POST` | `/api/skills/batch-toggle` | 批量为多个 Skill 开启/关闭指定 Target |
| `POST` | `/api/skills/sync-all` | 全量校验并修复所有已启用部署（检测失效链接/漂移） |
| `GET` | `/api/skills/unmanaged` | 扫描并返回所有未纳管 Skill |
| `POST` | `/api/skills/unmanaged/import` | 批量导入选中的未纳管 Skill |
| `POST` | `/api/skills/unmanaged/ignore` | 忽略指定未纳管路径 |
| `GET` | `/api/skills/repos` | 获取已配置的远程仓库源列表 |
| `POST` | `/api/skills/repos` | 添加远程仓库源并拉取索引 |
| `DELETE` | `/api/skills/repos/{repo_id}` | 删除仓库源 |
| `GET` | `/api/skills/discover` | 返回所有启用仓库中可安装的远端 Skill 列表（标注是否已安装） |
| `POST` | `/api/skills/check-updates` | 批量检查 Git 来源 Skill 的远端更新 |
| `POST` | `/api/skills/{id}/update` | 将指定 Skill 更新至远端最新版本 |
| `POST` | `/api/skills/{id}/open-dir` | 在本机文件管理器打开 Skill 目录（复用现有桌面平台工具） |

#### `GET /api/skills` 响应示例
```json
{
  "ssotDir": "C:/Users/Billy/.agenthub/skills",
  "targets": [
    {
      "id": "claude-code",
      "name": "Claude Code",
      "icon": "claude",
      "kind": "local_cli",
      "skillsDir": "C:/Users/Billy/.claude/skills",
      "detected": true,
      "enabledCount": 1
    }
  ],
  "skills": [
    {
      "id": "skl_01j...",
      "slug": "diagnosing-bugs",
      "name": "diagnosing-bugs",
      "description": "Diagnosis loop for hard bugs and performance regressions.",
      "sourceType": "local",
      "hasUpdate": false,
      "deployments": {
        "claude-code": { "enabled": false, "syncMode": "junction", "syncStatus": "synced" },
        "codex": { "enabled": true, "syncMode": "junction", "syncStatus": "synced" }
      },
      "updatedAt": 1796528971407
    }
  ],
  "unmanagedCount": 1
}
```

---

## 7. L4 状态与 L5 前端 UI 设计

### 7.1 导航与布局入口
- `src/stores/app-store.ts`：`SidebarMode` 联合类型新增 `'skills'`。
- `src/components/sidebar.tsx`：导航区新增 `Skills` 按钮（图标使用 `BookOpen` / `Sparkles`）。
- `src/app/page.tsx`：当 `sidebarMode === 'skills'` 时，主工作区渲染 `<SkillsWorkspace />`（全宽视图，保证多列矩阵有充足横向空间，超出时表格区支持横向滚动且左侧「名称列」`sticky left-0` 固定）。

### 7.2 页面分区（对标 CC Switch）
1. **顶部工具栏**：
   - 左侧：`Skills` 标题 + 帮助提示 Tooltip（说明 SSOT 与软链接/联接机制）。
   - 右侧：`+ 添加 Skill` 下拉按钮（新建空白 Skill / 导入本地目录 / 从 Git 仓库安装）+ `...` 菜单（管理仓库源、打开 SSOT 目录、全量同步校验）。
2. **二级导航与搜索栏**：
   - 左侧 Tabs：`已安装 {count}` | `发现`。
   - 右侧搜索框：`搜索名称、目录、描述或仓库`（客户端实时过滤）。
3. **筛选与更新条**：
   - 目标筛选下拉（全部 / 仅某目标已启用）+ 来源筛选下拉（全部 / 本地 / 仓库）+ 右侧 `检查更新` 按钮（带 loading 态）。
4. **未纳管提示横幅**（`unmanagedCount > 0` 时展示）：
   - 展示「本机有 N 个 Skill 不在 AgentHub 管理中。」+ `查看并导入`（打开勾选弹窗，列出来源工具、路径、冲突状态）+ `忽略`。
5. **矩阵表格（`SkillsMatrixTable`）**：
   - **表头**：全选 Checkbox + `名称`；右侧为每个 Target 的图标 + 下方启用数量数字（Tooltip 显示完整名称、目录路径及检测状态；未检测到的工具图标略微降透明度但仍可勾选）。
   - **数据行**：
     - 行勾选框（触发底部批量操作栏：批量启用到某目标 / 批量停用 / 批量删除）；
     - 标题行：`name` + 来源徽标（`本地` / 仓库名）+ 可更新圆点；次行单行截断 `description`；点击名称打开 `SkillEditorDrawer`；
     - 矩阵 Checkbox：点击立即乐观更新 UI 并调用 `POST /api/skills/{id}/targets/{target_id}`，若返回 `409 Conflict` 弹出冲突确认框，若报错则回滚并 Toast 提示；
     - 行末 `...` 菜单：编辑 `SKILL.md`、打开所在目录、检查/立即更新、卸载删除。

---

## 8. 安全与平台约束（遵守 CLAUDE.md §5）

1. **路径安全**：所有文件系统操作强制使用 `Path.resolve()` 验证目标位于 SSOT 根目录或对应 `target.skillsDir` 的直接子级，严禁路径穿越。
2. **保护源文件**：删除部署前必须判断 `is_symlink()` / `is_junction()`，仅解除链接本身，严禁对链接递归 `rmtree`。
3. **Git 协议白名单**：远程仓库安装与检查更新仅允许 `https://` URL，禁止 `--upload-pack` 等外部命令参数注入，子进程统一通过 `subprocess.run(args_list, shell=False)` 执行并配置超时。
4. **Windows 兼容性**：
   - Python 3.13 在 Windows 上优先使用 `_winapi.CreateJunction`（无需管理员权限且无 `cmd.exe` 编码问题），跨盘符/非 NTFS 时自动降级 `copy` 并在 UI Tooltip 标注同步模式。
   - 路径比较在 Windows 上使用 `os.path.normcase(os.path.realpath(p))` 处理大小写与盘符差异。
5. **与外部工具（如 CC Switch）共存**：
   - AgentHub 默认使用独立的 `<dataDir>/skills/` 作为 SSOT，不直接修改其他管理工具的内部数据库。
   - 若用户本机已通过 CC Switch 建好链接，扫描时检测到链接指向外部目录时按「未纳管」展示，导入采用「复制进 AgentHub SSOT」或由用户显式选择是否替换原链接，避免破坏原有环境。

---

## 9. 分阶段实施计划与验收标准

### Phase 1 — 核心闭环（SSOT + 矩阵分发 + 未纳管导入）
- [x] L1：新增 4 张 SQLite 表与迁移逻辑
- [x] L3：实现 `skill_parser.py`、`skill_targets.py`、`skill_sync.py`、`skill_service.py`、`routers/skills.py`
- [x] L4/L5：新增 `skills-store.ts`、`skills-api.ts`、Sidebar 入口、`SkillsWorkspace`、`SkillsMatrixTable`、`UnmanagedSkillsBanner`、`AddSkillDialog`（新建/本地导入）、`SkillEditorDrawer`
- [x] **验收**：Windows 下无需管理员权限即可勾选/取消勾选同步到至少 Claude Code / Codex / Antigravity 目录；未纳管 Skill 可扫描、导入、忽略；编辑 `SKILL.md` 后元数据与 `copy` 目标自动更新。

### Phase 2 — 远程仓库「发现」与「检查更新」
- [x] L3：实现 `skill_repo_service.py`（GitHub API + Git sparse 回退、安装、检查更新、升级）
- [x] L5：实现 `SkillDiscoverPanel`、`SkillReposDialog`、`AddSkillDialog`（Git URL 安装）、更新徽标与批量检查更新
- [x] **验收**：配置一个 GitHub Skills 仓库后，「发现」Tab 可列出并一键安装 Skill；远端有新 commit 时「检查更新」能识别并一键更新本地 SSOT。

### Phase 3 — AgentHub 内置 Agent 深度融合
- [x] L3/L2：实现 `skill_runtime.py`，在 `AgentRunner` 注入已启用 Skill 索引，在 `tools/registry.py` 注册只读工具 `read_skill`
- [x] L5：在矩阵中启用 `AgentHub 内置` 列，支持在聊天过程中通过 `read_skill` 按需加载并展示工具调用卡片
- [x] **验收**：在矩阵中勾选 `AgentHub 内置` 后，内置 Agent 对话中可发现并按需读取该 Skill 指令，取消勾选后立即不再生效。

---

## 10. 测试计划

- **后端单元测试（Pytest）**：
  - `test_skill_parser.py`：合法/缺省/畸形 frontmatter 解析、非法 slug 拒绝、目录哈希稳定性。
  - `test_skill_sync.py`：Junction/Symlink 创建与安全移除（验证不删源文件）、Copy 降级与漂移冲突 `409` 检测、幂等重复部署。
  - `test_skill_service.py`：未纳管扫描过滤（忽略列表、已指向 SSOT 链接、无 `SKILL.md` 目录）、导入重名处理。
- **前端检查**：
  - `pnpm typecheck` 与 `pnpm lint` 零报错。
  - Playwright E2E：新建本地 Skill → 矩阵勾选切换 → 刷新后状态持久化 → 编辑保存 → 删除清理。
