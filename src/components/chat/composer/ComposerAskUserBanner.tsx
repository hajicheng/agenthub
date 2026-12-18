'use client'

import {
  CheckCheck, ChevronDown, ChevronLeft, ChevronRight, HelpCircle, Loader2, Sparkles,
} from 'lucide-react'
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'

import { AgentAvatar } from '@/components/agent-avatar'
import { ComposerBannerItem } from '@/components/chat/composer/ComposerBanner'
import { Button } from '@/components/ui/button'
import { fetchPendingQuestions, submitQuestionAnswers } from '@/lib/api'
import { cn } from '@/lib/utils'
import type { AskUserAnswer, AskUserQuestionItem, PendingQuestion } from '@/shared/types'
import { useAppStore, usePendingQuestions } from '@/stores/app-store'

const FREE_OTHER = '__other__'
const AUTO_ADVANCE_MS = 200
const OPEN_DIALOG_SELECTOR =
  '[role="dialog"][data-open], [role="dialog"][data-state="open"], [data-slot="dialog-content"][data-open], dialog[open]'

/** 拉取并监听当前会话待答问题与主 Agent 代答状态 */
export function useComposerPendingQuestions(conversationId: string): {
  pending: PendingQuestion[]
  answeredByAgent: boolean
} {
  const pending = usePendingQuestions(conversationId)
  const answered = useAppStore((s) => s.agentAnswerByConv[conversationId])
  const setPendingQuestions = useAppStore((s) => s.setPendingQuestionsForConversation)

  useEffect(() => {
    if (!answered) return
    const timer = window.setTimeout(() => {
      useAppStore.setState((s) => {
        if (s.agentAnswerByConv[conversationId] === answered) delete s.agentAnswerByConv[conversationId]
      })
    }, 3500)
    return () => window.clearTimeout(timer)
  }, [answered, conversationId])

  useEffect(() => {
    let cancelled = false
    fetchPendingQuestions(conversationId)
      .then((list) => {
        if (!cancelled) setPendingQuestions(conversationId, list)
      })
      .catch((err) => console.warn('[ComposerAskUserBanner] fetch failed', err))
    return () => { cancelled = true }
  }, [conversationId, setPendingQuestions])

  return { pending, answeredByAgent: Boolean(answered) }
}

/** 内联非阻塞结构化问答卡片：挂载在 Composer 吸附栈，支持分页、1~9 快捷键与单选自动推进 */
export function ComposerAskUserBanner({
  conversationId,
  pending,
  answeredByAgent,
}: {
  conversationId: string
  pending: PendingQuestion[]
  answeredByAgent: boolean
}) {
  const agents = useAppStore((s) => s.agents)
  const current = pending[0] ?? null

  if (!current) {
    if (!answeredByAgent) return null
    return (
      <ComposerBannerItem tone="info">
        <span role="status" className="text-xs font-medium text-primary">已由主 Agent 代答</span>
      </ComposerBannerItem>
    )
  }

  return (
    <AskUserInlineCard
      key={current.id}
      conversationId={conversationId}
      questionId={current.id}
      agentId={current.agentId}
      agentName={agents[current.agentId]?.name ?? current.agentId}
      questions={current.questions}
      queueSize={pending.length}
    />
  )
}

function isEditableElement(el: Element | null): boolean {
  if (!el) return false
  const tag = el.tagName
  if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT') return true
  return (el as HTMLElement).isContentEditable === true
}

function initialDraft(questions: AskUserQuestionItem[]): Record<string, AskUserAnswer> {
  const out: Record<string, AskUserAnswer> = {}
  for (const q of questions) out[q.question] = { selectedLabels: [], freeformNote: '' }
  return out
}

function isQuestionAnswered(answer: AskUserAnswer | undefined): boolean {
  if (!answer) return false
  const hasPreset = answer.selectedLabels.some((label) => label !== FREE_OTHER)
  const hasOtherNote = answer.selectedLabels.includes(FREE_OTHER) && Boolean(answer.freeformNote?.trim())
  return hasPreset || hasOtherNote
}

function AskUserInlineCard({
  conversationId,
  questionId,
  agentId,
  agentName,
  questions,
  queueSize,
}: {
  conversationId: string
  questionId: string
  agentId: string
  agentName: string
  questions: AskUserQuestionItem[]
  queueSize: number
}) {
  const agent = useAppStore((s) => s.agents[agentId])
  const [expanded, setExpanded] = useState(true)
  const [pageIndex, setPageIndex] = useState(0)
  const [draft, setDraft] = useState<Record<string, AskUserAnswer>>(() => initialDraft(questions))
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const advanceTimer = useRef<ReturnType<typeof setTimeout> | null>(null)

  useEffect(() => () => {
    if (advanceTimer.current) clearTimeout(advanceTimer.current)
  }, [])

  const safeIndex = Math.min(pageIndex, Math.max(0, questions.length - 1))
  const currentQ = questions[safeIndex]

  const answeredCount = useMemo(
    () => questions.filter((q) => isQuestionAnswered(draft[q.question])).length,
    [questions, draft],
  )
  const allAnswered = answeredCount === questions.length

  const scheduleAutoAdvance = useCallback((fromIndex: number) => {
    if (fromIndex >= questions.length - 1) return
    if (advanceTimer.current) clearTimeout(advanceTimer.current)
    advanceTimer.current = setTimeout(() => {
      setPageIndex((cur) => (cur === fromIndex ? Math.min(questions.length - 1, fromIndex + 1) : cur))
    }, AUTO_ADVANCE_MS)
  }, [questions.length])

  const toggleOption = useCallback((q: AskUserQuestionItem, label: string, idx: number) => {
    const cur = draft[q.question] ?? { selectedLabels: [], freeformNote: '' }
    const exists = cur.selectedLabels.includes(label)
    setDraft((prev) => {
      const latest = prev[q.question] ?? { selectedLabels: [], freeformNote: '' }
      const already = latest.selectedLabels.includes(label)
      const nextLabels = q.multiSelect
        ? (already ? latest.selectedLabels.filter((l) => l !== label) : [...latest.selectedLabels, label])
        : (already ? [] : [label])
      const nextNote = !q.multiSelect && !already ? '' : latest.freeformNote
      return { ...prev, [q.question]: { ...latest, selectedLabels: nextLabels, freeformNote: nextNote } }
    })
    if (!q.multiSelect && !exists) scheduleAutoAdvance(idx)
  }, [draft, scheduleAutoAdvance])

  const toggleOther = useCallback((q: AskUserQuestionItem) => {
    setDraft((prev) => {
      const cur = prev[q.question] ?? { selectedLabels: [], freeformNote: '' }
      const has = cur.selectedLabels.includes(FREE_OTHER)
      const nextLabels = q.multiSelect
        ? (has ? cur.selectedLabels.filter((l) => l !== FREE_OTHER) : [...cur.selectedLabels, FREE_OTHER])
        : (has ? [] : [FREE_OTHER])
      return { ...prev, [q.question]: { ...cur, selectedLabels: nextLabels } }
    })
  }, [])

  const changeOther = useCallback((q: AskUserQuestionItem, text: string) => {
    setDraft((prev) => {
      const cur = prev[q.question] ?? { selectedLabels: [], freeformNote: '' }
      return { ...prev, [q.question]: { ...cur, freeformNote: text } }
    })
  }, [])

  // 键盘数字键 1~9 快速选选项（输入框未聚焦且无打开的模态弹窗时生效）
  useEffect(() => {
    if (!expanded || !currentQ) return
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.ctrlKey || event.metaKey || event.altKey) return
      if (isEditableElement(document.activeElement)) return
      if (document.querySelector(OPEN_DIALOG_SELECTOR)) return
      const num = Number(event.key)
      if (!Number.isInteger(num) || num < 1 || num > 9) return
      const optionIndex = num - 1
      if (optionIndex < currentQ.options.length) {
        event.preventDefault()
        toggleOption(currentQ, currentQ.options[optionIndex].label, safeIndex)
      } else if (optionIndex === currentQ.options.length) {
        event.preventDefault()
        toggleOther(currentQ)
      }
    }
    window.addEventListener('keydown', onKeyDown)
    return () => window.removeEventListener('keydown', onKeyDown)
  }, [currentQ, expanded, safeIndex, toggleOption, toggleOther])

  const handleSubmit = async () => {
    if (busy || !allAnswered) return
    setBusy(true)
    setError(null)
    try {
      const final: Record<string, AskUserAnswer> = {}
      for (const q of questions) {
        const a = draft[q.question]
        final[q.question] = a
          ? {
              selectedLabels: a.selectedLabels.map((l) => (l === FREE_OTHER ? '其他' : l)),
              freeformNote: a.freeformNote,
            }
          : { selectedLabels: [] }
      }
      await submitQuestionAnswers(conversationId, questionId, final)
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
      setBusy(false)
    }
  }

  if (!currentQ) return null

  const answer = draft[currentQ.question]
  const selected = new Set(answer?.selectedLabels ?? [])
  const otherSelected = selected.has(FREE_OTHER)

  return (
    <ComposerBannerItem tone="info" className="space-y-2">
      <div className="flex items-center gap-2">
        {agent ? <AgentAvatar agent={agent} size="xs" /> : <HelpCircle className="size-3.5 shrink-0 text-primary" />}
        <span className="min-w-0 flex-1 truncate font-medium">
          {agentName} 想确认几件事
          {queueSize > 1 && <span className="ml-1.5 font-normal text-muted-foreground">（还有 {queueSize - 1} 组）</span>}
        </span>
        {questions.length > 1 && (
          <div className="flex shrink-0 items-center gap-0.5 text-[11px] text-muted-foreground">
            <Button
              type="button"
              size="icon-xs"
              variant="ghost"
              aria-label="上一题"
              disabled={safeIndex === 0}
              onClick={() => setPageIndex((i) => Math.max(0, i - 1))}
            >
              <ChevronLeft className="size-3.5" />
            </Button>
            <span className="min-w-8 text-center font-mono tabular-nums">
              {safeIndex + 1} / {questions.length}
            </span>
            <Button
              type="button"
              size="icon-xs"
              variant="ghost"
              aria-label="下一题"
              disabled={safeIndex >= questions.length - 1}
              onClick={() => setPageIndex((i) => Math.min(questions.length - 1, i + 1))}
            >
              <ChevronRight className="size-3.5" />
            </Button>
          </div>
        )}
        <Button
          type="button"
          size="icon-xs"
          variant="ghost"
          aria-expanded={expanded}
          aria-label={expanded ? '收起问题' : '展开问题'}
          onClick={() => setExpanded((v) => !v)}
        >
          <ChevronDown className={cn('size-3.5 transition-transform', !expanded && '-rotate-90')} />
        </Button>
      </div>

      {expanded && (
        <div className="space-y-2">
          <div className="space-y-1">
            <div className="flex items-center gap-1.5">
              <span className="inline-flex items-center gap-1 rounded bg-primary/10 px-1.5 py-0.5 text-[10px] font-medium text-primary">
                <Sparkles className="size-2.5" />
                {currentQ.header}
              </span>
              {currentQ.multiSelect && <span className="text-[10px] text-muted-foreground">多选</span>}
            </div>
            <p className="text-[13px] font-medium text-foreground">
              Q{safeIndex + 1}. {currentQ.question}
            </p>
          </div>

          <div className="grid gap-1">
            {currentQ.options.map((opt, idx) => {
              const isSel = selected.has(opt.label)
              return (
                <button
                  key={opt.label}
                  type="button"
                  onClick={() => toggleOption(currentQ, opt.label, safeIndex)}
                  className={cn(
                    'flex items-start gap-2 rounded-lg border px-2.5 py-1.5 text-left transition-colors',
                    isSel
                      ? 'border-primary/60 bg-primary/8 text-foreground'
                      : 'border-border/50 bg-background/60 hover:border-border hover:bg-accent/50',
                  )}
                >
                  <span
                    className={cn(
                      'mt-0.5 inline-flex size-3.5 shrink-0 items-center justify-center rounded-full border-2',
                      isSel ? 'border-primary bg-primary' : 'border-muted-foreground/40',
                    )}
                  >
                    {isSel && <span className="size-1 rounded-full bg-primary-foreground" />}
                  </span>
                  <div className="min-w-0 flex-1">
                    <div className="font-medium">{opt.label}</div>
                    {opt.description && <div className="mt-0.5 text-[11px] text-muted-foreground">{opt.description}</div>}
                    {opt.preview && (
                      <pre className="mt-1 overflow-x-auto rounded bg-muted/60 px-2 py-1 font-mono text-[10px]">
                        {opt.preview}
                      </pre>
                    )}
                  </div>
                  {idx < 9 && (
                    <kbd className="mt-0.5 hidden shrink-0 rounded border border-border/70 bg-muted/60 px-1 font-mono text-[10px] text-muted-foreground sm:inline">
                      {idx + 1}
                    </kbd>
                  )}
                </button>
              )
            })}

            <button
              type="button"
              onClick={() => toggleOther(currentQ)}
              className={cn(
                'flex items-start gap-2 rounded-lg border px-2.5 py-1.5 text-left transition-colors',
                otherSelected
                  ? 'border-amber-400/70 bg-amber-500/8'
                  : 'border-dashed border-border/70 hover:border-border hover:bg-accent/40',
              )}
            >
              <span
                className={cn(
                  'mt-0.5 inline-flex size-3.5 shrink-0 items-center justify-center rounded-full border-2',
                  otherSelected ? 'border-amber-500 bg-amber-500' : 'border-muted-foreground/40',
                )}
              >
                {otherSelected && <span className="size-1 rounded-full bg-white" />}
              </span>
              <div className="min-w-0 flex-1">
                <div className="font-medium">其他（自由填写）</div>
                <div className="text-[11px] text-muted-foreground">选项以外的答案，下方填写说明</div>
              </div>
              {currentQ.options.length < 9 && (
                <kbd className="mt-0.5 hidden shrink-0 rounded border border-border/70 bg-muted/60 px-1 font-mono text-[10px] text-muted-foreground sm:inline">
                  {currentQ.options.length + 1}
                </kbd>
              )}
            </button>

            {otherSelected && (
              <textarea
                value={answer?.freeformNote ?? ''}
                onChange={(e) => changeOther(currentQ, e.target.value)}
                placeholder="写点说明，Agent 会基于这段文字继续"
                className="min-h-[54px] w-full resize-y rounded-lg border border-border bg-background px-2.5 py-1.5 text-xs outline-none focus:border-ring"
              />
            )}
          </div>

          {error && <p role="alert" className="text-xs text-destructive">{error}</p>}

          <div className="flex items-center justify-between gap-2 pt-0.5">
            <span className="text-[11px] text-muted-foreground tabular-nums">
              {allAnswered ? '已答完所有问题' : `${answeredCount} / ${questions.length} 已答`}
            </span>
            <Button size="xs" disabled={!allAnswered || busy} onClick={() => void handleSubmit()}>
              {busy ? <Loader2 className="size-3 animate-spin" /> : <CheckCheck className="size-3" />}
              提交答案
            </Button>
          </div>
        </div>
      )}
    </ComposerBannerItem>
  )
}
