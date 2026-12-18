'use client'

import { Box, FolderGit2, Sparkles } from 'lucide-react'
import { memo, useMemo } from 'react'

import { AgentAvatar } from '@/components/agent-avatar'
import { cn } from '@/lib/utils'
import { useAppStore } from '@/stores/app-store'

interface PromptStarter {
  label: string
  text: string
}

const LOCAL_PROMPTS: PromptStarter[] = [
  { label: '梳理项目结构', text: '请帮我快速梳理当前工作区的目录结构、技术栈和核心入口文件。' },
  { label: '检查近期改动', text: '请查看当前项目的近期修改或待处理问题，给出排查建议。' },
  { label: '规划功能实现', text: '我想在这个项目里新增一个功能，先帮我分析设计方案和改动范围：' },
  { label: '分析截图或报错', text: '我准备贴一张截图或报错日志，请帮我定位根因并给出修复方案。' },
]

const GROUP_PROMPTS: PromptStarter[] = [
  { label: '拆分协作任务', text: '请先帮我把下面这个需求拆分成清晰的子任务，再安排对应 Agent 协作完成：' },
  { label: '多视角方案评审', text: '请从产品、架构与实现三个角度评审下面这个方案的利弊与风险：' },
  { label: '原型与页面开发', text: '请先明确交互结构，再帮我生成一个可预览的交互页面原型：' },
  { label: '整理文档与摘要', text: '请帮我把下面这段素材整理成结构化文档和行动清单：' },
]

const SINGLE_PROMPTS: PromptStarter[] = [
  { label: '梳理复杂思路', text: '请帮我把下面这个想法拆解成结构化方案和分步计划：' },
  { label: '代码评审与重构', text: '请帮我评审下面这段代码，指出潜在问题并给出更简洁的实现：' },
  { label: '撰写文档或邮件', text: '请帮我起草一份清晰简洁的说明文档，受众和目标如下：' },
  { label: '分析图片或界面', text: '我可以直接粘贴或拖入截图，请帮我分析其中的内容或问题。' },
]

function workspaceDirName(boundPath: string): string {
  const parts = boundPath.replace(/[/\\]+$/, '').split(/[/\\]/)
  return parts[parts.length - 1] || boundPath
}

/** 空对话居中 Hero 头部：参与者头像、简介与工作区微标 */
export const EmptyConversationHeroHeader = memo(function EmptyConversationHeroHeader({
  conversationId,
  className,
}: {
  conversationId: string
  className?: string
}) {
  const conv = useAppStore((s) => s.conversations[conversationId])
  const agents = useAppStore((s) => s.agents)

  const participants = useMemo(
    () => (conv?.agentIds ?? []).map((id) => agents[id]).filter(Boolean),
    [agents, conv?.agentIds],
  )

  if (!conv) return null

  const primary = participants[0]
  const isGroup = conv.mode === 'group'
  const headline = isGroup ? conv.title : (primary?.name ?? conv.title)
  const description = isGroup
    ? participants.map((a) => a.name).join(' · ')
    : (primary?.description || '随时开始对话，支持粘贴截图或拖入文件')

  return (
    <div className={cn('chat-content-lane flex flex-col items-center gap-3 text-center', className)}>
      <div className="flex items-center justify-center">
        {isGroup ? (
          <div className="flex -space-x-2">
            {participants.slice(0, 4).map((agent) => (
              <AgentAvatar key={agent.id} agent={agent} size="lg" className="border-2 border-background shadow-xs" />
            ))}
            {participants.length > 4 && (
              <span className="inline-flex size-9 items-center justify-center rounded-full border-2 border-background bg-muted text-xs font-medium text-muted-foreground">
                +{participants.length - 4}
              </span>
            )}
          </div>
        ) : (
          primary && <AgentAvatar agent={primary} size="lg" className="size-11 shadow-xs" />
        )}
      </div>

      <div className="space-y-1">
        <h2 className="text-lg font-semibold tracking-tight text-foreground">{headline}</h2>
        <p className="mx-auto max-w-md text-xs leading-relaxed text-muted-foreground">{description}</p>
      </div>

      <div className="flex flex-wrap items-center justify-center gap-2 text-[11px] text-muted-foreground">
        {conv.workspaceMode === 'local' && conv.workspaceBoundPath ? (
          <span
            title={conv.workspaceBoundPath}
            className="inline-flex items-center gap-1.5 rounded-full border border-border/80 bg-muted/50 px-2.5 py-0.5 font-mono"
          >
            <FolderGit2 className="size-3 shrink-0" />
            <span className="max-w-56 truncate">local · {workspaceDirName(conv.workspaceBoundPath)}</span>
          </span>
        ) : (
          <span className="inline-flex items-center gap-1.5 rounded-full border border-border/80 bg-muted/50 px-2.5 py-0.5">
            <Box className="size-3 shrink-0" />
            <span>Sandbox 隔离工作区</span>
          </span>
        )}
      </div>
    </div>
  )
})

/** 空对话快捷起手提示芯片：点击填入 Composer 并聚焦 */
export const EmptyConversationPrompts = memo(function EmptyConversationPrompts({
  conversationId,
  className,
}: {
  conversationId: string
  className?: string
}) {
  const conv = useAppStore((s) => s.conversations[conversationId])
  if (!conv) return null

  const starters = conv.workspaceMode === 'local' && conv.workspaceBoundPath
    ? LOCAL_PROMPTS
    : conv.mode === 'group'
      ? GROUP_PROMPTS
      : SINGLE_PROMPTS

  const fillComposer = (text: string) => {
    const field = document.querySelector('[data-testid="composer-input"]')
    field?.dispatchEvent(new CustomEvent('chat-fill-draft', { detail: { text } }))
  }

  return (
    <div className={cn('chat-content-lane flex flex-wrap items-center justify-center gap-2', className)}>
      {starters.map((item) => (
        <button
          key={item.label}
          type="button"
          onClick={() => fillComposer(item.text)}
          className="inline-flex items-center gap-1.5 rounded-full border border-border/70 bg-card/70 px-3 py-1.5 text-xs text-muted-foreground transition-colors hover:border-border hover:bg-accent/60 hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring/50"
        >
          <Sparkles className="size-3 shrink-0 text-muted-foreground/70" />
          <span>{item.label}</span>
        </button>
      ))}
    </div>
  )
})
