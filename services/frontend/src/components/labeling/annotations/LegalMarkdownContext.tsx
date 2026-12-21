/**
 * Legal Markdown Context
 *
 * Provides shared state for heading synchronization between
 * Gliederung (outline) and Loesung (solution) annotation fields.
 * Supports bidirectional real-time heading sync and field value management.
 *
 * Issue #1041: Gliederung and Loesung annotation fields
 */

'use client'

import {
  diffHeadings,
  generateMarkdownFromHeadings,
  hasBodyContent,
  mergeHeadingsIntoMarkdown,
} from '@/lib/utils/headingSyncUtils'
import {
  extractLegalHeadings,
  LegalHeading,
} from '@/lib/validation/legalOutlineValidator'
import React, {
  createContext,
  useCallback,
  useContext,
  useMemo,
  useRef,
  useState,
} from 'react'

export interface FieldRegistration {
  name: string
  type: 'gliederung' | 'loesung' | 'angabe' | 'notizen'
  linkedTo?: string
}

// Callback type for field value changes from sync
export type FieldValueChangeCallback = (
  fieldName: string,
  newValue: string,
) => void

export interface LegalMarkdownContextValue {
  // Heading synchronization
  headings: Map<string, LegalHeading[]>
  setHeadings: (fieldName: string, headings: LegalHeading[]) => void
  getHeadings: (fieldName: string) => LegalHeading[]

  // Field registration
  fields: Map<string, FieldRegistration>
  registerField: (registration: FieldRegistration) => void
  unregisterField: (name: string) => void
  getLinkedField: (name: string) => FieldRegistration | undefined

  // Modal navigation state
  activeModal: string | null
  setActiveModal: (fieldName: string | null) => void
  navigateToField: (fieldName: string) => void
  getNavigableFields: () => string[]

  // Field value management for bidirectional sync
  fieldValues: Map<string, string>
  setFieldValue: (fieldName: string, value: string) => void
  getFieldValue: (fieldName: string) => string

  // Sync operations
  syncHeadingsFromSource: (sourceFieldName: string) => void
  registerValueChangeCallback: (callback: FieldValueChangeCallback) => void
  unregisterValueChangeCallback: (callback: FieldValueChangeCallback) => void

  // Sync state
  lastSyncTimestamp: number
}

const LegalMarkdownContext = createContext<LegalMarkdownContextValue | null>(
  null,
)

interface LegalMarkdownProviderProps {
  children: React.ReactNode
}

export function LegalMarkdownProvider({
  children,
}: LegalMarkdownProviderProps) {
  const [headings, setHeadingsMap] = useState<Map<string, LegalHeading[]>>(
    new Map(),
  )
  const [fields, setFields] = useState<Map<string, FieldRegistration>>(
    new Map(),
  )
  const [activeModal, setActiveModal] = useState<string | null>(null)
  const [fieldValues, setFieldValuesMap] = useState<Map<string, string>>(
    new Map(),
  )
  const [lastSyncTimestamp, setLastSyncTimestamp] = useState<number>(0)

  // Store callbacks for notifying components of value changes
  const valueChangeCallbacksRef = useRef<Set<FieldValueChangeCallback>>(
    new Set(),
  )

  // Use refs to store current values for stable callbacks
  const fieldsRef = useRef(fields)
  const headingsRef = useRef(headings)
  const fieldValuesRef = useRef(fieldValues)
  fieldsRef.current = fields
  headingsRef.current = headings
  fieldValuesRef.current = fieldValues

  // Track, per field, whether it has ever held real body prose this session.
  // Once true it is never unset, so heading sync can't regenerate a field that
  // has written prose into a headings-only skeleton (Klausur data-loss fix).
  const fieldEverHadBodyRef = useRef<Map<string, boolean>>(new Map())

  // Track if we're currently syncing to prevent infinite loops
  const isSyncingRef = useRef(false)

  const setHeadings = useCallback(
    (fieldName: string, newHeadings: LegalHeading[]) => {
      // Update ref immediately so sync functions can access latest value
      const updated = new Map(headingsRef.current)
      updated.set(fieldName, newHeadings)
      headingsRef.current = updated

      // Also update state for re-renders
      setHeadingsMap(updated)
    },
    [],
  )

  const getHeadings = useCallback(
    (fieldName: string): LegalHeading[] => {
      return headingsRef.current.get(fieldName) || []
    },
    [], // Stable - uses ref
  )

  // Stable register function - updates ref immediately for sync access
  const registerField = useCallback((registration: FieldRegistration) => {
    // Update ref immediately so sync functions can access it
    const updated = new Map(fieldsRef.current)
    updated.set(registration.name, registration)
    fieldsRef.current = updated

    // Also update state for re-renders
    setFields(updated)
  }, [])

  // Stable unregister function - uses functional setState, no dependencies
  const unregisterField = useCallback((name: string) => {
    setFields((prev) => {
      const updated = new Map(prev)
      updated.delete(name)
      return updated
    })
    setHeadingsMap((prev) => {
      const updated = new Map(prev)
      updated.delete(name)
      return updated
    })
  }, [])

  const getLinkedField = useCallback(
    (name: string): FieldRegistration | undefined => {
      const field = fieldsRef.current.get(name)
      if (!field?.linkedTo) return undefined
      return fieldsRef.current.get(field.linkedTo)
    },
    [], // Stable - uses ref
  )

  const navigateToField = useCallback((fieldName: string) => {
    setActiveModal(fieldName)
  }, [])

  const getNavigableFields = useCallback((): string[] => {
    // Return fields in order: angabe > notizen > gliederung > loesung
    const angabeFields: string[] = []
    const notizenFields: string[] = []
    const gliederungFields: string[] = []
    const loesungFields: string[] = []

    fieldsRef.current.forEach((field, name) => {
      if (field.type === 'angabe') {
        angabeFields.push(name)
      } else if (field.type === 'notizen') {
        notizenFields.push(name)
      } else if (field.type === 'gliederung') {
        gliederungFields.push(name)
      } else if (field.type === 'loesung') {
        loesungFields.push(name)
      }
    })

    return [
      ...angabeFields,
      ...notizenFields,
      ...gliederungFields,
      ...loesungFields,
    ]
  }, []) // Stable - uses ref

  // Field value management
  const setFieldValue = useCallback((fieldName: string, value: string) => {
    // Update ref immediately so sync functions can access latest value
    const updated = new Map(fieldValuesRef.current)
    updated.set(fieldName, value)
    fieldValuesRef.current = updated

    // Remember (permanently, for this session) that this field has held body
    // prose. A headings-only value won't set this — so a bad sync write can't
    // mark the field as "had body" — but once a real solution is written, the
    // flag stays and guards against later headings-only regeneration.
    if (hasBodyContent(value)) {
      fieldEverHadBodyRef.current.set(fieldName, true)
    }

    // Also update state for re-renders
    setFieldValuesMap(updated)
  }, [])

  const getFieldValue = useCallback((fieldName: string): string => {
    return fieldValuesRef.current.get(fieldName) || ''
  }, [])

  // Register/unregister callbacks for value changes
  const registerValueChangeCallback = useCallback(
    (callback: FieldValueChangeCallback) => {
      valueChangeCallbacksRef.current.add(callback)
    },
    [],
  )

  const unregisterValueChangeCallback = useCallback(
    (callback: FieldValueChangeCallback) => {
      valueChangeCallbacksRef.current.delete(callback)
    },
    [],
  )

  // Notify all registered callbacks of a value change
  const notifyValueChange = useCallback(
    (fieldName: string, newValue: string) => {
      valueChangeCallbacksRef.current.forEach((callback) => {
        callback(fieldName, newValue)
      })
    },
    [],
  )

  // Sync headings from a source field to all linked fields
  const syncHeadingsFromSource = useCallback(
    (sourceFieldName: string) => {
      // Prevent infinite loops
      if (isSyncingRef.current) {
        return
      }
      isSyncingRef.current = true

      try {
        const sourceField = fieldsRef.current.get(sourceFieldName)
        if (!sourceField) {
          return
        }

        const sourceHeadings = headingsRef.current.get(sourceFieldName) || []

        // Find all fields that should be synced with this source
        fieldsRef.current.forEach((field, fieldName) => {
          if (fieldName === sourceFieldName) return

          // Sync Gliederung -> Lösung (Lösung is linked to Gliederung)
          if (field.type === 'loesung' && field.linkedTo === sourceFieldName) {
            const targetValue = fieldValuesRef.current.get(fieldName) || ''
            const targetHeadings = headingsRef.current.get(fieldName) || []

            // Check for added or modified headings using diff
            const diff = diffHeadings(targetHeadings, sourceHeadings)

            if (diff.added.length > 0 || diff.modified.length > 0) {
              const everHadBody =
                fieldEverHadBodyRef.current.get(fieldName) === true

              // Data-loss guard: this field has held written prose, but our cached
              // copy of its value reads empty (the cache can lag the live editor
              // during field navigation / remounts). Regenerating now would replace
              // the live prose with a headings-only skeleton, so skip the write
              // entirely; sync resumes the next time the field is edited with its
              // content present.
              if (everHadBody && !hasBodyContent(targetValue)) {
                return
              }

              let newValue: string
              if (!everHadBody && targetValue.trim() === '') {
                // Genuinely first-time-empty field - scaffold from the outline.
                newValue = generateMarkdownFromHeadings(sourceHeadings)
              } else {
                // Field has content - merge headings in place, preserving the body.
                newValue = mergeHeadingsIntoMarkdown(
                  targetValue,
                  sourceHeadings,
                  targetHeadings,
                )
              }

              // Update field value and notify
              setFieldValue(fieldName, newValue)
              notifyValueChange(fieldName, newValue)

              // Update headings for the target field
              const newHeadings = extractLegalHeadings(newValue)
              setHeadings(fieldName, newHeadings)
            }
          }

          // Sync Lösung -> Gliederung (reverse sync)
          if (
            sourceField.type === 'loesung' &&
            sourceField.linkedTo === fieldName
          ) {
            const targetValue = fieldValuesRef.current.get(fieldName) || ''
            const targetHeadings = headingsRef.current.get(fieldName) || []

            // Check for added or modified headings using diff
            const diff = diffHeadings(targetHeadings, sourceHeadings)

            if (diff.added.length > 0 || diff.modified.length > 0) {
              const everHadBody =
                fieldEverHadBodyRef.current.get(fieldName) === true

              // Data-loss guard (see forward branch above): never regenerate a
              // field that has held prose into a headings-only skeleton when the
              // cached value reads empty.
              if (everHadBody && !hasBodyContent(targetValue)) {
                return
              }

              let newValue: string
              if (!everHadBody && targetValue.trim() === '') {
                // Genuinely first-time-empty Gliederung - scaffold from Lösung headings.
                newValue = generateMarkdownFromHeadings(sourceHeadings)
              } else {
                // Field has content - merge headings in place, preserving the body.
                newValue = mergeHeadingsIntoMarkdown(
                  targetValue,
                  sourceHeadings,
                  targetHeadings,
                )
              }

              // Update field value and notify
              setFieldValue(fieldName, newValue)
              notifyValueChange(fieldName, newValue)

              // Update headings for the target field
              const newHeadings = extractLegalHeadings(newValue)
              setHeadings(fieldName, newHeadings)
            }
          }
        })

        setLastSyncTimestamp(Date.now())
      } catch (error) {
        console.error('[SYNC] Error:', error)
      } finally {
        isSyncingRef.current = false
      }
    },
    [setFieldValue, setHeadings, notifyValueChange],
  )

  // Memoize context value to prevent unnecessary re-renders
  const value = useMemo<LegalMarkdownContextValue>(
    () => ({
      headings,
      setHeadings,
      getHeadings,
      fields,
      registerField,
      unregisterField,
      getLinkedField,
      activeModal,
      setActiveModal,
      navigateToField,
      getNavigableFields,
      fieldValues,
      setFieldValue,
      getFieldValue,
      syncHeadingsFromSource,
      registerValueChangeCallback,
      unregisterValueChangeCallback,
      lastSyncTimestamp,
    }),
    [
      headings,
      setHeadings,
      getHeadings,
      fields,
      registerField,
      unregisterField,
      getLinkedField,
      activeModal,
      navigateToField,
      getNavigableFields,
      fieldValues,
      setFieldValue,
      getFieldValue,
      syncHeadingsFromSource,
      registerValueChangeCallback,
      unregisterValueChangeCallback,
      lastSyncTimestamp,
    ],
  )

  return (
    <LegalMarkdownContext.Provider value={value}>
      {children}
    </LegalMarkdownContext.Provider>
  )
}

/**
 * Hook to access the Legal Markdown context.
 * Throws an error if used outside of LegalMarkdownProvider.
 */
export function useLegalMarkdown(): LegalMarkdownContextValue {
  const context = useContext(LegalMarkdownContext)
  if (!context) {
    throw new Error(
      'useLegalMarkdown must be used within a LegalMarkdownProvider',
    )
  }
  return context
}

/**
 * Hook to safely access the Legal Markdown context.
 * Returns null if used outside of LegalMarkdownProvider.
 */
export function useLegalMarkdownSafe(): LegalMarkdownContextValue | null {
  return useContext(LegalMarkdownContext)
}
