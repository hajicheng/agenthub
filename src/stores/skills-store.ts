'use client'

import { create } from 'zustand'
import { immer } from 'zustand/middleware/immer'

import {
  addSkillRepo,
  batchToggleSkillTarget,
  checkSkillUpdates,
  createSkill,
  deleteSkill,
  deleteSkillRepo,
  fetchDiscoverSkills,
  fetchSkillRepos,
  fetchSkillsOverview,
  fetchUnmanagedSkills,
  ignoreUnmanagedSkills,
  importUnmanagedSkills,
  syncAllSkills,
  toggleSkillTarget,
  updateSkillFromGit,
  type CreateSkillPayload,
  type DiscoverSkillItem,
  type SkillDeployment,
  type SkillRecord,
  type SkillRepoRecord,
  type SkillTarget,
  type UnmanagedSkillItem,
} from '@/lib/skills-api'

export type SkillsTab = 'installed' | 'discover'
export type SourceFilter = 'all' | 'local' | 'git'
export type TargetGroup = 'agents' | 'cli' | 'all'

interface SkillsState {
  ssotDir: string
  targets: SkillTarget[]
  skills: SkillRecord[]
  unmanagedCount: number
  unmanagedItems: UnmanagedSkillItem[]
  repos: SkillRepoRecord[]
  discoverItems: DiscoverSkillItem[]

  activeTab: SkillsTab
  targetGroup: TargetGroup
  searchQuery: string
  targetFilter: string
  sourceFilter: SourceFilter
  selectedSkillIds: string[]
  editingSkillId: string | null

  loading: boolean
  loadingDiscover: boolean
  checkingUpdates: boolean
  syncingAll: boolean
  error: string | null
  notice: string | null

  setActiveTab(tab: SkillsTab): void
  setTargetGroup(group: TargetGroup): void
  setSearchQuery(query: string): void
  setTargetFilter(targetId: string): void
  setSourceFilter(filter: SourceFilter): void
  toggleSelectSkill(skillId: string): void
  selectAllSkills(skillIds: string[]): void
  clearSelection(): void
  setEditingSkillId(skillId: string | null): void
  clearMessages(): void
  setNotice(msg: string | null): void
  setError(msg: string | null): void

  loadOverview(): Promise<void>
  loadUnmanaged(): Promise<void>
  loadRepos(): Promise<void>
  loadDiscover(refresh?: boolean): Promise<void>

  createNewSkill(payload: CreateSkillPayload): Promise<void>
  toggleDeployment(skillId: string, targetId: string, enabled: boolean, force?: boolean): Promise<void>
  batchToggle(skillIds: string[], targetId: string, enabled: boolean): Promise<void>
  removeSkill(skillId: string, force?: boolean): Promise<void>
  batchRemoveSkills(skillIds: string[]): Promise<void>
  syncAll(): Promise<void>
  checkUpdates(): Promise<void>
  updateSkill(skillId: string): Promise<void>

  importUnmanaged(
    items: Array<{ targetId: string; rawPath: string; slug?: string }>,
    mode: 'move_and_link' | 'copy_only',
    onConflict: 'rename' | 'overwrite' | 'skip',
  ): Promise<void>
  ignoreUnmanaged(items: Array<{ targetId: string; rawPath: string }>): Promise<void>

  createRepo(payload: {
    repoUrl: string
    name?: string
    branch?: string
    skillsRoot?: string
  }): Promise<void>
  removeRepo(repoId: string): Promise<void>
}

export const useSkillsStore = create<SkillsState>()(
  immer((set, get) => ({
    ssotDir: '',
    targets: [],
    skills: [],
    unmanagedCount: 0,
    unmanagedItems: [],
    repos: [],
    discoverItems: [],

    activeTab: 'installed',
    targetGroup: 'cli',
    searchQuery: '',
    targetFilter: 'all',
    sourceFilter: 'all',
    selectedSkillIds: [],
    editingSkillId: null,

    loading: false,
    loadingDiscover: false,
    checkingUpdates: false,
    syncingAll: false,
    error: null,
    notice: null,

    setActiveTab: (tab) =>
      set((s) => {
        s.activeTab = tab
      }),

    setTargetGroup: (group) =>
      set((s) => {
        s.targetGroup = group
        s.targetFilter = 'all'
      }),

    setSearchQuery: (query) =>
      set((s) => {
        s.searchQuery = query
      }),

    setTargetFilter: (targetId) =>
      set((s) => {
        s.targetFilter = targetId
      }),

    setSourceFilter: (filter) =>
      set((s) => {
        s.sourceFilter = filter
      }),

    toggleSelectSkill: (skillId) =>
      set((s) => {
        const idx = s.selectedSkillIds.indexOf(skillId)
        if (idx >= 0) s.selectedSkillIds.splice(idx, 1)
        else s.selectedSkillIds.push(skillId)
      }),

    selectAllSkills: (skillIds) =>
      set((s) => {
        s.selectedSkillIds = [...skillIds]
      }),

    clearSelection: () =>
      set((s) => {
        s.selectedSkillIds = []
      }),

    setEditingSkillId: (skillId) =>
      set((s) => {
        s.editingSkillId = skillId
      }),

    clearMessages: () =>
      set((s) => {
        s.error = null
        s.notice = null
      }),

    setNotice: (msg) =>
      set((s) => {
        s.notice = msg
      }),

    setError: (msg) =>
      set((s) => {
        s.error = msg
      }),

    loadOverview: async () => {
      set((s) => {
        s.loading = true
        s.error = null
      })
      try {
        const data = await fetchSkillsOverview()
        set((s) => {
          s.ssotDir = data.ssotDir
          s.targets = data.targets
          s.skills = data.skills
          s.unmanagedCount = data.unmanagedCount
          s.loading = false
          const validIds = new Set(data.skills.map((k) => k.id))
          s.selectedSkillIds = s.selectedSkillIds.filter((id) => validIds.has(id))
        })
      } catch (err) {
        set((s) => {
          s.loading = false
          s.error = err instanceof Error ? err.message : '加载 Skills 失败'
        })
      }
    },

    loadUnmanaged: async () => {
      try {
        const items = await fetchUnmanagedSkills()
        set((s) => {
          s.unmanagedItems = items
          s.unmanagedCount = items.length
        })
      } catch (err) {
        set((s) => {
          s.error = err instanceof Error ? err.message : '扫描未纳管 Skill 失败'
        })
      }
    },

    loadRepos: async () => {
      try {
        const repos = await fetchSkillRepos()
        set((s) => {
          s.repos = repos
        })
      } catch (err) {
        set((s) => {
          s.error = err instanceof Error ? err.message : '加载仓库列表失败'
        })
      }
    },

    loadDiscover: async (refresh = false) => {
      set((s) => {
        s.loadingDiscover = true
      })
      try {
        const items = await fetchDiscoverSkills(refresh)
        set((s) => {
          s.discoverItems = items
          s.loadingDiscover = false
        })
      } catch (err) {
        set((s) => {
          s.loadingDiscover = false
          s.error = err instanceof Error ? err.message : '加载发现列表失败'
        })
      }
    },

    createNewSkill: async (payload) => {
      await createSkill(payload)
      await get().loadOverview()
      set((s) => {
        s.notice = 'Skill 已添加'
      })
    },

    toggleDeployment: async (skillId, targetId, enabled, force = false) => {
      const prevSkill = get().skills.find((k) => k.id === skillId)
      const prevDep: SkillDeployment | undefined = prevSkill?.deployments[targetId]
      const prevEnabled = prevDep?.enabled ?? false

      // Optimistic update
      set((s) => {
        const sk = s.skills.find((k) => k.id === skillId)
        const target = s.targets.find((t) => t.id === targetId)
        if (sk) {
          sk.deployments[targetId] = {
            enabled,
            syncMode:
              prevDep?.syncMode ??
              (target?.kind === 'agent' || target?.kind === 'agenthub_builtin'
                ? 'runtime'
                : 'junction'),
            targetPath: prevDep?.targetPath ?? null,
            syncedHash: prevDep?.syncedHash ?? null,
            syncStatus: 'synced',
            lastError: null,
            updatedAt: Date.now(),
          }
        }
        if (target && prevEnabled !== enabled) {
          target.enabledCount = Math.max(0, target.enabledCount + (enabled ? 1 : -1))
        }
      })

      try {
        const deployment = await toggleSkillTarget(skillId, targetId, enabled, force)
        set((s) => {
          const sk = s.skills.find((k) => k.id === skillId)
          if (sk) sk.deployments[targetId] = deployment
        })
      } catch (err) {
        // Rollback optimistic change
        set((s) => {
          const sk = s.skills.find((k) => k.id === skillId)
          const target = s.targets.find((t) => t.id === targetId)
          if (sk) {
            if (prevDep) sk.deployments[targetId] = prevDep
            else delete sk.deployments[targetId]
          }
          if (target && prevEnabled !== enabled) {
            target.enabledCount = Math.max(0, target.enabledCount + (prevEnabled ? 1 : -1))
          }
        })
        throw err
      }
    },

    batchToggle: async (skillIds, targetId, enabled) => {
      const res = await batchToggleSkillTarget({ skillIds, targetId, enabled })
      await get().loadOverview()
      set((s) => {
        if (res.errors.length > 0) {
          s.error = `部分操作失败（${res.errors.length} 项）：${res.errors[0].error}`
        } else {
          s.notice = `已批量${enabled ? '启用' : '停用'} ${res.succeeded.length} 个 Skill`
        }
      })
    },

    removeSkill: async (skillId, force = false) => {
      await deleteSkill(skillId, force)
      await get().loadOverview()
      set((s) => {
        if (s.editingSkillId === skillId) s.editingSkillId = null
        s.notice = 'Skill 已卸载删除'
      })
    },

    batchRemoveSkills: async (skillIds) => {
      const errors: string[] = []
      for (const id of skillIds) {
        try {
          await deleteSkill(id, true)
        } catch (err) {
          errors.push(err instanceof Error ? err.message : String(err))
        }
      }
      await get().loadOverview()
      set((s) => {
        s.selectedSkillIds = []
        if (errors.length > 0) s.error = `部分删除失败：${errors[0]}`
        else s.notice = `已删除 ${skillIds.length} 个 Skill`
      })
    },

    syncAll: async () => {
      set((s) => {
        s.syncingAll = true
        s.error = null
      })
      try {
        const res = await syncAllSkills()
        await get().loadOverview()
        set((s) => {
          s.syncingAll = false
          if (res.errors.length > 0) {
            s.error = `同步校验完成，${res.errors.length} 项存在错误`
          } else {
            s.notice = `已校验 ${res.checked} 项部署，全部正常`
          }
        })
      } catch (err) {
        set((s) => {
          s.syncingAll = false
          s.error = err instanceof Error ? err.message : '全量同步校验失败'
        })
      }
    },

    checkUpdates: async () => {
      set((s) => {
        s.checkingUpdates = true
        s.error = null
      })
      try {
        const res = await checkSkillUpdates()
        await get().loadOverview()
        set((s) => {
          s.checkingUpdates = false
          if (res.updatesAvailable.length > 0) {
            s.notice = `发现 ${res.updatesAvailable.length} 个 Skill 有可用更新`
          } else if (res.checked === 0) {
            s.notice = '当前没有 Git 来源的 Skill 需要检查更新'
          } else {
            s.notice = `已检查 ${res.checked} 个仓库 Skill，均为最新版本`
          }
        })
      } catch (err) {
        set((s) => {
          s.checkingUpdates = false
          s.error = err instanceof Error ? err.message : '检查更新失败'
        })
      }
    },

    updateSkill: async (skillId) => {
      await updateSkillFromGit(skillId)
      await get().loadOverview()
      set((s) => {
        s.notice = 'Skill 已更新到最新版本'
      })
    },

    importUnmanaged: async (items, mode, onConflict) => {
      const res = await importUnmanagedSkills({ items, mode, onConflict })
      await Promise.all([get().loadOverview(), get().loadUnmanaged()])
      set((s) => {
        if (res.errors.length > 0) {
          s.error = `已导入 ${res.imported.length} 项，${res.errors.length} 项失败：${res.errors[0].error}`
        } else {
          s.notice = `已成功导入 ${res.imported.length} 个 Skill`
        }
      })
    },

    ignoreUnmanaged: async (items) => {
      await ignoreUnmanagedSkills(items)
      await Promise.all([get().loadOverview(), get().loadUnmanaged()])
      set((s) => {
        s.notice = `已忽略 ${items.length} 个未纳管路径`
      })
    },

    createRepo: async (payload) => {
      await addSkillRepo(payload)
      await Promise.all([get().loadRepos(), get().loadDiscover(false)])
      set((s) => {
        s.notice = '仓库源已添加'
      })
    },

    removeRepo: async (repoId) => {
      await deleteSkillRepo(repoId)
      await Promise.all([get().loadRepos(), get().loadDiscover(false)])
      set((s) => {
        s.notice = '仓库源已删除'
      })
    },
  })),
)
