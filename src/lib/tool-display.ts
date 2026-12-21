const AGENTHUB_TOOL_LABELS = {
  write_artifact: '创建产物',
  read_artifact: '读取产物',
  deploy_artifact: '部署网页',
  deploy_workspace: '部署目录',
  read_attachment: '读取附件',
  plan_tasks: '拆分任务',
  delegate_task: '委派任务',
  list_agent_runs: '查找 Agent 运行记录',
  read_agent_output: '读取 Agent 输出',
  search_chat_history: '搜索聊天记录',
  wait_agent_run: '等待 Agent',
  send_to_agent: '向 Agent 发消息',
  list_pending_requests: '查看子任务待处理请求',
  respond_pending_request: '代答子任务提问',
  task_status: '查看委派结果',
  worktree_cleanup: '清理工作树',
  task_cancel: '取消委派',
  submit_output: '提交结构化输出',
  report_task_result: '上报结果',
  fs_read: '读取文件',
  fs_write: '写入文件',
  fs_list: '浏览目录',
  fs_glob: '查找文件',
  fs_grep: '搜索文本',
  bash: '执行命令',
  ask_user: '询问用户',
  list_background_tasks: '查看后台任务',
  cancel_background_task: '取消后台任务',
} as const

const EXTERNAL_TOOL_LABELS: Record<string, string> = {
  bash: '执行命令',
  read: '读取文件',
  write: '写入文件',
  edit: '编辑文件',
  multiedit: '批量编辑文件',
  glob: '查找文件',
  grep: '搜索文本',
  ls: '列出目录',
  todowrite: '更新任务',
  webfetch: '读取网页',
  websearch: '搜索网页',
}

const AGENTHUB_TOOL_NAMES = Object.keys(AGENTHUB_TOOL_LABELS).sort(
  (a, b) => b.length - a.length,
)

export function getToolDisplayName(toolName: string): string {
  const normalized = toolName.trim()
  const lower = normalized.toLowerCase()
  const agentHubName = findAgentHubToolName(lower)

  if (agentHubName) return AGENTHUB_TOOL_LABELS[agentHubName]
  return EXTERNAL_TOOL_LABELS[lower] ?? normalized
}

export function isBashToolName(toolName: string): boolean {
  const lower = toolName.trim().toLowerCase()
  return findAgentHubToolName(lower) === 'bash' || lower === 'bash'
}

export function findAgentHubToolName(toolName: string): keyof typeof AGENTHUB_TOOL_LABELS | null {
  if (toolName in AGENTHUB_TOOL_LABELS) {
    return toolName as keyof typeof AGENTHUB_TOOL_LABELS
  }

  for (const name of AGENTHUB_TOOL_NAMES) {
    if (
      toolName.endsWith(`__${name}`) ||
      toolName.endsWith(`_${name}`) ||
      toolName.endsWith(`.${name}`)
    ) {
      return name as keyof typeof AGENTHUB_TOOL_LABELS
    }
  }

  return null
}
