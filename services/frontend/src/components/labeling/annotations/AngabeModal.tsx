/**
 * Angabe Modal
 *
 * Full-screen modal for the Angabe annotation field.
 * Displays read-only markdown text with highlight labels and comments.
 * Integrates with LegalMarkdownContext for Alt+Left/Right navigation
 * between Angabe, Gliederung, and Loesung fields.
 *
 * Highlights use a segment-based algorithm that correctly layers overlapping
 * spans with nested semi-transparent wrappers.
 */

'use client'

import { AngabeCommentsSidebar } from '@/components/labeling/annotations/AngabeCommentsSidebar'
import {
  AngabeExtraSections,
  type AngabeExtraSection,
} from '@/components/labeling/annotations/AngabeExtraSections'
import { useLegalMarkdownSafe } from '@/components/labeling/annotations/LegalMarkdownContext'
import {
  applyAngabeHighlights,
  type AngabeValue,
  type HighlightLabel,
} from '@/components/labeling/annotations/angabeHighlights'
import { computeSelectionOffsets } from '@/components/labeling/annotations/angabeSelection'
import { Alert } from '@/components/shared/Alert'
import { Button } from '@/components/shared/Button'
import { Card } from '@/components/shared/Card'
import { useI18n } from '@/contexts/I18nContext'
import {
  markdownRehypePlugins,
  markdownRemarkPlugins,
} from '@/lib/markdown/reactMarkdownPlugins'
import { getContrastColor } from '@/lib/utils/color'
import { Dialog, DialogBackdrop, DialogPanel } from '@headlessui/react'
import {
  ArrowLeftIcon,
  ArrowRightIcon,
  ChatBubbleLeftIcon,
  EllipsisVerticalIcon,
  XMarkIcon,
} from '@heroicons/react/24/outline'
import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from 'react'
import ReactMarkdown from 'react-markdown'

interface AngabeModalProps {
  isOpen: boolean
  onClose: () => void
  onCancel: () => void
  onSaveToDb?: (fieldName: string, value: AngabeValue) => Promise<void>
  title: string
  fieldName: string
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
  onAddComment: (
    type: 'anchored' | 'general',
    text: string,
    start?: number,
    end?: number,
    spanId?: string,
  ) => void
  onUpdateSpanLabels: (spanId: string, newLabels: string[]) => void
  onRemoveComment: (commentId: string) => void
  readOnly?: boolean
  /** Read-only case-side sections (Bearbeitervermerk / Zusatzmaterial),
   *  rendered below the highlightable text — never inside it (span offsets
   *  anchor to the pure Sachverhalt). */
  extraSections?: AngabeExtraSection[]
}

export function AngabeModal({
  isOpen,
  onClose,
  onCancel,
  onSaveToDb,
  title,
  fieldName,
  sourceText,
  labels,
  angabeValue,
  onAddSpan,
  onRemoveSpan,
  onAddComment,
  onUpdateSpanLabels,
  onRemoveComment,
  readOnly,
  extraSections,
}: AngabeModalProps) {
  const context = useLegalMarkdownSafe()
  const { t, locale } = useI18n()

  // Use callback ref so we get a re-render when the Dialog mounts the container.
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
  const [saveToast, setSaveToast] = useState<string | null>(null)

  // Selected highlight popover state
  const [selectedHighlight, setSelectedHighlight] = useState<{
    spanId: string
    rect: { top: number; left: number; bottom: number; right: number }
  } | null>(null)
  const [showLabelPicker, setShowLabelPicker] = useState(false)
  const popoverRef = useRef<HTMLDivElement>(null)

  // Derive actual span data from current angabeValue
  const selectedSpan = selectedHighlight
    ? angabeValue.spans.find((s) => s.id === selectedHighlight.spanId) || null
    : null
  const selectedSpanLabelConfig = selectedSpan
    ? labels.find((l) => selectedSpan.labels.includes(l.value)) || null
    : null

  // Navigation
  const navigableFields = useMemo(
    () => context?.getNavigableFields() || [],
    [context],
  )
  const currentIndex = navigableFields.indexOf(fieldName)
  const hasPrevious = currentIndex > 0
  const hasNext = currentIndex < navigableFields.length - 1
  const showNavigation = navigableFields.length > 1

  const navigatePrevious = useCallback(() => {
    if (hasPrevious && context) {
      const prevField = navigableFields[currentIndex - 1]
      context.navigateToField(prevField)
    }
  }, [hasPrevious, context, navigableFields, currentIndex])

  const navigateNext = useCallback(() => {
    if (hasNext && context) {
      const nextField = navigableFields[currentIndex + 1]
      context.navigateToField(nextField)
    }
  }, [hasNext, context, navigableFields, currentIndex])

  // Text selection handler. Offset math lives in computeSelectionOffsets so
  // the modal and the modern layout's Angabe panel produce identical span
  // offsets (they persist in annotations and must match across surfaces).
  const handleTextSelection = useCallback(() => {
    if (readOnly) return
    if (!textContainer) return
    const selection = window.getSelection()
    const offsets = computeSelectionOffsets(textContainer, selection)
    if (!offsets) return

    setPendingSelection(offsets)

    if (selectedLabel) {
      onAddSpan(offsets.start, offsets.end, offsets.text, [selectedLabel])
      selection?.removeAllRanges()
      setPendingSelection(null)
    }
  }, [selectedLabel, onAddSpan, textContainer, readOnly])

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

  const handleAddAnchoredComment = useCallback(() => {
    if (!pendingSelection) return
    setShowCommentInput({
      type: 'anchored',
      start: pendingSelection.start,
      end: pendingSelection.end,
    })
    window.getSelection()?.removeAllRanges()
    setPendingSelection(null)
  }, [pendingSelection])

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

  // Save to DB (Ctrl+S)
  const handleSaveToDb = useCallback(async () => {
    if (!onSaveToDb) return
    try {
      await onSaveToDb(fieldName, angabeValue)
      setSaveToast(t('annotation.modal.saved'))
      setTimeout(() => setSaveToast(null), 2000)
    } catch {
      setSaveToast(t('annotation.modal.saveFailed'))
      setTimeout(() => setSaveToast(null), 3000)
    }
  }, [onSaveToDb, fieldName, angabeValue, t])

  // Apply highlights to rendered markdown via DOM walking.
  // Uses a segment-based algorithm with nested wrappers for overlapping spans.
  useLayoutEffect(() => {
    const container = textContainer
    if (!container || !isOpen) return

    applyAngabeHighlights(
      container,
      angabeValue.spans,
      labels,
      (spanId, rect) => {
        setSelectedHighlight({ spanId, rect })
        setShowLabelPicker(false)
      },
    )
  }, [angabeValue.spans, labels, sourceText, isOpen, textContainer])

  // Keyboard shortcuts
  useEffect(() => {
    if (!isOpen) return

    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.altKey && e.key === 'ArrowLeft' && hasPrevious) {
        e.preventDefault()
        navigatePrevious()
      } else if (e.altKey && e.key === 'ArrowRight' && hasNext) {
        e.preventDefault()
        navigateNext()
      } else if (e.key === 'Escape') {
        if (selectedHighlight) {
          e.preventDefault()
          setSelectedHighlight(null)
          setShowLabelPicker(false)
        } else if (showCommentInput) {
          e.preventDefault()
          setShowCommentInput(null)
          setCommentDraft('')
        } else if (pendingSelection) {
          e.preventDefault()
          setPendingSelection(null)
          window.getSelection()?.removeAllRanges()
        } else {
          e.preventDefault()
          onCancel()
        }
      } else if (
        (e.key === 'Backspace' || e.key === 'Delete') &&
        selectedHighlight
      ) {
        const target = e.target as HTMLElement
        if (target.tagName === 'TEXTAREA' || target.tagName === 'INPUT') return
        e.preventDefault()
        onRemoveSpan(selectedHighlight.spanId)
        setSelectedHighlight(null)
        setShowLabelPicker(false)
      } else if ((e.ctrlKey || e.metaKey) && e.key === 's') {
        e.preventDefault()
        handleSaveToDb()
      } else if (
        e.key >= '1' &&
        e.key <= '9' &&
        !e.ctrlKey &&
        !e.metaKey &&
        !e.altKey
      ) {
        const target = e.target as HTMLElement
        if (target.tagName === 'TEXTAREA' || target.tagName === 'INPUT') return

        const index = parseInt(e.key) - 1
        if (index < labels.length) {
          const label = labels[index]
          if (selectedLabel === label.value) {
            setSelectedLabel(null)
          } else {
            setSelectedLabel(label.value)
            if (pendingSelection) {
              applyLabelToSelection(label.value)
            }
          }
        }
      }
    }

    window.addEventListener('keydown', handleKeyDown)
    return () => window.removeEventListener('keydown', handleKeyDown)
  }, [
    isOpen,
    hasPrevious,
    hasNext,
    navigatePrevious,
    navigateNext,
    onCancel,
    handleSaveToDb,
    labels,
    pendingSelection,
    applyLabelToSelection,
    selectedLabel,
    selectedHighlight,
    onRemoveSpan,
    showCommentInput,
  ])

  // Clear popover when modal closes
  useEffect(() => {
    if (!isOpen) {
      // eslint-disable-next-line react-hooks/set-state-in-effect -- Intentional: state reset keyed on the effect inputs
      setSelectedHighlight(null)
      setShowLabelPicker(false)
    }
  }, [isOpen])

  // Auto-clear selected highlight if the span was removed
  useEffect(() => {
    if (selectedHighlight && !selectedSpan) {
      // eslint-disable-next-line react-hooks/set-state-in-effect -- Intentional: state reset keyed on the effect inputs
      setSelectedHighlight(null)
      setShowLabelPicker(false)
    }
  }, [selectedHighlight, selectedSpan])

  // Visual feedback for selected highlight
  useEffect(() => {
    const container = textContainer
    if (!container) return
    container.querySelectorAll('[data-angabe-highlight]').forEach((el) => {
      ;(el as HTMLElement).style.outline = ''
      ;(el as HTMLElement).style.outlineOffset = ''
    })
    if (selectedHighlight) {
      container
        .querySelectorAll(
          `[data-angabe-highlight="${selectedHighlight.spanId}"]`,
        )
        .forEach((el) => {
          ;(el as HTMLElement).style.outline = '2px solid #10b981'
          ;(el as HTMLElement).style.outlineOffset = '1px'
        })
    }
  }, [selectedHighlight, textContainer, angabeValue.spans])

  // Popover positioning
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

  // Click-outside handler to dismiss popover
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

  // Group comments for sidebar display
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

  return (
    <Dialog
      open={isOpen}
      onClose={
        selectedHighlight || pendingSelection || showCommentInput
          ? () => {}
          : onCancel
      }
      className="relative z-50"
    >
      <DialogBackdrop className="fixed inset-0 bg-black/30 dark:bg-black/50" />

      {/* Full-screen feel — matches the Korrektur modal's `h-screen w-full`
          so the two surfaces visually align. The prior `h-[96vh] w-[96vw]`
          left a ~4vh/vw frame of dimmed backdrop that made this modal feel
          smaller than the korrektur one. */}
      <div className="fixed inset-0 flex items-stretch">
        <DialogPanel className="flex h-screen w-full flex-col bg-white shadow-xl dark:bg-zinc-800">
          {/* Header */}
          <div className="flex items-center justify-between border-b border-zinc-200 px-6 py-4 dark:border-zinc-700">
            <div className="flex items-center gap-4">
              {showNavigation && (
                <div className="flex items-center gap-2">
                  <button
                    type="button"
                    onClick={navigatePrevious}
                    disabled={!hasPrevious}
                    className="rounded-lg p-2 text-zinc-500 hover:bg-zinc-100 hover:text-zinc-700 disabled:cursor-not-allowed disabled:opacity-30 dark:text-zinc-400 dark:hover:bg-zinc-800 dark:hover:text-zinc-200"
                    title={t('annotation.modal.prevField')}
                  >
                    <ArrowLeftIcon className="h-5 w-5" />
                  </button>
                  <button
                    type="button"
                    onClick={navigateNext}
                    disabled={!hasNext}
                    className="rounded-lg p-2 text-zinc-500 hover:bg-zinc-100 hover:text-zinc-700 disabled:cursor-not-allowed disabled:opacity-30 dark:text-zinc-400 dark:hover:bg-zinc-800 dark:hover:text-zinc-200"
                    title={t('annotation.modal.nextField')}
                  >
                    <ArrowRightIcon className="h-5 w-5" />
                  </button>
                </div>
              )}

              <h2 className="text-xl font-semibold text-zinc-900 dark:text-zinc-100">
                {title}
              </h2>

              {showNavigation && (
                <span className="text-sm text-zinc-500 dark:text-zinc-400">
                  ({currentIndex + 1} / {navigableFields.length})
                </span>
              )}
            </div>

            <button
              type="button"
              onClick={onCancel}
              className="rounded-lg p-2 text-zinc-500 hover:bg-zinc-100 hover:text-zinc-700 dark:text-zinc-400 dark:hover:bg-zinc-800 dark:hover:text-zinc-200"
              title={t('annotation.modal.close')}
            >
              <XMarkIcon className="h-6 w-6" />
            </button>
          </div>

          {/* Toolbar: Label picker + Comment button (hidden in readOnly mode) */}
          <div
            className={`border-b border-zinc-200 px-6 py-3 dark:border-zinc-700 ${readOnly ? 'hidden' : ''}`}
          >
            <div className="flex items-center gap-3">
              <span className="text-xs font-medium text-zinc-500 dark:text-zinc-400">
                {t('annotation.angabe.labelPrefix')}
              </span>
              <div className="flex flex-wrap gap-2">
                {labels.map((label, index) => (
                  <button
                    key={label.value}
                    type="button"
                    onClick={() => {
                      if (selectedLabel === label.value) {
                        setSelectedLabel(null)
                      } else {
                        setSelectedLabel(label.value)
                        if (pendingSelection) {
                          applyLabelToSelection(label.value)
                        }
                      }
                    }}
                    className={`h-8 max-w-full truncate rounded-full px-3 text-sm font-medium whitespace-nowrap transition-all ${
                      selectedLabel === label.value
                        ? 'ring-2 ring-emerald-500 ring-offset-2 dark:ring-emerald-400'
                        : 'opacity-70 hover:opacity-100'
                    }`}
                    style={{
                      backgroundColor: label.background,
                      color: getContrastColor(label.background),
                    }}
                  >
                    {index < 9 && (
                      <span className="mr-1 rounded bg-white/20 px-1 text-xs">
                        {index + 1}
                      </span>
                    )}
                    {label.value}
                  </button>
                ))}
              </div>

              <div className="mx-2 h-6 w-px bg-zinc-300 dark:bg-zinc-600" />

              <button
                type="button"
                onClick={() => setShowCommentInput({ type: 'general' })}
                className="flex h-8 items-center gap-1.5 rounded-full bg-zinc-100 px-3 text-sm font-medium text-zinc-700 transition-colors hover:bg-zinc-200 dark:bg-zinc-800 dark:text-zinc-300 dark:hover:bg-zinc-700"
              >
                <ChatBubbleLeftIcon className="h-4 w-4" />
                {t('annotation.angabe.comment')}
              </button>
            </div>

            {/* Pending selection indicator */}
            {pendingSelection && (
              <Alert variant="success" className="mt-2">
                <div className="text-sm text-emerald-800 dark:text-emerald-200">
                  {t('annotation.angabe.selected')} &quot;
                  {pendingSelection.text.length > 80
                    ? pendingSelection.text.substring(0, 80) + '...'
                    : pendingSelection.text}
                  &quot;
                </div>
                <div className="mt-1.5 flex flex-wrap gap-2">
                  {labels.map((label, index) => (
                    <button
                      key={label.value}
                      type="button"
                      onClick={() => applyLabelToSelection(label.value)}
                      className="rounded-full px-2.5 py-1 text-xs font-medium transition-opacity hover:opacity-90"
                      style={{
                        backgroundColor: label.background,
                        color: getContrastColor(label.background),
                      }}
                    >
                      {index + 1}. {label.value}
                    </button>
                  ))}
                  <button
                    type="button"
                    onClick={handleAddAnchoredComment}
                    className="rounded-full bg-zinc-100 px-2.5 py-1 text-xs font-medium text-zinc-700 hover:bg-zinc-200 dark:bg-zinc-800 dark:text-zinc-300 dark:hover:bg-zinc-700"
                  >
                    <ChatBubbleLeftIcon className="mr-1 inline h-3 w-3" />
                    {t('annotation.angabe.comment')}
                  </button>
                  <button
                    type="button"
                    onClick={() => {
                      setPendingSelection(null)
                      window.getSelection()?.removeAllRanges()
                    }}
                    className="rounded-full bg-zinc-200 px-2.5 py-1 text-xs font-medium text-zinc-700 hover:bg-zinc-300 dark:bg-zinc-700 dark:text-zinc-300"
                  >
                    {t('annotation.modal.cancel')}
                  </button>
                </div>
              </Alert>
            )}
          </div>

          {/* Body: Text + Comments split */}
          <div className="flex flex-1 overflow-hidden">
            {/* Text area with highlights */}
            <div className="flex-1 overflow-y-auto p-6">
              <div
                ref={textContainerRef}
                onMouseUp={handleTextSelection}
                onTouchEnd={handleTextSelection}
                className="prose prose-base max-w-none leading-relaxed dark:prose-invert"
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
            </div>

            {/* Comments sidebar */}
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
            />
          </div>

          {/* Footer — matches LegalMarkdownModal pattern */}
          <div className="flex items-center justify-between border-t border-zinc-200 px-6 py-4 dark:border-zinc-700">
            <div className="text-sm text-zinc-500 dark:text-zinc-400">
              {showNavigation && (
                <span>
                  <kbd className="rounded bg-zinc-100 px-1.5 py-0.5 text-xs dark:bg-zinc-800">
                    Alt
                  </kbd>
                  +
                  <kbd className="rounded bg-zinc-100 px-1.5 py-0.5 text-xs dark:bg-zinc-800">
                    &larr;
                  </kbd>
                  /
                  <kbd className="rounded bg-zinc-100 px-1.5 py-0.5 text-xs dark:bg-zinc-800">
                    &rarr;
                  </kbd>{' '}
                  {t('annotation.modal.toNavigate')} |{' '}
                </span>
              )}
              <kbd className="rounded bg-zinc-100 px-1.5 py-0.5 text-xs dark:bg-zinc-800">
                Ctrl
              </kbd>
              +
              <kbd className="rounded bg-zinc-100 px-1.5 py-0.5 text-xs dark:bg-zinc-800">
                S
              </kbd>{' '}
              {t('annotation.modal.toSave')} |{' '}
              <kbd className="rounded bg-zinc-100 px-1.5 py-0.5 text-xs dark:bg-zinc-800">
                Esc
              </kbd>{' '}
              {t('annotation.modal.toCancel')}
            </div>

            <div className="flex items-center gap-3">
              {/* Save toast */}
              {saveToast && (
                <span
                  className={`text-sm font-medium ${
                    saveToast === t('annotation.modal.saveFailed')
                      ? 'text-red-600'
                      : 'text-emerald-600'
                  }`}
                >
                  {saveToast}
                </span>
              )}
              {readOnly ? (
                <Button type="button" variant="outline" onClick={onCancel}>
                  {t('annotation.modal.close')}
                </Button>
              ) : (
                <>
                  <Button type="button" variant="outline" onClick={onCancel}>
                    {t('annotation.modal.cancel')}
                  </Button>
                  <Button type="button" variant="filled" onClick={onClose}>
                    {t('annotation.modal.save')}
                  </Button>
                </>
              )}
            </div>
          </div>
          {/* Highlight popover — must be inside DialogPanel to prevent Headless UI outside-click */}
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
                  <button
                    type="button"
                    onClick={() => setShowLabelPicker(!showLabelPicker)}
                    className="rounded p-1 text-zinc-400 hover:bg-zinc-100 hover:text-zinc-600 dark:hover:bg-zinc-800 dark:hover:text-zinc-300"
                    title={t('annotation.angabe.changeLabel')}
                  >
                    <EllipsisVerticalIcon className="h-4 w-4" />
                  </button>
                </div>

                {showLabelPicker && (
                  <div className="border-t border-zinc-200 py-1 dark:border-zinc-700">
                    {labels.map((label) => {
                      const isActive = selectedSpan.labels.includes(label.value)
                      return (
                        <button
                          key={label.value}
                          type="button"
                          onClick={() => {
                            onUpdateSpanLabels(selectedSpan.id, [label.value])
                            setShowLabelPicker(false)
                          }}
                          className="flex w-full items-center gap-2 px-3 py-1.5 text-sm hover:bg-zinc-100 dark:hover:bg-zinc-800"
                        >
                          <span className="w-4 text-center text-emerald-500">
                            {isActive ? '\u2713' : ''}
                          </span>
                          <span
                            className="h-3 w-3 shrink-0 rounded-full"
                            style={{ backgroundColor: label.background }}
                          />
                          <span className="text-zinc-700 dark:text-zinc-300">
                            {label.value}
                          </span>
                        </button>
                      )
                    })}
                  </div>
                )}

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
                      setSelectedHighlight(null)
                      setShowLabelPicker(false)
                    }}
                    className="text-sm text-emerald-600 hover:text-emerald-700 dark:text-emerald-400 dark:hover:text-emerald-300"
                  >
                    {t('annotation.angabe.addCommentToHighlight')}
                  </button>
                </div>
              </Card>
            </div>
          )}
        </DialogPanel>
      </div>
    </Dialog>
  )
}
