'use client'

import {
  FilePenLine, FileText, FolderOpen, Globe, GitBranch, Layers, MessageSquareShare, Paperclip, Search, Terminal, Wrench,
} from 'lucide-react'
import type { ReactNode } from 'react'

import type { ToolIconKey } from '@/lib/tool-summary'

const ICONS: Record<ToolIconKey, ReactNode> = {
  read: <FileText />,
  write: <FilePenLine />,
  list: <FolderOpen />,
  search: <Search />,
  command: <Terminal />,
  artifact: <Layers />,
  attachment: <Paperclip />,
  agent: <GitBranch />,
  message: <MessageSquareShare />,
  web: <Globe />,
  tool: <Wrench />,
}

export function toolIcon(key: ToolIconKey): ReactNode {
  return ICONS[key]
}
