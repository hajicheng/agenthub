'use client'

import { ChevronDown, Shield } from 'lucide-react'
import { useState } from 'react'

import { APPROVAL_MODES } from '@/components/RuntimeControls'
import { Button } from '@/components/ui/button'
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuRadioGroup,
  DropdownMenuRadioItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu'
import type { ConversationWithMeta } from '@/db/schema'
import { revokeToolGrant, updateRunPolicy } from '@/lib/api'
import { cn } from '@/lib/utils'
import type { ApprovalMode } from '@/shared/types'
import { useAppStore } from '@/stores/app-store'

/** 悬浮 Composer 左下角的紧凑审批模式胶囊（Ask / Auto / Full），保留 aria-label 兼容 E2E */
export function ComposerApprovalModeControl({
  conversation,
  onError,
}: {
  conversation: ConversationWithMeta
  onError?: (message: string | null) => void
}) {
  const mode = conversation.approvalMode ?? (conversation.fsWriteApprovalMode === 'auto' ? 'full' : 'ask')
  const upsert = useAppStore((s) => s.upsertConversation)
  const [busy, setBusy] = useState(false)

  const saveMode = async (next: ApprovalMode) => {
    setBusy(true)
    onError?.(null)
    try {
      upsert(await updateRunPolicy(conversation.id, { approvalMode: next }))
    } catch (err) {
      onError?.(err instanceof Error ? err.message : String(err))
    } finally {
      setBusy(false)
    }
  }

  const revokeAll = async () => {
    setBusy(true)
    onError?.(null)
    try {
      await revokeToolGrant(conversation.id, 'all')
    } catch (err) {
      onError?.(err instanceof Error ? err.message : String(err))
    } finally {
      setBusy(false)
    }
  }

  return (
    <DropdownMenu modal={false}>
      <DropdownMenuTrigger
        disabled={busy}
        render={
          <Button
            type="button"
            variant="ghost"
            size="xs"
            aria-label="工具审批模式"
            title={`工具审批模式：${APPROVAL_MODES[mode].label}`}
            className={cn(
              'h-7 rounded-full px-2 text-xs',
              mode === 'full' ? 'text-destructive hover:text-destructive' : 'text-muted-foreground hover:text-foreground',
            )}
          />
        }
      >
        <Shield className="size-3.5" />
        <span>{APPROVAL_MODES[mode].shortLabel}</span>
        <ChevronDown className="size-3 opacity-60" />
      </DropdownMenuTrigger>
      <DropdownMenuContent align="start" side="top" className="w-72">
        <DropdownMenuRadioGroup value={mode} onValueChange={(value) => void saveMode(value as ApprovalMode)}>
          {(Object.keys(APPROVAL_MODES) as ApprovalMode[]).map((choice) => (
            <DropdownMenuRadioItem key={choice} value={choice} closeOnClick className="min-h-12">
              <span className="grid gap-0.5">
                <span className={choice === 'full' ? 'text-destructive' : ''}>{APPROVAL_MODES[choice].label}</span>
                <span className="text-xs text-muted-foreground">{APPROVAL_MODES[choice].detail}</span>
              </span>
            </DropdownMenuRadioItem>
          ))}
        </DropdownMenuRadioGroup>
        <DropdownMenuSeparator />
        <DropdownMenuItem onClick={() => void revokeAll()}>撤销本会话授权</DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenu>
  )
}
