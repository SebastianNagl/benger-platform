'use client'

import {
  type AngabeValue,
  type Comment,
  type HighlightLabel,
} from '@/components/labeling/annotations/angabeHighlights'
import { Badge } from '@/components/shared/Badge'
import { Button } from '@/components/shared/Button'
import { Card } from '@/components/shared/Card'
import { ItemGroup } from '@/components/shared/ItemGroup'
import { Textarea } from '@/components/shared/Textarea'
import { intlTag } from '@/lib/i18n/locales'
import { getContrastColor } from '@/lib/utils/color'
import {
  ChatBubbleLeftIcon,
  PlusIcon,
  XMarkIcon,
} from '@heroicons/react/24/outline'

type CommentInputState = {
  type: 'anchored' | 'general'
  start?: number
  end?: number
  spanId?: string
}

/**
 * Right-hand comments column of the Angabe modal: the highlighted spans (with
 * inline comments + per-span add/remove controls), text-anchored comments,
 * general comments, and the comment input/add-general-comment affordances.
 *
 * Extracted verbatim from AngabeModal; render output is identical.
 */
export function AngabeCommentsSidebar({
  t,
  locale,
  readOnly,
  angabeValue,
  labels,
  spanComments,
  textComments,
  generalComments,
  selectedComment,
  showCommentInput,
  commentDraft,
  onSelectComment,
  onShowCommentInput,
  onCommentDraftChange,
  onSubmitComment,
  onRemoveSpan,
  onRemoveComment,
  className = 'w-80 shrink-0 overflow-y-auto border-l border-zinc-200 bg-zinc-50 p-4 dark:border-zinc-700 dark:bg-zinc-800/50',
}: {
  t: (key: string, opts?: any) => string
  locale: string
  readOnly?: boolean
  angabeValue: AngabeValue
  labels: HighlightLabel[]
  spanComments: Comment[]
  textComments: Comment[]
  generalComments: Comment[]
  selectedComment: string | null
  showCommentInput: CommentInputState | null
  commentDraft: string
  onSelectComment: (id: string) => void
  onShowCommentInput: (state: CommentInputState | null) => void
  onCommentDraftChange: (text: string) => void
  onSubmitComment: () => void
  onRemoveSpan: (spanId: string) => void
  onRemoveComment: (commentId: string) => void
  /** Root classes. Default = the modal's right rail; the modern exam layout's
   *  Angabe panel passes a full-width variant for its comments tab. */
  className?: string
}) {
  return (
    <div className={className}>
      {/* Highlights with inline comments */}
      {angabeValue.spans.length > 0 && (
        <div className="mb-4 space-y-1">
          <div className="text-xs font-medium text-zinc-500 dark:text-zinc-400">
            {t('annotation.angabe.highlightsCount', {
              count: angabeValue.spans.length,
            })}
          </div>
          <div className="space-y-1.5">
            {angabeValue.spans.map((span) => {
              const labelConfig = labels.find((l) =>
                span.labels.includes(l.value),
              )
              const linkedComments = spanComments.filter(
                (c) => c.spanId === span.id,
              )
              return (
                <Card key={span.id}>
                  <div className="flex items-center justify-between p-1.5 text-xs">
                    <div className="flex items-center gap-1.5 overflow-hidden">
                      <span
                        className="shrink-0 rounded-full px-2 py-0.5 text-[10px] font-medium"
                        style={{
                          backgroundColor: labelConfig?.background || '#e4e4e7',
                          color: getContrastColor(
                            labelConfig?.background || '#e4e4e7',
                          ),
                        }}
                      >
                        {span.labels.join(', ')}
                      </span>
                      <span className="truncate text-zinc-500 dark:text-zinc-400">
                        {span.text.length > 25
                          ? span.text.substring(0, 25) + '...'
                          : span.text}
                      </span>
                    </div>
                    <div
                      className={`flex items-center gap-0.5 ${readOnly ? 'hidden' : ''}`}
                    >
                      <button
                        type="button"
                        onClick={() =>
                          onShowCommentInput({
                            type: 'anchored',
                            start: span.start,
                            end: span.end,
                            spanId: span.id,
                          })
                        }
                        className="shrink-0 rounded p-0.5 text-zinc-400 hover:text-emerald-500 dark:text-zinc-500 dark:hover:text-emerald-400"
                        title={t('annotation.angabe.addComment')}
                      >
                        <ChatBubbleLeftIcon className="h-3 w-3" />
                      </button>
                      <button
                        type="button"
                        onClick={() => onRemoveSpan(span.id)}
                        className="shrink-0 rounded p-0.5 text-zinc-400 hover:text-red-500"
                        title={t('annotation.angabe.removeHighlight')}
                      >
                        <XMarkIcon className="h-3 w-3" />
                      </button>
                    </div>
                  </div>
                  {/* Inline comments for this span */}
                  {linkedComments.length > 0 && (
                    <div className="border-t border-zinc-100 px-2 py-1 dark:border-zinc-800">
                      {linkedComments.map((comment) => (
                        <div
                          key={comment.id}
                          className="flex items-start justify-between gap-1 py-1 text-xs"
                        >
                          <p className="text-zinc-600 dark:text-zinc-400">
                            {comment.text}
                          </p>
                          {!readOnly && (
                            <button
                              type="button"
                              onClick={() => onRemoveComment(comment.id)}
                              className="mt-0.5 shrink-0 rounded p-0.5 text-zinc-400 hover:text-red-500"
                            >
                              <XMarkIcon className="h-3 w-3" />
                            </button>
                          )}
                        </div>
                      ))}
                    </div>
                  )}
                </Card>
              )
            })}
          </div>
        </div>
      )}

      {/* Text-anchored comments (no span link) */}
      {textComments.length > 0 && (
        <div className="mb-4">
          <div className="mb-1 text-xs font-medium text-zinc-500 dark:text-zinc-400">
            {t('annotation.angabe.textCommentsCount', {
              count: textComments.length,
            })}
          </div>
          <div className="space-y-2">
            {textComments.map((comment) => (
              <Card
                key={comment.id}
                className="p-3 text-sm"
                aria-current={selectedComment === comment.id || undefined}
                onClick={() => onSelectComment(comment.id)}
              >
                <div className="mb-1 flex items-center justify-between">
                  {/* The selected comment shows by its emerald range pill. */}
                  <Badge
                    variant={
                      selectedComment === comment.id ? 'default' : 'secondary'
                    }
                  >
                    [{comment.start}-{comment.end}]
                  </Badge>
                  <button
                    type="button"
                    onClick={(e) => {
                      e.stopPropagation()
                      onRemoveComment(comment.id)
                    }}
                    className="rounded p-0.5 text-zinc-400 hover:text-red-500"
                  >
                    <XMarkIcon className="h-3 w-3" />
                  </button>
                </div>
                <p className="text-zinc-700 dark:text-zinc-300">
                  {comment.text}
                </p>
                <p className="mt-1 text-xs text-zinc-400">
                  {new Date(comment.created_at).toLocaleTimeString(
                    intlTag(locale),
                    {
                      hour: '2-digit',
                      minute: '2-digit',
                    },
                  )}
                </p>
              </Card>
            ))}
          </div>
        </div>
      )}

      {/* General comments */}
      <div className="mb-3 text-xs font-medium text-zinc-500 dark:text-zinc-400">
        {t('annotation.angabe.generalCommentsCount', {
          count: generalComments.length,
        })}
      </div>
      <div className="space-y-2">
        {generalComments.map((comment) => (
          <Card
            key={comment.id}
            className="p-3 text-sm"
            aria-current={selectedComment === comment.id || undefined}
            onClick={() => onSelectComment(comment.id)}
          >
            <div className="mb-1 flex items-center justify-between">
              <Badge
                variant={
                  selectedComment === comment.id ? 'default' : 'secondary'
                }
              >
                {t('annotation.angabe.general')}
              </Badge>
              <button
                type="button"
                onClick={(e) => {
                  e.stopPropagation()
                  onRemoveComment(comment.id)
                }}
                className="rounded p-0.5 text-zinc-400 hover:text-red-500"
              >
                <XMarkIcon className="h-3 w-3" />
              </button>
            </div>
            <p className="text-zinc-700 dark:text-zinc-300">{comment.text}</p>
            <p className="mt-1 text-xs text-zinc-400">
              {new Date(comment.created_at).toLocaleTimeString(
                intlTag(locale),
                {
                  hour: '2-digit',
                  minute: '2-digit',
                },
              )}
            </p>
          </Card>
        ))}
      </div>

      {/* Comment input */}
      {showCommentInput && !readOnly && (
        <ItemGroup className="mt-3 p-3">
          <div className="mb-2 text-xs font-medium text-zinc-900 dark:text-white">
            {showCommentInput.spanId
              ? t('annotation.angabe.commentOnHighlight')
              : showCommentInput.type === 'anchored'
                ? t('annotation.angabe.textComment', {
                    start: showCommentInput.start,
                    end: showCommentInput.end,
                  })
                : t('annotation.angabe.generalComment')}
          </div>
          <Textarea
            value={commentDraft}
            onChange={(e) => onCommentDraftChange(e.target.value)}
            placeholder={t('annotation.angabe.commentPlaceholder')}
            rows={3}
            autoFocus
            onKeyDown={(e) => {
              if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) {
                e.preventDefault()
                onSubmitComment()
              }
              if (e.key === 'Escape') {
                e.stopPropagation()
                onShowCommentInput(null)
                onCommentDraftChange('')
              }
            }}
          />
          <div className="mt-2 flex items-center justify-between">
            <span className="text-xs text-zinc-400">Ctrl+Enter</span>
            <div className="flex gap-2">
              <button
                type="button"
                onClick={() => {
                  onShowCommentInput(null)
                  onCommentDraftChange('')
                }}
                className="rounded px-2 py-1 text-xs text-zinc-600 hover:bg-zinc-200 dark:text-zinc-400 dark:hover:bg-zinc-700"
              >
                {t('annotation.modal.cancel')}
              </button>
              <button
                type="button"
                onClick={onSubmitComment}
                disabled={!commentDraft.trim()}
                className="rounded-full bg-zinc-900 px-2 py-1 text-xs text-white hover:bg-zinc-700 disabled:opacity-50 dark:bg-emerald-500 dark:hover:bg-emerald-400"
              >
                {t('annotation.angabe.submitComment')}
              </button>
            </div>
          </div>
        </ItemGroup>
      )}

      {/* Add general comment button */}
      {!showCommentInput && !readOnly && (
        <Button
          type="button"
          variant="outline"
          onClick={() => onShowCommentInput({ type: 'general' })}
          className="mt-3 w-full gap-1.5 text-xs"
        >
          <PlusIcon className="h-3.5 w-3.5" />
          {t('annotation.angabe.addGeneralComment')}
        </Button>
      )}
    </div>
  )
}
