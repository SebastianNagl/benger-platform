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
    ;(apiClient.get as jest.Mock).mockResolvedValue(mockStructures)
    ;(apiClient.getProject as jest.Mock).mockResolvedValue(mockProject)
  })

  describe('Manager Rendering', () => {
    it('should show loading state initially', () => {
      render(<PromptStructuresManager projectId={mockProjectId} />)
      expect(
        screen.getByText('Loading prompt structures...'),
      ).toBeInTheDocument()
    })

    it('should render collapsed by default', async () => {
      render(<PromptStructuresManager projectId={mockProjectId} />)

      await waitFor(() => {
        expect(
          screen.queryByText('Loading prompt structures...'),
        ).not.toBeInTheDocument()
      })

      expect(screen.getByText('Prompt Structures')).toBeInTheDocument()
      expect(screen.getByText('1 active / 2 total')).toBeInTheDocument()
      expect(screen.queryByText('Legal Analysis')).not.toBeInTheDocument()
    })

    it('should expand to show structures when clicked', async () => {
      render(<PromptStructuresManager projectId={mockProjectId} />)

      await waitFor(() => {
        expect(
          screen.queryByText('Loading prompt structures...'),
        ).not.toBeInTheDocument()
      })

      const headerButton = screen.getByRole('button', {
        name: /Prompt Structures/i,
      })
      await userEvent.click(headerButton)

      expect(screen.getByText('Legal Analysis')).toBeInTheDocument()
      expect(screen.getByText('Simple Q&A')).toBeInTheDocument()
    })

    it('should show "Not configured" when no structures exist', async () => {
      ;(apiClient.get as jest.Mock).mockResolvedValue({})
      ;(apiClient.getProject as jest.Mock).mockResolvedValue({
        id: mockProjectId,
        generation_config: {
          selected_configuration: { active_structures: [] },
        },
      })

      render(<PromptStructuresManager projectId={mockProjectId} />)

      await waitFor(() => {
        expect(
          screen.queryByText('Loading prompt structures...'),
        ).not.toBeInTheDocument()
      })

      expect(screen.getByText('Not configured')).toBeInTheDocument()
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

      await waitFor(() => {
        expect(
          screen.queryByText('Loading prompt structures...'),
        ).not.toBeInTheDocument()
      })

      const headerButton = screen.getByRole('button', {
        name: /Prompt Structures/i,
      })
      await userEvent.click(headerButton)

      expect(
        screen.getByText(/No prompt structures configured yet/i),
      ).toBeInTheDocument()
      expect(
        screen.getByRole('button', { name: /Create First Structure/i }),
      ).toBeInTheDocument()
    })

    it('should display structure details correctly', async () => {
      render(<PromptStructuresManager projectId={mockProjectId} />)

      await waitFor(() => {
        expect(
          screen.queryByText('Loading prompt structures...'),
        ).not.toBeInTheDocument()
      })

      const headerButton = screen.getByRole('button', {
        name: /Prompt Structures/i,
      })
      await userEvent.click(headerButton)

      expect(screen.getByText('Legal Analysis')).toBeInTheDocument()
      expect(screen.getByText('Analyze legal documents')).toBeInTheDocument()
      expect(screen.getByText('legal-analysis')).toBeInTheDocument()
      expect(screen.getByText('Active')).toBeInTheDocument()
    })

    it('should show Add Structure button when expanded', async () => {
      render(<PromptStructuresManager projectId={mockProjectId} />)

      await waitFor(() => {
        expect(
          screen.queryByText('Loading prompt structures...'),
        ).not.toBeInTheDocument()
      })

      const headerButton = screen.getByRole('button', {
        name: /Prompt Structures/i,
      })
      await userEvent.click(headerButton)

      expect(
        screen.getByRole('button', { name: /Add Structure/i }),
      ).toBeInTheDocument()
    })
  })

  describe('Active Structure Toggle', () => {
    it('should toggle structure active state', async () => {
      ;(apiClient.put as jest.Mock).mockResolvedValue({})

      render(<PromptStructuresManager projectId={mockProjectId} />)

      await waitFor(() => {
        expect(
          screen.queryByText('Loading prompt structures...'),
        ).not.toBeInTheDocument()
      })

      const headerButton = screen.getByRole('button', {
        name: /Prompt Structures/i,
      })
      await userEvent.click(headerButton)

      // Find the Simple Q&A card (which is not active) and toggle it
      const simpleQaCard = screen
        .getByText('Simple Q&A')
        .closest('[class*="p-4"]')
      expect(simpleQaCard).toBeInTheDocument()

      const checkbox = within(simpleQaCard!).getByRole('checkbox')
      expect(checkbox).not.toBeChecked()

      await userEvent.click(checkbox)

      await waitFor(() => {
        expect(apiClient.put).toHaveBeenCalledWith(
          `/projects/${mockProjectId}/generation-config/structures`,
          ['legal-analysis', 'simple-qa'],
        )
      })
    })

    it('should handle toggle errors and revert state', async () => {
      ;(apiClient.put as jest.Mock).mockRejectedValue(
        new Error('Failed to update'),
      )

      render(<PromptStructuresManager projectId={mockProjectId} />)

      await waitFor(() => {
        expect(
          screen.queryByText('Loading prompt structures...'),
        ).not.toBeInTheDocument()
      })

      const headerButton = screen.getByRole('button', {
        name: /Prompt Structures/i,
      })
      await userEvent.click(headerButton)

      const checkboxes = screen.getAllByRole('checkbox')
      await userEvent.click(checkboxes[0])

      await waitFor(() => {
        expect(
          screen.getByText('Failed to update active structures'),
        ).toBeInTheDocument()
      })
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

      await waitFor(() => {
        expect(
          screen.queryByText('Loading prompt structures...'),
        ).not.toBeInTheDocument()
      })

      const headerButton = screen.getByRole('button', {
        name: /Prompt Structures/i,
      })
      await userEvent.click(headerButton)

      const checkboxes = screen.getAllByRole('checkbox')
      await userEvent.click(checkboxes[0])

      await waitFor(() => {
        expect(onStructuresChange).toHaveBeenCalled()
      })
    })
  })

  describe('Add Structure Modal', () => {
    it('should open add modal when Add Structure button is clicked', async () => {
      render(<PromptStructuresManager projectId={mockProjectId} />)

      await waitFor(() => {
        expect(
          screen.queryByText('Loading prompt structures...'),
        ).not.toBeInTheDocument()
      })

      const headerButton = screen.getByRole('button', {
        name: /Prompt Structures/i,
      })
      await userEvent.click(headerButton)

      const addButton = screen.getByRole('button', { name: /Add Structure/i })
      await userEvent.click(addButton)

      expect(screen.getByText('Add Prompt Structure')).toBeInTheDocument()
      expect(screen.getByLabelText('Structure Key')).toBeInTheDocument()
      expect(screen.getByLabelText('Name')).toBeInTheDocument()
    })

    it('should validate required fields in add modal', async () => {
      render(<PromptStructuresManager projectId={mockProjectId} />)

      await waitFor(() => {
        expect(
          screen.queryByText('Loading prompt structures...'),
        ).not.toBeInTheDocument()
      })

      const headerButton = screen.getByRole('button', {
        name: /Prompt Structures/i,
      })
      await userEvent.click(headerButton)

      const addButton = screen.getByRole('button', { name: /Add Structure/i })
      await userEvent.click(addButton)

      const createButton = screen.getByRole('button', {
        name: /Create Structure/i,
      })
      await userEvent.click(createButton)

      await waitFor(() => {
        expect(screen.getByText('Name is required')).toBeInTheDocument()
      })
    })

    it('should validate structure key format', async () => {
      render(<PromptStructuresManager projectId={mockProjectId} />)

      await waitFor(() => {
        expect(
          screen.queryByText('Loading prompt structures...'),
        ).not.toBeInTheDocument()
      })

      const headerButton = screen.getByRole('button', {
        name: /Prompt Structures/i,
      })
      await userEvent.click(headerButton)

      const addButton = screen.getByRole('button', { name: /Add Structure/i })
      await userEvent.click(addButton)

      const keyInput = screen.getByLabelText('Structure Key')
      const nameInput = screen.getByLabelText('Name')
      const configTextarea = screen.getByTestId('structure-config-textarea')

      await userEvent.type(keyInput, 'invalid key!')
      await userEvent.type(nameInput, 'Test Structure')
      await userEvent.click(configTextarea)
      await userEvent.paste(
        '{"system_prompt": "test", "instruction_prompt": "test"}',
      )

      const createButton = screen.getByRole('button', {
        name: /Create Structure/i,
      })
      await userEvent.click(createButton)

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

      await waitFor(() => {
        expect(
          screen.queryByText('Loading prompt structures...'),
        ).not.toBeInTheDocument()
      })

      const headerButton = screen.getByRole('button', {
        name: /Prompt Structures/i,
      })
      await userEvent.click(headerButton)

      const addButton = screen.getByRole('button', { name: /Add Structure/i })
      await userEvent.click(addButton)

      const keyInput = screen.getByLabelText('Structure Key')
      const nameInput = screen.getByLabelText('Name')
      const configTextarea = screen.getByTestId('structure-config-textarea')

      await userEvent.type(keyInput, 'legal-analysis')
      await userEvent.type(nameInput, 'Test Structure')
      await userEvent.click(configTextarea)
      await userEvent.paste(
        '{"system_prompt": "test", "instruction_prompt": "test"}',
      )

      const createButton = screen.getByRole('button', {
        name: /Create Structure/i,
      })
      await userEvent.click(createButton)

      await waitFor(() => {
        expect(
          screen.getByText('A structure with this key already exists'),
        ).toBeInTheDocument()
      })
    })

    it('should validate JSON in structure configuration', async () => {
      render(<PromptStructuresManager projectId={mockProjectId} />)

      await waitFor(() => {
        expect(
          screen.queryByText('Loading prompt structures...'),
        ).not.toBeInTheDocument()
      })

      const headerButton = screen.getByRole('button', {
        name: /Prompt Structures/i,
      })
      await userEvent.click(headerButton)

      const addButton = screen.getByRole('button', { name: /Add Structure/i })
      await userEvent.click(addButton)

      const keyInput = screen.getByLabelText('Structure Key')
      const nameInput = screen.getByLabelText('Name')
      const configTextarea = screen.getByTestId('structure-config-textarea')

      await userEvent.type(keyInput, 'new-structure')
      await userEvent.type(nameInput, 'Test Structure')
      await userEvent.click(configTextarea)
      await userEvent.paste('invalid json')

      const createButton = screen.getByRole('button', {
        name: /Create Structure/i,
      })
      await userEvent.click(createButton)

      await waitFor(() => {
        expect(
          screen.getByText('Invalid JSON in structure configuration'),
        ).toBeInTheDocument()
      })
    })

    it('should validate that at least one prompt is defined', async () => {
      render(<PromptStructuresManager projectId={mockProjectId} />)

      await waitFor(() => {
        expect(
          screen.queryByText('Loading prompt structures...'),
        ).not.toBeInTheDocument()
      })

      const headerButton = screen.getByRole('button', {
        name: /Prompt Structures/i,
      })
      await userEvent.click(headerButton)

      const addButton = screen.getByRole('button', { name: /Add Structure/i })
      await userEvent.click(addButton)

      const keyInput = screen.getByLabelText('Structure Key')
      const nameInput = screen.getByLabelText('Name')
      const configTextarea = screen.getByTestId('structure-config-textarea')

      await userEvent.type(keyInput, 'new-structure')
      await userEvent.type(nameInput, 'Test Structure')
      await userEvent.click(configTextarea)
      await userEvent.paste('{"evaluation_prompt": "test"}')

      const createButton = screen.getByRole('button', {
        name: /Create Structure/i,
      })
      await userEvent.click(createButton)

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
      ;(apiClient.getProject as jest.Mock).mockResolvedValue(mockProject)

      render(<PromptStructuresManager projectId={mockProjectId} />)

      await waitFor(() => {
        expect(
          screen.queryByText('Loading prompt structures...'),
        ).not.toBeInTheDocument()
      })

      const headerButton = screen.getByRole('button', {
        name: /Prompt Structures/i,
      })
      await userEvent.click(headerButton)

      const addButton = screen.getByRole('button', { name: /Add Structure/i })
      await userEvent.click(addButton)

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

      const createButton = screen.getByRole('button', {
        name: /Create Structure/i,
      })
      await userEvent.click(createButton)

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
    })

    it('should close modal on cancel', async () => {
      render(<PromptStructuresManager projectId={mockProjectId} />)

      await waitFor(() => {
        expect(
          screen.queryByText('Loading prompt structures...'),
        ).not.toBeInTheDocument()
      })

      const headerButton = screen.getByRole('button', {
        name: /Prompt Structures/i,
      })
      await userEvent.click(headerButton)

      const addButton = screen.getByRole('button', { name: /Add Structure/i })
      await userEvent.click(addButton)

      expect(screen.getByText('Add Prompt Structure')).toBeInTheDocument()

      const cancelButton = screen.getByRole('button', { name: /Cancel/i })
      await userEvent.click(cancelButton)

      await waitFor(() => {
        expect(
          screen.queryByText('Add Prompt Structure'),
        ).not.toBeInTheDocument()
      })
    })
  })

  describe('Edit Structure Modal', () => {
    it('should open edit modal when edit button is clicked', async () => {
      render(<PromptStructuresManager projectId={mockProjectId} />)

      await waitFor(() => {
        expect(
          screen.queryByText('Loading prompt structures...'),
        ).not.toBeInTheDocument()
      })

      const headerButton = screen.getByRole('button', {
        name: /Prompt Structures/i,
      })
      await userEvent.click(headerButton)

      // Find the Legal Analysis card and click its edit button
      const legalAnalysisCard = screen
        .getByText('Legal Analysis')
        .closest('[class*="p-4"]')
      expect(legalAnalysisCard).toBeInTheDocument()

      await userEvent.click(within(legalAnalysisCard!).getByTitle('Edit'))

      await waitFor(() => {
        expect(screen.getByText('Edit Prompt Structure')).toBeInTheDocument()
      })

      expect(screen.getByDisplayValue('Legal Analysis')).toBeInTheDocument()
      expect(screen.queryByLabelText('Structure Key')).not.toBeInTheDocument()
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
      ;(apiClient.getProject as jest.Mock).mockResolvedValue(mockProject)

      render(<PromptStructuresManager projectId={mockProjectId} />)

      await waitFor(() => {
        expect(
          screen.queryByText('Loading prompt structures...'),
        ).not.toBeInTheDocument()
      })

      const headerButton = screen.getByRole('button', {
        name: /Prompt Structures/i,
      })
      await userEvent.click(headerButton)

      // Find the Legal Analysis card and click its edit button
      const legalAnalysisCard = screen
        .getByText('Legal Analysis')
        .closest('[class*="p-4"]')
      await userEvent.click(within(legalAnalysisCard!).getByTitle('Edit'))

      await waitFor(() => {
        expect(screen.getByText('Edit Prompt Structure')).toBeInTheDocument()
      })

      const nameInput = screen.getByDisplayValue('Legal Analysis')
      await userEvent.clear(nameInput)
      await userEvent.type(nameInput, 'Updated Legal Analysis')

      const updateButton = screen.getByRole('button', {
        name: /Update Structure/i,
      })
      await userEvent.click(updateButton)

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

      await waitFor(() => {
        expect(
          screen.queryByText('Loading prompt structures...'),
        ).not.toBeInTheDocument()
      })

      const headerButton = screen.getByRole('button', {
        name: /Prompt Structures/i,
      })
      await userEvent.click(headerButton)

      // Find the Legal Analysis card and click its edit button
      const legalAnalysisCard = screen
        .getByText('Legal Analysis')
        .closest('[class*="p-4"]')
      expect(legalAnalysisCard).toBeInTheDocument()

      await userEvent.click(within(legalAnalysisCard!).getByTitle('Edit'))

      await waitFor(() => {
        expect(screen.getByText('Edit Prompt Structure')).toBeInTheDocument()
      })

      const updateButton = screen.getByRole('button', {
        name: /Update Structure/i,
      })
      await userEvent.click(updateButton)

      await waitFor(() => {
        expect(
          screen.getByText('Failed to update structure'),
        ).toBeInTheDocument()
      })
    })
  })

  describe('Delete Structure', () => {
    it('should open delete confirmation modal', async () => {
      render(<PromptStructuresManager projectId={mockProjectId} />)

      await waitFor(() => {
        expect(
          screen.queryByText('Loading prompt structures...'),
        ).not.toBeInTheDocument()
      })

      const headerButton = screen.getByRole('button', {
        name: /Prompt Structures/i,
      })
      await userEvent.click(headerButton)

      // Find delete button by searching for buttons with red styling
      const allButtons = screen.getAllByRole('button')
      const deleteButton = allButtons.find((button) => {
        return button.className.includes('text-red-600')
      })

      if (deleteButton) {
        await userEvent.click(deleteButton)

        await waitFor(() => {
          expect(
            screen.getByText('Delete Prompt Structure'),
          ).toBeInTheDocument()
          expect(
            screen.getByText(/Are you sure you want to delete/i),
          ).toBeInTheDocument()
        })
      }
    })

    it('should successfully delete a structure', async () => {
      ;(apiClient.delete as jest.Mock).mockResolvedValue({})
      ;(apiClient.get as jest.Mock)
        .mockResolvedValueOnce(mockStructures)
        .mockResolvedValueOnce({ 'simple-qa': mockStructures['simple-qa'] })
      ;(apiClient.getProject as jest.Mock).mockResolvedValue(mockProject)

      render(<PromptStructuresManager projectId={mockProjectId} />)

      await waitFor(() => {
        expect(
          screen.queryByText('Loading prompt structures...'),
        ).not.toBeInTheDocument()
      })

      const headerButton = screen.getByRole('button', {
        name: /Prompt Structures/i,
      })
      await userEvent.click(headerButton)

      // Find delete button by searching for buttons with red styling
      const allButtons = screen.getAllByRole('button')
      const deleteButton = allButtons.find((button) => {
        return button.className.includes('text-red-600')
      })

      if (deleteButton) {
        await userEvent.click(deleteButton)

        await waitFor(() => {
          expect(
            screen.getByText('Delete Prompt Structure'),
          ).toBeInTheDocument()
        })

        // Get all delete buttons and find the one in the modal (not the icon)
        const deleteButtons = screen.getAllByRole('button', { name: /Delete/i })
        const confirmButton = deleteButtons.find((btn) => {
          return btn.textContent === 'Delete' && !btn.querySelector('svg')
        })

        if (confirmButton) {
          await userEvent.click(confirmButton)

          await waitFor(() => {
            expect(apiClient.delete).toHaveBeenCalledWith(
              `/projects/${mockProjectId}/generation-config/structures/legal-analysis`,
            )
          })
        }
      }
    })

    it('should cancel delete on cancel button', async () => {
      render(<PromptStructuresManager projectId={mockProjectId} />)

      await waitFor(() => {
        expect(
          screen.queryByText('Loading prompt structures...'),
        ).not.toBeInTheDocument()
      })

      const headerButton = screen.getByRole('button', {
        name: /Prompt Structures/i,
      })
      await userEvent.click(headerButton)

      // Find delete button by searching for buttons with red styling
      const allButtons = screen.getAllByRole('button')
      const deleteButton = allButtons.find((button) => {
        return button.className.includes('text-red-600')
      })

      if (deleteButton) {
        await userEvent.click(deleteButton)

        await waitFor(() => {
          expect(
            screen.getByText('Delete Prompt Structure'),
          ).toBeInTheDocument()
        })

        const cancelButtons = screen.getAllByRole('button', { name: /Cancel/i })
        await userEvent.click(cancelButtons[cancelButtons.length - 1])

        await waitFor(() => {
          expect(
            screen.queryByText('Delete Prompt Structure'),
          ).not.toBeInTheDocument()
        })

        expect(apiClient.delete).not.toHaveBeenCalled()
      }
    })

    it('should close the delete confirmation on Escape, not on a backdrop click, without deleting', async () => {
      const user = userEvent.setup()
      render(<PromptStructuresManager projectId={mockProjectId} />)

      await waitFor(() => {
        expect(
          screen.queryByText('Loading prompt structures...'),
        ).not.toBeInTheDocument()
      })
      await user.click(
        screen.getByRole('button', { name: /Prompt Structures/i }),
      )

      const deleteButton = screen
        .getAllByRole('button')
        .find((button) => button.className.includes('text-red-600'))
      expect(deleteButton).toBeDefined()
      await user.click(deleteButton!)
      const title = await screen.findByText('Delete Prompt Structure')
      const backdrop = title.closest('.fixed') as HTMLElement
      expect(backdrop).not.toBeNull()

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

      await waitFor(() => {
        expect(
          screen.queryByText('Loading prompt structures...'),
        ).not.toBeInTheDocument()
      })

      const headerButton = screen.getByRole('button', {
        name: /Prompt Structures/i,
      })
      await userEvent.click(headerButton)

      // Find delete button by searching for buttons with red styling
      const allButtons = screen.getAllByRole('button')
      const deleteButton = allButtons.find((button) => {
        return button.className.includes('text-red-600')
      })

      if (deleteButton) {
        await userEvent.click(deleteButton)

        await waitFor(() => {
          expect(
            screen.getByText('Delete Prompt Structure'),
          ).toBeInTheDocument()
        })

        // Get all delete buttons and find the one in the modal (not the icon)
        const deleteButtons = screen.getAllByRole('button', { name: /Delete/i })
        const confirmButton = deleteButtons.find((btn) => {
          return btn.textContent === 'Delete' && !btn.querySelector('svg')
        })

        if (confirmButton) {
          await userEvent.click(confirmButton)

          await waitFor(() => {
            expect(
              screen.getByText('Failed to delete structure'),
            ).toBeInTheDocument()
          })
        }
      }
    })
  })

  describe('Error Handling', () => {
    it('should display error when fetching structures fails', async () => {
      ;(apiClient.get as jest.Mock).mockRejectedValue(
        new Error('Network error'),
      )

      render(<PromptStructuresManager projectId={mockProjectId} />)

      await waitFor(() => {
        expect(
          screen.queryByText('Loading prompt structures...'),
        ).not.toBeInTheDocument()
      })

      const headerButton = screen.getByRole('button', {
        name: /Prompt Structures/i,
      })
      await userEvent.click(headerButton)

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

      await waitFor(() => {
        expect(
          screen.queryByText('Loading prompt structures...'),
        ).not.toBeInTheDocument()
      })

      const headerButton = screen.getByRole('button', {
        name: /Prompt Structures/i,
      })
      await userEvent.click(headerButton)

      await waitFor(() => {
        expect(
          screen.getByText('Failed to load prompt structures'),
        ).toBeInTheDocument()
      })
    })
  })

  describe('Field References Extraction', () => {
    it('should extract and display field references from structures', async () => {
      render(<PromptStructuresManager projectId={mockProjectId} />)

      await waitFor(() => {
        expect(
          screen.queryByText('Loading prompt structures...'),
        ).not.toBeInTheDocument()
      })

      const headerButton = screen.getByRole('button', {
        name: /Prompt Structures/i,
      })
      await userEvent.click(headerButton)

      // The legal-analysis structure has $question reference
      // The simple-qa structure has nested field references
      await waitFor(() => {
        const referencesText = screen.queryAllByText('References fields:')
        expect(referencesText.length).toBeGreaterThan(0)
      })
    })
  })

  describe('Callbacks', () => {
    it('should call onStructuresChange after successful create', async () => {
      const onStructuresChange = jest.fn()
      ;(apiClient.put as jest.Mock).mockResolvedValue({})
      ;(apiClient.get as jest.Mock)
        .mockResolvedValueOnce(mockStructures)
        .mockResolvedValueOnce(mockStructures)
      ;(apiClient.getProject as jest.Mock).mockResolvedValue(mockProject)

      render(
        <PromptStructuresManager
          projectId={mockProjectId}
          onStructuresChange={onStructuresChange}
        />,
      )

      await waitFor(() => {
        expect(
          screen.queryByText('Loading prompt structures...'),
        ).not.toBeInTheDocument()
      })

      const headerButton = screen.getByRole('button', {
        name: /Prompt Structures/i,
      })
      await userEvent.click(headerButton)

      const addButton = screen.getByRole('button', { name: /Add Structure/i })
      await userEvent.click(addButton)

      const keyInput = screen.getByLabelText('Structure Key')
      const nameInput = screen.getByLabelText('Name')
      const configTextarea = screen.getByTestId('structure-config-textarea')

      await userEvent.type(keyInput, 'test-structure')
      await userEvent.type(nameInput, 'Test')
      await userEvent.click(configTextarea)
      await userEvent.paste(
        '{"system_prompt": "test", "instruction_prompt": "test"}',
      )

      const createButton = screen.getByRole('button', {
        name: /Create Structure/i,
      })
      await userEvent.click(createButton)

      await waitFor(() => {
        expect(onStructuresChange).toHaveBeenCalled()
      })
    })

    it('should call onStructuresChange after successful delete', async () => {
      const onStructuresChange = jest.fn()
      ;(apiClient.delete as jest.Mock).mockResolvedValue({})
      ;(apiClient.get as jest.Mock)
        .mockResolvedValueOnce(mockStructures)
        .mockResolvedValueOnce(mockStructures)
      ;(apiClient.getProject as jest.Mock).mockResolvedValue(mockProject)

      render(
        <PromptStructuresManager
          projectId={mockProjectId}
          onStructuresChange={onStructuresChange}
        />,
      )

      await waitFor(() => {
        expect(
          screen.queryByText('Loading prompt structures...'),
        ).not.toBeInTheDocument()
      })

      const headerButton = screen.getByRole('button', {
        name: /Prompt Structures/i,
      })
      await userEvent.click(headerButton)

      // Find delete button by searching for buttons with red styling
      const allButtons = screen.getAllByRole('button')
      const deleteButton = allButtons.find((button) => {
        return button.className.includes('text-red-600')
      })

      if (deleteButton) {
        await userEvent.click(deleteButton)

        await waitFor(() => {
          expect(
            screen.getByText('Delete Prompt Structure'),
          ).toBeInTheDocument()
        })

        // Get all delete buttons and find the one in the modal (not the icon)
        const deleteButtons = screen.getAllByRole('button', { name: /Delete/i })
        const confirmButton = deleteButtons.find((btn) => {
          return btn.textContent === 'Delete' && !btn.querySelector('svg')
        })

        if (confirmButton) {
          await userEvent.click(confirmButton)

          await waitFor(() => {
            expect(onStructuresChange).toHaveBeenCalled()
          })
        }
      }
    })
  })

  describe('Prompt texts and read-only mode', () => {
    const openList = async () => {
      await waitFor(() => {
        expect(
          screen.queryByText('Loading prompt structures...'),
        ).not.toBeInTheDocument()
      })
      await userEvent.click(
        screen.getByRole('button', { name: /Prompt Structures/i }),
      )
    }

    it('unfolds the system and instruction prompt of a structure', async () => {
      render(<PromptStructuresManager projectId={mockProjectId} />)
      await openList()

      expect(
        screen.queryByTestId('prompt-structure-texts-simple-qa'),
      ).not.toBeInTheDocument()
      const card = screen.getByText('Simple Q&A').closest('[class*="p-4"]')!
      await userEvent.click(
        within(card as HTMLElement).getByRole('button', {
          name: 'Show prompts',
        }),
      )

      const texts = screen.getByTestId('prompt-structure-texts-simple-qa')
      expect(
        within(texts).getByText('You are a helpful assistant'),
      ).toBeInTheDocument()
      // Object-shaped prompts render as pretty JSON
      expect(
        within(texts).getByText(/"template": "Answer: \{\{question\}\}"/),
      ).toBeInTheDocument()
      // No evaluation_prompt on this structure, so no third block
      expect(
        within(texts).queryByText('Evaluation prompt'),
      ).not.toBeInTheDocument()

      await userEvent.click(
        screen.getByRole('button', { name: 'Hide prompts' }),
      )
      expect(
        screen.queryByTestId('prompt-structure-texts-simple-qa'),
      ).not.toBeInTheDocument()
    })

    it('shows the evaluation prompt of a structure when it has one', async () => {
      ;(apiClient.get as jest.Mock).mockResolvedValue({
        'legal-analysis': {
          ...mockStructures['legal-analysis'],
          evaluation_prompt: 'Grade the answer strictly',
        },
      })
      render(<PromptStructuresManager projectId={mockProjectId} />)
      await openList()
      await userEvent.click(
        screen.getByRole('button', { name: 'Show prompts' }),
      )

      const texts = screen.getByTestId('prompt-structure-texts-legal-analysis')
      expect(within(texts).getByText('Evaluation prompt')).toBeInTheDocument()
      expect(
        within(texts).getByText('Grade the answer strictly'),
      ).toBeInTheDocument()
    })

    it('hides add, edit, delete and activation for read-only viewers', async () => {
      render(<PromptStructuresManager projectId={mockProjectId} readOnly />)
      await openList()

      expect(screen.getByText('Legal Analysis')).toBeInTheDocument()
      expect(screen.queryByText('Add Structure')).not.toBeInTheDocument()
      expect(screen.queryByTitle('Edit')).not.toBeInTheDocument()
      for (const box of screen.getAllByRole('checkbox')) {
        expect(box).toBeDisabled()
      }
      // Prompt texts stay readable
      expect(
        screen.getAllByRole('button', { name: 'Show prompts' }),
      ).toHaveLength(2)
    })

    it('shows a neutral empty state without a create button when read-only', async () => {
      ;(apiClient.get as jest.Mock).mockResolvedValue({})
      render(<PromptStructuresManager projectId={mockProjectId} readOnly />)
      await openList()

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

    const openList = async () => {
      await waitFor(() => {
        expect(
          screen.queryByText('Loading prompt structures...'),
        ).not.toBeInTheDocument()
      })
      await userEvent.click(
        screen.getByRole('button', { name: /Prompt Structures/i }),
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
      await openList()

      expect(
        screen.queryByTestId('prompt-structure-format-appended'),
      ).not.toBeInTheDocument()
      expect(
        screen.queryByTestId('prompt-structure-format-fixed'),
      ).not.toBeInTheDocument()

      const card = screen.getByText('Fixed design').closest('[class*="p-4"]')!
      await userEvent.click(within(card as HTMLElement).getByTitle('Edit'))
      const config = JSON.parse(
        (screen.getByTestId('structure-config-textarea') as HTMLTextAreaElement)
          .value,
      )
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
      await openList()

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
      await openList()

      const appendedCard = screen
        .getByText('Appended')
        .closest('[class*="p-4"]') as HTMLElement
      await userEvent.click(
        within(appendedCard).getByRole('button', { name: 'Show prompts' }),
      )
      const texts = screen.getByTestId('prompt-structure-texts-appended')
      expect(
        within(texts).getByText('Appended to the instruction prompt'),
      ).toBeInTheDocument()
      expect(
        within(texts).getByText(/IMPORTANT: Respond ONLY with valid JSON/),
      ).toBeInTheDocument()

      const fixedCard = screen
        .getByText('Fixed design')
        .closest('[class*="p-4"]') as HTMLElement
      await userEvent.click(
        within(fixedCard).getByRole('button', { name: 'Show prompts' }),
      )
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
      await openList()

      for (const [key, name] of [
        ['fixed', 'Fixed design'],
        ['appended', 'Appended'],
      ]) {
        const card = screen.getByText(name).closest('[class*="p-4"]')!
        await userEvent.click(within(card as HTMLElement).getByTitle('Edit'))
        const config = JSON.parse(
          (
            screen.getByTestId(
              'structure-config-textarea',
            ) as HTMLTextAreaElement
          ).value,
        )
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
  })
})
