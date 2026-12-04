'use client'

import { Trash2, X } from 'lucide-react'
import { useMemo } from 'react'

import { useAppStore } from '@/stores/app-store'
import { useWorkflowStore } from '@/stores/workflow-store'

export function WorkflowNodeInspector() {
  const workflows = useWorkflowStore((s) => s.workflows)
  const activeWorkflowId = useWorkflowStore((s) => s.activeWorkflowId)
  const selectedNodeId = useWorkflowStore((s) => s.selectedNodeId)
  const setSelectedNodeId = useWorkflowStore((s) => s.setSelectedNodeId)
  const updateNodeData = useWorkflowStore((s) => s.updateNodeData)
  const deleteNode = useWorkflowStore((s) => s.deleteNode)

  const agentsMap = useAppStore((s) => s.agents)
  const agents = useMemo(() => Object.values(agentsMap), [agentsMap])

  const activeWorkflow = workflows[activeWorkflowId]
  const node = activeWorkflow?.nodes.find((n) => n.id === selectedNodeId)
  if (!node) return null

  const { data } = node

  return (
    <aside className="nodrag nopan pointer-events-auto absolute top-16 right-5 bottom-20 z-30 flex w-80 flex-col overflow-hidden rounded-2xl border border-white/10 bg-[#141418]/92 text-white shadow-[0_16px_48px_rgba(0,0,0,0.65)] backdrop-blur-2xl">
      <div className="flex items-center justify-between border-b border-white/10 px-4 py-3">
        <div>
          <div className="text-xs font-semibold text-white">节点配置</div>
          <div className="text-[11px] text-white/45">{node.id}</div>
        </div>
        <div className="flex items-center gap-1">
          <button
            type="button"
            onClick={() => deleteNode(node.id)}
            title="删除节点"
            className="rounded-lg p-1.5 text-white/55 transition hover:bg-red-500/20 hover:text-red-300"
          >
            <Trash2 className="size-3.5" />
          </button>
          <button
            type="button"
            onClick={() => setSelectedNodeId(null)}
            title="关闭配置面板"
            className="rounded-lg p-1.5 text-white/55 transition hover:bg-white/10 hover:text-white"
          >
            <X className="size-3.5" />
          </button>
        </div>
      </div>

      <div className="flex-1 space-y-4 overflow-y-auto p-4 text-xs">
        <Field label="节点名称">
          <input
            type="text"
            value={data.title}
            onChange={(e) => updateNodeData(node.id, { title: e.target.value })}
            className="w-full rounded-xl border border-white/10 bg-white/[0.05] px-3 py-2 text-xs text-white outline-none transition focus:border-fuchsia-400/60"
          />
        </Field>

        <Field label="节点说明">
          <textarea
            rows={2}
            value={data.description}
            onChange={(e) => updateNodeData(node.id, { description: e.target.value })}
            placeholder="简述该节点在工作流中的职责…"
            className="w-full resize-none rounded-xl border border-white/10 bg-white/[0.05] px-3 py-2 text-xs text-white outline-none transition focus:border-fuchsia-400/60"
          />
        </Field>

        {data.kind === 'start' && (
          <>
            <Field label="触发方式">
              <select
                value={data.triggerType ?? 'manual'}
                onChange={(e) =>
                  updateNodeData(node.id, {
                    triggerType: e.target.value as 'manual' | 'message' | 'schedule',
                  })
                }
                className="w-full rounded-xl border border-white/10 bg-[#1c1c22] px-3 py-2 text-xs text-white outline-none focus:border-fuchsia-400/60"
              >
                <option value="manual">手动触发</option>
                <option value="message">会话消息触发</option>
                <option value="schedule">定时计划触发</option>
              </select>
            </Field>
            <Field label="默认输入提示">
              <textarea
                rows={4}
                value={data.inputPrompt ?? ''}
                onChange={(e) => updateNodeData(node.id, { inputPrompt: e.target.value })}
                className="w-full resize-none rounded-xl border border-white/10 bg-white/[0.05] px-3 py-2 text-xs text-white outline-none focus:border-fuchsia-400/60"
              />
            </Field>
          </>
        )}

        {data.kind === 'agent' && (
          <>
            <Field label="绑定 Agent">
              <select
                value={data.agentId ?? ''}
                onChange={(e) =>
                  updateNodeData(node.id, {
                    agentId: e.target.value ? e.target.value : null,
                  })
                }
                className="w-full rounded-xl border border-white/10 bg-[#1c1c22] px-3 py-2 text-xs text-white outline-none focus:border-fuchsia-400/60"
              >
                <option value="">未指定（运行时选择）</option>
                {agents.map((agent) => (
                  <option key={agent.id} value={agent.id}>
                    {agent.name} ({agent.modelId})
                  </option>
                ))}
              </select>
            </Field>

            <Field label="任务指令 / Prompt">
              <textarea
                rows={5}
                value={data.prompt ?? ''}
                onChange={(e) => updateNodeData(node.id, { prompt: e.target.value })}
                placeholder="描述该 Agent 节点需要完成的子任务…"
                className="w-full resize-none rounded-xl border border-white/10 bg-white/[0.05] px-3 py-2 text-xs text-white outline-none focus:border-fuchsia-400/60"
              />
            </Field>

            <label className="flex cursor-pointer items-center justify-between rounded-xl border border-white/10 bg-white/[0.04] px-3 py-2.5">
              <span className="text-white/80">允许调用 Workspace 工具</span>
              <input
                type="checkbox"
                checked={data.allowTools ?? true}
                onChange={(e) => updateNodeData(node.id, { allowTools: e.target.checked })}
                className="size-4 accent-fuchsia-400"
              />
            </label>
          </>
        )}

        {data.kind === 'condition' && (
          <Field label="分支判断表达式">
            <textarea
              rows={3}
              value={data.expression ?? ''}
              onChange={(e) => updateNodeData(node.id, { expression: e.target.value })}
              placeholder="例如：output.needsReview === true"
              className="w-full resize-none rounded-xl border border-amber-400/25 bg-amber-500/10 px-3 py-2 font-mono text-xs text-amber-100 outline-none focus:border-amber-400/60"
            />
            <p className="mt-1.5 text-[11px] text-white/45">
              绿色出口表示「满足」，琥珀色出口表示「否则」。
            </p>
          </Field>
        )}

        {data.kind === 'output' && (
          <>
            <Field label="输出类型">
              <select
                value={data.outputType ?? 'artifact'}
                onChange={(e) =>
                  updateNodeData(node.id, {
                    outputType: e.target.value as 'message' | 'artifact',
                  })
                }
                className="w-full rounded-xl border border-white/10 bg-[#1c1c22] px-3 py-2 text-xs text-white outline-none focus:border-fuchsia-400/60"
              >
                <option value="artifact">生成产物 (Artifact)</option>
                <option value="message">输出到对话消息</option>
              </select>
            </Field>
            {(data.outputType ?? 'artifact') === 'artifact' && (
              <Field label="产物格式">
                <select
                  value={data.outputFormat ?? 'markdown'}
                  onChange={(e) =>
                    updateNodeData(node.id, {
                      outputFormat: e.target.value as 'markdown' | 'code' | 'html' | 'ppt',
                    })
                  }
                  className="w-full rounded-xl border border-white/10 bg-[#1c1c22] px-3 py-2 text-xs text-white outline-none focus:border-fuchsia-400/60"
                >
                  <option value="markdown">Markdown 文档</option>
                  <option value="code">代码文件</option>
                  <option value="html">Web 应用预览</option>
                  <option value="ppt">PPT 幻灯片</option>
                </select>
              </Field>
            )}
          </>
        )}
      </div>
    </aside>
  )
}

function Field({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="space-y-1.5">
      <div className="text-[11px] font-medium text-white/60">{label}</div>
      {children}
    </div>
  )
}
