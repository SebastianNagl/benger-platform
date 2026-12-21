/**
 * Legal Markdown Modal
 *
 * Full-screen expandable modal for editing Gliederung and Loesung fields.
 * Includes navigation arrows for switching between linked fields.
 *
 * Issue #1041: Gliederung and Loesung annotation fields
 */

'use client'

import { useLegalMarkdownSafe } from '@/components/labeling/annotations/LegalMarkdownContext'
import { MilkdownEditor } from '@/components/labeling/annotations/MilkdownEditor'
import { Button } from '@/components/shared/Button'
import { useToast } from '@/components/shared/Toast'
import { useI18n } from '@/contexts/I18nContext'
import { Dialog, DialogBackdrop, DialogPanel } from '@headlessui/react'
import {
  ArrowLeftIcon,
  ArrowRightIcon,
  XMarkIcon,
} from '@heroicons/react/24/outline'
import {
  type ReactNode,
  useCallback,
  useEffect,
  useMemo,
  useState,
} from 'react'

interface LegalMarkdownModalProps {
  isOpen: boolean
  onClose: () => void
  title: string
  fieldName: string
  value: string
  onChange: (value: string) => void
  onSave: () => void
  onSaveToDb?: (fieldName: string, value: string) => Promise<void> // Trigger immediate DB save (Ctrl+S)
  placeholder?: string
  headerExtra?: ReactNode
  /** Actions in the header bar, left of the close button (e.g. take the text
   *  over from a file). Unlike ``headerExtra`` no extra row is drawn, so an
   *  action that renders nothing leaves no trace. */
  headerActions?: ReactNode
  readOnly?: boolean
  /** Parse GFM tables, highlight and superscript (the Lösung: the state
   *  interfaces' rich-text sheet may have written them). */
  richText?: boolean
}

export function LegalMarkdownModal({
  isOpen,
  onClose,
  title,
  fieldName,
  value,
  onChange,
  onSave,
  onSaveToDb,
  placeholder,
  headerExtra,
  headerActions,
  readOnly,
  richText,
}: LegalMarkdownModalProps) {
  const context = useLegalMarkdownSafe()
  const { showToast } = useToast()
  const { t } = useI18n()
  const [localValue, setLocalValue] = useState(value)

  // Sync local value with prop value when modal opens
  useEffect(() => {
    if (isOpen) {
      // eslint-disable-next-line react-hooks/set-state-in-effect -- Intentional: sync with prop on open
      setLocalValue(value)
    }
  }, [isOpen, value])

  // Get navigation fields
  const navigableFields = useMemo(
    () => context?.getNavigableFields() || [],
    [context],
  )
  const currentIndex = navigableFields.indexOf(fieldName)
  const hasPrevious = currentIndex > 0
  const hasNext = currentIndex < navigableFields.length - 1
  const showNavigation = navigableFields.length > 1

  // Handle navigation
  const navigatePrevious = useCallback(() => {
    if (hasPrevious && context) {
      // Save current changes
      onChange(localValue)
      // Navigate to previous field
      const prevField = navigableFields[currentIndex - 1]
      context.navigateToField(prevField)
    }
  }, [
    hasPrevious,
    context,
    navigableFields,
    currentIndex,
    onChange,
    localValue,
  ])

  const navigateNext = useCallback(() => {
    if (hasNext && context) {
      // Save current changes
      onChange(localValue)
      // Navigate to next field
      const nextField = navigableFields[currentIndex + 1]
      context.navigateToField(nextField)
    }
  }, [hasNext, context, navigableFields, currentIndex, onChange, localValue])

  // Define handlers before the useEffect that uses them
  const handleSave = useCallback(async () => {
    onChange(localValue)
    onSave()

    // Trigger immediate DB save if handler is provided
    // Pass fieldName and value directly to avoid race conditions with React state
    if (onSaveToDb) {
      try {
        await onSaveToDb(fieldName, localValue)
        showToast(t('labeling.legalMarkdown.savedToDb'), 'success')
      } catch (error) {
        console.error('Failed to save to DB:', error)
        showToast(t('labeling.legalMarkdown.saveFailed'), 'error')
      }
    } else {
      showToast(t('labeling.legalMarkdown.saved'), 'success')
    }

    onClose()
  }, [
    localValue,
    onChange,
    onSave,
    onSaveToDb,
    onClose,
    showToast,
    fieldName,
    t,
  ])

  const handleCancel = useCallback(() => {
    setLocalValue(value) // Reset to original value
    onClose()
  }, [value, onClose])

  const handleChange = useCallback(
    (newValue: string) => {
      setLocalValue(newValue)
      onChange(newValue) // Propagate to parent to trigger draft save (Issue #1110)
    },
    [onChange],
  )

  // Keyboard shortcuts
  useEffect(() => {
    if (!isOpen) return

    const handleKeyDown = (e: KeyboardEvent) => {
      // Alt+Left for previous
      if (e.altKey && e.key === 'ArrowLeft' && hasPrevious) {
        e.preventDefault()
        e.stopImmediatePropagation()
        navigatePrevious()
      }
      // Alt+Right for next
      else if (e.altKey && e.key === 'ArrowRight' && hasNext) {
        e.preventDefault()
        e.stopImmediatePropagation()
        navigateNext()
      }
      // Escape to close (stopImmediatePropagation prevents parent onSkip from firing)
      else if (e.key === 'Escape') {
        e.preventDefault()
        e.stopImmediatePropagation()
        handleCancel()
      }
      // Ctrl/Cmd+S to save
      else if ((e.ctrlKey || e.metaKey) && e.key === 's') {
        e.preventDefault()
        e.stopImmediatePropagation()
        handleSave()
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
    handleCancel,
    handleSave,
  ])

  return (
    <Dialog open={isOpen} onClose={handleCancel} className="relative z-50">
      <DialogBackdrop className="fixed inset-0 bg-black/30 dark:bg-black/50" />

      {/* Full-screen feel — matches the Korrektur modal's `h-screen w-full`
          so the two surfaces visually align. */}
      <div className="fixed inset-0 flex items-stretch">
        <DialogPanel className="flex h-screen w-full flex-col bg-white shadow-xl dark:bg-zinc-800">
          {/* Header */}
          <div className="flex items-center justify-between border-b border-zinc-200 px-6 py-4 dark:border-zinc-700">
            <div className="flex items-center gap-4">
              {/* Navigation arrows */}
              {showNavigation && (
                <div className="flex items-center gap-2">
                  <button
                    type="button"
                    onClick={navigatePrevious}
                    disabled={!hasPrevious}
                    className="rounded-lg p-2 text-zinc-500 hover:bg-zinc-100 hover:text-zinc-700 disabled:cursor-not-allowed disabled:opacity-30 dark:text-zinc-400 dark:hover:bg-zinc-800 dark:hover:text-zinc-200"
                    title={t('labeling.legalMarkdown.previousField')}
                    aria-label={t('labeling.legalMarkdown.previousFieldAria')}
                  >
                    <ArrowLeftIcon className="h-5 w-5" />
                  </button>
                  <button
                    type="button"
                    onClick={navigateNext}
                    disabled={!hasNext}
                    className="rounded-lg p-2 text-zinc-500 hover:bg-zinc-100 hover:text-zinc-700 disabled:cursor-not-allowed disabled:opacity-30 dark:text-zinc-400 dark:hover:bg-zinc-800 dark:hover:text-zinc-200"
                    title={t('labeling.legalMarkdown.nextField')}
                    aria-label={t('labeling.legalMarkdown.nextFieldAria')}
                  >
                    <ArrowRightIcon className="h-5 w-5" />
                  </button>
                </div>
              )}

              {/* Title */}
              <h2 className="text-xl font-semibold text-zinc-900 dark:text-zinc-100">
                {title}
              </h2>

              {/* Navigation indicator */}
              {showNavigation && (
                <span className="text-sm text-zinc-500 dark:text-zinc-400">
                  ({currentIndex + 1} / {navigableFields.length})
                </span>
              )}
            </div>

            <div className="flex items-center gap-3">
              {headerActions}
              {/* Close button */}
              <button
                type="button"
                onClick={handleCancel}
                className="rounded-lg p-2 text-zinc-500 hover:bg-zinc-100 hover:text-zinc-700 dark:text-zinc-400 dark:hover:bg-zinc-800 dark:hover:text-zinc-200"
                title={t('labeling.legalMarkdown.closeEscape')}
                aria-label={t('labeling.legalMarkdown.closeModal')}
              >
                <XMarkIcon className="h-6 w-6" />
              </button>
            </div>
          </div>

          {/* Extra header content (e.g. format help) */}
          {headerExtra && (
            <div className="border-b border-zinc-200 px-6 py-3 dark:border-zinc-700">
              {headerExtra}
            </div>
          )}

          {/* WYSIWYG Editor */}
          <div className="flex-1 overflow-y-auto p-6">
            <MilkdownEditor
              value={localValue}
              onChange={readOnly ? () => {} : handleChange}
              placeholder={
                placeholder || t('labeling.legalMarkdown.placeholder')
              }
              minHeight={500}
              className="h-full"
              readOnly={readOnly}
              showToolbar={true}
              richText={richText}
            />
          </div>

          {/* Footer */}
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
                  {t('labeling.legalMarkdown.toNavigate')} |{' '}
                </span>
              )}
              <kbd className="rounded bg-zinc-100 px-1.5 py-0.5 text-xs dark:bg-zinc-800">
                Ctrl
              </kbd>
              +
              <kbd className="rounded bg-zinc-100 px-1.5 py-0.5 text-xs dark:bg-zinc-800">
                S
              </kbd>{' '}
              {t('labeling.legalMarkdown.toSave')} |{' '}
              <kbd className="rounded bg-zinc-100 px-1.5 py-0.5 text-xs dark:bg-zinc-800">
                Esc
              </kbd>{' '}
              {t('labeling.legalMarkdown.toCancel')}
            </div>

            <div className="flex items-center gap-3">
              {readOnly ? (
                <Button type="button" variant="outline" onClick={onClose}>
                  {t('annotation.modal.close')}
                </Button>
              ) : (
                <>
                  <Button
                    type="button"
                    variant="outline"
                    onClick={handleCancel}
                  >
                    {t('labeling.legalMarkdown.cancel')}
                  </Button>
                  <Button type="button" variant="filled" onClick={handleSave}>
                    {t('labeling.legalMarkdown.save')}
                  </Button>
                </>
              )}
            </div>
          </div>
        </DialogPanel>
      </div>
    </Dialog>
  )
}
