'use client'

import dynamic from 'next/dynamic'

import { ChatPanel } from '@/components/chat-panel'
import { RightPanels } from '@/components/right-panels'
import { useAppStore } from '@/stores/app-store'

const WorkflowEditor = dynamic(
  () => import('@/components/workflow/workflow-editor').then((m) => m.WorkflowEditor),
  {
    ssr: false,
    loading: () => (
      <div className="flex flex-1 items-center justify-center bg-black text-xs text-white/50">
        正在加载工作流编排画布…
      </div>
    ),
  },
)

const UsageDashboard = dynamic(
  () => import('@/components/usage-dashboard').then((m) => m.UsageDashboard),
  {
    ssr: false,
    loading: () => (
      <div className="flex flex-1 items-center justify-center bg-background text-xs text-muted-foreground">
        正在加载用量分析…
      </div>
    ),
  },
)

const SkillsWorkspace = dynamic(
  () => import('@/components/skills/SkillsWorkspace').then((m) => m.SkillsWorkspace),
  {
    ssr: false,
    loading: () => (
      <div className="flex flex-1 items-center justify-center bg-background text-xs text-muted-foreground">
        正在加载 Skills 管理…
      </div>
    ),
  },
)

export function MainWorkspace() {
  const sidebarMode = useAppStore((s) => s.sidebarMode)

  if (sidebarMode === 'orchestration') {
    return (
      <main className="relative flex min-w-0 flex-1 overflow-hidden bg-black">
        <WorkflowEditor />
      </main>
    )
  }

  if (sidebarMode === 'skills') {
    return <SkillsWorkspace />
  }

  if (sidebarMode === 'analytics') {
    return <UsageDashboard />
  }

  return (
    <>
      <ChatPanel />
      <RightPanels />
    </>
  )
}
