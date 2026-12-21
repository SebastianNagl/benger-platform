/**
 * AngabePanel — the modern exam layout's docked surface for the Angabe (case
 * text) field: the same span-highlight + comment capabilities as AngabeModal,
 * compressed into a w-80/w-96 side panel with a [Text | Kommentare] tab
 * header.
 *
 * Shares the load-bearing pieces with the modal — applyAngabeHighlights
 * (DOM-walking highlight renderer), computeSelectionOffsets (span offset
 * math; offsets persist in annotations and must match across surfaces), and
 * AngabeCommentsSidebar (comments UI, full-width variant here). The glue
 * (compact toolbar, popover, key handling) is panel-specific: keys are
 * focus-scoped to the panel root, never window-global.
 */

'use client'

import { AngabeCommentsSidebar } from '@/components/labeling/annotations/AngabeCommentsSidebar'
import {
  AngabeExtraSections,
  type AngabeExtraSection,
} from '@/components/labeling/annotations/AngabeExtraSections'
import {
  applyAngabeHighlights,
  type AngabeValue,
  type HighlightLabel,
} from '@/components/labeling/annotations/angabeHighlights'
import { computeSelectionOffsets } from '@/components/labeling/annotations/angabeSelection'
import type { PanelSide } from '@/components/labeling/annotations/ExamLayoutContext'
import { useExamLayoutSafe } from '@/components/labeling/annotations/ExamLayoutContext'
import { ExamPanel } from '@/components/labeling/annotations/ExamPanel'
import { Alert } from '@/components/shared/Alert'
import { Card } from '@/components/shared/Card'
import { useToast } from '@/components/shared/Toast'
import { useI18n } from '@/contexts/I18nContext'
import {
  markdownRehypePlugins,
  markdownRemarkPlugins,
} from '@/lib/markdown/reactMarkdownPlugins'
import { getContrastColor } from '@/lib/utils/color'
import {
  ChatBubbleLeftIcon,
  EllipsisVerticalIcon,
} from '@heroicons/react/24/outline'
import React, {
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from 'react'
import ReactMarkdown from 'react-markdown'

interface AngabePanelProps {
  name: string
  side: PanelSide
  label: string
  sourceText: string
  labels: HighlightLabel[]
  angabeValue: AngabeValue
  onAddSpan: (
    start: number,
    end: number,
    text: string,
    labels: string[],
  ) => void
  onRemoveSpan: (spanId: string) => void
  onUpdateSpanLabels: (spanId: string, newLabels: string[]) => void
  onAddComment: (
    type: 'anchored' | 'general',
    text: string,
    start?: number,
    end?: number,
    spanId?: string,
  ) => void
  onRemoveComment: (commentId: string) => void
  onSaveToDb?: (fieldName: string, value: AngabeValue) => Promise<void>
  readOnly?: boolean
  hint?: string
  /** Read-only case-side sections (Bearbeitervermerk / Zusatzmaterial),
   *  rendered below the highlightable text — never inside it (span offsets
   *  anchor to the pure Sachverhalt). */
  extraSections?: AngabeExtraSection[]
}

export function AngabePanel({
  name,
  side,
  label,
  sourceText,
  labels,
  angabeValue,
  onAddSpan,
  onRemoveSpan,
  onUpdateSpanLabels,
  onAddComment,
  onRemoveComment,
  onSaveToDb,
  readOnly,
  hint,
  extraSections,
}: AngabePanelProps) {
  const { t, locale } = useI18n()
  const { showToast } = useToast()
  const layout = useExamLayoutSafe()
  const open = layout?.isOpen(name) ?? false

  const [activeTab, setActiveTab] = useState<'text' | 'comments'>('text')
  const [textContainer, setTextContainer] = useState<HTMLDivElement | null>(
    null,
  )
  const textContainerRef = useCallback((node: HTMLDivElement | null) => {
    setTextContainer(node)
  }, [])

  const [selectedLabel, setSelectedLabel] = useState<string | null>(
    labels.length > 0 ? labels[0].value : null,
  )
  const [pendingSelection, setPendingSelection] = useState<{
    start: number
    end: number
    text: string
  } | null>(null)
  const [showCommentInput, setShowCommentInput] = useState<{
    type: 'anchored' | 'general'
    start?: number
    end?: number
    spanId?: string
  } | null>(null)
  const [commentDraft, setCommentDraft] = useState('')
  const [selectedComment, setSelectedComment] = useState<string | null>(null)
  const [selectedHighlight, setSelectedHighlight] = useState<{
    spanId: string
    rect: { top: number; left: number; bottom: number; right: number }
  } | null>(null)
  const [showLabelPicker, setShowLabelPicker] = useState(false)
  const popoverRef = useRef<HTMLDivElement>(null)

  const selectedSpan = selectedHighlight
    ? angabeValue.spans.find((s) => s.id === selectedHighlight.spanId) || null
    : null
  const selectedSpanLabelConfig = selectedSpan
    ? labels.find((l) => selectedSpan.labels.includes(l.value)) || null
    : null

  // Text selection -> pending span (same offset math as the modal).
  const handleTextSelection = useCallback(() => {
    if (readOnly || !textContainer) return
    const selection = window.getSelection()
    const offsets = computeSelectionOffsets(textContainer, selection)
    if (!offsets) return

    setPendingSelection(offsets)
    if (selectedLabel) {
      onAddSpan(offsets.start, offsets.end, offsets.text, [selectedLabel])
      selection?.removeAllRanges()
      setPendingSelection(null)
    }
  }, [readOnly, textContainer, selectedLabel, onAddSpan])

  const applyLabelToSelection = useCallback(
    (labelValue: string) => {
      if (!pendingSelection) return
      onAddSpan(
        pendingSelection.start,
        pendingSelection.end,
        pendingSelection.text,
        [labelValue],
      )
      setPendingSelection(null)
      window.getSelection()?.removeAllRanges()
    },
    [pendingSelection, onAddSpan],
  )

  const handleSubmitComment = useCallback(() => {
    if (!commentDraft.trim() || !showCommentInput) return
    onAddComment(
      showCommentInput.type,
      commentDraft.trim(),
      showCommentInput.start,
      showCommentInput.end,
      showCommentInput.spanId,
    )
    setCommentDraft('')
    setShowCommentInput(null)
  }, [commentDraft, showCommentInput, onAddComment])

  const handleSaveToDb = useCallback(async () => {
    if (!onSaveToDb || readOnly) return
    try {
      await onSaveToDb(name, angabeValue)
      showToast(t('labeling.legalMarkdown.savedToDb'), 'success')
    } catch (error) {
      console.error('Failed to save to DB:', error)
      showToast(t('labeling.legalMarkdown.saveFailed'), 'error')
    }
  }, [onSaveToDb, readOnly, name, angabeValue, showToast, t])

  // Highlights: re-applied whenever the text pane's container (re)mounts —
  // panel reopen and tab switches both go through the callback ref, exactly
  // like the modal's open cycle.
  useLayoutEffect(() => {
    if (!textContainer || activeTab !== 'text') return
    applyAngabeHighlights(
      textContainer,
      angabeValue.spans,
      labels,
      (spanId, rect) => {
        setSelectedHighlight({ spanId, rect })
        setShowLabelPicker(false)
      },
    )
  }, [angabeValue.spans, labels, sourceText, textContainer, activeTab])

  // Selected-highlight outline (same visual feedback as the modal).
  useEffect(() => {
    if (!textContainer) return
    textContainer.querySelectorAll('[data-angabe-highlight]').forEach((el) => {
      ;(el as HTMLElement).style.outline = ''
      ;(el as HTMLElement).style.outlineOffset = ''
    })
    if (selectedHighlight) {
      textContainer
        .querySelectorAll(
          `[data-angabe-highlight="${selectedHighlight.spanId}"]`,
        )
        .forEach((el) => {
          ;(el as HTMLElement).style.outline = '2px solid #10b981'
          ;(el as HTMLElement).style.outlineOffset = '1px'
        })
    }
  }, [selectedHighlight, textContainer, angabeValue.spans])

  // Popover positioning (viewport-clamped; fixed works from a docked panel).
  useLayoutEffect(() => {
    if (!selectedHighlight || !popoverRef.current) return
    const popover = popoverRef.current
    const { bottom, top, left } = selectedHighlight.rect
    popover.style.top = `${bottom + 6}px`
    popover.style.left = `${left}px`
    if (bottom + 6 + popover.offsetHeight > window.innerHeight - 20) {
      popover.style.top = `${top - popover.offsetHeight - 6}px`
    }
    if (left + popover.offsetWidth > window.innerWidth - 20) {
      popover.style.left = `${window.innerWidth - popover.offsetWidth - 20}px`
    }
  }, [selectedHighlight, showLabelPicker])

  // Click-outside dismiss.
  useEffect(() => {
    if (!selectedHighlight) return
    const handleClickOutside = (e: MouseEvent) => {
      const target = e.target as HTMLElement
      if (popoverRef.current?.contains(target)) return
      if (target.closest('[data-angabe-highlight]')) return
      setSelectedHighlight(null)
      setShowLabelPicker(false)
    }
    document.addEventListener('mousedown', handleClickOutside)
    return () => document.removeEventListener('mousedown', handleClickOutside)
  }, [selectedHighlight])

  // Auto-clear when the span was removed elsewhere.
  useEffect(() => {
    if (selectedHighlight && !selectedSpan) {
      // eslint-disable-next-line react-hooks/set-state-in-effect -- Intentional: state reset keyed on the effect inputs
      setSelectedHighlight(null)
      setShowLabelPicker(false)
    }
  }, [selectedHighlight, selectedSpan])

  // Minimizing the panel dismisses transient UI (popover, pending selection,
  // comment input) — Esc minimizes via the provider, so this doubles as the
  // Esc cleanup path.
  useEffect(() => {
    if (!open) {
      // eslint-disable-next-line react-hooks/set-state-in-effect -- Intentional: state reset keyed on the effect inputs
      setSelectedHighlight(null)
      setShowLabelPicker(false)
      setPendingSelection(null)
      setShowCommentInput(null)
    }
  }, [open])

  // Comment groupings for the sidebar.
  const spanComments = useMemo(
    () => angabeValue.comments.filter((c) => c.spanId),
    [angabeValue.comments],
  )
  const textComments = useMemo(
    () =>
      angabeValue.comments.filter((c) => c.type === 'anchored' && !c.spanId),
    [angabeValue.comments],
  )
  const generalComments = useMemo(
    () => angabeValue.comments.filter((c) => c.type === 'general'),
    [angabeValue.comments],
  )

  // Panel-scoped keys: label digits + Delete for the selected highlight.
  const handlePanelKeys = (e: React.KeyboardEvent) => {
    const target = e.target as HTMLElement
    if (target.tagName === 'TEXTAREA' || target.tagName === 'INPUT') return
    if (
      (e.key === 'Backspace' || e.key === 'Delete') &&
      selectedHighlight &&
      !readOnly
    ) {
      e.preventDefault()
      onRemoveSpan(selectedHighlight.spanId)
      setSelectedHighlight(null)
      setShowLabelPicker(false)
    } else if (
      e.key >= '1' &&
      e.key <= '9' &&
      !e.ctrlKey &&
      !e.metaKey &&
      !e.altKey &&
      !readOnly
    ) {
      const index = parseInt(e.key) - 1
      if (index < labels.length) {
        const labelConfig = labels[index]
        if (selectedLabel === labelConfig.value) {
          setSelectedLabel(null)
        } else {
          setSelectedLabel(labelConfig.value)
          if (pendingSelection) {
            applyLabelToSelection(labelConfig.value)
          }
        }
      }
    }
  }

  const tabBar = (
    <div
      className="inline-flex items-center gap-0.5 rounded-full bg-zinc-100 p-0.5 dark:bg-zinc-800"
      role="tablist"
    >
      <button
        type="button"
        role="tab"
        aria-selected={activeTab === 'text'}
        data-testid={`angabe-panel-tab-text-${name}`}
        onClick={() => setActiveTab('text')}
        className={`rounded-full px-3 py-1 text-xs font-medium transition-colors ${
          activeTab === 'text'
            ? 'bg-white text-zinc-900 shadow-sm dark:bg-zinc-700 dark:text-white'
            : 'text-zinc-600 hover:text-zinc-900 dark:text-zinc-400 dark:hover:text-white'
        } focus:outline-none focus-visible:ring-2 focus-visible:ring-emerald-500 focus-visible:ring-offset-2 dark:focus-visible:ring-offset-zinc-900`}
      >
        {t('annotation.examLayout.textTab')}
      </button>
      <button
        type="button"
        role="tab"
        aria-selected={activeTab === 'comments'}
        data-testid={`angabe-panel-tab-comments-${name}`}
        onClick={() => setActiveTab('comments')}
        className={`rounded-full px-3 py-1 text-xs font-medium transition-colors ${
          activeTab === 'comments'
            ? 'bg-white text-zinc-900 shadow-sm dark:bg-zinc-700 dark:text-white'
            : 'text-zinc-600 hover:text-zinc-900 dark:text-zinc-400 dark:hover:text-white'
        } focus:outline-none focus-visible:ring-2 focus-visible:ring-emerald-500 focus-visible:ring-offset-2 dark:focus-visible:ring-offset-zinc-900`}
      >
        {t('annotation.examLayout.commentsTab')} ({angabeValue.comments.length})
      </button>
    </div>
  )

  return (
    <ExamPanel
      name={name}
      role="angabe"
      label={label}
      side={side}
      onSave={onSaveToDb && !readOnly ? () => void handleSaveToDb() : undefined}
      headerExtra={tabBar}
    >
      <div onKeyDown={handlePanelKeys} className="flex h-full flex-col">
        {activeTab === 'text' ? (
          <>
            {!readOnly && (
              <div className="mb-2 flex flex-wrap items-center gap-1.5">
                {labels.map((labelConfig, index) => (
                  <button
                    key={labelConfig.value}
                    type="button"
                    onClick={() => {
                      if (selectedLabel === labelConfig.value) {
                        setSelectedLabel(null)
                      } else {
                        setSelectedLabel(labelConfig.value)
                        if (pendingSelection) {
                          applyLabelToSelection(labelConfig.value)
                        }
                      }
                    }}
                    className={`rounded-full px-2 py-0.5 text-xs font-medium transition-all ${
                      selectedLabel === labelConfig.value
                        ? 'ring-2 ring-emerald-500 ring-offset-1 dark:ring-emerald-400'
                        : 'opacity-70 hover:opacity-100'
                    }`}
                    style={{
                      backgroundColor: labelConfig.background,
                      color: getContrastColor(labelConfig.background),
                    }}
                  >
                    {index < 9 && (
                      <span className="mr-0.5 rounded bg-white/20 px-0.5 text-[10px]">
                        {index + 1}
                      </span>
                    )}
                    {labelConfig.value}
                  </button>
                ))}
                <button
                  type="button"
                  onClick={() => setShowCommentInput({ type: 'general' })}
                  className="flex items-center gap-1 rounded-full bg-zinc-100 px-2 py-0.5 text-xs font-medium text-zinc-700 hover:bg-zinc-200 dark:bg-zinc-800 dark:text-zinc-300 dark:hover:bg-zinc-700"
                >
                  <ChatBubbleLeftIcon className="h-3 w-3" />
                  {t('annotation.angabe.comment')}
                </button>
              </div>
            )}

            {pendingSelection && (
              <Alert variant="success" className="mb-2">
                <div className="text-xs text-emerald-800 dark:text-emerald-200">
                  {t('annotation.angabe.selected')} &quot;
                  {pendingSelection.text.length > 60
                    ? pendingSelection.text.substring(0, 60) + '...'
                    : pendingSelection.text}
                  &quot;
                </div>
                <div className="mt-1.5 flex flex-wrap gap-1.5">
                  {labels.map((labelConfig, index) => (
                    <button
                      key={labelConfig.value}
                      type="button"
                      onClick={() => applyLabelToSelection(labelConfig.value)}
                      className="rounded-full px-2 py-0.5 text-xs font-medium transition-opacity hover:opacity-90"
                      style={{
                        backgroundColor: labelConfig.background,
                        color: getContrastColor(labelConfig.background),
                      }}
                    >
                      {index + 1}. {labelConfig.value}
                    </button>
                  ))}
                  <button
                    type="button"
                    onClick={() => {
                      setShowCommentInput({
                        type: 'anchored',
                        start: pendingSelection.start,
                        end: pendingSelection.end,
                      })
                      window.getSelection()?.removeAllRanges()
                      setPendingSelection(null)
                    }}
                    className="rounded-full bg-zinc-100 px-2 py-0.5 text-xs font-medium text-zinc-700 hover:bg-zinc-200 dark:bg-zinc-800 dark:text-zinc-300 dark:hover:bg-zinc-700"
                  >
                    <ChatBubbleLeftIcon className="mr-0.5 inline h-3 w-3" />
                    {t('annotation.angabe.comment')}
                  </button>
                  <button
                    type="button"
                    onClick={() => {
                      setPendingSelection(null)
                      window.getSelection()?.removeAllRanges()
                    }}
                    className="rounded-full bg-zinc-200 px-2 py-0.5 text-xs font-medium text-zinc-700 hover:bg-zinc-300 dark:bg-zinc-700 dark:text-zinc-300"
                  >
                    {t('annotation.modal.cancel')}
                  </button>
                </div>
              </Alert>
            )}

            <div
              ref={textContainerRef}
              data-testid={`angabe-panel-text-${name}`}
              onMouseUp={handleTextSelection}
              onTouchEnd={handleTextSelection}
              className="prose prose-sm max-w-none leading-relaxed dark:prose-invert"
              style={{ userSelect: 'text' }}
            >
              {sourceText ? (
                <ReactMarkdown
                  remarkPlugins={markdownRemarkPlugins}
                  rehypePlugins={markdownRehypePlugins}
                >
                  {sourceText}
                </ReactMarkdown>
              ) : (
                <span className="text-zinc-400 italic">
                  {t('annotation.modal.noText')}
                </span>
              )}
            </div>
            <AngabeExtraSections sections={extraSections ?? []} />
            {hint && (
              <p className="mt-2 text-sm text-zinc-500 dark:text-zinc-400">
                {hint}
              </p>
            )}
          </>
        ) : (
          <AngabeCommentsSidebar
            t={t}
            locale={locale}
            readOnly={readOnly}
            angabeValue={angabeValue}
            labels={labels}
            spanComments={spanComments}
            textComments={textComments}
            generalComments={generalComments}
            selectedComment={selectedComment}
            showCommentInput={showCommentInput}
            commentDraft={commentDraft}
            onSelectComment={setSelectedComment}
            onShowCommentInput={setShowCommentInput}
            onCommentDraftChange={setCommentDraft}
            onSubmitComment={handleSubmitComment}
            onRemoveSpan={onRemoveSpan}
            onRemoveComment={onRemoveComment}
            className="w-full overflow-y-auto bg-zinc-50 p-2 dark:bg-zinc-800/50"
          />
        )}

        {/* Highlight popover (fixed, viewport-clamped) */}
        {selectedSpan && selectedHighlight && (
          <div
            ref={popoverRef}
            className="fixed z-100 w-56"
            style={{
              top: selectedHighlight.rect.bottom + 6,
              left: selectedHighlight.rect.left,
            }}
            onClick={(e) => e.stopPropagation()}
            onMouseDown={(e) => e.stopPropagation()}
          >
            <Card className="shadow-lg">
              <div className="flex items-center justify-between p-2">
                <span
                  className="rounded-full px-2.5 py-1 text-xs font-medium"
                  style={{
                    backgroundColor:
                      selectedSpanLabelConfig?.background || '#e4e4e7',
                    color: getContrastColor(
                      selectedSpanLabelConfig?.background || '#e4e4e7',
                    ),
                  }}
                >
                  {selectedSpan.labels.join(', ')}
                </span>
                {!readOnly && (
                  <button
                    type="button"
                    onClick={() => setShowLabelPicker(!showLabelPicker)}
                    className="rounded p-1 text-zinc-400 hover:bg-zinc-100 hover:text-zinc-600 dark:hover:bg-zinc-800 dark:hover:text-zinc-300"
                    title={t('annotation.angabe.changeLabel')}
                  >
                    <EllipsisVerticalIcon className="h-4 w-4" />
                  </button>
                )}
              </div>

              {showLabelPicker && !readOnly && (
                <div className="border-t border-zinc-200 py-1 dark:border-zinc-700">
                  {labels.map((labelConfig) => {
                    const isActive = selectedSpan.labels.includes(
                      labelConfig.value,
                    )
                    return (
                      <button
                        key={labelConfig.value}
                        type="button"
                        onClick={() => {
                          onUpdateSpanLabels(selectedSpan.id, [
                            labelConfig.value,
                          ])
                          setShowLabelPicker(false)
                        }}
                        className="flex w-full items-center gap-2 px-3 py-1.5 text-sm hover:bg-zinc-100 dark:hover:bg-zinc-800"
                      >
                        <span className="w-4 text-center text-emerald-500">
                          {isActive ? '✓' : ''}
                        </span>
                        <span
                          className="h-3 w-3 shrink-0 rounded-full"
                          style={{ backgroundColor: labelConfig.background }}
                        />
                        <span className="text-zinc-700 dark:text-zinc-300">
                          {labelConfig.value}
                        </span>
                      </button>
                    )
                  })}
                </div>
              )}

              {!readOnly && (
                <div className="border-t border-zinc-200 px-3 py-2 dark:border-zinc-700">
                  <button
                    type="button"
                    onClick={() => {
                      setShowCommentInput({
                        type: 'anchored',
                        start: selectedSpan.start,
                        end: selectedSpan.end,
                        spanId: selectedSpan.id,
                      })
                      setActiveTab('comments')
                      setSelectedHighlight(null)
                      setShowLabelPicker(false)
                    }}
                    className="text-sm text-emerald-600 hover:text-emerald-700 dark:text-emerald-400 dark:hover:text-emerald-300"
                  >
                    {t('annotation.angabe.addCommentToHighlight')}
                  </button>
                </div>
              )}
            </Card>
          </div>
        )}
      </div>
    </ExamPanel>
  )
}
