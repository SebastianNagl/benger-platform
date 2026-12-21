/**
 * LoesungInput Component
 *
 * Markdown editor for German legal solutions (Loesung).
 * Can be linked to a Gliederung field to display synchronized headings.
 *
 * Issue #1041: Gliederung and Loesung annotation fields
 */

'use client'

import { useExamLayoutSafe } from '@/components/labeling/annotations/ExamLayoutContext'
import {
  FieldValueChangeCallback,
  useLegalMarkdownSafe,
} from '@/components/labeling/annotations/LegalMarkdownContext'
import { LegalMarkdownModal } from '@/components/labeling/annotations/LegalMarkdownModal'
import { MilkdownEditor } from '@/components/labeling/annotations/MilkdownEditor'
import { Alert } from '@/components/shared/Alert'
import { Card } from '@/components/shared/Card'
import { useToast } from '@/components/shared/Toast'
import { useI18n } from '@/contexts/I18nContext'
import { buildAnnotationResult } from '@/lib/labelConfig/dataBinding'
import { AnnotationComponentProps } from '@/lib/labelConfig/registry'
import { loadLegalDraft, saveLegalDraft } from '@/lib/labeling/legalDraft'
import {
  extractLegalHeadings,
  formatValidationError,
  LegalHeading,
  validateLegalOutline,
} from '@/lib/validation/legalOutlineValidator'
import { DocumentTextIcon, PencilSquareIcon } from '@heroicons/react/24/outline'
import { useCallback, useEffect, useRef, useState } from 'react'

export default function LoesungInput({
  config,
  value: externalValue,
  onChange,
  onAnnotation,
  taskData,
  taskId: taskIdProp,
  onSaveToDb,
  readOnly,
}: AnnotationComponentProps) {
  // The DB task UUID, forwarded by every mount path (DynamicAnnotationInterface,
  // ReviewLabelingInterface, ExamAttempt). NEVER fall back to taskData.id — it is
  // the import payload's id and repeats across projects (the cross-project draft leak);
  // without a taskId the draft helper simply no-ops (see lib/labeling/legalDraft.ts).
  const taskId = taskIdProp

  // Helper to extract markdown string from value (handles both string and object formats)
  const extractMarkdown = (val: any): string => {
    if (typeof val === 'string') return val
    if (typeof val === 'object' && val?.markdown) return val.markdown
    return ''
  }

  const { t } = useI18n()
  const { showToast } = useToast()

  const [value, setValue] = useState<string>(() => {
    // Try to load from localStorage first, fall back to externalValue
    const draft = loadLegalDraft(
      taskId,
      config.props.name || config.name || 'loesung',
    )
    return draft || extractMarkdown(externalValue) || ''
  })
  const [validationErrors, setValidationErrors] = useState<string[]>([])
  const [isModalOpen, setIsModalOpen] = useState(false)

  // Modern exam layout (null -> classic card+modal). All hooks above the
  // return run identically in every variant — only the JSX shell branches.
  const examLayout = useExamLayoutSafe()

  const context = useLegalMarkdownSafe()
  // Store context in ref to avoid dependency array issues
  const contextRef = useRef(context)
  contextRef.current = context

  // Track previous headings for sync detection
  const prevHeadingsRef = useRef<LegalHeading[]>([])
  // Track the value that was set from sync to prevent triggering reverse sync
  const syncedValueRef = useRef<string | null>(null)

  // Get configuration
  const name = config.props.name || config.name || 'loesung'
  const toName = config.props.toName
  const linkedTo = config.props.linkedTo
  const placeholder =
    config.props.placeholder || t('annotation.loesung.placeholder')
  const label = config.props.label || t('annotation.examFields.loesung')

  // Use refs to avoid recreating callback on every value change
  const valueRef = useRef(value)
  const onChangeRef = useRef(onChange)
  valueRef.current = value
  onChangeRef.current = onChange

  // Handle value changes from context sync (sync from Gliederung)
  const handleSyncedValueChange: FieldValueChangeCallback = useCallback(
    (fieldName, newValue) => {
      if (fieldName === name && newValue !== valueRef.current) {
        // Track this value as coming from sync to prevent reverse sync
        syncedValueRef.current = newValue
        setValue(newValue)
        onChangeRef.current(newValue)
      }
    },
    [name],
  ) // Only depend on name which is stable

  // Register with context on mount
  // Note: registerField and unregisterField are stable (memoized with empty deps)
  // Use contextRef to avoid dependency on changing context object
  useEffect(() => {
    const ctx = contextRef.current
    if (ctx) {
      ctx.registerField({
        name,
        type: 'loesung',
        linkedTo,
      })

      // Register for value change callbacks (sync from Gliederung)
      ctx.registerValueChangeCallback(handleSyncedValueChange)

      return () => {
        ctx.unregisterField(name)
        ctx.unregisterValueChangeCallback(handleSyncedValueChange)
      }
    }
  }, [name, linkedTo, handleSyncedValueChange]) // Remove context from deps - use ref instead

  // Sync external value — but never let a transient empty/undefined external
  // value wipe non-empty editor content. The parent can momentarily pass an
  // empty value during remounts/refetches; adopting it would blank the editor
  // and cascade into a headings-only regeneration that loses the user's prose.
  // Adopt the incoming value only when it has content, or when the editor is
  // already empty.
  useEffect(() => {
    const incoming = extractMarkdown(externalValue)
    setValue((prev) => (incoming.trim() || !prev.trim() ? incoming : prev))
  }, [externalValue])

  // Extract, publish headings, and trigger reverse sync when value changes
  useEffect(() => {
    const ctx = contextRef.current
    if (ctx && value) {
      const headings = extractLegalHeadings(value)
      ctx.setHeadings(name, headings)
      ctx.setFieldValue(name, value)

      // Trigger reverse sync to Gliederung only if:
      // 1. This is a user edit (not a value that came from sync)
      // 2. We have a linked field
      const isFromSync = syncedValueRef.current === value
      if (isFromSync) {
        // Clear the synced value ref now that we've processed it
        syncedValueRef.current = null
      }

      if (!isFromSync && linkedTo) {
        // Check if headings actually changed
        const prevHeadings = prevHeadingsRef.current
        const headingsChanged =
          headings.length !== prevHeadings.length ||
          headings.some(
            (h, i) =>
              prevHeadings[i]?.prefix !== h.prefix ||
              prevHeadings[i]?.text !== h.text,
          )

        if (headingsChanged) {
          ctx.syncHeadingsFromSource(name)
        }
      }

      prevHeadingsRef.current = headings
    }
  }, [name, value, linkedTo]) // Use contextRef instead of context

  // Publish the annotation synchronously whenever the value changes.
  //
  // This used to be debounced by 500ms. That debounce was the root cause of a
  // submission-truncation bug: onChange updates the parent's live componentValues
  // every keystroke, but the properly-shaped { markdown } annotation only reached
  // the parent's `annotations` Map (the copy the submit reads) 500ms later. If the
  // student hit "Abschicken" — or the strict timer auto-submitted — within that
  // window, the last burst of typing was dropped, and the stored submission ended
  // up shorter and older than the autosaved draft. Flushing immediately closes the
  // window; the effect still runs on programmatic (Gliederung sync) value changes.
  //
  // onAnnotation goes through a REF (NotizInput's pattern), NOT the dep array:
  // the host recreates the callback whenever the annotation lands in its state,
  // so depending on its identity re-fires this effect after every publish —
  // publish → parent setState → new callback → publish… an infinite synchronous
  // loop ("Maximum update depth exceeded" spam while typing). Publishing is
  // value-driven; only the value (and field wiring) belongs in the deps.
  const onAnnotationRef = useRef(onAnnotation)
  onAnnotationRef.current = onAnnotation

  useEffect(() => {
    if (toName && value && value.length > 0) {
      const result = buildAnnotationResult(
        name,
        'Loesung',
        { markdown: value },
        toName,
      )
      onAnnotationRef.current(result)
    }
  }, [value, name, toName])

  const handleChange = (newValue: string) => {
    setValue(newValue)
    onChange(newValue)

    // Save to localStorage
    saveLegalDraft(taskId, name, newValue)

    // Clear validation errors while typing
    if (validationErrors.length > 0) {
      setValidationErrors([])
    }
  }

  // On mount, notify parent of loaded draft value if different from external
  useEffect(() => {
    if (value && value !== externalValue) {
      onChange(value)
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []) // Only run once on mount

  const handleSave = () => {
    // Validate on save
    const validation = validateLegalOutline(value)
    if (!validation.valid) {
      setValidationErrors(
        validation.errors.map((e) => formatValidationError(e, t)),
      )
    } else {
      setValidationErrors([])
    }
  }

  const handleOpenModal = () => {
    setIsModalOpen(true)
    // Also set in context for navigation tracking
    contextRef.current?.setActiveModal(name)
  }

  const handleCloseModal = () => {
    setIsModalOpen(false)
    // Clear context's activeModal
    contextRef.current?.setActiveModal(null)
    handleBlur() // Trigger validation and annotation on close
  }

  // Sync modal state with context's activeModal for navigation between fields.
  // Bail out when no provider is mounted so the close branch can't fire on
  // every render and slam the modal shut a tick after the user opens it.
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
      // Another field's modal is being opened, close this one
      setIsModalOpen(false)
    }
  }, [context?.activeModal, name, isModalOpen])

  const handleBlur = () => {
    // Validate and create annotation on blur
    if (value) {
      const validation = validateLegalOutline(value)
      if (!validation.valid) {
        setValidationErrors(
          validation.errors.map((e) => formatValidationError(e, t)),
        )
      } else {
        setValidationErrors([])
      }

      if (toName) {
        const result = buildAnnotationResult(
          name,
          'Loesung',
          { markdown: value },
          toName,
        )
        onAnnotation(result)
      }
    }
  }

  // Modern layout: the Lösung is the always-open main writing sheet. Same
  // state machine, same publish effects — only the shell differs (no card,
  // no modal). Ctrl/Cmd+S is focus-scoped to the sheet root.
  if (examLayout) {
    const handleSheetSaveToDb = async () => {
      handleSave() // validation, mirrors the modal's onSave
      if (!onSaveToDb || readOnly) return
      try {
        await onSaveToDb(name, value)
        showToast(t('labeling.legalMarkdown.savedToDb'), 'success')
      } catch (error) {
        console.error('Failed to save to DB:', error)
        showToast(t('labeling.legalMarkdown.saveFailed'), 'error')
      }
    }

    return (
      <Card>
        <div
          ref={(node) => examLayout.registerMainField(name, node)}
          data-testid="loesung-sheet"
          tabIndex={-1}
          onFocusCapture={() => examLayout.setFocusedField(name)}
          onKeyDown={(e) => {
            if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 's') {
              e.preventDefault()
              e.stopPropagation()
              void handleSheetSaveToDb()
            }
          }}
          className="loesung-sheet flex flex-col outline-none"
        >
          <div className="flex items-center justify-between gap-2 border-b border-zinc-200 px-4 py-2.5 dark:border-zinc-800">
            <span className="text-sm font-medium text-zinc-900 dark:text-zinc-100">
              {label}
            </span>
            {onSaveToDb && !readOnly && (
              <button
                type="button"
                data-testid="loesung-sheet-save"
                onClick={() => void handleSheetSaveToDb()}
                className="rounded-full bg-zinc-900 px-3 py-1.5 text-xs font-medium text-white hover:bg-zinc-700 dark:bg-emerald-500 dark:hover:bg-emerald-400"
              >
                {t('annotation.examLayout.saveField')}
                <span className="ml-1.5 text-[10px] opacity-75">Ctrl+S</span>
              </button>
            )}
          </div>
          <div className="min-h-0 flex-1 p-4">
            <MilkdownEditor
              value={value}
              onChange={readOnly ? () => {} : handleChange}
              placeholder={placeholder}
              minHeight={560}
              showToolbar
              readOnly={readOnly}
              richText
            />
          </div>
          {validationErrors.length > 0 && (
            <div className="px-4 pb-4">
              <Alert variant="error">
                <ul className="list-inside list-disc">
                  {validationErrors.map((error, index) => (
                    <li key={index}>{error}</li>
                  ))}
                </ul>
              </Alert>
            </div>
          )}
          {config.props.hint && (
            <p className="px-4 pb-4 text-sm text-zinc-500 dark:text-zinc-400">
              {config.props.hint}
            </p>
          )}
        </div>
      </Card>
    )
  }

  return (
    <div className="loesung-input space-y-3">
      {/* Button to open editor modal */}
      <button
        type="button"
        onClick={handleOpenModal}
        // Read-only (closed or submitted exam): nothing to open when empty.
        disabled={readOnly && !value.trim()}
        className={`flex w-full items-center justify-center gap-2 rounded-lg px-4 py-6 text-sm font-medium transition-colors disabled:cursor-default disabled:hover:border-zinc-300 disabled:hover:bg-zinc-50 dark:disabled:hover:border-zinc-600 dark:disabled:hover:bg-zinc-800/50 ${
          value.trim()
            ? 'border border-emerald-200 bg-emerald-50 text-emerald-700 hover:bg-emerald-100 dark:border-emerald-800 dark:bg-emerald-900/30 dark:text-emerald-400 dark:hover:bg-emerald-900/50'
            : 'border-2 border-dashed border-zinc-300 bg-zinc-50 text-zinc-600 hover:border-zinc-400 hover:bg-zinc-100 dark:border-zinc-600 dark:bg-zinc-800/50 dark:text-zinc-400 dark:hover:border-zinc-500 dark:hover:bg-zinc-800'
        }`}
      >
        {value.trim() ? (
          <>
            {readOnly ? (
              <DocumentTextIcon className="h-5 w-5" />
            ) : (
              <PencilSquareIcon className="h-5 w-5" />
            )}
            {readOnly
              ? t('annotation.loesung.view')
              : t('annotation.loesung.edit')}
          </>
        ) : (
          <>
            <DocumentTextIcon className="h-5 w-5" />
            {readOnly
              ? t('annotation.readOnlyEmpty')
              : t('annotation.loesung.create')}
          </>
        )}
      </button>

      {/* Fullscreen modal editor */}
      <LegalMarkdownModal
        isOpen={isModalOpen}
        onClose={handleCloseModal}
        title={label}
        fieldName={name}
        value={value}
        onChange={readOnly ? () => {} : handleChange}
        onSave={readOnly ? () => {} : handleSave}
        onSaveToDb={readOnly ? undefined : onSaveToDb}
        placeholder={placeholder}
        readOnly={readOnly}
        richText
      />

      {validationErrors.length > 0 && (
        <Alert variant="error">
          <ul className="list-inside list-disc">
            {validationErrors.map((error, index) => (
              <li key={index}>{error}</li>
            ))}
          </ul>
        </Alert>
      )}

      {config.props.hint && (
        <p className="text-sm text-zinc-500 dark:text-zinc-400">
          {config.props.hint}
        </p>
      )}
    </div>
  )
}
