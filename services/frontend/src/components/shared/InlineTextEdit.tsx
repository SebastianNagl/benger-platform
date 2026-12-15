/**
 * InlineTextEdit - a short text shown in place that editors can change there.
 *
 * Shows the value (or a muted placeholder when it is empty). When editable,
 * the text and a pencil button open a pill `Input` in its place with save and
 * cancel buttons; Enter saves, Escape cancels. The trimmed text is handed to
 * `onSave` (`null` when blank); while it runs the controls are disabled, and
 * when it throws the field stays open with the typed text, so the caller can
 * report the error and the person can try again. It renders spans only, so
 * it can sit inside a heading.
 */

'use client'

import { Input } from '@/components/shared/Input'
import {
  CheckIcon,
  PencilSquareIcon,
  XMarkIcon,
} from '@heroicons/react/24/outline'
import clsx from 'clsx'
import { KeyboardEvent, useEffect, useRef, useState } from 'react'

export interface InlineTextEditProps {
  value: string | null | undefined
  onSave: (value: string | null) => Promise<void> | void
  /** Shown (muted) when there is no value, e.g. the fallback label. */
  placeholder?: string
  editable?: boolean
  maxLength?: number
  /** Accessible names of the controls. */
  editLabel: string
  saveLabel: string
  cancelLabel: string
  /** Layout of the wrapper (width, margin). */
  className?: string
  /** Size and weight of the shown text (a heading passes its own). */
  textClassName?: string
  'data-testid'?: string
}

const iconButton =
  'shrink-0 rounded p-1 text-zinc-500 hover:bg-zinc-100 hover:text-zinc-700 disabled:opacity-50 dark:text-zinc-400 dark:hover:bg-zinc-800 dark:hover:text-zinc-200'

export function InlineTextEdit({
  value,
  onSave,
  placeholder,
  editable = true,
  maxLength,
  editLabel,
  saveLabel,
  cancelLabel,
  className,
  textClassName = 'text-sm',
  'data-testid': testId,
}: InlineTextEditProps) {
  const [editing, setEditing] = useState(false)
  const [draft, setDraft] = useState(value ?? '')
  const [saving, setSaving] = useState(false)
  const inputRef = useRef<HTMLInputElement>(null)

  useEffect(() => {
    if (!editing) setDraft(value ?? '')
  }, [value, editing])

  useEffect(() => {
    if (editing) {
      inputRef.current?.focus()
      inputRef.current?.select()
    }
  }, [editing])

  const open = () => {
    setDraft(value ?? '')
    setEditing(true)
  }

  const cancel = () => {
    setDraft(value ?? '')
    setEditing(false)
  }

  const save = async () => {
    const next = draft.trim() || null
    if (next === (value?.trim() || null)) {
      setEditing(false)
      return
    }
    setSaving(true)
    try {
      await onSave(next)
      setEditing(false)
    } catch {
      // The caller reports the error; the field stays open with the text.
    } finally {
      setSaving(false)
    }
  }

  const onKeyDown = (e: KeyboardEvent<HTMLInputElement>) => {
    if (e.key === 'Enter') {
      e.preventDefault()
      void save()
    } else if (e.key === 'Escape') {
      e.preventDefault()
      cancel()
    }
  }

  if (editing) {
    return (
      <span
        className={clsx('flex min-w-0 items-center gap-1', className)}
        data-testid={testId}
      >
        <Input
          ref={inputRef}
          type="text"
          value={draft}
          maxLength={maxLength}
          onChange={(e) => setDraft(e.target.value)}
          onKeyDown={onKeyDown}
          placeholder={placeholder}
          aria-label={editLabel}
          disabled={saving}
          className="min-w-0 flex-1"
        />
        <button
          type="button"
          onClick={() => void save()}
          disabled={saving}
          className={iconButton}
          aria-label={saveLabel}
          title={saveLabel}
        >
          <CheckIcon className="h-4 w-4" />
        </button>
        <button
          type="button"
          onClick={cancel}
          disabled={saving}
          className={iconButton}
          aria-label={cancelLabel}
          title={cancelLabel}
        >
          <XMarkIcon className="h-4 w-4" />
        </button>
      </span>
    )
  }

  const shown = value?.trim() ? (
    <span className="text-zinc-900 dark:text-white">{value}</span>
  ) : (
    <span className="text-zinc-500 dark:text-zinc-400">
      {placeholder ?? '—'}
    </span>
  )

  if (!editable) {
    return (
      <span
        className={clsx('block min-w-0 break-words', textClassName, className)}
        data-testid={testId}
      >
        {shown}
      </span>
    )
  }

  return (
    <span
      className={clsx('group flex min-w-0 items-center gap-1', className)}
      data-testid={testId}
    >
      <button
        type="button"
        onClick={open}
        className={clsx(
          'min-w-0 cursor-text text-left break-words',
          textClassName,
        )}
        title={editLabel}
      >
        {shown}
      </button>
      <button
        type="button"
        onClick={open}
        className={clsx(
          iconButton,
          'opacity-60 group-hover:opacity-100 focus-visible:opacity-100',
        )}
        aria-label={editLabel}
        title={editLabel}
      >
        <PencilSquareIcon className="h-4 w-4" />
      </button>
    </span>
  )
}

export default InlineTextEdit
