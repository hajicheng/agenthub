'use client'

import { Plus, Trash2, X } from 'lucide-react'
import { nanoid } from 'nanoid'
import { useEffect, useState } from 'react'
import { z } from 'zod'

import { fetchBots, fetchScopeMemoryGrants, updateBotMemoryGrant } from '@/lib/api'
import { issueWebhookToken, revokeWebhookToken } from '@/lib/ws/workflow-ws-service'
import { useAppStore, useBotList, useConversationList } from '@/stores/app-store'
import { useWorkflowStore } from '@/stores/workflow-store'

import { formatStats, parseNodeStats } from './workflow-stats'
import { ApprovalRequest, statusLabel } from './workflow-run-panel'
import { providerConfigOptions, useWorkflowAgentConfig } from './workflow-agent-config'
import { WorkflowRuntimePills } from './workflow-node-edit-dock'

const worktreeResult = z.object({ branch: z.string(), commit: z.string().optional(),
  diff: z.string().optional(), diffStat: z.string().optional(), diffTruncated: z.boolean().optional() })

function WorktreeChanges({ output }: { output: string }) {
  const [status, setStatus] = useState('')
  let raw: unknown
  try { raw = JSON.parse(output) } catch { return null }
  const result = worktreeResult.safeParse(raw)
  if (!result.success) return null
  const { branch, commit, diff, diffStat, diffTruncated } = result.data
  const safeRef = commit && /^[a-f0-9]{7,64}$/i.test(commit) ? commit : null
  return <details className="rounded border border-white/15 p-2">
    <summary className="cursor-pointer">Worktree 变更</summary>
    <p className="my-2 break-all font-mono text-white/60">{branch}</p>
    {diffStat && <pre className="max-h-28 overflow-auto whitespace-pre-wrap">{diffStat}</pre>}
    {diff && <pre className="max-h-64 overflow-auto whitespace-pre rounded bg-black/30 p-2">{diff}</pre>}
    {diffTruncated && <p className="mt-1 text-white/55">差异预览已截断。</p>}
    {safeRef && <button type="button" className="mt-2 text-sky-300 hover:underline" onClick={() => {
      void navigator.clipboard.writeText(`git merge ${safeRef}`).then(() => setStatus('已复制合并命令'))
        .catch((error) => setStatus(String(error)))
    }}>复制合并命令</button>}
    {status && <p role="status" className="mt-1 text-white/60">{status}</p>}
  </details>
}

export function WorkflowNodeInspector() {
  const standaloneBots = useBotList().filter((b) => b.state === 'active')
  const allBotsMap = useAppStore((s) => s.bots)
  const availableGroups = useConversationList().filter((c) => c.isBot && !!c.botGroup && !c.archived)
  const workflows = useWorkflowStore((s) => s.workflows)
  const activeWorkflowId = useWorkflowStore((s) => s.activeWorkflowId)
  const selectedNodeId = useWorkflowStore((s) => s.selectedNodeId)
  const closeInspector = useWorkflowStore((s) => s.setInspectorOpen)
  const runNode = useWorkflowStore((s) => s.runNode)
  const updateNodeData = useWorkflowStore((s) => s.updateNodeData)
  const deleteNode = useWorkflowStore((s) => s.deleteNode)
  const runtime = useWorkflowStore((s) => s.runtime)
  const log = useWorkflowStore((s) => selectedNodeId ? s.logs[selectedNodeId] : undefined)
  const command = useWorkflowStore((s) => s.workflowCommand)
  const [instruction, setInstruction] = useState('')
  const [executionError, setExecutionError] = useState('')

  const agentsMap = useAppStore((s) => s.agents)
  const agents = Object.values({ ...agentsMap,
    ...Object.fromEntries((runtime?.availableAgents ?? []).map((agent) => [agent.id, agent])) })

  const activeWorkflow = workflows[activeWorkflowId]
  const node = activeWorkflow?.nodes.find((n) => n.id === selectedNodeId)
  const provider = useWorkflowAgentConfig(node?.data ?? { kind: 'agent', title: '', description: '' })
  if (!node || !activeWorkflow) return null

  const { data } = node
  const attempt = runtime?.nodeRuns.find((item) => item.node_id === node.id)
  const run = runtime?.activeRun
  const nodeRunning = attempt?.status === 'running' || attempt?.status === 'waiting_approval' || attempt?.status === 'queued'
  const runActive = !!run && ['queued', 'running', 'waiting_approval'].includes(run.status)
  const nodeStats = parseNodeStats(attempt?.output_json)
  const approvals = runtime?.approvals.filter((item) => item.runId === attempt?.agent_run_id)
  const configOptions = providerConfigOptions(provider.snapshot)
  const interactionOption = configOptions.find((option) => (option.category ?? option.id) === 'mode')
  const acpOptions = configOptions.filter((option) => !['model', 'mode', 'thought_level', 'reasoning', 'reasoningEffort',
    'thinking', 'effort', 'reasoning_effort', 'effortLevel', 'thoughtLevel'].includes(option.category ?? option.id))

  const canRerun = run?.status === 'paused' && !!attempt

  function execute(action: 'debug' | 'rerun' | 'steer' | 'cancel') {
    setExecutionError('')
    if (!node || (action !== 'debug' && !run)) return
    const inputOverride = instruction ? { text: instruction } : undefined
    const result = action === 'debug' ? runNode(node.id, inputOverride)
      : action === 'rerun' ? command('node.run', {
        nodeId: node.id, runId: run?.runId, idempotencyKey: nanoid(), inputOverride,
      }) : command('run.control', { nodeId: node.id, runId: run?.runId, action, text: instruction })
    void result.catch((error) => setExecutionError(error instanceof Error ? error.message : String(error)))
  }

  return (
    <aside onPointerDown={(event) => event.stopPropagation()} className="nodrag nopan nowheel pointer-events-auto absolute top-24 right-5 bottom-20 z-40 flex w-80 flex-col overflow-hidden rounded-2xl border border-white/10 bg-[#141418]/92 text-white shadow-[0_16px_48px_rgba(0,0,0,0.65)] backdrop-blur-2xl">
      <div className="flex items-center justify-between border-b border-white/10 px-4 py-3">
        <div>
          <div className="text-xs font-semibold text-white">{data.kind === 'agent' ? '高级设置与日志' : '节点配置'}</div>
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
            onClick={() => closeInspector(false)}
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
            onChange={(e) => updateNodeData(node.id, { title: e.target.value || '未命名节点' })}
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
                    triggerType: e.target.value as 'manual' | 'message' | 'schedule' | 'webhook',
                  })
                }
                className="w-full rounded-xl border border-white/10 bg-[#1c1c22] px-3 py-2 text-xs text-white outline-none focus:border-fuchsia-400/60"
              >
                <option value="manual">手动触发</option>
                <option value="message">从会话 /workflow 触发</option>
                <option value="schedule">定时计划 (Cron)</option>
                <option value="webhook">Webhook HTTP 触发</option>
              </select>
            </Field>
            {data.triggerType === 'schedule' && (
              <Field label="Cron 表达式（5 段：分 时 日 月 周）">
                <input
                  type="text"
                  value={data.cronExpression ?? ''}
                  onChange={(e) => updateNodeData(node.id, { cronExpression: e.target.value })}
                  placeholder="*/30 * * * *"
                  className="w-full rounded-xl border border-white/10 bg-white/[0.05] px-3 py-2 font-mono text-xs text-white outline-none focus:border-fuchsia-400/60"
                />
                <p className="mt-1 text-[11px] text-white/45">示例：<code>0 9 * * 1-5</code>（工作日 09:00）</p>
              </Field>
            )}
            {data.triggerType === 'webhook' && (
              <WebhookField workflowId={activeWorkflow.id} initialToken={runtime?.workflow.webhookToken ?? activeWorkflow.webhookToken ?? null} />
            )}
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
                onChange={(e) => {
                  const nextAgent = agents.find((item) => item.id === e.target.value)
                  updateNodeData(node.id, { agentId: nextAgent?.id ?? null,
                    providerInstanceId: nextAgent?.providerInstanceId ?? null,
                    modelId: null, providerOptions: null, threadMode: 'isolated', reuseFromNodeId: null })
                }}
                className="w-full rounded-xl border border-white/10 bg-[#1c1c22] px-3 py-2 text-xs text-white outline-none focus:border-fuchsia-400/60"
              >
                <option value="">请选择 Agent</option>
                {agents.map((agent) => (
                  <option key={agent.id} value={agent.id}>
                    {agent.name} ({agent.modelId})
                  </option>
                ))}
              </select>
            </Field>

            <div className="flex flex-wrap gap-1.5"><WorkflowRuntimePills node={node} /></div>
            {interactionOption && <Field label={interactionOption.name ?? 'ACP 交互模式'}>
              <select aria-label="ACP 交互模式" className="w-full rounded border border-white/15 bg-[#1c1c22] p-2"
                value={data.providerOptions?.interactionMode ?? ''} onChange={(event) => updateNodeData(node.id, {
                  providerOptions: { ...data.providerOptions, interactionMode: event.target.value || null },
                })}>
                <option value="">继承默认值</option>
                {interactionOption.choices.filter(({ value }) => value.length <= 64).map(({ value, name }) =>
                  <option key={value} value={value}>{name ?? value}</option>)}
              </select>
            </Field>}
            {acpOptions.map((option) => <Field key={option.id} label={option.name ?? option.id}>
              <select aria-label={option.name ?? option.id} className="w-full rounded border border-white/15 bg-[#1c1c22] p-2"
                value={data.providerOptions?.acpConfig?.[option.id] ?? ''} onChange={(event) => {
                  const acpConfig = { ...data.providerOptions?.acpConfig }
                  if (event.target.value) acpConfig[option.id] = event.target.value
                  else delete acpConfig[option.id]
                  if (Object.keys(acpConfig).length <= 16) updateNodeData(node.id, { providerOptions: { ...data.providerOptions, acpConfig } })
                }}>
                <option value="">继承默认值</option>
                {option.choices.map(({ value, name }) => <option key={value} value={value}>{name ?? value}</option>)}
              </select>
            </Field>)}

            <label className="flex cursor-pointer items-center justify-between rounded-xl border border-white/10 bg-white/[0.04] px-3 py-2.5">
              <span className="text-white/80">允许调用 Workspace 工具</span>
              <input
                type="checkbox"
                checked={data.allowTools ?? true}
                onChange={(e) => updateNodeData(node.id, { allowTools: e.target.checked })}
                className="size-4 accent-fuchsia-400"
              />
            </label>
            <Field label="原生会话">
              <select className="w-full rounded border border-white/15 bg-[#1c1c22] p-2" value={data.threadMode ?? 'isolated'}
                onChange={(e) => updateNodeData(node.id, { threadMode: e.target.value === 'reuse' ? 'reuse' : 'isolated' })}>
                <option value="isolated">独立线程</option><option value="reuse">复用上游线程</option>
              </select>
            </Field>
            {data.threadMode === 'reuse' && <Field label="上游 Agent 节点">
              <select className="w-full rounded border border-white/15 bg-[#1c1c22] p-2" value={data.reuseFromNodeId ?? ''}
                onChange={(e) => updateNodeData(node.id, { reuseFromNodeId: e.target.value || null })}>
                <option value="">选择节点</option>
                {activeWorkflow.nodes.filter((item) => item.id !== node.id && item.data.kind === 'agent' && item.data.agentId === data.agentId)
                  .map((item) => <option key={item.id} value={item.id}>{item.data.title}</option>)}
              </select>
            </Field>}
            {data.threadMode === 'reuse' && data.reuseFromNodeId && (() => {
              const upstream = activeWorkflow.nodes.find((item) => item.id === data.reuseFromNodeId)?.data
              return upstream && ((upstream.modelId ?? null) !== (data.modelId ?? null)
                || (upstream.providerOptions?.reasoningEffort ?? null) !== (data.providerOptions?.reasoningEffort ?? null))
                ? <p className="text-[11px] text-white/55">切换模型或推理程度可能开启新的原生会话。</p> : null
            })()}
            <Field label="执行超时（秒）"><input type="number" min={1} max={86400} className="w-full rounded border border-white/15 p-2"
              value={data.timeoutSeconds ?? 600} onChange={(e) => {
                const timeoutSeconds = e.target.valueAsNumber
                if (Number.isInteger(timeoutSeconds) && timeoutSeconds >= 1 && timeoutSeconds <= 86400) updateNodeData(node.id, { timeoutSeconds })
              }} /></Field>
            <label className="flex cursor-pointer items-center justify-between rounded-xl border border-white/10 bg-white/[0.04] px-3 py-2.5">
              <span className="text-white/80">Git Worktree 隔离（并行写代码）</span>
              <input type="checkbox" className="size-4 accent-fuchsia-400" checked={data.workspaceStrategy === 'worktree'}
                onChange={(e) => updateNodeData(node.id, { workspaceStrategy: e.target.checked ? 'worktree' : 'shared' })} />
            </label>
            {data.workspaceStrategy === 'worktree' && <p className="text-[11px] text-white/45">需要 Git 仓库工作区；节点在独立分支运行，结束后保留分支与 diff。</p>}
            <SchemaField key={node.id} schema={data.outputSchema ?? undefined} retries={data.schemaRetries ?? 2}
              onSchema={(outputSchema) => updateNodeData(node.id, { outputSchema })}
              onRetries={(schemaRetries) => updateNodeData(node.id, { schemaRetries })} />
            <Field label="失败回退 Agent">
              <select className="w-full rounded border border-white/15 bg-[#1c1c22] p-2" value={data.fallbackAgentId ?? ''}
                onChange={(e) => updateNodeData(node.id, { fallbackAgentId: e.target.value || null })}>
                <option value="">不启用</option>
                {agents.filter((agent) => agent.id !== data.agentId).map((agent) =>
                  <option key={agent.id} value={agent.id}>{agent.name}</option>)}
              </select>
            </Field>
          </>
        )}

        {data.kind === 'bot' && (
          <BotNodeInspectorSection
            workflowId={activeWorkflow.id}
            workflowName={activeWorkflow.name}
            nodeId={node.id}
            nodeTitle={data.title}
            botId={data.botId ?? ''}
            targetKind={data.targetKind ?? undefined}
            prompt={data.prompt ?? ''}
            allowTools={!!data.allowTools}
            standaloneBots={standaloneBots}
            allBotsMap={allBotsMap}
            availableGroups={availableGroups}
            onUpdate={(patch) => updateNodeData(node.id, patch)}
          />
        )}

        {data.kind === 'condition' && (
          <Field label="分支判断表达式">
            <textarea
              rows={3}
              value={data.expression ?? ''}
              onChange={(e) => updateNodeData(node.id, { expression: e.target.value })}
              placeholder="例如：'needsReview' in input and input.needsReview == True"
              className="w-full resize-none rounded-xl border border-amber-400/25 bg-amber-500/10 px-3 py-2 font-mono text-xs text-amber-100 outline-none focus:border-amber-400/60"
            />
            <p className="mt-1.5 text-[11px] text-white/45">
              绿色出口表示「满足」，琥珀色出口表示「否则」。
            </p>
            <p className="mt-1 text-[11px] text-white/45">
              带连字符的节点 ID 用 <code>{"nodes['node-id'].text"}</code> 引用。
            </p>
          </Field>
        )}

        {data.kind === 'human_gate' && (
          <>
            <Field label="决策模式">
              <select
                value={data.gateMode ?? 'approve'}
                onChange={(e) => updateNodeData(node.id, { gateMode: e.target.value === 'choice' ? 'choice' : 'approve' })}
                className="w-full rounded-xl border border-white/10 bg-[#1c1c22] px-3 py-2 text-xs text-white outline-none focus:border-fuchsia-400/60"
              >
                <option value="approve">批准 / 拒绝（双出口）</option>
                <option value="choice">多选项分支决策</option>
              </select>
            </Field>
            <Field label="审批提示 / 问题描述">
              <textarea
                rows={3}
                value={data.gatePrompt ?? ''}
                onChange={(e) => updateNodeData(node.id, { gatePrompt: e.target.value })}
                placeholder="支持 {{nodeId.text}} 模板渲染…"
                className="w-full resize-none rounded-xl border border-white/10 bg-white/[0.05] px-3 py-2 text-xs text-white outline-none focus:border-fuchsia-400/60"
              />
            </Field>
            {data.gateMode === 'choice' && (
              <>
                <label className="flex cursor-pointer items-center justify-between rounded-xl border border-white/10 bg-white/[0.04] px-3 py-2">
                  <span className="text-white/80">允许多选并发分支</span>
                  <input
                    type="checkbox"
                    checked={Boolean(data.gateMultiSelect)}
                    onChange={(e) => updateNodeData(node.id, { gateMultiSelect: e.target.checked })}
                    className="size-4 accent-fuchsia-400"
                  />
                </label>
                <Field label="候选决策项（每项生成右侧出口）">
                  <div className="space-y-1.5">
                    {(data.gateOptions ?? []).map((opt, index) => (
                      <div key={index} className="flex items-center gap-1.5">
                        <input
                          type="text"
                          value={opt.label}
                          onChange={(e) => {
                            const next = [...(data.gateOptions ?? [])]
                            next[index] = { ...opt, label: e.target.value }
                            updateNodeData(node.id, { gateOptions: next })
                          }}
                          placeholder={`选项 ${index + 1}`}
                          className="flex-1 rounded-lg border border-white/10 bg-white/[0.05] px-2.5 py-1.5 text-xs text-white outline-none focus:border-fuchsia-400/60"
                        />
                        <button
                          type="button"
                          disabled={(data.gateOptions ?? []).length <= 2}
                          onClick={() => {
                            const next = (data.gateOptions ?? []).filter((_, i) => i !== index)
                            updateNodeData(node.id, { gateOptions: next })
                          }}
                          className="rounded p-1 text-white/45 hover:text-red-300 disabled:opacity-30"
                        >
                          <X className="size-3.5" />
                        </button>
                      </div>
                    ))}
                    {(data.gateOptions ?? []).length < 8 && (
                      <button
                        type="button"
                        onClick={() =>
                          updateNodeData(node.id, {
                            gateOptions: [...(data.gateOptions ?? []), { label: `选项 ${(data.gateOptions?.length ?? 0) + 1}`, description: '' }],
                          })
                        }
                        className="inline-flex items-center gap-1 text-[11px] text-rose-300 hover:underline"
                      >
                        <Plus className="size-3" /> 添加选项
                      </button>
                    )}
                  </div>
                </Field>
              </>
            )}
          </>
        )}

        {data.kind === 'script' && (
          <>
            <Field label="Shell 脚本命令（受 Workspace 沙箱约束）">
              <textarea
                rows={4}
                value={data.command ?? ''}
                onChange={(e) => updateNodeData(node.id, { command: e.target.value })}
                placeholder="例如：pnpm test 或 python test.py {{start.text}}（自动转义；也可读 $env:WORKFLOW_INPUT_TEXT）"
                className="w-full resize-none rounded-xl border border-cyan-400/25 bg-cyan-500/10 px-3 py-2 font-mono text-xs text-cyan-100 outline-none focus:border-cyan-400/60"
              />
            </Field>
            <label className="flex cursor-pointer items-center justify-between rounded-xl border border-white/10 bg-white/[0.04] px-3 py-2.5">
              <span className="text-white/80">非零退出码视为节点失败</span>
              <input
                type="checkbox"
                checked={data.failOnNonZero ?? true}
                onChange={(e) => updateNodeData(node.id, { failOnNonZero: e.target.checked })}
                className="size-4 accent-fuchsia-400"
              />
            </label>
            <Field label="执行超时（秒）">
              <input
                type="number"
                min={1}
                max={86400}
                value={data.timeoutSeconds ?? 300}
                onChange={(e) => {
                  const timeoutSeconds = e.target.valueAsNumber
                  if (Number.isInteger(timeoutSeconds) && timeoutSeconds >= 1 && timeoutSeconds <= 86400) {
                    updateNodeData(node.id, { timeoutSeconds })
                  }
                }}
                className="w-full rounded border border-white/15 p-2"
              />
            </Field>
          </>
        )}

        {data.kind === 'loop' && (
          <>
            <Field label="最大迭代次数（1–20）">
              <input
                type="number"
                min={1}
                max={20}
                value={data.maxIterations ?? 3}
                onChange={(e) => {
                  const maxIterations = e.target.valueAsNumber
                  if (Number.isInteger(maxIterations) && maxIterations >= 1 && maxIterations <= 20) {
                    updateNodeData(node.id, { maxIterations })
                  }
                }}
                className="w-full rounded border border-white/15 p-2"
              />
            </Field>
            <Field label="继续迭代条件表达式（为真且未达上限时走上方橙色出口）">
              <textarea
                rows={3}
                value={data.expression ?? ''}
                onChange={(e) => updateNodeData(node.id, { expression: e.target.value })}
                placeholder="例如：nodes['test-node'].json.exitCode != 0"
                className="w-full resize-none rounded-xl border border-orange-400/25 bg-orange-500/10 px-3 py-2 font-mono text-xs text-orange-100 outline-none focus:border-orange-400/60"
              />
              <p className="mt-1.5 text-[11px] text-white/45">
                上方橙色出口连回循环体起点（如修复/编码节点），下方绿色出口连接闭环完成后的下游节点；可用 <code>loop.iteration</code> 读取当前轮次。
              </p>
            </Field>
          </>
        )}

        {data.kind === 'sub_workflow' && (
          <>
            <Field label="调用目标工作流">
              <select
                value={data.subWorkflowId ?? ''}
                onChange={(e) => updateNodeData(node.id, { subWorkflowId: e.target.value || null })}
                className="w-full rounded-xl border border-white/10 bg-[#1c1c22] px-3 py-2 text-xs text-white outline-none focus:border-fuchsia-400/60"
              >
                <option value="">请选择子工作流</option>
                {Object.values(workflows)
                  .filter((wf) => wf.id !== activeWorkflow.id)
                  .map((wf) => (
                    <option key={wf.id} value={wf.id}>
                      {wf.name} ({wf.id})
                    </option>
                  ))}
              </select>
            </Field>
            <Field label="子工作流输入（留空继承上游文本；支持模板或 JSON 对象）">
              <textarea
                rows={4}
                value={data.subWorkflowInput ?? ''}
                onChange={(e) => updateNodeData(node.id, { subWorkflowInput: e.target.value })}
                placeholder="可选：{{planner.text}} 或 JSON 字符串"
                className="w-full resize-none rounded-xl border border-white/10 bg-white/[0.05] px-3 py-2 font-mono text-xs text-white outline-none focus:border-fuchsia-400/60"
              />
            </Field>
          </>
        )}

        <section className="grid gap-2 border-t border-white/10 pt-3">
          {attempt && <p>第 {attempt.attempt} 次 · {statusLabel[attempt.status] ?? attempt.status}</p>}
          {nodeStats && <p className="text-white/55">{formatStats(nodeStats.durationMs, nodeStats.usage)}{nodeStats.fallback ? ` · 已回退到 ${nodeStats.fallback}` : ''}{nodeStats.retries ? ` · Schema 纠错 ${nodeStats.retries} 次` : ''}</p>}
          <input value={instruction} onChange={(e) => setInstruction(e.target.value)} placeholder={nodeRunning ? '插入指令' : '调试输入'}
            className="rounded border border-white/15 p-2" />
          <div className="flex gap-3">
            <button className="text-sky-300 disabled:text-white/35" type="button" disabled={runActive} onClick={() => execute('debug')}>用当前配置单节点运行</button>
            {canRerun && <button className="text-sky-300" type="button" title="使用本次运行的快照和上游结果"
              onClick={() => execute('rerun')}>在本次运行中重跑</button>}
            {nodeRunning && <button className="text-sky-300" type="button" disabled={!instruction.trim()} onClick={() => execute('steer')}>插话</button>}
            {nodeRunning && <button className="text-red-300" type="button" onClick={() => execute('cancel')}>停止节点</button>}
          </div>
          {(executionError || attempt?.error) && <p role="alert" className="text-red-300">{executionError || attempt?.error}</p>}
          {approvals?.map((approval) => <ApprovalRequest key={approval.id} approval={approval} />)}
          {attempt?.output_json && <WorktreeChanges output={attempt.output_json} />}
          {(log || attempt?.output_json) && <pre aria-label="节点实时日志" className="max-h-64 overflow-auto whitespace-pre-wrap rounded bg-black/30 p-2 font-mono">
            {log || attempt?.output_json}
          </pre>}
        </section>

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

function SchemaField({ schema, retries, onSchema, onRetries }: {
  schema: Record<string, unknown> | undefined
  retries: number
  onSchema: (schema: Record<string, unknown> | undefined) => void
  onRetries: (retries: number) => void
}) {
  const [draft, setDraft] = useState(() => (schema ? JSON.stringify(schema, null, 2) : ''))
  const [problem, setProblem] = useState('')

  function change(text: string) {
    setDraft(text)
    if (!text.trim()) {
      setProblem('')
      onSchema(undefined)
      return
    }
    try {
      const parsed: unknown = JSON.parse(text)
      if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) throw new Error('Schema 必须是 JSON 对象')
      setProblem('')
      onSchema(parsed as Record<string, unknown>)
    } catch (error) {
      setProblem(error instanceof Error ? error.message : String(error))
    }
  }

  return (
    <>
      <Field label="输出 JSON Schema（可选）">
        <textarea
          rows={5}
          value={draft}
          onChange={(e) => change(e.target.value)}
          placeholder='{"type":"object","required":["summary"]}'
          className="w-full resize-none rounded-xl border border-white/10 bg-white/[0.05] px-3 py-2 font-mono text-xs text-white outline-none focus:border-fuchsia-400/60"
        />
        {problem && <p role="alert" className="mt-1 text-[11px] text-red-300">{problem}（未保存）</p>}
      </Field>
      {schema && (
        <Field label="Schema 自动纠错次数（0–2）">
          <input
            type="number"
            min={0}
            max={2}
            value={retries}
            onChange={(e) => {
              const value = e.target.valueAsNumber
              if (Number.isInteger(value) && value >= 0 && value <= 2) onRetries(value)
            }}
            className="w-full rounded border border-white/15 p-2"
          />
        </Field>
      )}
    </>
  )
}

function WebhookField({ workflowId, initialToken }: { workflowId: string; initialToken: string | null }) {
  const [token, setToken] = useState<string | null>(initialToken)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')

  async function manage(action: 'issue' | 'rotate' | 'revoke') {
    setBusy(true)
    setError('')
    try {
      if (action === 'revoke') {
        await revokeWebhookToken(workflowId)
        setToken(null)
      } else {
        setToken(await issueWebhookToken(workflowId, action === 'rotate'))
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    } finally {
      setBusy(false)
    }
  }

  const endpoint = `/api/workflows/${encodeURIComponent(workflowId)}/webhook`

  return (
    <Field label="Webhook 端点与密钥">
      <div className="space-y-2 rounded-xl border border-white/10 bg-white/[0.04] p-2.5 text-[11px]">
        <div className="break-all font-mono text-white/75">POST {endpoint}</div>
        {token ? (
          <>
            <div className="break-all rounded bg-black/40 p-1.5 font-mono text-emerald-300">
              X-Webhook-Token: {token}
            </div>
            <div className="flex gap-2">
              <button
                type="button"
                disabled={busy}
                onClick={() => void manage('rotate')}
                className="text-sky-300 hover:underline disabled:opacity-40"
              >
                轮换密钥
              </button>
              <button
                type="button"
                disabled={busy}
                onClick={() => void manage('revoke')}
                className="text-red-300 hover:underline disabled:opacity-40"
              >
                吊销
              </button>
            </div>
          </>
        ) : (
          <button
            type="button"
            disabled={busy}
            onClick={() => void manage('issue')}
            className="text-emerald-300 hover:underline disabled:opacity-40"
          >
            生成 Webhook 密钥
          </button>
        )}
        {error && <p role="alert" className="text-red-300">{error}</p>}
      </div>
    </Field>
  )
}

function BotNodeInspectorSection({
  workflowId,
  workflowName,
  nodeId,
  nodeTitle,
  botId,
  targetKind,
  prompt,
  allowTools,
  standaloneBots,
  allBotsMap,
  availableGroups,
  onUpdate,
}: {
  workflowId: string
  workflowName: string
  nodeId: string
  nodeTitle: string
  botId: string
  targetKind?: 'bot' | 'group'
  prompt: string
  allowTools: boolean
  standaloneBots: import('@/db/schema').BotRecord[]
  allBotsMap: Record<string, import('@/db/schema').BotRecord>
  availableGroups: import('@/db/schema').ConversationWithMeta[]
  onUpdate: (patch: Partial<import('@/lib/workflow-model').WorkflowNodeData>) => void
}) {
  const [grantedIds, setGrantedIds] = useState<Set<string>>(new Set())
  const [grantBusy, setGrantBusy] = useState(false)
  const [grantError, setGrantError] = useState('')

  useEffect(() => {
    let active = true
    void fetchScopeMemoryGrants('workflow_node', workflowId, nodeId)
      .then((list) => {
        if (active) setGrantedIds(new Set(list.map((g) => g.botId)))
      })
      .catch(() => {})
    return () => { active = false }
  }, [workflowId, nodeId, botId])

  const matchedBot = targetKind !== 'group' ? standaloneBots.find((b) => b.id === botId) : undefined
  const matchedGroup = targetKind !== 'bot' ? availableGroups.find((g) => g.id === botId) : undefined
  const sourceAvailable = Boolean(matchedBot || matchedGroup)
  const archivedBot = !sourceAvailable && botId ? allBotsMap[botId] : undefined

  const grantableMembers = matchedBot
    ? [{ id: matchedBot.id, name: matchedBot.name, missing: false }]
    : matchedGroup?.botGroup?.members.map((m) => ({
        id: m.id,
        name: m.name,
        missing: Boolean(m.missing || m.state === 'archived'),
      })) ?? []

  async function toggleGrant(memberBotId: string, allowed: boolean) {
    setGrantBusy(true)
    setGrantError('')
    try {
      await updateBotMemoryGrant(memberBotId, {
        scopeKind: 'workflow_node',
        scopeId: workflowId,
        nodeId,
        allowed,
      })
      setGrantedIds((prev) => {
        const next = new Set(prev)
        if (allowed) next.add(memberBotId)
        else next.delete(memberBotId)
        return next
      })
      useAppStore.getState().setBots(await fetchBots())
    } catch (cause) {
      setGrantError(cause instanceof Error ? cause.message : String(cause))
    } finally {
      setGrantBusy(false)
    }
  }

  return (
    <>
      <Field label="来源 Bot 或群聊">
        <select
          aria-label="来源 Bot 或群聊"
          className="w-full rounded-lg border border-white/15 bg-[#18181b] p-2"
          value={sourceAvailable ? `${matchedGroup ? 'group' : 'bot'}:${botId}` : ''}
          onChange={(e) => {
            const raw = e.target.value
            if (!raw) return
            const [kind, id] = raw.split(':', 2) as ['bot' | 'group', string]
            const prevSourceName = matchedBot?.name ?? matchedGroup?.title
            const nextSource =
              kind === 'group'
                ? availableGroups.find((g) => g.id === id)
                : standaloneBots.find((b) => b.id === id)
            if (!nextSource) return
            const nextName = 'name' in nextSource ? nextSource.name : nextSource.title
            const keepCustomTitle = prevSourceName && nodeTitle !== prevSourceName
            onUpdate({
              botId: id,
              targetKind: kind,
              ...(keepCustomTitle ? {} : { title: nextName }),
            })
            setGrantedIds(new Set())
          }}
        >
          {!sourceAvailable && (
            <option value="" disabled>
              {archivedBot ? `来源「${archivedBot.name}」已归档，请恢复或换源` : '来源不可用，请重新选择'}
            </option>
          )}
          {availableGroups.map((g) => (
            <option key={`group:${g.id}`} value={`group:${g.id}`}>群聊 · {g.title}</option>
          ))}
          {standaloneBots.map((b) => (
            <option key={`bot:${b.id}`} value={`bot:${b.id}`}>Bot · {b.name}</option>
          ))}
        </select>
        <p className="mt-1 text-[11px] text-white/45">
          切换来源时保留节点 ID 与连线，并自动撤销旧节点的记忆授权。
        </p>
      </Field>

      <Field label="Bot 任务">
        <textarea
          rows={5}
          value={prompt}
          placeholder="留空时使用上游输出或初始输入"
          onChange={(e) => onUpdate({ prompt: e.target.value })}
          className="w-full resize-y rounded-xl border border-cyan-400/25 bg-cyan-500/10 p-3 text-xs text-cyan-100"
        />
        <label className="mt-2 flex items-center gap-2 text-xs">
          <input type="checkbox" checked={allowTools} onChange={(e) => onUpdate({ allowTools: e.target.checked })} />
          允许普通 Bot 使用工具（编排 Bot 使用自身节点配置）
        </label>
      </Field>

      {grantableMembers.length > 0 && (
        <Field label="长期记忆授权（默认关闭）">
          <div className="space-y-2 rounded-xl border border-amber-400/25 bg-amber-500/10 p-2.5 text-[11px] text-amber-100/90">
            <p>
              作用范围：工作流「{workflowName}」/ 节点「{nodeTitle}」。
              开启后，该成员可用的长期记忆可能被模型复述并进入下游节点输出。复制、导入或换源均不继承授权。
            </p>
            <div className="space-y-1.5">
              {grantableMembers.map((member) => (
                <label
                  key={member.id}
                  className="flex items-center justify-between gap-2 rounded-lg bg-black/30 px-2.5 py-1.5 text-xs text-white"
                >
                  <span className="truncate">{member.name}{member.missing ? '（不可用）' : ''}</span>
                  <input
                    type="checkbox"
                    aria-label={`允许节点 ${nodeTitle} 读取 ${member.name} 的长期记忆`}
                    checked={grantedIds.has(member.id)}
                    disabled={grantBusy || member.missing}
                    onChange={(e) => void toggleGrant(member.id, e.target.checked)}
                    className="size-4 accent-cyan-400"
                  />
                </label>
              ))}
            </div>
            {grantError && <p role="alert" className="text-red-300">{grantError}</p>}
          </div>
        </Field>
      )}
    </>
  )
}
