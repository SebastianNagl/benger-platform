/**
 * AngabeInput Component
 *
 * Read-only markdown display with configurable highlight labels (span markup)
 * and anchored/general comments. Opens in a fullscreen modal (AngabeModal)
 * with Alt+Left/Right navigation between annotation fields.
 *
 * XML Config:
 * <Angabe name="angabe" value="$sachverhalt" toName="sachverhalt" linkedTo="gliederung">
 *   <Label value="Wichtig" background="#fef08a"/>
 *   <Label value="Problematisch" background="#fca5a5"/>
 * </Angabe>
 *
 * Annotation Result Format:
 * {
 *   from_name: "angabe",
 *   to_name: "sachverhalt",
 *   type: "angabe",
 *   value: {
 *     spans: [{ id, start, end, text, labels }],
 *     comments: [{ id, type, start?, end?, text, created_at }]
 *   }
 * }
 */

'use client'

import { angabeExtraSections } from '@/components/labeling/annotations/AngabeExtraSections'
import { AngabeModal } from '@/components/labeling/annotations/AngabeModal'
import { AngabePanel } from '@/components/labeling/annotations/AngabePanel'
import { useExamLayoutSafe } from '@/components/labeling/annotations/ExamLayoutContext'
import { useLegalMarkdownSafe } from '@/components/labeling/annotations/LegalMarkdownContext'
import { useI18n } from '@/contexts/I18nContext'
import { resolveDataBinding } from '@/lib/labelConfig/dataBinding'
import { AnnotationComponentProps } from '@/lib/labelConfig/registry'
import { loadLegalDraft, saveLegalDraft } from '@/lib/labeling/legalDraft'
import { DocumentTextIcon, PencilSquareIcon } from '@heroicons/react/24/outline'
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'

// --- Types ---

interface HighlightLabel {
  value: string
  background: string
}

interface Span {
  id: string
  start: number
  end: number
  text: string
  labels: string[]
}

interface Comment {
  id: string
  type: 'anchored' | 'general'
  start?: number
  end?: number
  text: string
  created_at: string
}

interface AngabeValue {
  spans: Span[]
  comments: Comment[]
}

// --- Helpers ---

function generateId(prefix: string): string {
  return `${prefix}-${Date.now()}-${Math.random().toString(36).substr(2, 9)}`
}

// --- Draft Persistence ---

function saveDraft(
  taskId: string | undefined,
  fieldName: string,
  value: AngabeValue,
): void {
  const isEmpty = value.spans.length === 0 && value.comments.length === 0
  saveLegalDraft(taskId, fieldName, isEmpty ? '' : JSON.stringify(value))
}

function loadDraft(
  taskId: string | undefined,
  fieldName: string,
): AngabeValue | null {
  const stored = loadLegalDraft(taskId, fieldName)
  if (!stored) return null
  try {
    return JSON.parse(stored) as AngabeValue
  } catch {
    return null
  }
}

// Parse initial value from external annotation
function parseInitialValue(value: any): AngabeValue {
  if (!value) return { spans: [], comments: [] }
  if (typeof value === 'object' && !Array.isArray(value)) {
    return {
      spans: Array.isArray(value.spans) ? value.spans : [],
      comments: Array.isArray(value.comments) ? value.comments : [],
    }
  }
  return { spans: [], comments: [] }
}

function valuesEqual(a: AngabeValue, b: AngabeValue): boolean {
  return (
    JSON.stringify(a.spans) === JSON.stringify(b.spans) &&
    JSON.stringify(a.comments) === JSON.stringify(b.comments)
  )
}

// --- Component ---

export default function AngabeInput({
  config,
  taskData,
  taskId: taskIdProp,
  value: externalValue,
  onChange,
  onAnnotation,
  onSaveToDb,
  readOnly,
}: AnnotationComponentProps) {
  const { t } = useI18n()
  // The DB task UUID, forwarded by every mount path (DynamicAnnotationInterface,
  // ReviewLabelingInterface, ExamAttempt). NEVER fall back to taskData.id — it is
  // the import payload's id and repeats across projects (the cross-project draft leak);
  // without a taskId the draft helper simply no-ops (see lib/labeling/legalDraft.ts).
  const taskId = taskIdProp
  const name = config.props.name || config.name || 'angabe'
  const toName = config.props.toName || 'sachverhalt'
  const linkedTo = config.props.linkedTo
  const hint = config.props.hint

  // Resolve markdown text from data binding
  const sourceText = useMemo(() => {
    const valueBinding = config.props.value
    if (!valueBinding) return ''
    const resolved = resolveDataBinding(valueBinding, taskData)
    return typeof resolved === 'string' ? resolved : ''
  }, [config.props.value, taskData])

  // Optional case-side sections (Bearbeitervermerk / Zusatzmaterial) — their
  // own $-bound props so the highlightable sourceText stays the pure
  // Sachverhalt (span offsets anchor to it) while the parts still render
  // inside the Angabe surface.
  const extraSections = useMemo(
    () =>
      angabeExtraSections(
        t,
        config.props.bearbeitervermerk
          ? resolveDataBinding(config.props.bearbeitervermerk, taskData)
          : undefined,
        config.props.zusatzmaterial
          ? resolveDataBinding(config.props.zusatzmaterial, taskData)
          : undefined,
      ),
    [config.props.bearbeitervermerk, config.props.zusatzmaterial, taskData, t],
  )

  // Extract labels from <Label> children
  const labels: HighlightLabel[] = useMemo(() => {
    return config.children
      .filter((child) => child.type === 'Label')
      .map((child) => ({
        value: child.props.value || '',
        background: child.props.background || '#fef08a',
      }))
  }, [config.children])

  // State
  const [angabeValue, setAngabeValue] = useState<AngabeValue>(() => {
    const draft = loadDraft(taskId, name)
    return draft || parseInitialValue(externalValue)
  })
  const [isModalOpen, setIsModalOpen] = useState(false)

  // Modern exam layout (null -> classic card+modal). All hooks above the
  // return run identically in every variant — only the JSX shell branches.
  const examLayout = useExamLayoutSafe()

  const onChangeRef = useRef(onChange)
  const onAnnotationRef = useRef(onAnnotation)
  const previousValueRef = useRef<AngabeValue>(angabeValue)
  const previousExternalRef = useRef(externalValue)

  // eslint-disable-next-line react-hooks/refs -- Intentional: latest-value ref written during render
  onChangeRef.current = onChange
  // eslint-disable-next-line react-hooks/refs -- Intentional: latest-value ref written during render
  onAnnotationRef.current = onAnnotation

  // Context registration for linking and navigation
  const context = useLegalMarkdownSafe()
  const contextRef = useRef(context)
  // eslint-disable-next-line react-hooks/refs -- Intentional: latest-value ref written during render
  contextRef.current = context

  useEffect(() => {
    const ctx = contextRef.current
    if (ctx) {
      ctx.registerField({ name, type: 'angabe', linkedTo })
      return () => ctx.unregisterField(name)
    }
  }, [name, linkedTo])

  // Notify parent when value changes
  useEffect(() => {
    if (!valuesEqual(angabeValue, previousValueRef.current)) {
      previousValueRef.current = angabeValue
      onChangeRef.current(angabeValue)
      onAnnotationRef.current({
        from_name: name,
        to_name: toName,
        type: 'angabe',
        value: angabeValue,
      })
      saveDraft(taskId, name, angabeValue)
    }
  }, [angabeValue, name, toName, taskId])

  // Sync with external value changes (task change)
  useEffect(() => {
    const prevExt = previousExternalRef.current
    previousExternalRef.current = externalValue

    if (
      prevExt !== undefined &&
      (externalValue === undefined || externalValue === null)
    ) {
      if (
        previousValueRef.current.spans.length > 0 ||
        previousValueRef.current.comments.length > 0
      ) {
        const empty = { spans: [], comments: [] }
        setAngabeValue(empty)
        previousValueRef.current = empty
      }
    } else if (externalValue && typeof externalValue === 'object') {
      const parsed = parseInitialValue(externalValue)
      if (!valuesEqual(parsed, previousValueRef.current)) {
        setAngabeValue(parsed)
        previousValueRef.current = parsed
      }
    }
  }, [externalValue])

  // --- Highlight operations ---

  const addSpan = useCallback(
    (start: number, end: number, text: string, labelValues: string[]) => {
      setAngabeValue((prev) => ({
        ...prev,
        spans: [
          ...prev.spans,
          { id: generateId('span'), start, end, text, labels: labelValues },
        ],
      }))
    },
    [],
  )

  const removeSpan = useCallback((spanId: string) => {
    setAngabeValue((prev) => ({
      ...prev,
      spans: prev.spans.filter((s) => s.id !== spanId),
    }))
  }, [])

  const updateSpanLabels = useCallback(
    (spanId: string, newLabels: string[]) => {
      setAngabeValue((prev) => ({
        ...prev,
        spans: prev.spans.map((s) =>
          s.id === spanId ? { ...s, labels: newLabels } : s,
        ),
      }))
    },
    [],
  )

  // --- Comment operations ---

  const addComment = useCallback(
    (
      type: 'anchored' | 'general',
      text: string,
      start?: number,
      end?: number,
      spanId?: string,
    ) => {
      setAngabeValue((prev) => ({
        ...prev,
        comments: [
          ...prev.comments,
          {
            id: generateId('cmt'),
            type,
            start,
            end,
            text,
            created_at: new Date().toISOString(),
          },
        ],
      }))
    },
    [],
  )

  const removeComment = useCallback((commentId: string) => {
    setAngabeValue((prev) => ({
      ...prev,
      comments: prev.comments.filter((c) => c.id !== commentId),
    }))
  }, [])

  // --- Modal handlers ---

  const handleOpenModal = useCallback(() => {
    setIsModalOpen(true)
    contextRef.current?.setActiveModal(name)
  }, [name])

  const handleCloseModal = useCallback(() => {
    setIsModalOpen(false)
    contextRef.current?.setActiveModal(null)
  }, [])

  // Sync modal state with context's activeModal for Alt+Left/Right navigation.
  // Bail out when no provider is mounted: `ctx?.activeModal` is then
  // `undefined`, which makes the close branch (`undefined !== null` truthy)
  // fire on every render and slam the modal shut a tick after the user opens it.
  useEffect(() => {
    const ctx = contextRef.current
    if (!ctx) return
    if (ctx.activeModal === name && !isModalOpen) {
      setIsModalOpen(true)
    } else if (
      ctx.activeModal !== name &&
      ctx.activeModal !== null &&
      isModalOpen
    ) {
      setIsModalOpen(false)
    }
  }, [context?.activeModal, name, isModalOpen])

  const hasContent =
    angabeValue.spans.length > 0 || angabeValue.comments.length > 0

  // Modern layout: docked case panel (the case has no 'none' — the exam text
  // is mandatory; placementFor still returns a side defensively).
  if (examLayout) {
    const placement = examLayout.placementFor('angabe')
    if (placement !== 'left' && placement !== 'right') return null

    return (
      <AngabePanel
        name={name}
        side={placement}
        label={config.props.label || t('annotation.examFields.angabe')}
        sourceText={sourceText}
        labels={labels}
        angabeValue={angabeValue}
        onAddSpan={readOnly ? () => {} : addSpan}
        onRemoveSpan={readOnly ? () => {} : removeSpan}
        onUpdateSpanLabels={readOnly ? () => {} : updateSpanLabels}
        onAddComment={readOnly ? () => {} : addComment}
        onRemoveComment={readOnly ? () => {} : removeComment}
        onSaveToDb={readOnly ? undefined : onSaveToDb}
        readOnly={readOnly}
        hint={hint}
        extraSections={extraSections}
      />
    )
  }

  return (
    <div className="angabe-input space-y-3">
      {/* Button to open modal */}
      <button
        type="button"
        onClick={handleOpenModal}
        className={`flex w-full items-center justify-center gap-2 rounded-lg px-4 py-6 text-sm font-medium transition-colors ${
          hasContent
            ? 'border border-emerald-200 bg-emerald-50 text-emerald-700 hover:bg-emerald-100 dark:border-emerald-800 dark:bg-emerald-900/30 dark:text-emerald-400 dark:hover:bg-emerald-900/50'
            : 'border-2 border-dashed border-zinc-300 bg-zinc-50 text-zinc-600 hover:border-zinc-400 hover:bg-zinc-100 dark:border-zinc-600 dark:bg-zinc-800/50 dark:text-zinc-400 dark:hover:border-zinc-500 dark:hover:bg-zinc-800'
        }`}
      >
        {hasContent ? (
          <>
            <PencilSquareIcon className="h-5 w-5" />
            {t('annotation.angabe.edit')}
            <span className="ml-1 text-xs opacity-75">
              ({angabeValue.spans.length} {t('annotation.angabe.highlights')},{' '}
              {angabeValue.comments.length} {t('annotation.angabe.comment')})
            </span>
          </>
        ) : (
          <>
            <DocumentTextIcon className="h-5 w-5" />
            {t('annotation.angabe.open')}
          </>
        )}
      </button>

      {/* Fullscreen modal */}
      <AngabeModal
        isOpen={isModalOpen}
        onClose={handleCloseModal}
        onCancel={handleCloseModal}
        onSaveToDb={readOnly ? undefined : onSaveToDb}
        title={
          readOnly
            ? t('annotation.angabe.view') || name
            : t('annotation.angabe.edit')
        }
        fieldName={name}
        sourceText={sourceText}
        labels={labels}
        angabeValue={angabeValue}
        onAddSpan={readOnly ? () => {} : addSpan}
        onRemoveSpan={readOnly ? () => {} : removeSpan}
        onAddComment={readOnly ? () => {} : addComment}
        onUpdateSpanLabels={readOnly ? () => {} : updateSpanLabels}
        onRemoveComment={readOnly ? () => {} : removeComment}
        readOnly={readOnly}
        extraSections={extraSections}
      />

      {hint && (
        <p className="text-sm text-zinc-500 dark:text-zinc-400">{hint}</p>
      )}
    </div>
  )
}
