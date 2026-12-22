'use client'

import { Handle, Position, type NodeProps } from '@xyflow/react'
import { Bot, Copy, GitBranch, Play, Repeat, Settings2, ShieldCheck, Sparkles, Terminal, Trash2, Workflow } from 'lucide-react'
import { nanoid } from 'nanoid'
import { memo, useState } from 'react'

import { BotAvatar } from '@/components/bots/bot-avatar'
import { GroupAvatar } from '@/components/bots/bot-group'
import { useAppStore } from '@/stores/app-store'
import { cn } from '@/lib/utils'
import {
  useWorkflowStore,
  type WorkflowNode,
  type WorkflowNodeKind,
} from '@/stores/workflow-store'
import { ProviderLogo, supportsProviderLogo } from './provider-logo'
import { useWorkflowAgentConfig } from './workflow-agent-config'
import { formatDuration, parseNodeStats, totalTokens } from './workflow-stats'
import { statusLabel } from './workflow-run-panel'

const KIND_META: Record<
  WorkflowNodeKind,
  {
    label: string
    accentText: string
    accentBg: string
    accentBorder: string
    glowRing: string
    Icon: typeof Play
  }
> = {
  bot: {
    label: 'Bot',
    accentText: 'text-cyan-300',
    accentBg: 'bg-cyan-500/15',
    accentBorder: 'border-cyan-400/30',
    glowRing: 'ring-cyan-400/50',
    Icon: Bot,
  },
  start: {
    label: '开始',
    accentText: 'text-emerald-300',
    accentBg: 'bg-emerald-500/15',
    accentBorder: 'border-emerald-400/30',
    glowRing: 'ring-emerald-400/50',
    Icon: Play,
  },
  agent: {
    label: 'Agent',
    accentText: 'text-sky-300',
    accentBg: 'bg-sky-500/15',
    accentBorder: 'border-sky-400/30',
    glowRing: 'ring-sky-400/50',
    Icon: Bot,
  },
  condition: {
    label: '条件分支',
    accentText: 'text-amber-300',
    accentBg: 'bg-amber-500/15',
    accentBorder: 'border-amber-400/30',
    glowRing: 'ring-amber-400/50',
    Icon: GitBranch,
  },
  output: {
    label: '输出汇总',
    accentText: 'text-fuchsia-300',
    accentBg: 'bg-fuchsia-500/15',
    accentBorder: 'border-fuchsia-400/30',
    glowRing: 'ring-fuchsia-400/50',
    Icon: Sparkles,
  },
  human_gate: {
    label: '人工关卡',
    accentText: 'text-rose-300',
    accentBg: 'bg-rose-500/15',
    accentBorder: 'border-rose-400/30',
    glowRing: 'ring-rose-400/50',
    Icon: ShieldCheck,
  },
  script: {
    label: '本地脚本',
    accentText: 'text-cyan-300',
    accentBg: 'bg-cyan-500/15',
    accentBorder: 'border-cyan-400/30',
    glowRing: 'ring-cyan-400/50',
    Icon: Terminal,
  },
  loop: {
    label: '闭环循环',
    accentText: 'text-orange-300',
    accentBg: 'bg-orange-500/15',
    accentBorder: 'border-orange-400/30',
    glowRing: 'ring-orange-400/50',
    Icon: Repeat,
  },
  sub_workflow: {
    label: '子工作流',
    accentText: 'text-violet-300',
    accentBg: 'bg-violet-500/15',
    accentBorder: 'border-violet-400/30',
    glowRing: 'ring-violet-400/50',
    Icon: Workflow,
  },
}

export const WorkflowNodeComponent = memo(function WorkflowNodeComponent({
  id,
  data,
  selected,
}: NodeProps<WorkflowNode>) {
  const { agent, catalog, instanceId, provider, snapshot, modelId, effort } = useWorkflowAgentConfig(data)
  const fallbackIcon = useAppStore((s) => (instanceId ? s.providerIcons[instanceId] : undefined))
  const selectNode = useWorkflowStore((s) => s.setSelectedNodeId)
  const openInspector = useWorkflowStore((s) => s.setInspectorOpen)
  const command = useWorkflowStore((s) => s.workflowCommand)
  const log = useWorkflowStore((s) => s.logs[id])
  const approvals = useWorkflowStore((s) => s.runtime?.approvals)
  const [approvalBusy, setApprovalBusy] = useState(false)
  const [approvalError, setApprovalError] = useState('')
  const updateNodeData = useWorkflowStore((s) => s.updateNodeData)
  const duplicateNode = useWorkflowStore((s) => s.duplicateNode)
  const deleteNode = useWorkflowStore((s) => s.deleteNode)
  const attempt = useWorkflowStore((s) => s.runtime?.nodeRuns.find((node) => node.node_id === id))
  const status = attempt?.status
  const workflows = useWorkflowStore((s) => s.workflows)

  const [editingTitle, setEditingTitle] = useState(false)
  const [draftTitle, setDraftTitle] = useState(data.title)

  const botRecord = useAppStore((s) => (data.botId ? s.bots[data.botId] : null))
  const botGroupConv = useAppStore((s) => {
    if (!data.botId) return null
    const conv = s.conversations[data.botId]
    return conv?.isBot && conv.botGroup ? conv : null
  })
  const hasInvalidGroupMember = Boolean(
    botGroupConv?.botGroup?.members.some((m) => m.missing || m.state === 'archived' || m.state === 'corrupted'),
  )
  const meta = KIND_META[data.kind]
  const Icon = meta.Icon
  const isAgent = data.kind === 'agent'
  const isBot = data.kind === 'bot'
  const activeSingleBot = isBot && data.targetKind !== 'group' && botRecord?.state === 'active' ? botRecord : null
  const activeBotGroup =
    isBot && !activeSingleBot && botGroupConv && !botGroupConv.archived && botGroupConv.botGroup
      ? botGroupConv.botGroup
      : null
  const driverKind = catalog?.driverKind ?? provider?.driverKind ?? agent?.adapterName
  const agentStatus = ['unauthenticated', 'not_installed'].includes(snapshot?.status ?? '')
  const stats = parseNodeStats(attempt?.output_json)
  const tokens = stats ? totalTokens(stats.usage) : 0
  const approval = status === 'waiting_approval' && attempt?.agent_run_id
    ? approvals?.find((item) => item.runId === attempt.agent_run_id) : undefined

  function showInspector() {
    selectNode(id)
    openInspector(true)
  }

  async function respond(decision: 'approve' | 'reject') {
    if (!approval) return
    setApprovalBusy(true)
    setApprovalError('')
    try { await command('approval.respond', { approvalId: approval.id, decision, idempotencyKey: nanoid() }) }
    catch (cause) { setApprovalError(cause instanceof Error ? cause.message : String(cause)) }
    finally { setApprovalBusy(false) }
  }

  const commitTitle = () => {
    setEditingTitle(false)
    const trimmed = draftTitle.trim()
    if (trimmed && trimmed !== data.title) {
      updateNodeData(id, { title: trimmed })
    } else {
      setDraftTitle(data.title)
    }
  }

  return (
    <div
      className={cn(
        'group relative w-[264px] rounded-2xl border bg-[#141418]/92 text-white shadow-[0_12px_36px_rgba(0,0,0,0.55)] backdrop-blur-xl transition-[border-color,box-shadow] duration-150',
        selected
          ? `border-white/35 ring-2 ${meta.glowRing}`
          : 'border-white/10 hover:border-white/22',
        isAgent && status === 'running' && 'workflow-agent-running',
        isAgent && status === 'waiting_approval' && 'workflow-agent-waiting',
        isAgent && status === 'failed' && '!border-red-400/70',
        isAgent && status === 'stale' && 'workflow-agent-stale',
      )}
    >
      {/* 悬浮快捷操作条 */}
      <div
        className={cn(
          'nodrag nopan absolute -top-9 right-1 flex items-center gap-1 rounded-xl border border-white/10 bg-[#18181d]/95 p-1 shadow-lg backdrop-blur-xl transition-opacity duration-150',
          selected ? 'opacity-100' : 'pointer-events-none opacity-0 group-hover:pointer-events-auto group-hover:opacity-100',
        )}
      >
        {isAgent && <button type="button" title="高级设置与日志" aria-label="高级设置与日志"
          className="flex size-6 items-center justify-center rounded-lg text-white/70 hover:bg-white/10 hover:text-white"
          onClick={(event) => { event.stopPropagation(); showInspector() }}>
          <Settings2 className="size-3.5" />
        </button>}
        <button
          type="button"
          onClick={(e) => {
            e.stopPropagation()
            duplicateNode(id)
          }}
          title="复制节点"
          className="flex size-6 items-center justify-center rounded-lg text-white/70 transition hover:bg-white/10 hover:text-white"
        >
          <Copy className="size-3.5" />
        </button>
        <button
          type="button"
          onClick={(e) => {
            e.stopPropagation()
            deleteNode(id)
          }}
          title="删除节点"
          className="flex size-6 items-center justify-center rounded-lg text-white/70 transition hover:bg-red-500/20 hover:text-red-300"
        >
          <Trash2 className="size-3.5" />
        </button>
      </div>

      {/* 节点头部 */}
      <div className="flex items-center gap-2.5 border-b border-white/[0.07] px-3.5 py-2.5">
        {isAgent ? (catalog || provider || fallbackIcon || supportsProviderLogo(driverKind) ? <ProviderLogo
          driverKind={driverKind}
          acpAgentId={catalog?.acpAgentId}
          icon={catalog || provider ? undefined : fallbackIcon}
          accentColor={catalog?.accentColor ?? provider?.accentColor} size={22} />
          : agent?.avatar ? <span className="text-lg">{agent.avatar}</span> : <Bot className="size-5 text-white/55" />)
          : activeSingleBot ? <BotAvatar avatar={activeSingleBot.avatar} className="size-7 shrink-0 rounded-lg" />
          : activeBotGroup ? <GroupAvatar group={activeBotGroup} />
          : <div
          className={cn(
            'flex size-7 shrink-0 items-center justify-center rounded-lg border',
            meta.accentBg,
            meta.accentBorder,
            meta.accentText,
          )}
        >
          <Icon className="size-3.5" />
        </div>}

        <div className="min-w-0 flex-1">
          {editingTitle ? (
            <input
              type="text"
              autoFocus
              value={draftTitle}
              onChange={(e) => setDraftTitle(e.target.value)}
              onBlur={commitTitle}
              onKeyDown={(e) => {
                if (e.key === 'Enter') commitTitle()
                if (e.key === 'Escape') {
                  e.preventDefault()
                  e.stopPropagation()
                  setDraftTitle(data.title)
                  setEditingTitle(false)
                }
              }}
              className="nodrag nopan w-full rounded bg-white/10 px-1.5 py-0.5 text-xs font-semibold text-white outline-none ring-1 ring-white/30"
            />
          ) : (
            <div
              onDoubleClick={(e) => {
                e.stopPropagation()
                setDraftTitle(data.title)
                setEditingTitle(true)
              }}
              title="双击重命名"
              className="truncate text-[13px] font-semibold tracking-tight text-white/95"
            >
              {data.title}
            </div>
          )}
          {!isAgent && <div className={cn('text-[10px] font-medium uppercase tracking-wider', meta.accentText)}>
            {activeBotGroup ? `群聊 · ${activeBotGroup.members.length} 位成员` : meta.label}
            {status && <span className="ml-2 normal-case" data-node-status={status}>● {statusLabel[status] ?? status}</span>}
          </div>}
        </div>
        {isAgent && agentStatus && <span className="size-1.5 rounded-full bg-amber-400"
          title={snapshot?.status === 'not_installed' ? 'Provider 未安装' : 'Provider 待认证'} />}
      </div>

      {/* 节点主体预览 */}
      <div className="space-y-2 px-3.5 py-3 text-xs text-white/65">
        {!isAgent && data.description && <p className="line-clamp-2 leading-relaxed">{data.description}</p>}

        {isAgent && <>
          {status === 'running' && log
            ? <p aria-label="节点运行输出" className="line-clamp-3 break-words whitespace-pre-wrap leading-relaxed">{log.slice(-420)}</p>
            : <p className={cn('line-clamp-3 min-h-8 break-words whitespace-pre-wrap leading-relaxed', !data.prompt?.trim() && 'text-white/40')}>
                {data.prompt?.trim() || '点击配置任务与模型…'}
              </p>}
          {status === 'failed' && attempt?.error && <p title={attempt.error} className="truncate text-red-300">{attempt.error}</p>}
          {status === 'stale' && <p className="text-white/55">上游已重跑</p>}
          {approval && <div className="nodrag nopan rounded-lg bg-amber-400/10 p-2 text-[11px] text-amber-200"
            onPointerDown={(event) => event.stopPropagation()}>
            <div className="truncate" title={String(approval.label ?? approval.toolName ?? approval.title ?? '')}>
              等待审批 · {String(approval.label ?? approval.toolName ?? approval.title ?? '人工输入')}
            </div>
            {approval.questions && <button type="button" className="mt-1 hover:underline"
              onClick={(event) => { event.stopPropagation(); showInspector() }}>去回答</button>}
            {!approval.questions && approval.toolName && <div className="mt-1 flex gap-3">
              <button type="button" disabled={approvalBusy} className="hover:underline" onClick={() => void respond('reject')}>拒绝</button>
              <button type="button" disabled={approvalBusy} className="hover:underline" onClick={() => void respond('approve')}>批准继续</button>
            </div>}
            {approvalError && <p role="alert" className="mt-1 text-red-300">{approvalError}</p>}
          </div>}
          <div className="flex items-center justify-between gap-2 border-t border-white/[0.07] pt-2 text-[10px] text-white/50">
            <span className="min-w-0 truncate" title={[modelId, effort].filter(Boolean).join(' · ')}>
              {modelId ?? '默认模型'}{effort ? ` · ${effort}` : ''}
            </span>
            {status && <span data-node-status={status} className="shrink-0 text-white/70">
              {statusLabel[status] ?? status}
              {stats ? ` ${formatDuration(stats.durationMs)}` : ''}
              {tokens ? ` · ${tokens >= 1000 ? `${(tokens / 1000).toFixed(1)}k` : tokens}` : ''}
            </span>}
          </div>
        </>}

        {data.kind === 'bot' && (
          activeSingleBot ? (
            <p className={cn('line-clamp-3 min-h-8 break-words whitespace-pre-wrap leading-relaxed', !data.prompt?.trim() && !activeSingleBot.purpose && 'text-white/40')}>
              {data.prompt?.trim() || activeSingleBot.purpose || '按 Bot 配置执行'}
            </p>
          ) : data.targetKind !== 'group' && botRecord ? (
            <span className="text-amber-300">Bot「{botRecord.name}」已归档，请恢复或重新选择来源</span>
          ) : activeBotGroup ? (
            <div className="space-y-1">
              <p className="line-clamp-2 leading-relaxed">
                {data.prompt?.trim() || activeBotGroup.members.map((m) => m.name).join('、')}
              </p>
              {data.prompt?.trim() && (
                <p className="truncate text-[11px] text-white/45">
                  成员：{activeBotGroup.members.map((m) => m.name).join('、')}
                </p>
              )}
              {hasInvalidGroupMember && (
                <p className="text-[11px] text-amber-300">包含已归档或缺失成员，运行前需修复</p>
              )}
            </div>
          ) : (
            <span className="text-amber-300">Bot 不可用，请在检查器中重新选择</span>
          )
        )}

        {data.kind === 'condition' && (
          <div className="rounded-xl border border-amber-400/20 bg-amber-500/10 px-2.5 py-1.5 font-mono text-[11px] text-amber-200">
            {data.expression || '未设置条件表达式'}
          </div>
        )}

        {data.kind === 'start' && (
          <div className="flex items-center justify-between rounded-xl border border-white/[0.07] bg-white/[0.04] px-2.5 py-1.5 text-[11px]">
            <span className="text-white/45">触发方式</span>
            <span className="font-medium text-emerald-300">
              {data.triggerType === 'message'
                ? '会话消息'
                : data.triggerType === 'schedule'
                  ? `Cron · ${data.cronExpression || '未设置'}`
                  : data.triggerType === 'webhook'
                    ? 'Webhook 回调'
                    : '手动触发'}
            </span>
          </div>
        )}

        {data.kind === 'human_gate' && (
          <div className="flex items-center justify-between rounded-xl border border-rose-400/20 bg-rose-500/10 px-2.5 py-1.5 text-[11px] text-rose-200">
            <span className="text-white/55">决策模式</span>
            <span className="font-medium">
              {data.gateMode === 'choice'
                ? `多选分支 (${(data.gateOptions ?? []).length})`
                : '批准 / 拒绝'}
            </span>
          </div>
        )}

        {data.kind === 'script' && (
          <div className="truncate rounded-xl border border-cyan-400/20 bg-cyan-500/10 px-2.5 py-1.5 font-mono text-[11px] text-cyan-200">
            {data.command || '未配置脚本命令'}
          </div>
        )}

        {data.kind === 'loop' && (
          <div className="space-y-1 rounded-xl border border-orange-400/20 bg-orange-500/10 px-2.5 py-1.5 text-[11px] text-orange-200">
            <div className="flex justify-between">
              <span className="text-white/55">最大迭代</span>
              <span className="font-semibold">{data.maxIterations ?? 3} 次</span>
            </div>
            <div className="truncate font-mono text-[10px] text-orange-100/80">
              {data.expression || '未设置继续条件'}
            </div>
          </div>
        )}

        {data.kind === 'sub_workflow' && (
          <div className="flex items-center justify-between rounded-xl border border-violet-400/20 bg-violet-500/10 px-2.5 py-1.5 text-[11px] text-violet-200">
            <span className="text-white/55">目标编排</span>
            <span className="truncate font-medium">
              {data.subWorkflowId ? (workflows[data.subWorkflowId]?.name ?? data.subWorkflowId) : '未选择'}
            </span>
          </div>
        )}

        {data.kind === 'output' && (
          <div className="flex items-center justify-between rounded-xl border border-white/[0.07] bg-white/[0.04] px-2.5 py-1.5 text-[11px]">
            <span className="text-white/45">交付形式</span>
            <span className="font-medium text-fuchsia-300">
              {data.outputType === 'message' ? '群聊消息' : `产物 · ${data.outputFormat ?? 'markdown'}`}
            </span>
          </div>
        )}
      </div>

      {/* 左侧输入锚点（开始节点无输入） */}
      {data.kind !== 'start' && (
        <Handle
          type="target"
          position={Position.Left}
          className="workflow-handle !size-3 !border-2 !border-[#141418] !bg-white/80 hover:!scale-125 hover:!bg-fuchsia-400"
        />
      )}

      {/* 右侧输出锚点（输出节点无输出；条件/闭环/审批关卡多出口） */}
      {data.kind === 'condition' ? (
        <>
          <Handle
            id="true"
            type="source"
            position={Position.Right}
            style={{ top: '38%' }}
            title="满足 (true)"
            className="workflow-handle !size-3 !border-2 !border-[#141418] !bg-emerald-400 hover:!scale-125"
          />
          <Handle
            id="false"
            type="source"
            position={Position.Right}
            style={{ top: '72%' }}
            title="否则 (false)"
            className="workflow-handle !size-3 !border-2 !border-[#141418] !bg-amber-400 hover:!scale-125"
          />
        </>
      ) : data.kind === 'loop' ? (
        <>
          <Handle
            id="repeat"
            type="source"
            position={Position.Right}
            style={{ top: '38%' }}
            title="继续迭代 (repeat → 连回上游节点)"
            className="workflow-handle !size-3 !border-2 !border-[#141418] !bg-orange-400 hover:!scale-125"
          />
          <Handle
            id="exit"
            type="source"
            position={Position.Right}
            style={{ top: '72%' }}
            title="退出闭环 (exit)"
            className="workflow-handle !size-3 !border-2 !border-[#141418] !bg-emerald-400 hover:!scale-125"
          />
        </>
      ) : data.kind === 'human_gate' && data.gateMode !== 'choice' ? (
        <>
          <Handle
            id="approve"
            type="source"
            position={Position.Right}
            style={{ top: '38%' }}
            title="批准 (approve)"
            className="workflow-handle !size-3 !border-2 !border-[#141418] !bg-emerald-400 hover:!scale-125"
          />
          <Handle
            id="reject"
            type="source"
            position={Position.Right}
            style={{ top: '72%' }}
            title="拒绝 (reject)"
            className="workflow-handle !size-3 !border-2 !border-[#141418] !bg-rose-400 hover:!scale-125"
          />
        </>
      ) : data.kind === 'human_gate' && data.gateMode === 'choice' && (data.gateOptions?.length ?? 0) > 0 ? (
        <>
          {(data.gateOptions ?? []).map((opt, idx, arr) => {
            const top = arr.length === 1 ? 50 : 26 + (idx * 52) / (arr.length - 1)
            return (
              <Handle
                key={opt.label}
                id={opt.label}
                type="source"
                position={Position.Right}
                style={{ top: `${Math.round(top)}%` }}
                title={`选项：${opt.label}`}
                className="workflow-handle !size-3 !border-2 !border-[#141418] !bg-rose-300 hover:!scale-125"
              />
            )
          })}
        </>
      ) : (
        data.kind !== 'output' && (
          <Handle
            type="source"
            position={Position.Right}
            className="workflow-handle !size-3 !border-2 !border-[#141418] !bg-white/80 hover:!scale-125 hover:!bg-fuchsia-400"
          />
        )
      )}
    </div>
  )
})
