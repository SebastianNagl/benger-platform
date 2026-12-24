'use client'

import { ArrowUpTrayIcon } from '@heroicons/react/24/outline'
import { useId, useRef, useState } from 'react'

import { Alert } from '@/components/shared/Alert'
import { Button } from '@/components/shared/Button'
import { Textarea } from '@/components/shared/Textarea'
import { useI18n } from '@/contexts/I18nContext'
import {
  extractTextErrorText,
  extractTextNotes,
} from '@/lib/api/extractTextErrors'
import { filesAPI } from '@/lib/api/files'

interface Props {
  label: string
  value: string
  onChange: (value: string) => void
  required?: boolean
  placeholder?: string
  rows?: number
  /** When true, an extraction over a non-blank field does NOT overwrite
   *  silently: a choice bar (Ersetzen / Anhängen / Verwerfen) appears first.
   *  Default false keeps the original replace-on-upload behavior. */
  confirmOverwrite?: boolean
}

/**
 * A labelled text field with BOTH a paste area and an "upload" button that
 * POSTs the chosen file to /api/files/extract-text and fills the field with
 * the extracted text. A refusal (an image-only PDF, a file too large or too
 * long) shows the catalog text of its code inline; Word formatting that
 * Markdown could not keep (merged table cells, list indentation) is listed
 * below the field.
 */
export function ExtractableTextField({
  label,
  value,
  onChange,
  required,
  placeholder,
  rows = 6,
  confirmOverwrite = false,
}: Props) {
  const { t } = useI18n()
  const fieldId = useId()
  const inputRef = useRef<HTMLInputElement>(null)
  const [uploading, setUploading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [notes, setNotes] = useState<{
    intro: string | null
    items: string[]
  }>({ intro: null, items: [] })
  // Extracted text held back while the user decides replace/append/discard
  // (confirmOverwrite mode with existing content only).
  const [pendingText, setPendingText] = useState<string | null>(null)

  const handleFile = async (file: File) => {
    setError(null)
    setNotes({ intro: null, items: [] })
    setPendingText(null)
    setUploading(true)
    try {
      const res = await filesAPI.extractText(file)
      if (confirmOverwrite && value.trim()) {
        setPendingText(res.text)
      } else {
        onChange(res.text)
      }
      setNotes(extractTextNotes(t, res))
    } catch (err) {
      setError(
        extractTextErrorText(t, err) || t('student.exam.extract.genericError'),
      )
    } finally {
      setUploading(false)
      if (inputRef.current) inputRef.current.value = ''
    }
  }

  return (
    <div className="space-y-1.5">
      <div className="flex items-center justify-between">
        <label
          htmlFor={fieldId}
          className="text-sm font-medium text-zinc-700 dark:text-zinc-300"
        >
          {label}
          {required && <span className="ml-0.5 text-red-500">*</span>}
        </label>
        <div className="flex items-center gap-2">
          {uploading && (
            <span
              className="inline-block h-4 w-4 animate-spin rounded-full border-2 border-zinc-300 border-t-emerald-500 dark:border-zinc-600 dark:border-t-emerald-400"
              role="status"
              aria-label={t('common.loading')}
            />
          )}
          <Button
            type="button"
            variant="outline"
            onClick={() => inputRef.current?.click()}
            disabled={uploading}
            className="gap-1.5 text-xs"
          >
            <ArrowUpTrayIcon className="h-4 w-4" />
            {t('student.exam.extract.upload')}
          </Button>
          <input
            ref={inputRef}
            type="file"
            accept=".docx,.pdf,.txt,.md,.markdown,application/pdf,application/vnd.openxmlformats-officedocument.wordprocessingml.document,text/plain,text/markdown"
            className="hidden"
            onChange={(e) => {
              const file = e.target.files?.[0]
              if (file) handleFile(file)
            }}
          />
        </div>
      </div>

      <Textarea
        id={fieldId}
        aria-required={required || undefined}
        value={value}
        onChange={(e) => onChange(e.target.value)}
        rows={rows}
        placeholder={placeholder}
      />

      {pendingText != null && (
        <div data-testid="extract-overwrite-choice">
          <Alert variant="warning">
            <div className="flex flex-wrap items-center gap-2">
              <span className="text-xs text-amber-800 dark:text-amber-300">
                {t('student.exam.extract.pendingHint')}
              </span>
              <Button
                type="button"
                variant="outline"
                className="text-xs"
                onClick={() => {
                  onChange(pendingText)
                  setPendingText(null)
                }}
              >
                {t('student.exam.extract.replace')}
              </Button>
              <Button
                type="button"
                variant="outline"
                className="text-xs"
                onClick={() => {
                  onChange(`${value}\n\n${pendingText}`)
                  setPendingText(null)
                }}
              >
                {t('student.exam.extract.append')}
              </Button>
              <Button
                type="button"
                variant="outline"
                className="text-xs"
                onClick={() => setPendingText(null)}
              >
                {t('student.exam.extract.discard')}
              </Button>
            </div>
          </Alert>
        </div>
      )}

      <p className="text-xs text-zinc-400 dark:text-zinc-500">
        {t('student.exam.extract.formats')}{' '}
        {t('student.exam.extract.supportedFormats')}
      </p>

      {error && (
        <p className="text-xs font-medium text-red-600 dark:text-red-400">
          {error}
        </p>
      )}
      {notes.items.length > 0 && (
        <div data-testid="extract-notes">
          {notes.intro && (
            <p className="text-xs text-amber-600 dark:text-amber-400">
              {notes.intro}
            </p>
          )}
          {/* The items carry the colour: the dark theme's base style colours
              every list item (and its marker) zinc. */}
          <ul className="list-inside list-disc text-xs">
            {notes.items.map((w, i) => (
              <li
                key={i}
                className="text-amber-600 marker:text-amber-600 dark:text-amber-400 dark:marker:text-amber-400"
              >
                {w}
              </li>
            ))}
          </ul>
        </div>
      )}
    </div>
  )
}

export default ExtractableTextField
