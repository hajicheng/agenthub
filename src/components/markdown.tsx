'use client'

import { Children, createContext, isValidElement, memo, useContext, useMemo, type ReactNode } from 'react'
import ReactMarkdown, { type Components } from 'react-markdown'
import remarkGfm from 'remark-gfm'

import { CodeBlock } from '@/components/code-block'
import { findMentions, type Mention } from '@/lib/agent-mentions'
import { splitMarkdownForStreaming } from '@/lib/markdown-blocks'
import { cn } from '@/lib/utils'

interface MarkdownProps {
  children: string
  className?: string
  streaming?: boolean
}

const REMARK_PLUGINS = [remarkGfm]

export const MessageMentions = createContext<Mention[]>([])

function createMarkdownComponents(streaming: boolean, mentions?: Mention[]): Components {
  const highlight = (children: ReactNode) => {
    if (!mentions?.length) return children
    return Children.map(children, (child) => {
      if (typeof child !== 'string') return child
      const result: ReactNode[] = []
      let cursor = 0
      for (const { start, end } of findMentions(child, mentions)) {
        result.push(child.slice(cursor, start),
          <mark key={start} className="rounded bg-primary/12 px-1 py-0.5 font-medium text-primary">
            {child.slice(start, end)}
          </mark>)
        cursor = end
      }
      return [...result, child.slice(cursor)]
    })
  }
  return {
    h1: ({ children }) => <h1 className="mt-5 mb-2 text-lg font-semibold tracking-tight">{highlight(children)}</h1>,
    h2: ({ children }) => <h2 className="mt-4 mb-1.5 text-base font-semibold">{highlight(children)}</h2>,
    h3: ({ children }) => <h3 className="mt-3.5 mb-1 text-[14.5px] font-semibold">{highlight(children)}</h3>,
    h4: ({ children }) => <h4 className="mt-3.5 mb-1 text-[14.5px] font-semibold">{highlight(children)}</h4>,
    p: ({ children }) => <p className="my-2.5">{highlight(children)}</p>,
    ul: ({ children }) => <ul className="my-1.5 list-disc space-y-0.5 pl-5">{children}</ul>,
    ol: ({ children }) => <ol className="my-1.5 list-decimal space-y-0.5 pl-5">{children}</ol>,
    li: ({ children }) => <li className="leading-6">{highlight(children)}</li>,
    a: ({ href, children }) => (
      <a
        href={href}
        target="_blank"
        rel="noopener noreferrer"
        className="text-primary underline-offset-2 hover:underline"
      >
        {children}
      </a>
    ),
    strong: ({ children }) => <strong className="font-semibold">{highlight(children)}</strong>,
    em: ({ children }) => <em className="italic">{highlight(children)}</em>,
    blockquote: ({ children }) => (
      <blockquote className="my-1.5 border-l-2 border-foreground/20 pl-3.5 text-foreground/80">
        {children}
      </blockquote>
    ),
    hr: () => <hr className="my-3 border-muted" />,
    code: ({ className: codeClass, children }) => {
      const isBlock = codeClass?.startsWith('language-')
      if (isBlock) {
        const language = codeClass!.slice('language-'.length)
        return (
          <CodeBlock
            code={String(children).replace(/\n$/, '')}
            language={language}
            streaming={streaming}
          />
        )
      }
      return (
        <code className="rounded-[5px] border border-border/50 bg-muted/80 px-1.5 py-0.5 font-mono text-[0.86em]">
          {children}
        </code>
      )
    },
    pre: ({ children }) => {
      const child = Children.toArray(children)[0]
      if (!isValidElement<{ children?: ReactNode; className?: string }>(child)) return <pre>{children}</pre>
      if (child.props.className?.startsWith('language-')) return <>{children}</>
      return <CodeBlock code={String(child.props.children ?? '').replace(/\n$/, '')} language="text" streaming={streaming} />
    },
    table: ({ children }) => (
      <div className="my-2 overflow-x-auto rounded-lg border border-border/70">
        <table className="w-full border-collapse text-xs">{children}</table>
      </div>
    ),
    th: ({ children }) => (
      <th className="border-b border-foreground/20 bg-muted/40 px-3 py-2 text-left font-semibold">
        {children}
      </th>
    ),
    td: ({ children }) => (
      <td className="border-b border-foreground/10 bg-transparent px-3 py-2 align-top">{highlight(children)}</td>
    ),
  }
}

const STATIC_COMPONENTS = createMarkdownComponents(false)
const STREAMING_COMPONENTS = createMarkdownComponents(true)

const MarkdownBlock = memo(function MarkdownBlock({
  content,
  streaming,
}: {
  content: string
  streaming: boolean
}) {
  const mentions = useContext(MessageMentions)
  const components = useMemo(() => mentions.length ? createMarkdownComponents(streaming, mentions)
    : streaming ? STREAMING_COMPONENTS : STATIC_COMPONENTS, [mentions, streaming])
  return (
    <ReactMarkdown
      remarkPlugins={REMARK_PLUGINS}
      components={components}
    >
      {content}
    </ReactMarkdown>
  )
})

/**
 * 受控的 Markdown 渲染器。fenced code block 交给 CodeBlock（shiki 双主题高亮），
 * 流式输出时按稳定块切分并 memo 冻结前置段落，避免每次 delta 全量重解析。
 */
function MarkdownImpl({ children, className, streaming = false }: MarkdownProps) {
  const blocks = useMemo(
    () => (streaming ? splitMarkdownForStreaming(children) : null),
    [children, streaming],
  )

  return (
    <div className={cn('min-w-0 text-[14.5px] leading-[1.7] [overflow-wrap:anywhere] [&>:first-child]:mt-0 [&>:last-child]:mb-0', className)}>
      {blocks && blocks.length > 1 ? (
        blocks.map((block, index) => (
          <MarkdownBlock
            key={index}
            content={block}
            streaming={index === blocks.length - 1}
          />
        ))
      ) : (
        <MarkdownBlock content={children} streaming={streaming} />
      )}
    </div>
  )
}

export const Markdown = memo(MarkdownImpl)
Markdown.displayName = 'Markdown'
