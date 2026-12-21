/**
 * NotizInput Component
 *
 * Free-form markdown notes/scratchpad for annotation workflows.
 * No validation or heading sync — just a markdown editor with draft persistence.
 * Reuses LegalMarkdownModal for fullscreen editing.
 */

'use client'

import { useExamLayoutSafe } from '@/components/labeling/annotations/ExamLayoutContext'
import { ExamPanel } from '@/components/labeling/annotations/ExamPanel'
import { useLegalMarkdownSafe } from '@/components/labeling/annotations/LegalMarkdownContext'
import { LegalMarkdownModal } from '@/components/labeling/annotations/LegalMarkdownModal'
import { MilkdownEditor } from '@/components/labeling/annotations/MilkdownEditor'
import { useToast } from '@/components/shared/Toast'
import { useI18n } from '@/contexts/I18nContext'
import { buildAnnotationResult } from '@/lib/labelConfig/dataBinding'
import { AnnotationComponentProps } from '@/lib/labelConfig/registry'
import {
  loadLegalDraft as loadDraft,
  saveLegalDraft as saveDraft,
} from '@/lib/labeling/legalDraft'
import { DocumentTextIcon, PencilSquareIcon } from '@heroicons/react/24/outline'
import { useCallback, useEffect, useRef, useState } from 'react'

export default function NotizInput({
  config,
  value: externalValue,
  onChange,
  onAnnotation,
  taskData,
  onSaveToDb,
  taskId: taskIdProp,
  readOnly,
}: AnnotationComponentProps) {
  // NEVER fall back to taskData.id — it repeats across projects (the cross-project
  // draft leak); without a taskId the draft helper no-ops (lib/labeling/legalDraft.ts).
  const taskId = taskIdProp
  const { t } = useI18n()

  const extractMarkdown = (val: any): string => {
    if (typeof val === 'string') return val
    if (typeof val === 'object' && val?.markdown) return val.markdown
    return ''
  }

  const name = config.props.name || config.name || 'notizen'
  const toName = config.props.toName
  const placeholder =
    config.props.placeholder || t('annotation.notizen.placeholder')
  const label = config.props.label || t('annotation.notizen.label')

  const { showToast } = useToast()

  const [value, setValue] = useState<string>(() => {
    const draft = loadDraft(taskId, name)
    return draft || extractMarkdown(externalValue) || ''
  })
  const [isModalOpen, setIsModalOpen] = useState(false)

  // Modern exam layout (null -> classic card+modal). All hooks above the
  // return run identically in every variant — only the JSX shell branches.
  const examLayout = useExamLayoutSafe()

  const context = useLegalMarkdownSafe()
  const contextRef = useRef(context)
  contextRef.current = context

  const valueRef = useRef(value)
  const onChangeRef = useRef(onChange)
  valueRef.current = value
  onChangeRef.current = onChange

  // Track whether we loaded from a localStorage draft to prevent overwriting on mount
  const hadDraftOnMount = useRef(!!loadDraft(taskId, name))

  // Register with context on mount
  useEffect(() => {
    const ctx = contextRef.current
    if (ctx) {
      ctx.registerField({ name, type: 'notizen' })
      return () => ctx.unregisterField(name)
    }
  }, [name])

  // Sync external value — skip empty overwrites when a localStorage draft was loaded
  useEffect(() => {
    const ext = extractMarkdown(externalValue) || ''
    if (hadDraftOnMount.current && !ext) {
      // Don't overwrite draft with empty; wait for parent to restore from whole-form draft
      hadDraftOnMount.current = false
      return
    }
    hadDraftOnMount.current = false
    setValue(ext)
  }, [externalValue])

  // Create annotation after value stabilizes
  const onAnnotationRef = useRef(onAnnotation)
  onAnnotationRef.current = onAnnotation

  useEffect(() => {
    if (toName && value && value.length > 0) {
      const timer = setTimeout(() => {
        const result = buildAnnotationResult(
          name,
          'Notizen',
          { markdown: value },
          toName,
        )
        onAnnotationRef.current(result)
      }, 500)
      return () => clearTimeout(timer)
    }
  }, [value, name, toName])

  const handleChange = useCallback(
    (newValue: string) => {
      setValue(newValue)
      onChangeRef.current(newValue)
      saveDraft(taskId, name, newValue)
    },
    [taskId, name],
  )

  // On mount, notify parent of loaded draft value if different from external
  useEffect(() => {
    if (value && value !== externalValue) {
      onChange(value)
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  const handleOpenModal = useCallback(() => {
    setIsModalOpen(true)
    contextRef.current?.setActiveModal(name)
  }, [name])

  const handleCloseModal = useCallback(() => {
    setIsModalOpen(false)
    contextRef.current?.setActiveModal(null)
  }, [])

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
      setIsModalOpen(false)
    }
  }, [context?.activeModal, name, isModalOpen])

  // Modern layout: side panel (or fully hidden on 'none' — the component
  // stays MOUNTED so the localStorage draft push, context registration, and
  // the debounced publish keep running; only the UI disappears).
  if (examLayout) {
    const placement = examLayout.placementFor('notizen')
    if (placement !== 'left' && placement !== 'right') return null

    const handlePanelSaveToDb = async () => {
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
        role="notizen"
        label={label}
        side={placement}
        onSave={
          onSaveToDb && !readOnly ? () => void handlePanelSaveToDb() : undefined
        }
      >
        <MilkdownEditor
          value={value}
          onChange={readOnly ? () => {} : handleChange}
          placeholder={placeholder}
          minHeight={300}
          showToolbar
          readOnly={readOnly}
        />
        {config.props.hint && (
          <p className="mt-2 text-sm text-zinc-500 dark:text-zinc-400">
            {config.props.hint}
          </p>
        )}
      </ExamPanel>
    )
  }

  return (
    <div className="notiz-input space-y-3">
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
              ? t('annotation.notizen.view')
              : t('annotation.notizen.edit')}
          </>
        ) : (
          <>
            <DocumentTextIcon className="h-5 w-5" />
            {readOnly
              ? t('annotation.readOnlyEmpty')
              : t('annotation.notizen.create')}
          </>
        )}
      </button>

      <LegalMarkdownModal
        isOpen={isModalOpen}
        onClose={handleCloseModal}
        title={label}
        fieldName={name}
        value={value}
        onChange={readOnly ? () => {} : handleChange}
        onSave={() => {}}
        onSaveToDb={readOnly ? undefined : onSaveToDb}
        placeholder={placeholder}
        readOnly={readOnly}
      />

      {config.props.hint && (
        <p className="text-sm text-zinc-500 dark:text-zinc-400">
          {config.props.hint}
        </p>
      )}
    </div>
  )
}
