/**
 * The generation prompts of a project (prompt structures), for the Prompts
 * card: one collapsible entry per structure that shows its system and
 * instruction prompt, whether the generation uses it, and edits the prompt
 * texts in place. The JSON dialog stays for adding a structure and for
 * what the inline editor does not cover (field mappings, answer format).
 * Issue #762: Support for multiple prompt structures per project
 */

'use client'

import { GenerationStructureEditor } from '@/components/projects/GenerationStructureEditor'
import { PromptText } from '@/components/projects/PromptText'
import { SubSection } from '@/components/projects/SubSection'
import { Alert } from '@/components/shared/Alert'
import { Badge } from '@/components/shared/Badge'
import { Button } from '@/components/shared/Button'
import { Checkbox } from '@/components/shared/Checkbox'
import { Collapsible } from '@/components/shared/Collapsible'
import { Input } from '@/components/shared/Input'
import { Label } from '@/components/shared/Label'
import { TaskFieldReferencePanel } from '@/components/shared/TaskFieldReferencePanel'
import { Textarea } from '@/components/shared/Textarea'
import { useI18n } from '@/contexts/I18nContext'
import { CloseOnEscape } from '@/hooks/useEscapeKey'
import { apiClient } from '@/lib/api/client'
import { useFeatureFlag } from '@/lib/featureFlags'
import { VARIANT_EXPERIMENTS } from '@/lib/featureFlags/platformFlags'
import { logger } from '@/lib/utils/logger'
import { PlusIcon, XMarkIcon } from '@heroicons/react/24/outline'
import { useCallback, useEffect, useRef, useState } from 'react'

interface PromptStructure {
  key: string
  name: string
  description?: string
  system_prompt: string | object
  instruction_prompt: string | object
  evaluation_prompt?: string | object | null
  exclude_from_generation?: boolean
  // Answer-format options (as generation uses them) and the read-only text
  // a generation appends to the user prompt (null: nothing is appended).
  append_schema_instruction?: boolean
  structured_output?: 'auto' | 'off'
  format_retry?: { message: string } | null
  answer_schema?: Record<string, unknown> | null
  refusal_heuristic?: {
    pattern: string
    flags?: string
    window?: number
  } | null
  schema_instruction_preview?: string | null
}

/** The answer-format options a structure's JSON configuration may carry;
 * the editor round-trips them, so editing a prompt never drops them. */
const ANSWER_FORMAT_KEYS = [
  'append_schema_instruction',
  'structured_output',
  'format_retry',
  'answer_schema',
  'refusal_heuristic',
] as const

/** The text of a prompt the inline editor can change: a plain string, or
 * the `template` of a template prompt (its `fields` stay as they are).
 * null: only the JSON dialog edits it. */
function editableText(value: unknown): string | null {
  if (typeof value === 'string') return value
  if (
    value &&
    typeof value === 'object' &&
    !Array.isArray(value) &&
    typeof (value as { template?: unknown }).template === 'string'
  ) {
    return (value as { template: string }).template
  }
  return null
}

/** What the list shows of a prompt: the text of a plain or template
 * prompt (the fields it fills in are listed under it), other shapes as
 * JSON. */
function promptForReading(value: unknown): unknown {
  return editableText(value) ?? value
}

/** Whether a prompt has content: a non-blank text, or any other shape
 * (which only the JSON dialog edits). */
function hasPrompt(value: unknown): boolean {
  const text = editableText(value)
  return text === null ? value != null : text.trim() !== ''
}

/** The prompt with its text replaced (see `editableText`). */
function withEditedText(value: unknown, text: string): string | object {
  if (typeof value === 'string') return text
  return { ...(value as object), template: text }
}

/** One prompt of the inline editor: a textarea when its text is editable in
 * place, else the prompt read-only. */
function InlinePromptField({
  id,
  label,
  value,
  draft,
  onDraftChange,
}: {
  id: string
  label: string
  value: unknown
  draft: string | null
  onDraftChange: (text: string) => void
}) {
  if (draft === null)
    return <PromptText label={label} value={promptForReading(value)} />
  return (
    <div>
      <Label htmlFor={id}>{label}</Label>
      <Textarea
        id={id}
        value={draft}
        onChange={(e) => onDraftChange(e.target.value)}
        rows={Math.min(14, Math.max(3, draft.split('\n').length + 1))}
        className="mt-1 font-mono text-xs"
      />
    </div>
  )
}

interface PromptStructuresManagerProps {
  projectId: string
  onStructuresChange?: () => void
  /** Viewers without edit rights see the structures and their prompts but
   * no add / edit / delete / activate controls. */
  readOnly?: boolean
}

export function PromptStructuresManager({
  projectId,
  onStructuresChange,
  readOnly = false,
}: PromptStructuresManagerProps) {
  const { t } = useI18n()
  // Read t through a ref so a locale or catalog change does not refetch the
  // structures (t gets a new identity on each of those changes).
  const tRef = useRef(t)
  tRef.current = t
  // The answer-format options belong to the variant_experiments flag: off,
  // the editor neither shows nor sends them (the API ignores them too).
  const answerFormat = useFeatureFlag(VARIANT_EXPERIMENTS)
  const [structures, setStructures] = useState<Record<string, PromptStructure>>(
    {},
  )
  const [activeStructures, setActiveStructures] = useState<string[]>([])
  const [loading, setLoading] = useState(true)
  // Only the first load replaces the list with the loading line; a refetch
  // after a save keeps the open entries open.
  const [loadedOnce, setLoadedOnce] = useState(false)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [expanded, setExpanded] = useState(false)
  // The structure whose prompts are edited in place (null text: that
  // prompt is not editable in place).
  const [inlineEdit, setInlineEdit] = useState<{
    key: string
    system: string | null
    instruction: string | null
  } | null>(null)
  const [inlineError, setInlineError] = useState<string | null>(null)

  // Modal state
  const [showModal, setShowModal] = useState(false)
  const [editingKey, setEditingKey] = useState<string | null>(null)
  const [modalData, setModalData] = useState<{
    key: string
    name: string
    description: string
    config: string
  }>({
    key: '',
    name: '',
    description: '',
    config: '',
  })
  const [modalError, setModalError] = useState<string | null>(null)

  // Delete confirmation
  const [deletingKey, setDeletingKey] = useState<string | null>(null)

  const fetchStructures = useCallback(async () => {
    setLoading(true)
    setError(null)
    try {
      // Fetch structures
      const structuresData = await apiClient.get(
        `/projects/${projectId}/generation-config/structures`,
      )
      setStructures(structuresData || {})

      // Fetch active structures from project
      const project = await apiClient.getProject(projectId)
      const activeKeys =
        project?.generation_config?.selected_configuration?.active_structures ||
        []
      setActiveStructures(activeKeys)
    } catch (err) {
      console.error('Failed to fetch prompt structures:', err)
      setError(tRef.current('projects.promptStructures.loadFailed'))
      setStructures({})
      setActiveStructures([])
    } finally {
      setLoading(false)
      setLoadedOnce(true)
    }
  }, [projectId])

  // Fetch structures on mount
  useEffect(() => {
    fetchStructures()
  }, [fetchStructures])

  const handleToggleActive = async (key: string) => {
    const newActiveStructures = activeStructures.includes(key)
      ? activeStructures.filter((k) => k !== key)
      : [...activeStructures, key]

    setActiveStructures(newActiveStructures)

    try {
      await apiClient.put(
        `/projects/${projectId}/generation-config/structures`,
        newActiveStructures,
      )
      if (onStructuresChange) {
        onStructuresChange()
      }
    } catch (err) {
      console.error('Failed to update active structures:', err)
      setError(t('projects.promptStructures.updateFailed'))
      // Revert on error
      setActiveStructures(activeStructures)
    }
  }

  const openAddModal = () => {
    setEditingKey(null)
    setModalData({
      key: '',
      name: '',
      description: '',
      config: '',
    })
    setModalError(null)
    setShowModal(true)
  }

  const openEditModal = (key: string, structure: PromptStructure) => {
    setEditingKey(key)
    setModalData({
      key,
      name: structure.name,
      description: structure.description || '',
      config: JSON.stringify(
        {
          system_prompt: structure.system_prompt,
          instruction_prompt: structure.instruction_prompt,
          evaluation_prompt: structure.evaluation_prompt,
          // The two switches are always shown so their current value is
          // visible; the optional blocks only when set.
          ...(answerFormat
            ? {
                append_schema_instruction:
                  structure.append_schema_instruction ?? true,
                structured_output: structure.structured_output ?? 'auto',
                ...Object.fromEntries(
                  (
                    [
                      'format_retry',
                      'answer_schema',
                      'refusal_heuristic',
                    ] as const
                  )
                    .filter((k) => structure[k] != null)
                    .map((k) => [k, structure[k]]),
                ),
              }
            : {}),
        },
        null,
        2,
      ),
    })
    setModalError(null)
    setShowModal(true)
  }

  const validateStructureKey = (key: string): string | null => {
    if (!key || key.length < 1 || key.length > 50) {
      return t('projects.promptStructures.keyLengthError')
    }
    if (!/^[a-zA-Z0-9_-]+$/.test(key)) {
      return t('projects.promptStructures.keyCharacterError')
    }
    if (!editingKey && structures[key]) {
      return t('projects.promptStructures.keyExistsError')
    }
    return null
  }

  const handleSaveModal = async () => {
    logger.debug('handleSaveModal called')
    logger.debug('modalData:', modalData)
    setModalError(null)

    // Validate inputs
    if (!modalData.name.trim()) {
      logger.debug('Validation failed: Name is required')
      setModalError(t('projects.promptStructures.nameRequired'))
      return
    }

    if (!editingKey) {
      const keyError = validateStructureKey(modalData.key)
      if (keyError) {
        logger.debug('Validation failed: Key error:', keyError)
        setModalError(keyError)
        return
      }
    }

    if (!modalData.config.trim()) {
      logger.debug('Validation failed: Config is required')
      setModalError(t('projects.promptStructures.configRequired'))
      return
    }

    // Parse and validate config
    let parsedConfig: any
    try {
      parsedConfig = JSON.parse(modalData.config)
    } catch (err) {
      logger.debug('Validation failed: Invalid JSON')
      setModalError(t('projects.promptStructures.invalidJson'))
      return
    }

    if (!parsedConfig.system_prompt && !parsedConfig.instruction_prompt) {
      logger.debug('Validation failed: No prompts defined')
      setModalError(t('projects.promptStructures.missingPrompts'))
      return
    }

    logger.debug('Validation passed, saving...')
    setSaving(true)
    try {
      const key = editingKey || modalData.key
      const structureData = {
        name: modalData.name,
        description: modalData.description || undefined,
        system_prompt: parsedConfig.system_prompt,
        instruction_prompt: parsedConfig.instruction_prompt,
        evaluation_prompt: parsedConfig.evaluation_prompt || null,
        // The PUT replaces the structure: keep the flag the editor does not
        // show, and send the answer-format options of the configuration.
        exclude_from_generation: editingKey
          ? (structures[editingKey]?.exclude_from_generation ?? false)
          : false,
        ...(answerFormat
          ? Object.fromEntries(
              ANSWER_FORMAT_KEYS.filter((k) => k in parsedConfig).map((k) => [
                k,
                parsedConfig[k],
              ]),
            )
          : {}),
      }

      logger.debug('Calling API with:', key, structureData)
      await apiClient.put(
        `/projects/${projectId}/generation-config/structures/${key}`,
        structureData,
      )

      // Refresh structures
      await fetchStructures()

      setShowModal(false)
      if (onStructuresChange) {
        onStructuresChange()
      }
      logger.debug('Save successful')
    } catch (err: any) {
      console.error('Failed to save structure:', err)
      setModalError(
        err?.detail ||
          err?.message ||
          t('projects.promptStructures.saveFailed'),
      )
    } finally {
      setSaving(false)
    }
  }

  /** The PUT body of a stored structure: the PUT replaces the structure, so
   * it keeps the flag and the answer-format options it does not change. */
  const structurePayload = (structure: PromptStructure) => ({
    name: structure.name,
    description: structure.description || undefined,
    system_prompt: structure.system_prompt,
    instruction_prompt: structure.instruction_prompt,
    evaluation_prompt: structure.evaluation_prompt || null,
    exclude_from_generation: structure.exclude_from_generation ?? false,
    ...(answerFormat
      ? Object.fromEntries(
          ANSWER_FORMAT_KEYS.filter((k) => structure[k] != null).map((k) => [
            k,
            structure[k],
          ]),
        )
      : {}),
  })

  const startInlineEdit = (key: string, structure: PromptStructure) => {
    setInlineError(null)
    setInlineEdit({
      key,
      system: editableText(structure.system_prompt),
      instruction: editableText(structure.instruction_prompt),
    })
  }

  const handleSaveInline = async (key: string) => {
    if (!inlineEdit || inlineEdit.key !== key) return
    const structure = structures[key]
    const system =
      inlineEdit.system === null
        ? structure.system_prompt
        : withEditedText(structure.system_prompt, inlineEdit.system)
    const instruction =
      inlineEdit.instruction === null
        ? structure.instruction_prompt
        : withEditedText(structure.instruction_prompt, inlineEdit.instruction)
    if (!hasPrompt(system) && !hasPrompt(instruction)) {
      setInlineError(t('projects.promptStructures.missingPrompts'))
      return
    }
    setSaving(true)
    setInlineError(null)
    try {
      await apiClient.put(
        `/projects/${projectId}/generation-config/structures/${key}`,
        structurePayload({
          ...structure,
          system_prompt: system,
          instruction_prompt: instruction,
        }),
      )
      await fetchStructures()
      setInlineEdit(null)
      onStructuresChange?.()
    } catch (err: any) {
      setInlineError(
        err?.detail ||
          err?.message ||
          t('projects.promptStructures.saveFailed'),
      )
    } finally {
      setSaving(false)
    }
  }

  const handleDelete = async (key: string) => {
    setSaving(true)
    try {
      await apiClient.delete(
        `/projects/${projectId}/generation-config/structures/${key}`,
      )

      // Refresh structures
      await fetchStructures()

      setDeletingKey(null)
      if (onStructuresChange) {
        onStructuresChange()
      }
    } catch (err) {
      console.error('Failed to delete structure:', err)
      setError(t('projects.promptStructures.deleteFailed'))
    } finally {
      setSaving(false)
    }
  }

  // Extract field references from a structure
  const extractFieldReferences = (structure: PromptStructure): string[] => {
    const refs: string[] = []

    const extract = (value: any) => {
      if (typeof value === 'string' && value.startsWith('$')) {
        refs.push(value.substring(1))
      } else if (typeof value === 'object' && value !== null) {
        Object.values(value).forEach(extract)
      }
    }

    extract(structure.system_prompt)
    extract(structure.instruction_prompt)
    if (structure.evaluation_prompt) {
      extract(structure.evaluation_prompt)
    }

    return [...new Set(refs)] // Remove duplicates
  }

  const structureKeys = Object.keys(structures)
  const activeCount = activeStructures.length
  const totalCount = structureKeys.length

  if (loading && !loadedOnce) {
    return (
      <div className="flex items-center justify-center py-8">
        <div className="text-sm text-zinc-600 dark:text-zinc-400">
          {t('project.promptStructures.loadingStructures')}
        </div>
      </div>
    )
  }

  return (
    <>
      <SubSection
        title={t('project.prompts.generation.title')}
        badge={
          totalCount === 0
            ? t('project.prompts.generation.none')
            : t('project.prompts.generation.usedStatus', {
                active: activeCount,
                total: totalCount,
              })
        }
        expanded={expanded}
        onExpandedChange={setExpanded}
        actions={
          readOnly ? undefined : (
            <Button
              onClick={openAddModal}
              variant="outline"
              className="text-sm"
            >
              <PlusIcon className="mr-2 h-4 w-4" />
              {t('project.prompts.generation.add')}
            </Button>
          )
        }
      >
        <>
          {error && (
            <Alert variant="error">
              <p className="text-sm text-red-800 dark:text-red-200">{error}</p>
            </Alert>
          )}

          {totalCount === 0 ? (
            <div className="py-8 text-center">
              <p className="mb-4 text-zinc-600 dark:text-zinc-400">
                {readOnly
                  ? t('project.prompts.noStructures')
                  : t('project.promptStructures.noStructuresYet')}
              </p>
              {!readOnly && (
                <Button onClick={openAddModal} variant="outline">
                  <PlusIcon className="mr-2 h-4 w-4" />
                  {t('project.promptStructures.createFirstStructure')}
                </Button>
              )}
            </div>
          ) : (
            <div className="space-y-3">
              {structureKeys.map((key) => {
                const structure = structures[key]
                const isActive = activeStructures.includes(key)
                const fieldRefs = extractFieldReferences(structure)
                const editing = inlineEdit?.key === key ? inlineEdit : null
                const editableInPlace =
                  editableText(structure.system_prompt) !== null ||
                  editableText(structure.instruction_prompt) !== null

                return (
                  <Collapsible
                    key={key}
                    title={structure.name}
                    badge={
                      isActive
                        ? t('project.prompts.generation.used')
                        : undefined
                    }
                    description={structure.description || undefined}
                    bodyClassName="space-y-3"
                    data-testid={`prompt-structure-${key}`}
                  >
                    {!readOnly && (
                      <Checkbox
                        id={`prompt-structure-active-${key}`}
                        label={t('project.prompts.generation.useForGeneration')}
                        checked={isActive}
                        onChange={() => handleToggleActive(key)}
                      />
                    )}

                    {editing ? (
                      <div
                        className="space-y-3"
                        data-testid={`prompt-structure-editor-${key}`}
                      >
                        <InlinePromptField
                          id={`prompt-structure-system-${key}`}
                          label={t('generation.prompts.system')}
                          value={structure.system_prompt}
                          draft={editing.system}
                          onDraftChange={(system) =>
                            setInlineEdit({ ...editing, system })
                          }
                        />
                        <InlinePromptField
                          id={`prompt-structure-instruction-${key}`}
                          label={t('generation.prompts.instruction')}
                          value={structure.instruction_prompt}
                          draft={editing.instruction}
                          onDraftChange={(instruction) =>
                            setInlineEdit({ ...editing, instruction })
                          }
                        />
                        <p className="text-xs text-zinc-500 dark:text-zinc-400">
                          {t('project.prompts.generation.editHint')}
                        </p>
                        {inlineError && (
                          <Alert variant="error">
                            <p className="text-sm text-red-800 dark:text-red-200">
                              {inlineError}
                            </p>
                          </Alert>
                        )}
                        <div className="flex flex-wrap gap-2">
                          <Button
                            className="text-xs"
                            onClick={() => handleSaveInline(key)}
                            disabled={saving}
                          >
                            {saving
                              ? t('project.promptStructures.saving')
                              : t('project.prompts.generation.save')}
                          </Button>
                          <Button
                            variant="outline"
                            className="text-xs"
                            onClick={() => {
                              setInlineEdit(null)
                              setInlineError(null)
                            }}
                            disabled={saving}
                          >
                            {t('project.promptStructures.cancel')}
                          </Button>
                        </div>
                      </div>
                    ) : (
                      <div
                        className="space-y-3"
                        data-testid={`prompt-structure-texts-${key}`}
                      >
                        <PromptText
                          label={t('generation.prompts.system')}
                          value={promptForReading(structure.system_prompt)}
                        />
                        <PromptText
                          label={t('generation.prompts.instruction')}
                          value={promptForReading(structure.instruction_prompt)}
                        />
                        {answerFormat &&
                        structure.schema_instruction_preview ? (
                          <PromptText
                            label={t(
                              'project.promptStructures.format.appendedText',
                            )}
                            value={structure.schema_instruction_preview}
                          />
                        ) : null}
                        {answerFormat && structure.format_retry ? (
                          <PromptText
                            label={t(
                              'project.promptStructures.format.retryMessage',
                            )}
                            value={structure.format_retry.message}
                          />
                        ) : null}
                        {structure.evaluation_prompt ? (
                          <PromptText
                            label={t('project.prompts.evaluation.prompt')}
                            value={structure.evaluation_prompt}
                          />
                        ) : null}
                      </div>
                    )}

                    {fieldRefs.length > 0 && (
                      <p className="text-xs text-zinc-500 dark:text-zinc-400">
                        {t('project.prompts.generation.fields', {
                          fields: fieldRefs.join(', '),
                        })}
                      </p>
                    )}

                    {answerFormat && (
                      <div
                        className="flex flex-wrap gap-1"
                        data-testid={`prompt-structure-format-${key}`}
                      >
                        <Badge variant="secondary">
                          {structure.schema_instruction_preview
                            ? t(
                                'project.promptStructures.format.instructionAppended',
                              )
                            : t(
                                'project.promptStructures.format.instructionNotAppended',
                              )}
                        </Badge>
                        <Badge variant="secondary">
                          {structure.structured_output === 'off'
                            ? t('project.promptStructures.format.structuredOff')
                            : t(
                                'project.promptStructures.format.structuredAuto',
                              )}
                        </Badge>
                        {structure.format_retry && (
                          <Badge variant="secondary">
                            {t('project.promptStructures.format.retry')}
                          </Badge>
                        )}
                        {structure.answer_schema && (
                          <Badge variant="secondary">
                            {t('project.promptStructures.format.answerKeys')}
                          </Badge>
                        )}
                        {structure.refusal_heuristic && (
                          <Badge variant="secondary">
                            {t(
                              'project.promptStructures.format.refusalHeuristic',
                            )}
                          </Badge>
                        )}
                      </div>
                    )}

                    {!readOnly && !editing && (
                      <div className="flex flex-wrap gap-2">
                        {editableInPlace && (
                          <Button
                            variant="outline"
                            className="text-xs"
                            onClick={() => startInlineEdit(key, structure)}
                          >
                            {t('project.prompts.generation.edit')}
                          </Button>
                        )}
                        <Button
                          variant="outline"
                          className="text-xs"
                          onClick={() => openEditModal(key, structure)}
                        >
                          {t('project.prompts.generation.editAdvanced')}
                        </Button>
                        <Button
                          variant="danger"
                          className="text-xs"
                          onClick={() => setDeletingKey(key)}
                        >
                          {t('project.promptStructures.delete')}
                        </Button>
                      </div>
                    )}
                  </Collapsible>
                )
              })}
            </div>
          )}
        </>
      </SubSection>

      {/* Add/Edit Modal */}
      {showModal && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/30 p-4 dark:bg-black/50">
          <div className="max-h-[90vh] w-full max-w-4xl overflow-y-auto rounded-2xl bg-white p-6 shadow-xl dark:bg-zinc-800">
            <div className="mb-4 flex items-center justify-between">
              <h3 className="text-lg font-semibold text-zinc-900 dark:text-white">
                {editingKey
                  ? t('project.promptStructures.editPromptStructure')
                  : t('project.promptStructures.addPromptStructure')}
              </h3>
              <Button
                onClick={() => setShowModal(false)}
                variant="outline"
                className="text-sm"
              >
                <XMarkIcon className="h-4 w-4" />
              </Button>
            </div>

            <div className="space-y-4">
              {/* Key input (only for new structures) */}
              {!editingKey && (
                <div>
                  <Label htmlFor="structure-key">
                    {t('project.promptStructures.structureKey')}
                  </Label>
                  <Input
                    id="structure-key"
                    value={modalData.key}
                    onChange={(e) =>
                      setModalData({ ...modalData, key: e.target.value })
                    }
                    placeholder={t(
                      'project.promptStructures.structureKeyPlaceholder',
                    )}
                    className="mt-1"
                  />
                  <p className="mt-1 text-xs text-zinc-500 dark:text-zinc-400">
                    {t('project.promptStructures.structureKeyHelp')}
                  </p>
                </div>
              )}

              {/* Name input */}
              <div>
                <Label htmlFor="structure-name">
                  {t('project.promptStructures.name')}
                </Label>
                <Input
                  id="structure-name"
                  value={modalData.name}
                  onChange={(e) =>
                    setModalData({ ...modalData, name: e.target.value })
                  }
                  placeholder={t('project.promptStructures.namePlaceholder')}
                  className="mt-1"
                />
              </div>

              {/* Description input */}
              <div>
                <Label htmlFor="structure-description">
                  {t('project.promptStructures.description')}
                </Label>
                <Textarea
                  id="structure-description"
                  value={modalData.description}
                  onChange={(e) =>
                    setModalData({ ...modalData, description: e.target.value })
                  }
                  placeholder={t(
                    'project.promptStructures.descriptionPlaceholder',
                  )}
                  rows={2}
                  className="mt-1"
                />
              </div>

              {/* Available task fields reference */}
              <TaskFieldReferencePanel
                projectId={projectId}
                defaultExpanded={false}
                description={t('project.promptStructures.fieldReferenceHelp')}
              />

              {/* Structure configuration */}
              <div>
                <Label htmlFor="structure-config">
                  {t('project.promptStructures.structureConfiguration')}
                </Label>
                <p className="mb-2 text-xs text-zinc-500 dark:text-zinc-400">
                  {t(
                    answerFormat
                      ? 'project.promptStructures.structureConfigHelpAnswerFormat'
                      : 'project.promptStructures.structureConfigHelp',
                  )}
                </p>
                <GenerationStructureEditor
                  initialConfig={modalData.config}
                  onChange={(config) => {
                    logger.debug(
                      'Editor onChange called with config length:',
                      config.length,
                    )
                    setModalData({ ...modalData, config })
                  }}
                  onSave={(config) => {
                    logger.debug('Editor onSave called with config:', config)
                    setModalData({ ...modalData, config })
                  }}
                  onCancel={() => {
                    // Just update the internal state without closing modal
                  }}
                  showActionButtons={false}
                />
              </div>

              {modalError && (
                <Alert variant="error">
                  <p className="text-sm text-red-800 dark:text-red-200">
                    {modalError}
                  </p>
                </Alert>
              )}

              <div className="flex justify-end space-x-3 border-t border-zinc-200 pt-4 dark:border-zinc-700">
                <Button
                  onClick={() => {
                    logger.debug('Cancel button clicked')
                    setShowModal(false)
                  }}
                  variant="outline"
                  disabled={saving}
                >
                  {t('project.promptStructures.cancel')}
                </Button>
                <Button
                  onClick={() => {
                    logger.debug('Create Structure button clicked')
                    handleSaveModal()
                  }}
                  disabled={saving}
                >
                  {saving
                    ? t('project.promptStructures.saving')
                    : editingKey
                      ? t('project.promptStructures.updateStructure')
                      : t('project.promptStructures.createStructure')}
                </Button>
              </div>
            </div>
          </div>
        </div>
      )}

      {/* Delete Confirmation Modal */}
      {deletingKey && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/30 p-4 dark:bg-black/50">
          <CloseOnEscape
            onEscape={() => {
              if (!saving) setDeletingKey(null)
            }}
          />
          <div className="w-full max-w-md rounded-2xl bg-white p-6 shadow-xl dark:bg-zinc-800">
            <h3 className="mb-4 text-lg font-semibold text-zinc-900 dark:text-white">
              {t('project.promptStructures.deletePromptStructure')}
            </h3>
            <p className="mb-6 text-zinc-600 dark:text-zinc-400">
              {t('project.promptStructures.deleteConfirmMessage', {
                name: structures[deletingKey]?.name,
              })}
            </p>
            <div className="flex justify-end space-x-3">
              <Button
                variant="outline"
                onClick={() => setDeletingKey(null)}
                disabled={saving}
              >
                {t('project.promptStructures.cancel')}
              </Button>
              <Button
                onClick={() => handleDelete(deletingKey)}
                className="bg-red-600 text-white hover:bg-red-700"
                disabled={saving}
              >
                {saving
                  ? t('project.promptStructures.deleting')
                  : t('project.promptStructures.delete')}
              </Button>
            </div>
          </div>
        </div>
      )}
    </>
  )
}
