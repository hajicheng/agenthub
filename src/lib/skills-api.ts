export type SkillTargetKind = 'agent' | 'local_cli' | 'provider_instance' | 'agenthub_builtin'
export type SkillSourceType = 'local' | 'git' | 'imported'
export type SkillSyncMode = 'symlink' | 'junction' | 'copy' | 'runtime'
export type SkillSyncStatus = 'synced' | 'drifted' | 'error'

export interface SkillTarget {
  id: string
  name: string
  icon: string
  avatar?: string | null
  description?: string | null
  kind: SkillTargetKind
  skillsDir: string | null
  detected: boolean
  enabledCount: number
}

export interface SkillDeployment {
  enabled: boolean
  syncMode: SkillSyncMode
  targetPath: string | null
  syncedHash: string | null
  syncStatus: SkillSyncStatus
  lastError: string | null
  updatedAt: number
}

export interface SkillRecord {
  id: string
  slug: string
  name: string
  description: string
  sourceType: SkillSourceType
  repoId: string | null
  repoName: string | null
  repoUrl: string | null
  repoSubpath: string | null
  branch: string | null
  commitSha: string | null
  remoteSha: string | null
  hasUpdate: boolean
  contentHash: string
  deployments: Record<string, SkillDeployment>
  createdAt: number
  updatedAt: number
}

export interface SkillFileEntry {
  path: string
  size: number
}

export interface SkillDetail extends SkillRecord {
  content: string
  files: SkillFileEntry[]
  ssotPath: string
}

export interface SkillsOverview {
  ssotDir: string
  targets: SkillTarget[]
  skills: SkillRecord[]
  unmanagedCount: number
}

export interface UnmanagedSkillItem {
  targetId: string
  targetName: string
  slug: string
  dirName: string
  name: string
  description: string
  rawPath: string
  pathHash: string
  fileCount: number
  isLink: boolean
  conflict: boolean
}

export interface SkillRepoRecord {
  id: string
  name: string
  repoUrl: string
  branch: string
  skillsRoot: string
  enabled: boolean
  skillCount: number
  lastFetchedAt: number | null
  createdAt: number
  updatedAt: number
}

export interface DiscoverSkillItem {
  repoId: string
  repoName: string
  repoUrl: string
  branch: string
  subpath: string
  slug: string
  name: string
  description: string
  installed: boolean
  installedSkillId: string | null
}

export class SkillConflictError extends Error {
  readonly status = 409
  readonly code: string
  readonly targetPath: string | null

  constructor(message: string, code = 'conflict', targetPath: string | null = null) {
    super(message)
    this.name = 'SkillConflictError'
    this.code = code
    this.targetPath = targetPath
  }
}

async function requestJson<T>(url: string, init?: RequestInit): Promise<T> {
  const res = await fetch(url, { cache: 'no-store', ...init })
  if (!res.ok) {
    let message = res.statusText || `HTTP ${res.status}`
    let code = 'error'
    let targetPath: string | null = null
    try {
      const payload = (await res.json()) as {
        detail?: string | { message?: string; code?: string; targetPath?: string | null }
      }
      if (typeof payload.detail === 'string') {
        message = payload.detail
      } else if (payload.detail && typeof payload.detail === 'object') {
        message = payload.detail.message || message
        code = payload.detail.code || code
        targetPath = payload.detail.targetPath ?? null
      }
    } catch {
      const text = await res.text().catch(() => '')
      if (text) message = text
    }
    if (res.status === 409) {
      throw new SkillConflictError(message, code, targetPath)
    }
    throw new Error(message)
  }
  return res.json() as Promise<T>
}

export function fetchSkillsOverview(): Promise<SkillsOverview> {
  return requestJson<SkillsOverview>('/api/skills')
}

export async function fetchSkillDetail(skillId: string): Promise<SkillDetail> {
  const { skill } = await requestJson<{ skill: SkillDetail }>(
    `/api/skills/${encodeURIComponent(skillId)}`,
  )
  return skill
}

export interface CreateSkillPayload {
  mode: 'create' | 'import_dir' | 'install_git'
  slug?: string
  name?: string
  description?: string
  content?: string
  sourceDir?: string
  repoUrl?: string
  branch?: string
  subpath?: string
  repoId?: string
  targetIds?: string[]
  overwrite?: boolean
}

export async function createSkill(payload: CreateSkillPayload): Promise<SkillDetail> {
  const { skill } = await requestJson<{ skill: SkillDetail }>('/api/skills', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  })
  return skill
}

export async function updateSkillContent(skillId: string, content: string): Promise<SkillDetail> {
  const { skill } = await requestJson<{ skill: SkillDetail }>(
    `/api/skills/${encodeURIComponent(skillId)}`,
    {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ content }),
    },
  )
  return skill
}

export async function deleteSkill(skillId: string, force = false): Promise<void> {
  const qs = force ? '?force=true' : ''
  await requestJson<{ ok: true }>(`/api/skills/${encodeURIComponent(skillId)}${qs}`, {
    method: 'DELETE',
  })
}

export async function toggleSkillTarget(
  skillId: string,
  targetId: string,
  enabled: boolean,
  force = false,
): Promise<SkillDeployment> {
  const encodedTarget = targetId
    .split('/')
    .map((segment) => encodeURIComponent(segment))
    .join('/')
  const { deployment } = await requestJson<{ deployment: SkillDeployment }>(
    `/api/skills/${encodeURIComponent(skillId)}/targets/${encodedTarget}`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ enabled, force }),
    },
  )
  return deployment
}

export function batchToggleSkillTarget(payload: {
  skillIds: string[]
  targetId: string
  enabled: boolean
  force?: boolean
}): Promise<{ succeeded: string[]; errors: Array<{ skillId: string; error: string }> }> {
  return requestJson('/api/skills/batch-toggle', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  })
}

export function syncAllSkills(): Promise<{
  checked: number
  repaired: number
  errors: Array<{ skillId: string; targetId: string; error: string }>
}> {
  return requestJson('/api/skills/sync-all', { method: 'POST' })
}

export function openSsotDir(): Promise<{ ok: true; path: string }> {
  return requestJson('/api/skills/open-ssot', { method: 'POST' })
}

export function openSkillDir(skillId: string): Promise<{ ok: true; path: string }> {
  return requestJson(`/api/skills/${encodeURIComponent(skillId)}/open-dir`, {
    method: 'POST',
  })
}

export async function fetchUnmanagedSkills(): Promise<UnmanagedSkillItem[]> {
  const { items } = await requestJson<{ items: UnmanagedSkillItem[] }>('/api/skills/unmanaged')
  return items
}

export function importUnmanagedSkills(payload: {
  items: Array<{ targetId: string; rawPath: string; slug?: string }>
  mode: 'move_and_link' | 'copy_only'
  onConflict: 'rename' | 'overwrite' | 'skip'
}): Promise<{
  imported: SkillDetail[]
  skipped: Array<{ rawPath: string; reason: string }>
  errors: Array<{ rawPath: string; error: string }>
}> {
  return requestJson('/api/skills/unmanaged/import', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  })
}

export function ignoreUnmanagedSkills(
  items: Array<{ targetId: string; rawPath: string }>,
): Promise<{ ok: true; ignoredCount: number }> {
  return requestJson('/api/skills/unmanaged/ignore', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ items }),
  })
}

export async function fetchSkillRepos(): Promise<SkillRepoRecord[]> {
  const { repos } = await requestJson<{ repos: SkillRepoRecord[] }>('/api/skills/repos')
  return repos
}

export async function addSkillRepo(payload: {
  repoUrl: string
  name?: string
  branch?: string
  skillsRoot?: string
}): Promise<SkillRepoRecord> {
  const { repo } = await requestJson<{ repo: SkillRepoRecord }>('/api/skills/repos', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  })
  return repo
}

export async function deleteSkillRepo(repoId: string): Promise<void> {
  await requestJson<{ ok: true }>(`/api/skills/repos/${encodeURIComponent(repoId)}`, {
    method: 'DELETE',
  })
}

export async function fetchDiscoverSkills(refresh = false): Promise<DiscoverSkillItem[]> {
  const qs = refresh ? '?refresh=true' : ''
  const { items } = await requestJson<{ items: DiscoverSkillItem[] }>(`/api/skills/discover${qs}`)
  return items
}

export function checkSkillUpdates(): Promise<{
  checked: number
  updatesAvailable: string[]
  errors: Array<{ repoUrl: string; error: string }>
}> {
  return requestJson('/api/skills/check-updates', { method: 'POST' })
}

export async function updateSkillFromGit(skillId: string): Promise<SkillDetail> {
  const { skill } = await requestJson<{ skill: SkillDetail }>(
    `/api/skills/${encodeURIComponent(skillId)}/update`,
    { method: 'POST' },
  )
  return skill
}
