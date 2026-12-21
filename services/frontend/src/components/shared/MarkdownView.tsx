'use client'

import ReactMarkdown from 'react-markdown'

import {
  markdownRehypePlugins,
  markdownRemarkPlugins,
} from '@/lib/markdown/reactMarkdownPlugins'

/**
 * Markdown as prose: GFM tables, sanitized inline HTML (underline and the
 * highlight marks of the rich-text editors, see
 * `@/lib/markdown/reactMarkdownPlugins`). For text a model or a person wrote
 * in Markdown: judge feedback, a task's reference solution or case text.
 */
export function MarkdownView({
  markdown,
  className = 'max-w-none',
  'data-testid': testId = 'markdown-view',
}: {
  markdown: string
  /** Width and extra classes of the prose block (default: full width). */
  className?: string
  'data-testid'?: string
}) {
  return (
    <div
      className={`prose prose-sm ${className} leading-relaxed break-words dark:prose-invert prose-table:text-xs prose-th:border prose-th:border-zinc-300 prose-th:px-2 prose-th:py-1 dark:prose-th:border-zinc-600 prose-td:border prose-td:border-zinc-200 prose-td:px-2 prose-td:py-1 dark:prose-td:border-zinc-700`}
      data-testid={testId}
    >
      <ReactMarkdown
        remarkPlugins={markdownRemarkPlugins}
        rehypePlugins={markdownRehypePlugins}
      >
        {markdown}
      </ReactMarkdown>
    </div>
  )
}
