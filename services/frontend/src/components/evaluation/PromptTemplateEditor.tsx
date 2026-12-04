'use client'

import { Alert } from '@/components/shared/Alert'
import { Button } from '@/components/shared/Button'
import { Textarea } from '@/components/shared/Textarea'
import { useI18n } from '@/contexts/I18nContext'
import { useCallback, useMemo, useRef } from 'react'

interface PromptTemplateEditorProps {
  value: string
  onChange: (template: string) => void
  /**
   * Variables known to be available for substitution. The component
   * shows pills for these; clicking inserts `{{name}}` at the cursor.
   * Variables detected in the textarea but absent from this list are
   * surfaced as a warning ("not yet mapped").
   */
  knownVariables: string[]
  /**
   * Dimension keys from custom_criteria. Used to detect when the user
   * has authored a prompt that asks the judge to score dimensions
   * inline (we can't auto-validate the prompt's semantics, but we can
   * sanity-check that every dimension key is mentioned somewhere).
   */
  dimensionKeys?: string[]
  placeholder?: string
}

const PLACEHOLDER_REGEX = /\{\{(\w+)\}\}|\{(\w+)\}/g

export function PromptTemplateEditor({
  value,
  onChange,
  knownVariables,
  dimensionKeys = [],
  placeholder,
}: PromptTemplateEditorProps) {
  const { t } = useI18n()
  const textareaRef = useRef<HTMLTextAreaElement>(null)

  const detectedVariables = useMemo(() => {
    const found = new Set<string>()
    const re = new RegExp(PLACEHOLDER_REGEX.source, 'g')
    let m: RegExpExecArray | null
    while ((m = re.exec(value || '')) !== null) {
      found.add(m[1] || m[2])
    }
    return Array.from(found)
  }, [value])

  const unmappedVariables = detectedVariables.filter(
    (v) => !knownVariables.includes(v),
  )
  const missingDimensions = dimensionKeys.filter(
    (k) => !(value || '').includes(k),
  )

  const insertAtCursor = useCallback(
    (snippet: string) => {
      const ta = textareaRef.current
      if (!ta) {
        onChange((value || '') + snippet)
        return
      }
      const start = ta.selectionStart ?? value.length
      const end = ta.selectionEnd ?? value.length
      const next =
        (value || '').slice(0, start) + snippet + (value || '').slice(end)
      onChange(next)
      requestAnimationFrame(() => {
        ta.focus()
        const cursor = start + snippet.length
        ta.setSelectionRange(cursor, cursor)
      })
    },
    [onChange, value],
  )

  return (
    <div className="space-y-2">
      <label className="block text-xs font-medium text-zinc-700 dark:text-zinc-300">
        {t('evaluationBuilder.parameters.customPromptTemplate')}
      </label>

      <Textarea
        ref={textareaRef}
        value={value || ''}
        onChange={(e) => onChange(e.target.value)}
        placeholder={
          placeholder ||
          t('evaluationBuilder.parameters.promptTemplatePlaceholder')
        }
        rows={14}
        spellCheck={false}
        className="font-mono text-xs leading-relaxed sm:text-xs"
      />

      <div className="flex flex-wrap gap-2">
        <span className="text-xs text-zinc-500 dark:text-zinc-400">
          {t('evaluationBuilder.parameters.insertVariable')}:
        </span>
        {knownVariables.map((name) => {
          const used = detectedVariables.includes(name)
          return (
            <Button
              key={name}
              type="button"
              variant={used ? 'filled' : 'outline'}
              onClick={() => insertAtCursor(`{{${name}}}`)}
              className="text-xs"
              title={
                used
                  ? t('evaluationBuilder.parameters.variableInUse')
                  : t('evaluationBuilder.parameters.variableAvailable')
              }
            >
              {used ? '✓ ' : ''}
              {`{{${name}}}`}
            </Button>
          )
        })}
      </div>

      {unmappedVariables.length > 0 && (
        <Alert variant="warning">
          <p className="text-xs text-amber-800 dark:text-amber-200">
            {t('evaluationBuilder.parameters.unmappedVariables')}:{' '}
            <code className="font-mono">{unmappedVariables.join(', ')}</code>.{' '}
            {t('evaluationBuilder.parameters.unmappedVariablesHint')}
          </p>
        </Alert>
      )}

      {missingDimensions.length > 0 && (
        <Alert variant="warning">
          <p className="text-xs text-amber-800 dark:text-amber-200">
            {t('evaluationBuilder.parameters.missingDimensions')}:{' '}
            <code className="font-mono">{missingDimensions.join(', ')}</code>.{' '}
            {t('evaluationBuilder.parameters.missingDimensionsHint')}
          </p>
        </Alert>
      )}
    </div>
  )
}
