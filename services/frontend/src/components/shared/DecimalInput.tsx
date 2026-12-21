'use client'

/**
 * A number field that writes decimals the way the page around it does:
 * "2,5" in German and French, "2.5" in English. A browser's number input
 * always shows "2.5" whatever the page language, so a grade table reading
 * "2,5 / 6" stood next to a field reading "2.5". This field shows the
 * page's decimal separator and accepts either one while typing.
 *
 * `value` is the number (NaN for an empty field); `onValueChange` gets the
 * typed number, NaN while the text is empty or no number. A form that keeps
 * no NaN (an empty score counts as 0) may answer NaN with another number:
 * while the field has focus and the typed text is no number, it keeps the
 * text as typed so the grader can clear the field, and on blur it shows the
 * number the form holds. Any other number the form holds (a clamped or
 * rounded score) replaces the text at once.
 */

import { useState } from 'react'

import { Input } from '@/components/shared/Input'

type InputProps = Omit<
  React.InputHTMLAttributes<HTMLInputElement>,
  'value' | 'onChange' | 'type'
>

interface Props extends InputProps {
  value: number
  onValueChange: (value: number) => void
  /** The page language ("de", "fr", "en"). */
  locale: string
}

/** The decimal separator of a page language. */
export function decimalSeparator(locale: string): string {
  return locale.startsWith('en') ? '.' : ','
}

/** `value` as the field shows it ("" for no number). */
export function formatDecimalInput(value: number, locale: string): string {
  return Number.isFinite(value)
    ? String(value).replace('.', decimalSeparator(locale))
    : ''
}

/** The number a person typed, with a comma or a dot; NaN for anything
 *  else, including an empty field. */
export function parseDecimalInput(text: string): number {
  const normalized = text.trim().replace(',', '.')
  if (!/^-?(\d+\.?\d*|\.\d+)$/.test(normalized)) return Number.NaN
  return Number(normalized)
}

export function DecimalInput({
  value,
  onValueChange,
  locale,
  onFocus,
  onBlur,
  ...rest
}: Props) {
  // The text as typed, with the value and language it stands for. A new
  // value from outside (a reset, another row) or another page language
  // replaces the text; the echo of what was just typed does not, so "2,"
  // stays while typing. While the field has focus and the typed text is no
  // number, the form's answer (0 for an empty score) does not replace it.
  const [shown, setShown] = useState(() => ({
    text: formatDecimalInput(value, locale),
    value,
    locale,
  }))
  const [focused, setFocused] = useState(false)
  if (
    locale !== shown.locale ||
    (!Object.is(value, shown.value) && !(focused && Number.isNaN(shown.value)))
  ) {
    setShown({ text: formatDecimalInput(value, locale), value, locale })
  }

  return (
    <Input
      {...rest}
      type="text"
      inputMode="decimal"
      autoComplete="off"
      value={shown.text}
      onChange={(e) => {
        const next = parseDecimalInput(e.target.value)
        setShown({ text: e.target.value, value: next, locale })
        onValueChange(next)
      }}
      onFocus={(e) => {
        setFocused(true)
        onFocus?.(e)
      }}
      onBlur={(e) => {
        setFocused(false)
        // The number the form holds, which can differ from the one typed.
        if (Number.isFinite(value))
          setShown({ text: formatDecimalInput(value, locale), value, locale })
        else setShown({ ...shown, value })
        onBlur?.(e)
      }}
    />
  )
}
