/**
 * One self-saving settings section of the project page, on the platform's
 * shared auto-save (`@/components/shared/AutoSave`) and risk registry
 * (`@/components/shared/settingRisk`).
 *
 * The section shows `value`: its stored value, or the user's change while
 * that is not saved yet. `change(next)` applies a user change, asking first
 * when the change is risky (`riskChanges`); a cancelled change is never
 * applied, so only confirmed values are ever saved. The shared auto-save
 * then saves it (a moment later, or at once with `commit: true`), shows the
 * one "Gespeichert" toast with "Rückgängig", and an undo of a risky change
 * is confirmed the same way.
 *
 * `stored` is the value as the server last returned it: the section updates
 * it from each save's response, so after a save the section shows what the
 * server stored (normalized), not what was typed.
 */

'use client'

import { useAutoSave, type AutoSaveState } from '@/components/shared/AutoSave'
import {
  useGatedSettingChange,
  type SettingChange,
} from '@/components/shared/settingRisk'
import { useEffect, useRef, useState } from 'react'

/** The value the shared auto-save holds, with the baseline generation. */
interface Synced<T> {
  value: T
  sync: number
}

const same = (a: unknown, b: unknown) =>
  JSON.stringify(a ?? null) === JSON.stringify(b ?? null)

export interface UseSectionAutoSaveOptions<T> {
  /** The value as stored on the server. */
  stored: T
  /**
   * Persist a value. Report errors yourself (inline or toast) and throw so
   * the change stays unsaved. Never toast success.
   */
  save: (value: T) => Promise<void>
  /** The registered risky settings a change from one value to another touches. */
  riskChanges?: (from: T, to: T) => SettingChange[]
  /** A value this rejects is never saved; the section shows why inline. */
  isValid?: (value: T) => boolean
  delayMs?: number
  /** Off: never saves (read-only viewers). */
  enabled?: boolean
  /**
   * Ask only for the first risky change while the section is open: editors
   * of long lists (codes, thresholds) confirm once, not on every click.
   */
  askOnce?: boolean
}

export interface SectionAutoSave<T> extends AutoSaveState {
  /** What the section shows: the pending change, else the stored value. */
  value: T
  /**
   * Apply a user change, confirming it first when it is risky. `commit`
   * saves right away instead of after the usual delay (a finished edit:
   * blur, Enter). `onCancel` runs when the confirmation is cancelled.
   */
  change: (
    next: T,
    options?: { commit?: boolean; onCancel?: () => void },
  ) => void
  /** Drop the pending change: the section shows the stored value again. */
  discard: () => void
}

export function useSectionAutoSave<T>({
  stored,
  save,
  riskChanges,
  isValid,
  delayMs,
  enabled = true,
  askOnce = false,
}: UseSectionAutoSaveOptions<T>): SectionAutoSave<T> {
  const gate = useGatedSettingChange()
  // Boxed, so a pending value equal to null (e.g. "back to the default")
  // is still a pending change.
  const [pending, setPending] = useState<{ value: T } | null>(null)
  const pendingRef = useRef(pending)
  pendingRef.current = pending
  const value = pending ? pending.value : stored

  // The shared buffer keeps the value it sent as the saved one. The server
  // may store it normalized (a host added, a key lowercased), so once a save
  // has settled, `sync` moves the buffer's baseline to the stored value:
  // both sides change together, which leaves nothing to save and no second
  // toast.
  const [sync, setSync] = useState(0)
  const savedRef = useRef<{ submitted: { value: T } | null } | null>(null)
  const [saves, setSaves] = useState(0)
  const autoSave = useAutoSave<Synced<T>>({
    value: { value, sync },
    savedValue: { value: stored, sync },
    isValid: isValid ? (v) => isValid(v.value) : undefined,
    riskChanges: riskChanges
      ? (from, to) => riskChanges(from.value, to.value)
      : undefined,
    delayMs,
    enabled,
    save: async (next) => {
      const submitted = pendingRef.current
      await save(next.value)
      savedRef.current = { submitted }
      // Renders after the buffer has recorded this save (state updates
      // render in a later task than the save's own continuation).
      setSaves((n) => n + 1)
    },
    onUndo: (previous) => setPending({ value: previous.value }),
  })

  // Saved and settled: from now on the section shows the stored value (the
  // caller set it from the response), unless the user changed it meanwhile.
  useEffect(() => {
    if (!savedRef.current) return
    const { submitted } = savedRef.current
    savedRef.current = null
    setPending((current) => (current === submitted ? null : current))
    setSync((n) => n + 1)
  }, [saves])

  // Save once a committed change has rendered (the auto-save reads the
  // rendered value).
  const [commitRequest, setCommitRequest] = useState(0)
  const commitNow = autoSave.commit
  useEffect(() => {
    if (commitRequest > 0) void commitNow()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [commitRequest])

  const confirmedRef = useRef(false)
  const change: SectionAutoSave<T>['change'] = (next, options = {}) => {
    if (same(next, value)) return
    const apply = () => {
      setPending({ value: next })
      if (options.commit) setCommitRequest((n) => n + 1)
    }
    if (askOnce && confirmedRef.current) {
      apply()
      return
    }
    // Applied at once (nothing to confirm) or after the user confirmed.
    let asking = false
    gate(
      riskChanges ? riskChanges(value, next) : [],
      () => {
        if (asking) confirmedRef.current = true
        apply()
      },
      options.onCancel,
    )
    asking = true
  }

  return {
    ...autoSave,
    value,
    change,
    discard: () => setPending(null),
  }
}

/** The risk-registry change of one key between two values, if it differs. */
export function riskChange(
  key: string,
  from: unknown,
  to: unknown,
): SettingChange[] {
  return same(from, to) ? [] : [{ key, from, to }]
}
