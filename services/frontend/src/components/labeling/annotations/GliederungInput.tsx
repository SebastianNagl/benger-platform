/**
 * GliederungInput Component
 *
 * Markdown editor for German legal outlines (Gliederung).
 * Extracts and validates legal headings, syncs with linked Loesung fields.
 *
 * Issue #1041: Gliederung and Loesung annotation fields
 */

'use client'

import { useExamLayoutSafe } from '@/components/labeling/annotations/ExamLayoutContext'
import { ExamPanel } from '@/components/labeling/annotations/ExamPanel'
import {
  FieldValueChangeCallback,
  useLegalMarkdownSafe,
} from '@/components/labeling/annotations/LegalMarkdownContext'
import { LegalMarkdownModal } from '@/components/labeling/annotations/LegalMarkdownModal'
import { MilkdownEditor } from '@/components/labeling/annotations/MilkdownEditor'
import { Alert } from '@/components/shared/Alert'
import { useToast } from '@/components/shared/Toast'
import { useI18n } from '@/contexts/I18nContext'
import { buildAnnotationResult } from '@/lib/labelConfig/dataBinding'
import { AnnotationComponentProps } from '@/lib/labelConfig/registry'
import { loadLegalDraft, saveLegalDraft } from '@/lib/labeling/legalDraft'
import {
  extractLegalHeadings,
  formatValidationError,
  getOutlineLevelDescriptions,
  LegalHeading,
  validateLegalOutline,
} from '@/lib/validation/legalOutlineValidator'
import { DocumentTextIcon, PencilSquareIcon } from '@heroicons/react/24/outline'
import { useCallback, useEffect, useRef, useState } from 'react'

export default function GliederungInput({
  config,
  value: externalValue,
  onChange,
  onAnnotation,
  taskData,
  taskId: taskIdProp,
  onSaveToDb,
  readOnly,
}: AnnotationComponentProps) {
  const { t } = useI18n()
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

  const { showToast } = useToast()

  const [value, setValue] = useState<string>(() => {
    // Try to load from localStorage first, fall back to externalValue
    const draft = loadLegalDraft(
      taskId,
      config.props.name || config.name || 'gliederung',
    )
    return draft || extractMarkdown(externalValue) || ''
  })
  const [validationErrors, setValidationErrors] = useState<string[]>([])
  const [showHelp, setShowHelp] = useState(false)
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
  const name = config.props.name || config.name || 'gliederung'
  const toName = config.props.toName
  const placeholder =
    config.props.placeholder || t('labeling.gliederung.placeholder')
  const label = config.props.label || t('annotation.examFields.gliederung')

  // Use refs to avoid recreating callback on every value change
  const valueRef = useRef(value)
  const onChangeRef = useRef(onChange)
  valueRef.current = value
  onChangeRef.current = onChange

  // Handle value changes from context sync (reverse sync from Lösung)
  const handleSyncedValueChange: FieldValueChangeCallback = useCallback(
    (fieldName, newValue) => {
      if (fieldName === name && newValue !== valueRef.current) {
        // Track this value as coming from sync to prevent triggering forward sync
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
        type: 'gliederung',
      })

      // Register for value change callbacks (reverse sync)
      ctx.registerValueChangeCallback(handleSyncedValueChange)

      return () => {
        ctx.unregisterField(name)
        ctx.unregisterValueChangeCallback(handleSyncedValueChange)
      }
    }
  }, [name, handleSyncedValueChange]) // Remove context from deps - use ref instead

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

  // Extract, publish headings, and trigger sync when value changes
  useEffect(() => {
    const ctx = contextRef.current
    if (ctx && value) {
      const headings = extractLegalHeadings(value)

      ctx.setHeadings(name, headings)
      ctx.setFieldValue(name, value)

      // Trigger sync to linked fields only if:
      // 1. This is a user edit (not a value that came from sync)
      const isFromSync = syncedValueRef.current === value
      if (isFromSync) {
        // Clear the synced value ref now that we've processed it
        syncedValueRef.current = null
      }

      if (!isFromSync) {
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
  }, [name, value]) // Use contextRef instead of context

  // Publish the annotation synchronously whenever the value changes.
  //
  // Previously debounced by 500ms, which was the root cause of a submission-
  // truncation bug (see LoesungInput for the full explanation): the live text
  // reached the parent's componentValues every keystroke, but the properly-shaped
  // { markdown, headings } annotation that the submit path reads only landed 500ms
  // later. A submit or strict-timer auto-submit inside that window dropped the last
  // burst of typing. Flushing immediately closes the window.
  //
  // onAnnotation goes through a REF (NotizInput's pattern), NOT the dep array:
  // the host recreates the callback whenever the annotation lands in its state,
  // so depending on its identity re-fires this effect after every publish —
  // an infinite synchronous loop ("Maximum update depth exceeded"). Publishing
  // is value-driven; only the value (and field wiring) belongs in the deps.
  const onAnnotationRef = useRef(onAnnotation)
  onAnnotationRef.current = onAnnotation

  useEffect(() => {
    if (toName && value && value.length > 0) {
      const headings = extractLegalHeadings(value)
      const result = buildAnnotationResult(
        name,
        'Gliederung',
        { markdown: value, headings },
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
        const headings = extractLegalHeadings(value)
        const result = buildAnnotationResult(
          name,
          'Gliederung',
          { markdown: value, headings },
          toName,
        )
        onAnnotation(result)
      }
    }
  }

  const helpContent = (
    <div className="space-y-2">
      <button
        type="button"
        onClick={() => setShowHelp(!showHelp)}
        className="text-sm text-zinc-500 hover:text-zinc-700 dark:text-zinc-400 dark:hover:text-zinc-200"
      >
        {showHelp
          ? t('labeling.gliederung.hideHelp')
          : t('labeling.gliederung.showFormat')}
      </button>
      {showHelp && (
        <div className="rounded-lg bg-zinc-50 p-4 text-sm dark:bg-zinc-800">
          <p className="mb-2 font-medium">
            {t('labeling.gliederung.allowedLevels')}
          </p>
          <ul className="list-inside list-disc space-y-1 text-zinc-600 dark:text-zinc-400">
            {getOutlineLevelDescriptions().map((desc, i) => (
              <li key={i}>{desc}</li>
            ))}
          </ul>
          <p className="mt-3 text-zinc-500 dark:text-zinc-400">
            {t('labeling.gliederung.markdownInstructions')}
          </p>
          <p className="mt-1 text-zinc-500 dark:text-zinc-400">
            {t('labeling.gliederung.example')}:{' '}
            <code className="rounded bg-zinc-200 px-1 dark:bg-zinc-700">
              # A Anspruchsgrundlage
            </code>
          </p>
        </div>
      )}
    </div>
  )

  // Modern layout: side panel (or fully hidden on 'none' — the component
  // stays MOUNTED so the draft push, context registration, and the reverse
  // heading sync from the Lösung sheet keep running; only the UI disappears).
  if (examLayout) {
    const placement = examLayout.placementFor('gliederung')
    if (placement !== 'left' && placement !== 'right') return null

    const handlePanelSaveToDb = async () => {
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
      <ExamPanel
        name={name}
        role="gliederung"
        label={label}
        side={placement}
        onSave={
          onSaveToDb && !readOnly ? () => void handlePanelSaveToDb() : undefined
        }
        // Classic close semantics on every minimize path (tab click, Esc,
        // side-switch, Alt-nav): validation + annotation republish.
        onMinimized={handleBlur}
        headerExtra={helpContent}
      >
        <MilkdownEditor
          value={value}
          onChange={readOnly ? () => {} : handleChange}
          placeholder={placeholder}
          minHeight={300}
          showToolbar
          readOnly={readOnly}
        />
        {validationErrors.length > 0 && (
          <div className="mt-2">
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
          <p className="mt-2 text-sm text-zinc-500 dark:text-zinc-400">
            {config.props.hint}
          </p>
        )}
      </ExamPanel>
    )
  }

  return (
    <div className="gliederung-input space-y-3">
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
              ? t('labeling.gliederung.viewOutline')
              : t('labeling.gliederung.editOutline')}
          </>
        ) : (
          <>
            <DocumentTextIcon className="h-5 w-5" />
            {readOnly
              ? t('annotation.readOnlyEmpty')
              : t('labeling.gliederung.createOutline')}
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
        headerExtra={helpContent}
        readOnly={readOnly}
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
