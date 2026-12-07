'use client'

import { Handle, Position, type NodeProps } from '@xyflow/react'
import { Bot, Copy, GitBranch, Play, Repeat, ShieldCheck, Sparkles, Terminal, Trash2, Workflow } from 'lucide-react'
import { memo, useState } from 'react'

import { AgentAvatar } from '@/components/agent-avatar'
import { cn } from '@/lib/utils'
import { useAppStore } from '@/stores/app-store'
import {
  useWorkflowStore,
  type WorkflowNode,
  type WorkflowNodeKind,
} from '@/stores/workflow-store'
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
  const agents = useAppStore((s) => s.agents)
  const updateNodeData = useWorkflowStore((s) => s.updateNodeData)
  const duplicateNode = useWorkflowStore((s) => s.duplicateNode)
  const deleteNode = useWorkflowStore((s) => s.deleteNode)
  const status = useWorkflowStore((s) => s.runtime?.nodeRuns.find((node) => node.node_id === id)?.status)
  const workflows = useWorkflowStore((s) => s.workflows)

  const [editingTitle, setEditingTitle] = useState(false)
  const [draftTitle, setDraftTitle] = useState(data.title)

  const meta = KIND_META[data.kind]
  const Icon = meta.Icon
  const boundAgent = data.agentId ? agents[data.agentId] : null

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
      )}
    >
      {/* 悬浮快捷操作条 */}
      <div
        className={cn(
          'nodrag nopan absolute -top-9 right-1 flex items-center gap-1 rounded-xl border border-white/10 bg-[#18181d]/95 p-1 shadow-lg backdrop-blur-xl transition-opacity duration-150',
          selected ? 'opacity-100' : 'pointer-events-none opacity-0 group-hover:pointer-events-auto group-hover:opacity-100',
        )}
      >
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
        <div
          className={cn(
            'flex size-7 shrink-0 items-center justify-center rounded-lg border',
            meta.accentBg,
            meta.accentBorder,
            meta.accentText,
          )}
        >
          <Icon className="size-3.5" />
        </div>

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
          <div className={cn('text-[10px] font-medium uppercase tracking-wider', meta.accentText)}>
            {meta.label}
            {status && <span className="ml-2 normal-case" data-node-status={status}>● {statusLabel[status] ?? status}</span>}
          </div>
        </div>
      </div>

      {/* 节点主体预览 */}
      <div className="space-y-2 px-3.5 py-3 text-xs text-white/65">
        {data.description && <p className="line-clamp-2 leading-relaxed">{data.description}</p>}

        {data.kind === 'agent' && (
          <div className="flex items-center gap-2 rounded-xl border border-white/[0.07] bg-white/[0.04] px-2.5 py-1.5">
            {boundAgent ? (
              <>
                <AgentAvatar agent={boundAgent} size="sm" />
                <div className="min-w-0 flex-1">
                  <div className="truncate text-[11px] font-medium text-white/90">
                    {boundAgent.name}
                  </div>
                  <div className="truncate text-[10px] text-white/45">{boundAgent.modelId}</div>
                </div>
              </>
            ) : (
              <span className="text-[11px] text-white/45">未绑定 Agent（点击右侧配置）</span>
            )}
          </div>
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
