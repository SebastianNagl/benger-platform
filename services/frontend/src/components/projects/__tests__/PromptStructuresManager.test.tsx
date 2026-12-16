/**
 * @jest-environment jsdom
 */

import { apiClient } from '@/lib/api/client'
import { setMockFeatureFlags } from '@/test-utils/featureFlagsMock'
import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { PromptStructuresManager } from '../PromptStructuresManager'

// Mock I18nContext
jest.mock('@/lib/featureFlags', () =>
  jest.requireActual('@/test-utils/featureFlagsMock').featureFlagsMockModule(),
)
jest.mock('@/contexts/I18nContext', () => ({
  useI18n: () => ({
    t: (key: string, vars?: Record<string, unknown>) => {
      const translations: Record<
        string,
        any
      > = require('../../../locales/en/common.json')
      const parts = key.split('.')
      let value: any = translations
      for (const part of parts) {
        if (value && typeof value === 'object' && part in value) {
          value = value[part]
        } else {
          return key
        }
      }
      if (typeof value !== 'string') return key
      if (vars) {
        for (const [k, v] of Object.entries(vars)) {
          value = value.replace(new RegExp(`\\{${k}\\}`, 'g'), String(v))
        }
      }
      return value
    },
    locale: 'en',
  }),
}))

// Mock dependencies
jest.mock('@/lib/api/client', () => ({
  apiClient: {
    get: jest.fn(),
    put: jest.fn(),
    delete: jest.fn(),
    getProject: jest.fn(),
  },
}))

// The field list of the modal fetches through an API module this test does
// not mock; it is not part of what these tests check.
jest.mock('@/components/shared/TaskFieldReferencePanel', () => ({
  TaskFieldReferencePanel: () => <div data-testid="task-field-reference" />,
}))

jest.mock('../GenerationStructureEditor', () => ({
  GenerationStructureEditor: ({
    initialConfig,
    onChange,
    onSave,
    onCancel,
    showActionButtons,
  }: any) => (
    <div data-testid="generation-structure-editor">
      <textarea
        data-testid="structure-config-textarea"
        value={initialConfig}
        onChange={(e) => onChange?.(e.target.value)}
      />
      {showActionButtons && (
        <>
          <button onClick={() => onSave?.(initialConfig)}>Save</button>
          <button onClick={() => onCancel?.()}>Cancel</button>
        </>
      )}
    </div>
  ),
}))

const LOADING = 'Loading prompt structures...'

/** Waits for the first load to finish. */
const waitLoaded = async () => {
  await waitFor(() => {
    expect(screen.queryByText(LOADING)).not.toBeInTheDocument()
  })
}

/** Opens the "Generation" sub-section after the first load. */
const openSection = async () => {
  await waitLoaded()
  await userEvent.click(screen.getByRole('button', { name: /Generation/ }))
}

/** Opens the collapsible entry of one structure and returns it. */
const openEntry = async (key: string) => {
  await userEvent.click(screen.getByTestId(`prompt-structure-${key}-toggle`))
  return screen.getByTestId(`prompt-structure-${key}`)
}

/** The delete confirmation dialog (its backdrop). */
const deleteDialog = async () => {
  const title = await screen.findByText('Delete Prompt Structure')
  const backdrop = title.closest('.fixed') as HTMLElement
  expect(backdrop).not.toBeNull()
  return backdrop
}

describe('PromptStructuresManager', () => {
  const mockProjectId = 'test-project-123'
  const mockStructures = {
    'legal-analysis': {
      key: 'legal-analysis',
      name: 'Legal Analysis',
      description: 'Analyze legal documents',
      system_prompt: 'You are a legal expert',
      instruction_prompt: '$question',
      evaluation_prompt: null,
    },
    'simple-qa': {
      key: 'simple-qa',
      name: 'Simple Q&A',
      description: 'Simple question answering',
      system_prompt: 'You are a helpful assistant',
      instruction_prompt: {
        template: 'Answer: {{question}}',
        fields: { question: '$question' },
      },
      evaluation_prompt: null,
    },
  }

  const mockProject = {
    id: mockProjectId,
    generation_config: {
      selected_configuration: {
        active_structures: ['legal-analysis'],
      },
    },
  }

  beforeEach(() => {
    jest.clearAllMocks()
    setMockFeatureFlags({})
    ;(apiClient.get as jest.Mock).mockResolvedValue(mockStructures)
    ;(apiClient.getProject as jest.Mock).mockResolvedValue(mockProject)
  })

  describe('Manager Rendering', () => {
    it('should show loading state initially', async () => {
      render(<PromptStructuresManager projectId={mockProjectId} />)
      expect(screen.getByText(LOADING)).toBeInTheDocument()
      await waitLoaded()
    })

    it('should render collapsed by default', async () => {
      render(<PromptStructuresManager projectId={mockProjectId} />)
      await waitLoaded()

      expect(screen.getByText('Generation')).toBeInTheDocument()
      expect(screen.getByText('1 of 2 used')).toBeInTheDocument()
      expect(screen.queryByText('Legal Analysis')).not.toBeInTheDocument()
    })

    it('should expand to show structures when clicked', async () => {
      render(<PromptStructuresManager projectId={mockProjectId} />)
      await openSection()

      expect(screen.getByText('Legal Analysis')).toBeInTheDocument()
      expect(screen.getByText('Simple Q&A')).toBeInTheDocument()
      // The entries themselves start closed.
      expect(
        screen.queryByTestId('prompt-structure-texts-legal-analysis'),
      ).not.toBeInTheDocument()
    })

    it('should show "No prompts" when no structures exist', async () => {
      ;(apiClient.get as jest.Mock).mockResolvedValue({})
      ;(apiClient.getProject as jest.Mock).mockResolvedValue({
        id: mockProjectId,
        generation_config: {
          selected_configuration: { active_structures: [] },
        },
      })

      render(<PromptStructuresManager projectId={mockProjectId} />)
      await waitLoaded()

      expect(screen.getByText('No prompts')).toBeInTheDocument()
    })

    it('should show empty state when expanded with no structures', async () => {
      ;(apiClient.get as jest.Mock).mockResolvedValue({})
      ;(apiClient.getProject as jest.Mock).mockResolvedValue({
        id: mockProjectId,
        generation_config: {
          selected_configuration: { active_structures: [] },
        },
      })

      render(<PromptStructuresManager projectId={mockProjectId} />)
      await openSection()

      expect(
        screen.getByText(/No prompt structures configured yet/i),
      ).toBeInTheDocument()
      expect(
        screen.getByRole('button', { name: /Create First Structure/i }),
      ).toBeInTheDocument()
    })

    it('should display structure details correctly', async () => {
      render(<PromptStructuresManager projectId={mockProjectId} />)
      await openSection()

      const legal = screen.getByTestId('prompt-structure-legal-analysis')
      const legalToggle = screen.getByTestId(
        'prompt-structure-legal-analysis-toggle',
      )
      expect(
        within(legalToggle).getByText('Legal Analysis'),
      ).toBeInTheDocument()
      expect(within(legalToggle).getByText('Used')).toBeInTheDocument()
      expect(
        within(legal).getByText('Analyze legal documents'),
      ).toBeInTheDocument()

      // The inactive structure carries no "Used" badge.
      const qaToggle = screen.getByTestId('prompt-structure-simple-qa-toggle')
      expect(within(qaToggle).getByText('Simple Q&A')).toBeInTheDocument()
      expect(within(qaToggle).queryByText('Used')).not.toBeInTheDocument()
    })

    it('should show Add prompt button when expanded', async () => {
      render(<PromptStructuresManager projectId={mockProjectId} />)
      await openSection()

      expect(
        screen.getByRole('button', { name: /Add prompt/i }),
      ).toBeInTheDocument()
    })
  })

  describe('Active Structure Toggle', () => {
    it('should toggle structure active state', async () => {
      ;(apiClient.put as jest.Mock).mockResolvedValue({})

      render(<PromptStructuresManager projectId={mockProjectId} />)
      await openSection()

      // Simple Q&A is not active; turn it on.
      const entry = await openEntry('simple-qa')
      const checkbox = within(entry).getByRole('checkbox', {
        name: 'Use for generation',
      })
      expect(checkbox).not.toBeChecked()

      await userEvent.click(checkbox)

      await waitFor(() => {
        expect(apiClient.put).toHaveBeenCalledWith(
          `/projects/${mockProjectId}/generation-config/structures`,
          ['legal-analysis', 'simple-qa'],
        )
      })
      expect(checkbox).toBeChecked()
      expect(screen.getByText('2 of 2 used')).toBeInTheDocument()
    })

    it('should handle toggle errors and revert state', async () => {
      ;(apiClient.put as jest.Mock).mockRejectedValue(
        new Error('Failed to update'),
      )

      render(<PromptStructuresManager projectId={mockProjectId} />)
      await openSection()

      const entry = await openEntry('legal-analysis')
      const checkbox = within(entry).getByRole('checkbox', {
        name: 'Use for generation',
      })
      expect(checkbox).toBeChecked()
      await userEvent.click(checkbox)

      await waitFor(() => {
        expect(
          screen.getByText('Failed to update active structures'),
        ).toBeInTheDocument()
      })
      expect(apiClient.put).toHaveBeenCalledWith(
        `/projects/${mockProjectId}/generation-config/structures`,
        [],
      )
      expect(checkbox).toBeChecked()
    })

    it('should call onStructuresChange callback after toggle', async () => {
      const onStructuresChange = jest.fn()
      ;(apiClient.put as jest.Mock).mockResolvedValue({})

      render(
        <PromptStructuresManager
          projectId={mockProjectId}
          onStructuresChange={onStructuresChange}
        />,
      )
      await openSection()

      const entry = await openEntry('legal-analysis')
      await userEvent.click(within(entry).getByRole('checkbox'))

      await waitFor(() => {
        expect(onStructuresChange).toHaveBeenCalled()
      })
    })
  })

  describe('Add Structure Modal', () => {
    const openAddModal = async () => {
      await openSection()
      await userEvent.click(screen.getByRole('button', { name: /Add prompt/i }))
    }

    it('should open add modal when Add prompt button is clicked', async () => {
      render(<PromptStructuresManager projectId={mockProjectId} />)
      await openAddModal()

      expect(screen.getByText('Add Prompt Structure')).toBeInTheDocument()
      expect(screen.getByLabelText('Structure Key')).toBeInTheDocument()
      expect(screen.getByLabelText('Name')).toBeInTheDocument()
    })

    it('should validate required fields in add modal', async () => {
      render(<PromptStructuresManager projectId={mockProjectId} />)
      await openAddModal()

      await userEvent.click(
        screen.getByRole('button', { name: /Create Structure/i }),
      )

      await waitFor(() => {
        expect(screen.getByText('Name is required')).toBeInTheDocument()
      })
    })

    it('should validate structure key format', async () => {
      render(<PromptStructuresManager projectId={mockProjectId} />)
      await openAddModal()

      const keyInput = screen.getByLabelText('Structure Key')
      const nameInput = screen.getByLabelText('Name')
      const configTextarea = screen.getByTestId('structure-config-textarea')

      await userEvent.type(keyInput, 'invalid key!')
      await userEvent.type(nameInput, 'Test Structure')
      await userEvent.click(configTextarea)
      await userEvent.paste(
        '{"system_prompt": "test", "instruction_prompt": "test"}',
      )

      await userEvent.click(
        screen.getByRole('button', { name: /Create Structure/i }),
      )

      await waitFor(() => {
        expect(
          screen.getByText(
            /Structure key can only contain alphanumeric characters, underscores, and hyphens/i,
          ),
        ).toBeInTheDocument()
      })
    })

    it('should validate duplicate structure keys', async () => {
      render(<PromptStructuresManager projectId={mockProjectId} />)
      await openAddModal()

      const keyInput = screen.getByLabelText('Structure Key')
      const nameInput = screen.getByLabelText('Name')
      const configTextarea = screen.getByTestId('structure-config-textarea')

      await userEvent.type(keyInput, 'legal-analysis')
      await userEvent.type(nameInput, 'Test Structure')
      await userEvent.click(configTextarea)
      await userEvent.paste(
        '{"system_prompt": "test", "instruction_prompt": "test"}',
      )

      await userEvent.click(
        screen.getByRole('button', { name: /Create Structure/i }),
      )

      await waitFor(() => {
        expect(
          screen.getByText('A structure with this key already exists'),
        ).toBeInTheDocument()
      })
    })

    it('should validate JSON in structure configuration', async () => {
      render(<PromptStructuresManager projectId={mockProjectId} />)
      await openAddModal()

      const keyInput = screen.getByLabelText('Structure Key')
      const nameInput = screen.getByLabelText('Name')
      const configTextarea = screen.getByTestId('structure-config-textarea')

      await userEvent.type(keyInput, 'new-structure')
      await userEvent.type(nameInput, 'Test Structure')
      await userEvent.click(configTextarea)
      await userEvent.paste('invalid json')

      await userEvent.click(
        screen.getByRole('button', { name: /Create Structure/i }),
      )

      await waitFor(() => {
        expect(
          screen.getByText('Invalid JSON in structure configuration'),
        ).toBeInTheDocument()
      })
    })

    it('should validate that at least one prompt is defined', async () => {
      render(<PromptStructuresManager projectId={mockProjectId} />)
      await openAddModal()

      const keyInput = screen.getByLabelText('Structure Key')
      const nameInput = screen.getByLabelText('Name')
      const configTextarea = screen.getByTestId('structure-config-textarea')

      await userEvent.type(keyInput, 'new-structure')
      await userEvent.type(nameInput, 'Test Structure')
      await userEvent.click(configTextarea)
      await userEvent.paste('{"evaluation_prompt": "test"}')

      await userEvent.click(
        screen.getByRole('button', { name: /Create Structure/i }),
      )

      await waitFor(() => {
        expect(
          screen.getByText(
            'Structure must have at least system_prompt or instruction_prompt',
          ),
        ).toBeInTheDocument()
      })
    })

    it('should successfully create a new structure', async () => {
      ;(apiClient.put as jest.Mock).mockResolvedValue({})
      ;(apiClient.get as jest.Mock)
        .mockResolvedValueOnce(mockStructures)
        .mockResolvedValueOnce({
          ...mockStructures,
          'new-structure': {
            key: 'new-structure',
            name: 'New Structure',
            description: 'Test description',
            system_prompt: 'test',
            instruction_prompt: 'test',
            evaluation_prompt: null,
          },
        })

      render(<PromptStructuresManager projectId={mockProjectId} />)
      await openAddModal()

      const keyInput = screen.getByLabelText('Structure Key')
      const nameInput = screen.getByLabelText('Name')
      const descriptionInput = screen.getByLabelText(/Description/i)
      const configTextarea = screen.getByTestId('structure-config-textarea')

      await userEvent.type(keyInput, 'new-structure')
      await userEvent.type(nameInput, 'New Structure')
      await userEvent.type(descriptionInput, 'Test description')
      await userEvent.clear(configTextarea)
      await userEvent.click(configTextarea)
      await userEvent.paste(
        '{"system_prompt": "test", "instruction_prompt": "test"}',
      )

      await userEvent.click(
        screen.getByRole('button', { name: /Create Structure/i }),
      )

      await waitFor(() => {
        expect(apiClient.put).toHaveBeenCalledWith(
          `/projects/${mockProjectId}/generation-config/structures/new-structure`,
          expect.objectContaining({
            name: 'New Structure',
            description: 'Test description',
            system_prompt: 'test',
            instruction_prompt: 'test',
          }),
        )
      })
      expect(
        await screen.findByTestId('prompt-structure-new-structure'),
      ).toBeInTheDocument()
      expect(screen.queryByText('Add Prompt Structure')).not.toBeInTheDocument()
    })

    it('should close modal on cancel', async () => {
      render(<PromptStructuresManager projectId={mockProjectId} />)
      await openAddModal()

      expect(screen.getByText('Add Prompt Structure')).toBeInTheDocument()

      await userEvent.click(screen.getByRole('button', { name: /Cancel/i }))

      await waitFor(() => {
        expect(
          screen.queryByText('Add Prompt Structure'),
        ).not.toBeInTheDocument()
      })
    })
  })

  describe('Edit Structure Modal', () => {
    const openJsonEditor = async (key: string) => {
      const entry = await openEntry(key)
      await userEvent.click(
        within(entry).getByRole('button', { name: 'Edit as JSON' }),
      )
      await waitFor(() => {
        expect(screen.getByText('Edit Prompt Structure')).toBeInTheDocument()
      })
    }

    it('should open edit modal when Edit as JSON is clicked', async () => {
      render(<PromptStructuresManager projectId={mockProjectId} />)
      await openSection()
      await openJsonEditor('legal-analysis')

      expect(screen.getByDisplayValue('Legal Analysis')).toBeInTheDocument()
      expect(screen.queryByLabelText('Structure Key')).not.toBeInTheDocument()
      const config = JSON.parse(
        (screen.getByTestId('structure-config-textarea') as HTMLTextAreaElement)
          .value,
      )
      expect(config.system_prompt).toBe('You are a legal expert')
      expect(config.instruction_prompt).toBe('$question')
    })

    it('should successfully update an existing structure', async () => {
      ;(apiClient.put as jest.Mock).mockResolvedValue({})
      ;(apiClient.get as jest.Mock)
        .mockResolvedValueOnce(mockStructures)
        .mockResolvedValueOnce({
          ...mockStructures,
          'legal-analysis': {
            ...mockStructures['legal-analysis'],
            name: 'Updated Legal Analysis',
          },
        })

      render(<PromptStructuresManager projectId={mockProjectId} />)
      await openSection()
      await openJsonEditor('legal-analysis')

      const nameInput = screen.getByDisplayValue('Legal Analysis')
      await userEvent.clear(nameInput)
      await userEvent.type(nameInput, 'Updated Legal Analysis')

      await userEvent.click(
        screen.getByRole('button', { name: /Update Structure/i }),
      )

      await waitFor(() => {
        expect(apiClient.put).toHaveBeenCalledWith(
          `/projects/${mockProjectId}/generation-config/structures/legal-analysis`,
          expect.objectContaining({
            name: 'Updated Legal Analysis',
          }),
        )
      })
    })

    it('should handle edit errors', async () => {
      ;(apiClient.put as jest.Mock).mockRejectedValue({
        detail: 'Failed to update structure',
        message: 'Failed to update',
      })

      render(<PromptStructuresManager projectId={mockProjectId} />)
      await openSection()
      await openJsonEditor('legal-analysis')

      await userEvent.click(
        screen.getByRole('button', { name: /Update Structure/i }),
      )

      await waitFor(() => {
        expect(
          screen.getByText('Failed to update structure'),
        ).toBeInTheDocument()
      })
    })
  })

  describe('Inline prompt editing', () => {
    const startInlineEdit = async (key: string) => {
      const entry = await openEntry(key)
      await userEvent.click(within(entry).getByRole('button', { name: 'Edit' }))
      return entry
    }

    const replaceText = async (field: HTMLElement, text: string) => {
      await userEvent.clear(field)
      if (text) {
        await userEvent.click(field)
        await userEvent.paste(text)
      }
    }

    it('saves an edited plain system prompt with the full structure', async () => {
      const onStructuresChange = jest.fn()
      ;(apiClient.put as jest.Mock).mockResolvedValue({})
      render(
        <PromptStructuresManager
          projectId={mockProjectId}
          onStructuresChange={onStructuresChange}
        />,
      )
      await openSection()
      const entry = await startInlineEdit('legal-analysis')

      const system = within(entry).getByLabelText('System Prompt')
      expect(system).toHaveValue('You are a legal expert')
      expect(within(entry).getByLabelText('Instruction Prompt')).toHaveValue(
        '$question',
      )
      await replaceText(system, 'You are a careful judge')
      await userEvent.click(within(entry).getByRole('button', { name: 'Save' }))

      await waitFor(() => expect(apiClient.put).toHaveBeenCalledTimes(1))
      expect(apiClient.put).toHaveBeenCalledWith(
        `/projects/${mockProjectId}/generation-config/structures/legal-analysis`,
        {
          name: 'Legal Analysis',
          description: 'Analyze legal documents',
          system_prompt: 'You are a careful judge',
          instruction_prompt: '$question',
          evaluation_prompt: null,
          exclude_from_generation: false,
        },
      )
      await waitFor(() => expect(onStructuresChange).toHaveBeenCalled())
      // Back to the read view.
      await waitFor(() => {
        expect(
          screen.queryByTestId('prompt-structure-editor-legal-analysis'),
        ).not.toBeInTheDocument()
      })
    })

    it('keeps the fields of a template prompt and changes only its template', async () => {
      ;(apiClient.put as jest.Mock).mockResolvedValue({})
      render(<PromptStructuresManager projectId={mockProjectId} />)
      await openSection()
      const entry = await startInlineEdit('simple-qa')

      const instruction = within(entry).getByLabelText('Instruction Prompt')
      expect(instruction).toHaveValue('Answer: {{question}}')
      await replaceText(instruction, 'Reply briefly to: {{question}}')
      await userEvent.click(within(entry).getByRole('button', { name: 'Save' }))

      await waitFor(() => expect(apiClient.put).toHaveBeenCalledTimes(1))
      expect(apiClient.put).toHaveBeenCalledWith(
        `/projects/${mockProjectId}/generation-config/structures/simple-qa`,
        {
          name: 'Simple Q&A',
          description: 'Simple question answering',
          system_prompt: 'You are a helpful assistant',
          instruction_prompt: {
            template: 'Reply briefly to: {{question}}',
            fields: { question: '$question' },
          },
          evaluation_prompt: null,
          exclude_from_generation: false,
        },
      )
    })

    it('shows the missing-prompts error and saves nothing when both prompts are cleared', async () => {
      render(<PromptStructuresManager projectId={mockProjectId} />)
      await openSection()
      const entry = await startInlineEdit('legal-analysis')

      await replaceText(within(entry).getByLabelText('System Prompt'), '')
      await replaceText(within(entry).getByLabelText('Instruction Prompt'), '')
      await userEvent.click(within(entry).getByRole('button', { name: 'Save' }))

      expect(
        await within(entry).findByText(
          'Structure must have at least system_prompt or instruction_prompt',
        ),
      ).toBeInTheDocument()
      expect(apiClient.put).not.toHaveBeenCalled()
      // Still editing.
      expect(
        screen.getByTestId('prompt-structure-editor-legal-analysis'),
      ).toBeInTheDocument()
    })

    it('saves a cleared prompt when the other one is only editable as JSON', async () => {
      ;(apiClient.get as jest.Mock).mockResolvedValue({
        mixed: {
          key: 'mixed',
          name: 'Mixed',
          system_prompt: 'You are a judge',
          instruction_prompt: { parts: ['$question'] },
          evaluation_prompt: null,
        },
      })
      ;(apiClient.put as jest.Mock).mockResolvedValue({})
      render(<PromptStructuresManager projectId={mockProjectId} />)
      await openSection()
      const entry = await startInlineEdit('mixed')

      await replaceText(within(entry).getByLabelText('System Prompt'), '')
      await userEvent.click(within(entry).getByRole('button', { name: 'Save' }))

      await waitFor(() =>
        expect(apiClient.put).toHaveBeenCalledWith(
          `/projects/${mockProjectId}/generation-config/structures/mixed`,
          expect.objectContaining({
            system_prompt: '',
            instruction_prompt: { parts: ['$question'] },
          }),
        ),
      )
    })

    it('restores the read view without saving on cancel', async () => {
      render(<PromptStructuresManager projectId={mockProjectId} />)
      await openSection()
      const entry = await startInlineEdit('legal-analysis')

      await replaceText(
        within(entry).getByLabelText('System Prompt'),
        'Something else',
      )
      await userEvent.click(
        within(entry).getByRole('button', { name: 'Cancel' }),
      )

      expect(
        screen.queryByTestId('prompt-structure-editor-legal-analysis'),
      ).not.toBeInTheDocument()
      const texts = screen.getByTestId('prompt-structure-texts-legal-analysis')
      expect(
        within(texts).getByText('You are a legal expert'),
      ).toBeInTheDocument()
      expect(
        within(texts).queryByText('Something else'),
      ).not.toBeInTheDocument()
      expect(
        within(entry).getByRole('button', { name: 'Edit' }),
      ).toBeInTheDocument()
      expect(apiClient.put).not.toHaveBeenCalled()

      // Editing again starts from the stored text.
      await userEvent.click(within(entry).getByRole('button', { name: 'Edit' }))
      expect(within(entry).getByLabelText('System Prompt')).toHaveValue(
        'You are a legal expert',
      )
    })

    it('keeps the entry open while the list is refetched after a save', async () => {
      ;(apiClient.put as jest.Mock).mockResolvedValue({})
      let resolveRefetch: (value: unknown) => void = () => {}
      ;(apiClient.get as jest.Mock)
        .mockResolvedValueOnce(mockStructures)
        .mockImplementationOnce(
          () =>
            new Promise((resolve) => {
              resolveRefetch = resolve
            }),
        )

      render(<PromptStructuresManager projectId={mockProjectId} />)
      await openSection()
      const entry = await startInlineEdit('legal-analysis')
      await replaceText(
        within(entry).getByLabelText('System Prompt'),
        'You are a careful judge',
      )
      await userEvent.click(within(entry).getByRole('button', { name: 'Save' }))

      // The refetch is in flight: no loading line, the entry stays open.
      await waitFor(() => expect(apiClient.get).toHaveBeenCalledTimes(2))
      expect(screen.queryByText(LOADING)).not.toBeInTheDocument()
      expect(
        screen.getByTestId('prompt-structure-legal-analysis'),
      ).toHaveAttribute('data-open', 'true')

      resolveRefetch({
        ...mockStructures,
        'legal-analysis': {
          ...mockStructures['legal-analysis'],
          system_prompt: 'You are a careful judge',
        },
      })

      const texts = await screen.findByTestId(
        'prompt-structure-texts-legal-analysis',
      )
      expect(
        within(texts).getByText('You are a careful judge'),
      ).toBeInTheDocument()
      expect(
        screen.getByTestId('prompt-structure-legal-analysis'),
      ).toHaveAttribute('data-open', 'true')
      expect(screen.queryByText(LOADING)).not.toBeInTheDocument()
    })
  })

  describe('Delete Structure', () => {
    const askDelete = async (key: string) => {
      const entry = await openEntry(key)
      await userEvent.click(
        within(entry).getByRole('button', { name: 'Delete' }),
      )
      return deleteDialog()
    }

    it('should open delete confirmation modal', async () => {
      render(<PromptStructuresManager projectId={mockProjectId} />)
      await openSection()
      const dialog = await askDelete('legal-analysis')

      expect(
        within(dialog).getByText(/Are you sure you want to delete/i),
      ).toBeInTheDocument()
      expect(within(dialog).getByText(/"Legal Analysis"/)).toBeInTheDocument()
    })

    it('should successfully delete a structure', async () => {
      ;(apiClient.delete as jest.Mock).mockResolvedValue({})
      ;(apiClient.get as jest.Mock)
        .mockResolvedValueOnce(mockStructures)
        .mockResolvedValueOnce({ 'simple-qa': mockStructures['simple-qa'] })

      render(<PromptStructuresManager projectId={mockProjectId} />)
      await openSection()
      const dialog = await askDelete('legal-analysis')

      await userEvent.click(
        within(dialog).getByRole('button', { name: 'Delete' }),
      )

      await waitFor(() => {
        expect(apiClient.delete).toHaveBeenCalledWith(
          `/projects/${mockProjectId}/generation-config/structures/legal-analysis`,
        )
      })
      await waitFor(() => {
        expect(
          screen.queryByTestId('prompt-structure-legal-analysis'),
        ).not.toBeInTheDocument()
      })
      expect(
        screen.queryByText('Delete Prompt Structure'),
      ).not.toBeInTheDocument()
    })

    it('should cancel delete on cancel button', async () => {
      render(<PromptStructuresManager projectId={mockProjectId} />)
      await openSection()
      const dialog = await askDelete('legal-analysis')

      await userEvent.click(
        within(dialog).getByRole('button', { name: /Cancel/i }),
      )

      await waitFor(() => {
        expect(
          screen.queryByText('Delete Prompt Structure'),
        ).not.toBeInTheDocument()
      })
      expect(apiClient.delete).not.toHaveBeenCalled()
    })

    it('should close the delete confirmation on Escape, not on a backdrop click, without deleting', async () => {
      const user = userEvent.setup()
      render(<PromptStructuresManager projectId={mockProjectId} />)
      await openSection()
      const backdrop = await askDelete('legal-analysis')

      // A click on the backdrop leaves the confirmation open.
      await user.click(backdrop)
      expect(screen.getByText('Delete Prompt Structure')).toBeInTheDocument()

      await user.keyboard('{Escape}')

      await waitFor(() => {
        expect(
          screen.queryByText('Delete Prompt Structure'),
        ).not.toBeInTheDocument()
      })
      expect(apiClient.delete).not.toHaveBeenCalled()
    })

    it('should handle delete errors', async () => {
      ;(apiClient.delete as jest.Mock).mockRejectedValue(
        new Error('Failed to delete'),
      )

      render(<PromptStructuresManager projectId={mockProjectId} />)
      await openSection()
      const dialog = await askDelete('legal-analysis')

      await userEvent.click(
        within(dialog).getByRole('button', { name: 'Delete' }),
      )

      await waitFor(() => {
        expect(
          screen.getByText('Failed to delete structure'),
        ).toBeInTheDocument()
      })
    })
  })

  describe('Error Handling', () => {
    it('should display error when fetching structures fails', async () => {
      ;(apiClient.get as jest.Mock).mockRejectedValue(
        new Error('Network error'),
      )

      render(<PromptStructuresManager projectId={mockProjectId} />)
      await openSection()

      await waitFor(() => {
        expect(
          screen.getByText('Failed to load prompt structures'),
        ).toBeInTheDocument()
      })
    })

    it('should handle project fetch failure gracefully', async () => {
      ;(apiClient.get as jest.Mock).mockResolvedValue(mockStructures)
      ;(apiClient.getProject as jest.Mock).mockRejectedValue(
        new Error('Project not found'),
      )

      render(<PromptStructuresManager projectId={mockProjectId} />)
      await openSection()

      await waitFor(() => {
        expect(
          screen.getByText('Failed to load prompt structures'),
        ).toBeInTheDocument()
      })
    })
  })

  describe('Field References Extraction', () => {
    it('should extract and display field references from structures', async () => {
      ;(apiClient.get as jest.Mock).mockResolvedValue({
        ...mockStructures,
        multi: {
          key: 'multi',
          name: 'Multi',
          system_prompt: '$context',
          instruction_prompt: {
            template: '{{question}} / {{context}}',
            fields: { question: '$question', context: '$context' },
          },
          evaluation_prompt: null,
        },
      })
      render(<PromptStructuresManager projectId={mockProjectId} />)
      await openSection()

      // A plain $field prompt
      const legal = await openEntry('legal-analysis')
      expect(
        within(legal).getByText('Fields used: question'),
      ).toBeInTheDocument()
      // Nested field references of a template prompt, without duplicates
      const multi = await openEntry('multi')
      expect(
        within(multi).getByText('Fields used: context, question'),
      ).toBeInTheDocument()
    })
  })

  describe('Callbacks', () => {
    it('should call onStructuresChange after successful create', async () => {
      const onStructuresChange = jest.fn()
      ;(apiClient.put as jest.Mock).mockResolvedValue({})

      render(
        <PromptStructuresManager
          projectId={mockProjectId}
          onStructuresChange={onStructuresChange}
        />,
      )
      await openSection()

      await userEvent.click(screen.getByRole('button', { name: /Add prompt/i }))

      const keyInput = screen.getByLabelText('Structure Key')
      const nameInput = screen.getByLabelText('Name')
      const configTextarea = screen.getByTestId('structure-config-textarea')

      await userEvent.type(keyInput, 'test-structure')
      await userEvent.type(nameInput, 'Test')
      await userEvent.click(configTextarea)
      await userEvent.paste(
        '{"system_prompt": "test", "instruction_prompt": "test"}',
      )

      await userEvent.click(
        screen.getByRole('button', { name: /Create Structure/i }),
      )

      await waitFor(() => {
        expect(onStructuresChange).toHaveBeenCalled()
      })
    })

    it('should call onStructuresChange after successful delete', async () => {
      const onStructuresChange = jest.fn()
      ;(apiClient.delete as jest.Mock).mockResolvedValue({})

      render(
        <PromptStructuresManager
          projectId={mockProjectId}
          onStructuresChange={onStructuresChange}
        />,
      )
      await openSection()

      const entry = await openEntry('legal-analysis')
      await userEvent.click(
        within(entry).getByRole('button', { name: 'Delete' }),
      )
      const dialog = await deleteDialog()
      await userEvent.click(
        within(dialog).getByRole('button', { name: 'Delete' }),
      )

      await waitFor(() => {
        expect(onStructuresChange).toHaveBeenCalled()
      })
    })
  })

  describe('Prompt texts and read-only mode', () => {
    it('shows the system and instruction prompt when an entry is opened', async () => {
      render(<PromptStructuresManager projectId={mockProjectId} />)
      await openSection()

      expect(
        screen.queryByTestId('prompt-structure-texts-simple-qa'),
      ).not.toBeInTheDocument()
      await openEntry('simple-qa')

      const texts = screen.getByTestId('prompt-structure-texts-simple-qa')
      expect(within(texts).getByText('System Prompt')).toBeInTheDocument()
      expect(
        within(texts).getByText('You are a helpful assistant'),
      ).toBeInTheDocument()
      expect(within(texts).getByText('Instruction Prompt')).toBeInTheDocument()
      // No evaluation_prompt on this structure, so no third block
      expect(
        within(texts).queryByText('Evaluation prompt'),
      ).not.toBeInTheDocument()

      // Closing the entry hides the prompts again.
      await userEvent.click(
        screen.getByTestId('prompt-structure-simple-qa-toggle'),
      )
      expect(
        screen.queryByTestId('prompt-structure-texts-simple-qa'),
      ).not.toBeInTheDocument()
    })

    it('shows a template prompt as its template text, not as JSON', async () => {
      render(<PromptStructuresManager projectId={mockProjectId} />)
      await openSection()
      await openEntry('simple-qa')

      const texts = screen.getByTestId('prompt-structure-texts-simple-qa')
      expect(
        within(texts).getByText('Answer: {{question}}'),
      ).toBeInTheDocument()
      expect(texts.textContent).not.toMatch(/"template"/)
      expect(texts.textContent).not.toMatch(/"fields"/)
    })

    it('shows the evaluation prompt of a structure when it has one', async () => {
      ;(apiClient.get as jest.Mock).mockResolvedValue({
        'legal-analysis': {
          ...mockStructures['legal-analysis'],
          evaluation_prompt: 'Grade the answer strictly',
        },
      })
      render(<PromptStructuresManager projectId={mockProjectId} />)
      await openSection()
      await openEntry('legal-analysis')

      const texts = screen.getByTestId('prompt-structure-texts-legal-analysis')
      expect(within(texts).getByText('Evaluation prompt')).toBeInTheDocument()
      expect(
        within(texts).getByText('Grade the answer strictly'),
      ).toBeInTheDocument()
    })

    it('hides add, edit, delete and activation for read-only viewers', async () => {
      render(<PromptStructuresManager projectId={mockProjectId} readOnly />)
      await openSection()

      expect(screen.getByText('Legal Analysis')).toBeInTheDocument()
      expect(screen.queryByText('Add prompt')).not.toBeInTheDocument()

      const entry = await openEntry('legal-analysis')
      expect(within(entry).queryByRole('checkbox')).not.toBeInTheDocument()
      for (const name of ['Edit', 'Edit as JSON', 'Delete']) {
        expect(
          within(entry).queryByRole('button', { name }),
        ).not.toBeInTheDocument()
      }
      // Prompt texts stay readable
      const texts = screen.getByTestId('prompt-structure-texts-legal-analysis')
      expect(
        within(texts).getByText('You are a legal expert'),
      ).toBeInTheDocument()
    })

    it('shows a neutral empty state without a create button when read-only', async () => {
      ;(apiClient.get as jest.Mock).mockResolvedValue({})
      render(<PromptStructuresManager projectId={mockProjectId} readOnly />)
      await openSection()

      expect(
        screen.getByText(
          'No prompt structures are configured for this project.',
        ),
      ).toBeInTheDocument()
      expect(
        screen.queryByText('Create First Structure'),
      ).not.toBeInTheDocument()
    })
  })

  describe('Answer format', () => {
    const preview =
      '\n\n---\nIMPORTANT: Respond ONLY with valid JSON using these exact field names:'
    const formatStructures = {
      appended: {
        key: 'appended',
        name: 'Appended',
        system_prompt: 'Sys',
        instruction_prompt: '$question',
        append_schema_instruction: true,
        structured_output: 'auto',
        schema_instruction_preview: preview,
        exclude_from_generation: true,
      },
      fixed: {
        key: 'fixed',
        name: 'Fixed design',
        system_prompt: 'Sys',
        instruction_prompt: '$akte',
        append_schema_instruction: false,
        structured_output: 'off',
        format_retry: { message: 'Bitte nur JSON.' },
        answer_schema: { fields: { anteil: { key: 'anteil_{{name}}' } } },
        refusal_heuristic: { pattern: 'kann nicht', flags: 'i', window: 1500 },
        schema_instruction_preview: null,
      },
    }

    const openJsonEditor = async (key: string) => {
      const entry = screen.getByTestId(`prompt-structure-${key}`)
      if (entry.getAttribute('data-open') !== 'true') await openEntry(key)
      await userEvent.click(
        within(screen.getByTestId(`prompt-structure-${key}`)).getByRole(
          'button',
          { name: 'Edit as JSON' },
        ),
      )
      return JSON.parse(
        (screen.getByTestId('structure-config-textarea') as HTMLTextAreaElement)
          .value,
      )
    }

    beforeEach(() => {
      ;(apiClient.get as jest.Mock).mockResolvedValue(formatStructures)
      // The answer-format options belong to variant_experiments.
      setMockFeatureFlags({ variant_experiments: true })
    })

    it('shows and sends no answer-format options with variant_experiments off', async () => {
      setMockFeatureFlags({})
      ;(apiClient.put as jest.Mock).mockResolvedValue({})
      render(<PromptStructuresManager projectId={mockProjectId} />)
      await openSection()
      await openEntry('appended')
      await openEntry('fixed')

      expect(
        screen.queryByTestId('prompt-structure-format-appended'),
      ).not.toBeInTheDocument()
      expect(
        screen.queryByTestId('prompt-structure-format-fixed'),
      ).not.toBeInTheDocument()
      // Nor the appended text or the retry message.
      expect(
        screen.queryByText('Appended to the instruction prompt'),
      ).not.toBeInTheDocument()
      expect(screen.queryByText('Bitte nur JSON.')).not.toBeInTheDocument()

      const config = await openJsonEditor('fixed')
      expect(Object.keys(config).sort()).toEqual(
        ['evaluation_prompt', 'instruction_prompt', 'system_prompt'].filter(
          (k) => k in config,
        ),
      )
      await userEvent.click(
        screen.getByRole('button', { name: /Update Structure/i }),
      )
      await waitFor(() => expect(apiClient.put).toHaveBeenCalled())
      const body = (apiClient.put as jest.Mock).mock.calls[0][1]
      for (const key of [
        'append_schema_instruction',
        'structured_output',
        'format_retry',
        'answer_schema',
        'refusal_heuristic',
      ]) {
        expect(body).not.toHaveProperty(key)
      }
    })

    it('says per structure what a generation adds to the prompt', async () => {
      render(<PromptStructuresManager projectId={mockProjectId} />)
      await openSection()
      await openEntry('appended')
      await openEntry('fixed')

      const appended = screen.getByTestId('prompt-structure-format-appended')
      expect(
        within(appended).getByText('Appends answer fields to the prompt'),
      ).toBeInTheDocument()
      expect(
        within(appended).getByText('Structured output: auto'),
      ).toBeInTheDocument()

      const fixed = screen.getByTestId('prompt-structure-format-fixed')
      expect(
        within(fixed).getByText('Prompt sent as written'),
      ).toBeInTheDocument()
      expect(
        within(fixed).getByText('Structured output: off'),
      ).toBeInTheDocument()
      expect(within(fixed).getByText('Format retry')).toBeInTheDocument()
      expect(
        within(fixed).getByText('Answer keys from task data'),
      ).toBeInTheDocument()
      expect(within(fixed).getByText('Refusal heuristic')).toBeInTheDocument()
    })

    it('shows the exact appended text and the retry message', async () => {
      render(<PromptStructuresManager projectId={mockProjectId} />)
      await openSection()

      await openEntry('appended')
      const texts = screen.getByTestId('prompt-structure-texts-appended')
      expect(
        within(texts).getByText('Appended to the instruction prompt'),
      ).toBeInTheDocument()
      expect(
        within(texts).getByText(/IMPORTANT: Respond ONLY with valid JSON/),
      ).toBeInTheDocument()

      await openEntry('fixed')
      const fixedTexts = screen.getByTestId('prompt-structure-texts-fixed')
      expect(
        within(fixedTexts).queryByText('Appended to the instruction prompt'),
      ).not.toBeInTheDocument()
      expect(
        within(fixedTexts).getByText('Bitte nur JSON.'),
      ).toBeInTheDocument()
    })

    it('keeps the options and the exclusion flag when a prompt is edited', async () => {
      ;(apiClient.put as jest.Mock).mockResolvedValue({})
      render(<PromptStructuresManager projectId={mockProjectId} />)
      await openSection()

      for (const key of ['fixed', 'appended']) {
        const config = await openJsonEditor(key)
        const stored = formatStructures[key as keyof typeof formatStructures]
        expect(config.append_schema_instruction).toBe(
          stored.append_schema_instruction,
        )
        expect(config.structured_output).toBe(stored.structured_output)
        await userEvent.click(
          screen.getByRole('button', { name: /Update Structure/i }),
        )
        await waitFor(() => {
          expect(apiClient.put).toHaveBeenLastCalledWith(
            `/projects/${mockProjectId}/generation-config/structures/${key}`,
            expect.objectContaining({
              append_schema_instruction: stored.append_schema_instruction,
              structured_output: stored.structured_output,
              exclude_from_generation: key === 'appended',
            }),
          )
        })
        await waitFor(() => {
          expect(
            screen.queryByText('Edit Prompt Structure'),
          ).not.toBeInTheDocument()
        })
      }
      const fixedBody = (apiClient.put as jest.Mock).mock.calls[0][1]
      expect(fixedBody.format_retry).toEqual(
        formatStructures.fixed.format_retry,
      )
      expect(fixedBody.answer_schema).toEqual(
        formatStructures.fixed.answer_schema,
      )
      expect(fixedBody.refusal_heuristic).toEqual(
        formatStructures.fixed.refusal_heuristic,
      )
      const appendedBody = (apiClient.put as jest.Mock).mock.calls[1][1]
      expect(appendedBody).not.toHaveProperty('format_retry')
    })

    it('keeps the options and the exclusion flag when a prompt is edited inline', async () => {
      ;(apiClient.put as jest.Mock).mockResolvedValue({})
      render(<PromptStructuresManager projectId={mockProjectId} />)
      await openSection()

      const entry = await openEntry('fixed')
      await userEvent.click(within(entry).getByRole('button', { name: 'Edit' }))
      const system = within(entry).getByLabelText('System Prompt')
      await userEvent.clear(system)
      await userEvent.type(system, 'New system')
      await userEvent.click(within(entry).getByRole('button', { name: 'Save' }))

      await waitFor(() => expect(apiClient.put).toHaveBeenCalledTimes(1))
      expect(apiClient.put).toHaveBeenCalledWith(
        `/projects/${mockProjectId}/generation-config/structures/fixed`,
        {
          name: 'Fixed design',
          description: undefined,
          system_prompt: 'New system',
          instruction_prompt: '$akte',
          evaluation_prompt: null,
          exclude_from_generation: false,
          append_schema_instruction: false,
          structured_output: 'off',
          format_retry: formatStructures.fixed.format_retry,
          answer_schema: formatStructures.fixed.answer_schema,
          refusal_heuristic: formatStructures.fixed.refusal_heuristic,
        },
      )
    })
  })
})
