/**
 * @jest-environment jsdom
 */

import { ImportDataModal } from '@/components/projects/ImportDataModal'
import { useToast } from '@/components/shared/Toast'
import { useProgress } from '@/contexts/ProgressContext'
import { projectsAPI } from '@/lib/api/projects'
import { useProjectStore } from '@/stores/projectStore'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'

// Mock dependencies
jest.mock('@/contexts/ProgressContext', () => ({
  useProgress: jest.fn(),
}))

jest.mock('@/components/shared/Toast', () => ({
  useToast: jest.fn(),
}))

jest.mock('@/lib/api/projects', () => ({
  projectsAPI: {
    runNestedImportJob: jest.fn(),
  },
}))

// The modal serializes the assembled nested envelope into a JSON File and hands
// it to runNestedImportJob. Read that File back to assert on the parsed payload
// (the client-side parse/validation/field-mapping that used to be asserted via
// the importData call args).
async function uploadedImportEnvelope(callIndex = 0): Promise<any> {
  const call = (projectsAPI.runNestedImportJob as jest.Mock).mock.calls[
    callIndex
  ]
  const file = call[1] as File
  return JSON.parse(await file.text())
}

jest.mock('@/stores/projectStore', () => ({
  useProjectStore: jest.fn(),
}))

// The real CloudImportPanel talks to auth/progress contexts and the API —
// the modal only has to inject it in immediate mode with the project id.
jest.mock('@/components/projects/import/CloudImportPanel', () => ({
  CloudImportPanel: ({ mode, projectId }: any) => (
    <div
      data-testid="cloud-import-panel-stub"
      data-mode={mode}
      data-project-id={projectId}
    >
      cloud panel
    </div>
  ),
}))

jest.mock('@/contexts/I18nContext', () =>
  require('@/test-utils/i18nMock').i18nMock('en'),
)

jest.mock('@/components/tasks/ImportPreviewWithMapping', () => ({
  ImportPreviewWithMapping: ({
    onImport,
    onCancel,
  }: {
    onImport: (data: any[]) => void
    onCancel: () => void
  }) => (
    <div data-testid="import-preview-with-mapping">
      <button onClick={() => onImport([{ data: { text: 'mapped data' } }])}>
        Import Mapped
      </button>
      <button onClick={onCancel}>Cancel Mapping</button>
    </div>
  ),
}))

describe('ImportDataModal', () => {
  const mockOnClose = jest.fn()
  const mockOnImportComplete = jest.fn()
  const mockAddToast = jest.fn()
  const mockStartProgress = jest.fn()
  const mockUpdateProgress = jest.fn()
  const mockCompleteProgress = jest.fn()
  const mockFetchProject = jest.fn()

  const defaultProps = {
    isOpen: true,
    onClose: mockOnClose,
    projectId: 'test-project-123',
    onImportComplete: mockOnImportComplete,
  }

  const mockProject = {
    id: 'test-project-123',
    title: 'Test Project',
    label_config: '<View><Text name="text" value="$text"/></View>',
    description: 'Test description',
    created_at: '2025-01-01T00:00:00Z',
    updated_at: '2025-01-01T00:00:00Z',
  }

  beforeEach(() => {
    jest.clearAllMocks()
    ;(useToast as jest.Mock).mockReturnValue({
      addToast: mockAddToast,
    })
    ;(useProgress as jest.Mock).mockReturnValue({
      startProgress: mockStartProgress,
      updateProgress: mockUpdateProgress,
      completeProgress: mockCompleteProgress,
    })
    ;(useProjectStore as jest.Mock).mockReturnValue({
      fetchProject: mockFetchProject,
    })
    ;(projectsAPI.runNestedImportJob as jest.Mock).mockResolvedValue({
      job_id: 'job-1',
      status: 'completed',
      result: { created_tasks: 5 },
    })

    mockFetchProject.mockResolvedValue(mockProject)
  })

  describe('Modal Rendering', () => {
    it('renders modal when isOpen is true', () => {
      render(<ImportDataModal {...defaultProps} />)

      expect(
        screen.getByRole('heading', { name: 'Import Data' }),
      ).toBeInTheDocument()
      expect(
        screen.getByText(/Import data to create tasks in your project/i),
      ).toBeInTheDocument()
    })

    it('does not render modal when isOpen is false', () => {
      render(<ImportDataModal {...defaultProps} isOpen={false} />)

      expect(screen.queryByText('Import Data')).not.toBeInTheDocument()
    })

    it('fetches project template fields when modal opens', async () => {
      render(<ImportDataModal {...defaultProps} />)

      await waitFor(() => {
        expect(mockFetchProject).toHaveBeenCalledWith('test-project-123')
      })
    })

    it('displays template field requirements', async () => {
      render(<ImportDataModal {...defaultProps} />)

      await waitFor(() => {
        expect(screen.getByText('Data Field Requirements')).toBeInTheDocument()
      })

      expect(screen.getByText('$text')).toBeInTheDocument()
    })
  })

  describe('Tab Navigation', () => {
    it('renders all three tabs', () => {
      render(<ImportDataModal {...defaultProps} />)

      expect(screen.getByText('Upload raw data (JSON, CSV, TSV, TXT)')).toBeInTheDocument()
      expect(screen.getByText('Paste table/JSON')).toBeInTheDocument()
      expect(screen.getByText('Cloud storage')).toBeInTheDocument()
    })

    it('shows upload tab content by default', () => {
      render(<ImportDataModal {...defaultProps} />)

      expect(
        screen.getByText('Drop files here or click to upload'),
      ).toBeInTheDocument()
    })

    it('switches to paste tab when clicked', async () => {
      const user = userEvent.setup()
      render(<ImportDataModal {...defaultProps} />)

      await user.click(screen.getByText('Paste table/JSON'))

      expect(
        screen.getByPlaceholderText('Paste JSON, CSV, or plain text data...'),
      ).toBeInTheDocument()
    })

    it('shows the immediate-mode cloud import panel on the cloud tab', async () => {
      const user = userEvent.setup()
      render(<ImportDataModal {...defaultProps} />)

      await user.click(screen.getByText('Cloud storage'))

      const panel = screen.getByTestId('cloud-import-panel-stub')
      expect(panel).toHaveAttribute('data-mode', 'immediate')
      expect(panel).toHaveAttribute('data-project-id', defaultProps.projectId)
    })
  })

  describe('File Upload', () => {
    it('handles file selection via input', async () => {
      render(<ImportDataModal {...defaultProps} />)

      const file = new File(['{"data": {"text": "test"}}'], 'test.json', {
        type: 'application/json',
      })

      const input = document.querySelector(
        'input[type="file"]',
      ) as HTMLInputElement

      await userEvent.upload(input, file)

      await waitFor(() => {
        expect(screen.getByText('Selected: test.json')).toBeInTheDocument()
      })
    })

    it('displays selected file information', async () => {
      render(<ImportDataModal {...defaultProps} />)

      const file = new File(['test content'], 'test.txt', {
        type: 'text/plain',
      })
      const input = document.querySelector(
        'input[type="file"]',
      ) as HTMLInputElement

      await userEvent.upload(input, file)

      await waitFor(() => {
        expect(screen.getByText('Selected: test.txt')).toBeInTheDocument()
      })
    })

    it('allows removing selected file', async () => {
      const user = userEvent.setup()
      render(<ImportDataModal {...defaultProps} />)

      const file = new File(['test'], 'test.txt', { type: 'text/plain' })
      const input = document.querySelector(
        'input[type="file"]',
      ) as HTMLInputElement

      await userEvent.upload(input, file)
      await waitFor(() => screen.getByText('Selected: test.txt'))

      const removeButton = screen.getByRole('button', { name: /Remove/i })
      await user.click(removeButton)

      expect(screen.queryByText('Selected: test.txt')).not.toBeInTheDocument()
      expect(
        screen.getByText('Drop files here or click to upload'),
      ).toBeInTheDocument()
    })

    it('handles file drag and drop', async () => {
      render(<ImportDataModal {...defaultProps} />)

      const file = new File(['{"data": {"text": "test"}}'], 'dropped.json', {
        type: 'application/json',
      })

      const dropZone = screen.getByText(
        'Drop files here or click to upload',
      ).parentElement!

      fireEvent.dragOver(dropZone)
      fireEvent.drop(dropZone, {
        dataTransfer: { files: [file] },
      })

      await waitFor(() => {
        expect(screen.getByText('Selected: dropped.json')).toBeInTheDocument()
      })
    })

    it('clears pasted data when file is selected', async () => {
      render(<ImportDataModal {...defaultProps} />)

      const user = userEvent.setup()
      await user.click(screen.getByText('Paste table/JSON'))

      const textarea = screen.getByPlaceholderText(
        'Paste JSON, CSV, or plain text data...',
      )
      await user.type(textarea, 'some pasted data')

      await user.click(screen.getByText('Upload raw data (JSON, CSV, TSV, TXT)'))

      const file = new File(['test'], 'test.txt', { type: 'text/plain' })
      const input = document.querySelector(
        'input[type="file"]',
      ) as HTMLInputElement
      await userEvent.upload(input, file)

      await waitFor(() => {
        expect(screen.getByText('Selected: test.txt')).toBeInTheDocument()
      })
    })
  })

  describe('Paste Data', () => {
    it('accepts pasted data in textarea', async () => {
      const user = userEvent.setup()
      render(<ImportDataModal {...defaultProps} />)

      await user.click(screen.getByText('Paste table/JSON'))

      const textarea = screen.getByPlaceholderText(
        'Paste JSON, CSV, or plain text data...',
      )
      fireEvent.change(textarea, {
        target: { value: '{"data": {"text": "pasted"}}' },
      })

      expect(textarea).toHaveValue('{"data": {"text": "pasted"}}')
    })

    it('clears file selection when data is pasted', async () => {
      const user = userEvent.setup()
      render(<ImportDataModal {...defaultProps} />)

      // First select a file
      const file = new File(['test'], 'test.txt', { type: 'text/plain' })
      const input = document.querySelector(
        'input[type="file"]',
      ) as HTMLInputElement
      await userEvent.upload(input, file)

      await waitFor(() => screen.getByText('Selected: test.txt'))

      // Then paste data
      await user.click(screen.getByText('Paste table/JSON'))
      const textarea = screen.getByPlaceholderText(
        'Paste JSON, CSV, or plain text data...',
      )
      await user.type(textarea, 'some text')

      // File should be cleared
      await user.click(screen.getByText('Upload raw data (JSON, CSV, TSV, TXT)'))
      expect(screen.queryByText('Selected: test.txt')).not.toBeInTheDocument()
    })
  })

  describe('Import Button State', () => {
    it('disables import button when no data is provided', () => {
      render(<ImportDataModal {...defaultProps} />)

      const importButton = screen.getByRole('button', { name: /Import Data/i })
      expect(importButton).toBeDisabled()
    })

    it('enables import button when file is selected', async () => {
      render(<ImportDataModal {...defaultProps} />)

      const file = new File(['test'], 'test.txt', { type: 'text/plain' })
      const input = document.querySelector(
        'input[type="file"]',
      ) as HTMLInputElement

      await userEvent.upload(input, file)

      await waitFor(() => {
        const importButton = screen.getByRole('button', {
          name: /Import Data/i,
        })
        expect(importButton).toBeEnabled()
      })
    })

    it('enables import button when pasted data is provided', async () => {
      const user = userEvent.setup()
      render(<ImportDataModal {...defaultProps} />)

      await user.click(screen.getByText('Paste table/JSON'))
      const textarea = screen.getByPlaceholderText(
        'Paste JSON, CSV, or plain text data...',
      )
      await user.type(textarea, 'test data')

      const importButton = screen.getByRole('button', { name: /Import Data/i })
      expect(importButton).toBeEnabled()
    })

    it('disables buttons during import', async () => {
      const user = userEvent.setup()
      render(<ImportDataModal {...defaultProps} />)

      const file = new File(['{"data": {"text": "test"}}'], 'test.json', {
        type: 'application/json',
      })
      const input = document.querySelector(
        'input[type="file"]',
      ) as HTMLInputElement

      await userEvent.upload(input, file)
      await waitFor(() => screen.getByText('Selected: test.json'))

      const importButton = screen.getByRole('button', { name: /Import Data/i })
      await user.click(importButton)

      expect(importButton).toBeDisabled()
    })
  })

  describe('Import Process', () => {
    it('imports JSON file successfully', async () => {
      const user = userEvent.setup()
      render(<ImportDataModal {...defaultProps} />)

      const jsonContent = JSON.stringify([{ data: { text: 'test' } }])
      const file = new File([jsonContent], 'test.json', {
        type: 'application/json',
      })

      const input = document.querySelector(
        'input[type="file"]',
      ) as HTMLInputElement
      await userEvent.upload(input, file)

      await waitFor(() => screen.getByText('Selected: test.json'))

      const importButton = screen.getByRole('button', { name: /Import Data/i })
      await user.click(importButton)

      await waitFor(() => {
        expect(projectsAPI.runNestedImportJob).toHaveBeenCalledWith(
          'test-project-123',
          expect.any(File),
          expect.objectContaining({ onStatus: expect.any(Function) }),
        )
      })
      // The serialized envelope carries the parsed task list.
      expect(await uploadedImportEnvelope()).toEqual({
        data: [{ data: { text: 'test' } }],
      })
    })

    it('imports CSV file successfully', async () => {
      const user = userEvent.setup()
      render(<ImportDataModal {...defaultProps} />)

      const csvContent = 'text\nhello\nworld'
      const file = new File([csvContent], 'test.csv', { type: 'text/csv' })

      const input = document.querySelector(
        'input[type="file"]',
      ) as HTMLInputElement
      await userEvent.upload(input, file)

      await waitFor(() => screen.getByText('Selected: test.csv'))

      const importButton = screen.getByRole('button', { name: /Import Data/i })
      await user.click(importButton)

      await waitFor(() => {
        expect(projectsAPI.runNestedImportJob).toHaveBeenCalled()
      })
      expect(await uploadedImportEnvelope()).toEqual(
        expect.objectContaining({
          data: expect.arrayContaining([
            expect.objectContaining({ data: expect.any(Object) }),
          ]),
        }),
      )
    })

    it('says a file the project already imported added nothing', async () => {
      ;(projectsAPI.runNestedImportJob as jest.Mock).mockResolvedValue({
        job_id: 'job-2',
        status: 'completed',
        duplicate_of_job_id: 'job-1',
        result: {
          project_id: 'test-project-123',
          no_op: true,
          duplicate_of: {
            job_id: 'job-1',
            completed_at: '2026-11-19T08:00:00+00:00',
            payload_sha256: 'a'.repeat(64),
          },
        },
      })
      const user = userEvent.setup()
      render(<ImportDataModal {...defaultProps} />)

      const file = new File(['text\nhello'], 'test.csv', { type: 'text/csv' })
      const input = document.querySelector(
        'input[type="file"]',
      ) as HTMLInputElement
      await userEvent.upload(input, file)
      await waitFor(() => screen.getByText('Selected: test.csv'))
      await user.click(screen.getByRole('button', { name: /Import Data/i }))

      await waitFor(() => {
        expect(mockAddToast).toHaveBeenCalledWith(
          expect.stringContaining(
            'This file was already imported into this project on',
          ),
          'info',
        )
      })
      expect(mockAddToast).toHaveBeenCalledWith(
        expect.stringContaining('Nothing was added.'),
        'info',
      )
      expect(mockAddToast).not.toHaveBeenCalledWith(
        'Data imported successfully',
        'success',
      )
    })

    it('imports plain text successfully', async () => {
      const user = userEvent.setup()
      render(<ImportDataModal {...defaultProps} />)

      const textContent = 'Line 1\nLine 2\nLine 3'
      const file = new File([textContent], 'test.txt', { type: 'text/plain' })

      const input = document.querySelector(
        'input[type="file"]',
      ) as HTMLInputElement
      await userEvent.upload(input, file)

      await waitFor(() => screen.getByText('Selected: test.txt'))

      const importButton = screen.getByRole('button', { name: /Import Data/i })
      await user.click(importButton)

      await waitFor(() => {
        expect(projectsAPI.runNestedImportJob).toHaveBeenCalled()
      })
    })

    it('imports pasted JSON successfully', async () => {
      const user = userEvent.setup()
      render(<ImportDataModal {...defaultProps} />)

      await user.click(screen.getByText('Paste table/JSON'))
      const textarea = screen.getByPlaceholderText(
        'Paste JSON, CSV, or plain text data...',
      )
      fireEvent.change(textarea, {
        target: { value: JSON.stringify([{ data: { text: 'pasted' } }]) },
      })

      const importButton = screen.getByRole('button', { name: /Import Data/i })
      await user.click(importButton)

      await waitFor(() => {
        expect(projectsAPI.runNestedImportJob).toHaveBeenCalled()
      })
      expect(await uploadedImportEnvelope()).toEqual(
        expect.objectContaining({
          data: expect.arrayContaining([
            expect.objectContaining({ data: { text: 'pasted' } }),
          ]),
        }),
      )
    })

    it('shows progress indicators during import', async () => {
      const user = userEvent.setup()
      render(<ImportDataModal {...defaultProps} />)

      const file = new File(['{"data": {"text": "test"}}'], 'test.json', {
        type: 'application/json',
      })
      const input = document.querySelector(
        'input[type="file"]',
      ) as HTMLInputElement

      await userEvent.upload(input, file)
      await waitFor(() => screen.getByText('Selected: test.json'))

      const importButton = screen.getByRole('button', { name: /Import Data/i })
      await user.click(importButton)

      await waitFor(() => {
        expect(mockStartProgress).toHaveBeenCalledWith(
          expect.any(String),
          'Importing data...',
          expect.any(Object),
        )
        expect(mockUpdateProgress).toHaveBeenCalled()
        expect(mockCompleteProgress).toHaveBeenCalledWith(
          expect.any(String),
          'success',
        )
      })
    })

    it('displays success toast on successful import', async () => {
      const user = userEvent.setup()
      render(<ImportDataModal {...defaultProps} />)

      const file = new File(['{"data": {"text": "test"}}'], 'test.json', {
        type: 'application/json',
      })
      const input = document.querySelector(
        'input[type="file"]',
      ) as HTMLInputElement

      await userEvent.upload(input, file)
      await waitFor(() => screen.getByText('Selected: test.json'))

      const importButton = screen.getByRole('button', { name: /Import Data/i })
      await user.click(importButton)

      await waitFor(() => {
        expect(mockAddToast).toHaveBeenCalledWith(
          'Data imported successfully',
          'success',
        )
      })
    })

    it('calls onImportComplete after successful import', async () => {
      const user = userEvent.setup()
      render(<ImportDataModal {...defaultProps} />)

      const file = new File(['{"data": {"text": "test"}}'], 'test.json', {
        type: 'application/json',
      })
      const input = document.querySelector(
        'input[type="file"]',
      ) as HTMLInputElement

      await userEvent.upload(input, file)
      await waitFor(() => screen.getByText('Selected: test.json'))

      const importButton = screen.getByRole('button', { name: /Import Data/i })
      await user.click(importButton)

      await waitFor(
        () => {
          expect(mockOnImportComplete).toHaveBeenCalled()
        },
        { timeout: 3000 },
      )
    })

    it('closes modal after successful import', async () => {
      const user = userEvent.setup()
      render(<ImportDataModal {...defaultProps} />)

      const file = new File(['{"data": {"text": "test"}}'], 'test.json', {
        type: 'application/json',
      })
      const input = document.querySelector(
        'input[type="file"]',
      ) as HTMLInputElement

      await userEvent.upload(input, file)
      await waitFor(() => screen.getByText('Selected: test.json'))

      const importButton = screen.getByRole('button', { name: /Import Data/i })
      await user.click(importButton)

      await waitFor(
        () => {
          expect(mockOnClose).toHaveBeenCalled()
        },
        { timeout: 3000 },
      )
    })
  })

  describe('Error Handling', () => {
    it('handles invalid JSON format', async () => {
      const user = userEvent.setup()
      render(<ImportDataModal {...defaultProps} />)

      await user.click(screen.getByText('Paste table/JSON'))
      const textarea = screen.getByPlaceholderText(
        'Paste JSON, CSV, or plain text data...',
      )
      fireEvent.change(textarea, { target: { value: '{invalid json}' } })

      const importButton = screen.getByRole('button', { name: /Import Data/i })
      await user.click(importButton)

      await waitFor(() => {
        expect(mockAddToast).toHaveBeenCalledWith(
          'Failed to import data',
          'error',
        )
      })
    })

    it('handles API import failure', async () => {
      ;(projectsAPI.runNestedImportJob as jest.Mock).mockRejectedValue(
        new Error('Import failed'),
      )

      const user = userEvent.setup()
      render(<ImportDataModal {...defaultProps} />)

      const file = new File(['{"data": {"text": "test"}}'], 'test.json', {
        type: 'application/json',
      })
      const input = document.querySelector(
        'input[type="file"]',
      ) as HTMLInputElement

      await userEvent.upload(input, file)
      await waitFor(() => screen.getByText('Selected: test.json'))

      const importButton = screen.getByRole('button', { name: /Import Data/i })
      await user.click(importButton)

      await waitFor(() => {
        expect(mockAddToast).toHaveBeenCalledWith(expect.any(String), 'error')
        expect(mockCompleteProgress).toHaveBeenCalledWith(
          expect.any(String),
          'error',
        )
      })
    })

    it.each([
      [
        'the API refusal',
        {
          response: {
            status: 422,
            data: {
              detail: {
                code: 'multi_task_unsupported',
                message: 'Linked exams hold exactly one task.',
              },
            },
          },
        },
      ],
      [
        'the failed import job',
        new Error(
          '422: multi_task_unsupported: This exam is linked to a learning platform activity.',
        ),
      ],
    ])(
      'explains the one-task limit of a linked exam (%s)',
      async (_label, rejection) => {
        ;(projectsAPI.runNestedImportJob as jest.Mock).mockRejectedValue(
          rejection,
        )

        const user = userEvent.setup()
        render(<ImportDataModal {...defaultProps} />)

        const file = new File(['{"data": {"text": "test"}}'], 'test.json', {
          type: 'application/json',
        })
        const input = document.querySelector(
          'input[type="file"]',
        ) as HTMLInputElement

        await userEvent.upload(input, file)
        await waitFor(() => screen.getByText('Selected: test.json'))
        await user.click(screen.getByRole('button', { name: /Import Data/i }))

        await waitFor(() => {
          expect(mockAddToast).toHaveBeenCalledWith(
            "This exam is linked as a whole to a learning platform activity, so it holds exactly one task. Bind the activity to the exam's task first, then you can import further tasks.",
            'error',
          )
        })
      },
    )

    it('handles authentication errors', async () => {
      ;(projectsAPI.runNestedImportJob as jest.Mock).mockRejectedValue({
        response: { status: 401 },
      })

      const user = userEvent.setup()
      render(<ImportDataModal {...defaultProps} />)

      const file = new File(['{"data": {"text": "test"}}'], 'test.json', {
        type: 'application/json',
      })
      const input = document.querySelector(
        'input[type="file"]',
      ) as HTMLInputElement

      await userEvent.upload(input, file)
      await waitFor(() => screen.getByText('Selected: test.json'))

      const importButton = screen.getByRole('button', { name: /Import Data/i })
      await user.click(importButton)

      await waitFor(() => {
        expect(mockAddToast).toHaveBeenCalledWith(
          'Failed to import data',
          'error',
        )
      })
    })

    it('handles permission errors', async () => {
      ;(projectsAPI.runNestedImportJob as jest.Mock).mockRejectedValue({
        response: { status: 403 },
      })

      const user = userEvent.setup()
      render(<ImportDataModal {...defaultProps} />)

      const file = new File(['{"data": {"text": "test"}}'], 'test.json', {
        type: 'application/json',
      })
      const input = document.querySelector(
        'input[type="file"]',
      ) as HTMLInputElement

      await userEvent.upload(input, file)
      await waitFor(() => screen.getByText('Selected: test.json'))

      const importButton = screen.getByRole('button', { name: /Import Data/i })
      await user.click(importButton)

      await waitFor(() => {
        expect(mockAddToast).toHaveBeenCalledWith(
          'Failed to import data',
          'error',
        )
      })
    })
  })

  describe('Field Mapping', () => {
    it('shows field mapping when validation fails', async () => {
      const user = userEvent.setup()
      render(<ImportDataModal {...defaultProps} />)

      // Import data that doesn't match template fields
      const file = new File(
        ['{"data": {"wrong_field": "test"}}'],
        'test.json',
        { type: 'application/json' },
      )
      const input = document.querySelector(
        'input[type="file"]',
      ) as HTMLInputElement

      await userEvent.upload(input, file)
      await waitFor(() => screen.getByText('Selected: test.json'))

      const importButton = screen.getByRole('button', { name: /Import Data/i })
      await user.click(importButton)

      await waitFor(() => {
        expect(screen.getByText('Import Validation Error')).toBeInTheDocument()
      })
    })

    it('displays validation errors in mapping view', async () => {
      const user = userEvent.setup()
      render(<ImportDataModal {...defaultProps} />)

      const file = new File(
        ['{"data": {"wrong_field": "test"}}'],
        'test.json',
        { type: 'application/json' },
      )
      const input = document.querySelector(
        'input[type="file"]',
      ) as HTMLInputElement

      await userEvent.upload(input, file)
      await waitFor(() => screen.getByText('Selected: test.json'))

      const importButton = screen.getByRole('button', { name: /Import Data/i })
      await user.click(importButton)

      await waitFor(() => {
        expect(screen.getByText('Import Validation Error')).toBeInTheDocument()
      })
    })

    it('shows import anyway option when validation fails', async () => {
      const user = userEvent.setup()
      render(<ImportDataModal {...defaultProps} />)

      // Wait for template fields to load
      await waitFor(() => screen.getByText('$text'))

      const file = new File(
        [JSON.stringify([{ data: { wrong_field: 'test' } }])],
        'test.json',
        { type: 'application/json' },
      )
      const input = document.querySelector(
        'input[type="file"]',
      ) as HTMLInputElement

      await userEvent.upload(input, file)
      await waitFor(() => screen.getByText('Selected: test.json'))

      const importButton = screen.getByRole('button', { name: /Import Data/i })
      await user.click(importButton)

      // Verify validation error and "Import Anyway" button appear
      await waitFor(
        () => {
          expect(screen.getByText('Import Anyway')).toBeInTheDocument()
          expect(
            screen.getByText(/Import Validation Error/i),
          ).toBeInTheDocument()
          expect(mockAddToast).toHaveBeenCalledWith(
            "Some fields don't match your template. You can import as-is or use field mapping.",
            'error',
          )
        },
        { timeout: 3000 },
      )
    })

    it('closes field mapping view when cancelled', async () => {
      const user = userEvent.setup()
      render(<ImportDataModal {...defaultProps} />)

      const file = new File(
        ['{"data": {"wrong_field": "test"}}'],
        'test.json',
        { type: 'application/json' },
      )
      const input = document.querySelector(
        'input[type="file"]',
      ) as HTMLInputElement

      await userEvent.upload(input, file)
      await waitFor(() => screen.getByText('Selected: test.json'))

      const importButton = screen.getByRole('button', { name: /Import Data/i })
      await user.click(importButton)

      await waitFor(() => screen.getByText('Import Validation Error'))

      const cancelButton = screen.getByRole('button', {
        name: /Cancel Mapping/i,
      })
      await user.click(cancelButton)

      expect(
        screen.queryByText('Import Validation Error'),
      ).not.toBeInTheDocument()
    })
  })

  describe('Modal Close', () => {
    it('closes modal when cancel button is clicked', async () => {
      const user = userEvent.setup()
      render(<ImportDataModal {...defaultProps} />)

      const cancelButton = screen.getByRole('button', { name: /Cancel/i })
      await user.click(cancelButton)

      expect(mockOnClose).toHaveBeenCalled()
    })

    it('prevents closing during import', async () => {
      // Mock a slow import
      ;(projectsAPI.runNestedImportJob as jest.Mock).mockImplementation(
        () =>
          new Promise((resolve) => {
            setTimeout(
              () =>
                resolve({
                  job_id: 'job-1',
                  status: 'completed',
                  result: { created_tasks: 1 },
                }),
              100,
            )
          }),
      )

      render(<ImportDataModal {...defaultProps} />)

      const file = new File(
        [JSON.stringify([{ data: { text: 'test' } }])],
        'test.json',
        {
          type: 'application/json',
        },
      )
      const input = document.querySelector(
        'input[type="file"]',
      ) as HTMLInputElement

      await userEvent.upload(input, file)
      await waitFor(() => screen.getByText('Selected: test.json'))

      const importButton = screen.getByRole('button', { name: /Import Data/i })
      await userEvent.click(importButton)

      // Check that cancel button is disabled during import
      await waitFor(() => {
        const cancelButton = screen.getByRole('button', { name: /Cancel/i })
        expect(cancelButton).toBeDisabled()
      })
    })
  })

  describe('Format Detection', () => {
    it('detects JSON format from pasted content', async () => {
      const user = userEvent.setup()
      render(<ImportDataModal {...defaultProps} />)

      await user.click(screen.getByText('Paste table/JSON'))
      const textarea = screen.getByPlaceholderText(
        'Paste JSON, CSV, or plain text data...',
      )
      fireEvent.change(textarea, {
        target: { value: '{"data": {"text": "test"}}' },
      })

      const importButton = screen.getByRole('button', { name: /Import Data/i })
      await user.click(importButton)

      await waitFor(() => {
        expect(projectsAPI.runNestedImportJob).toHaveBeenCalled()
      })
    })

    it('detects CSV format from pasted content', async () => {
      const user = userEvent.setup()
      render(<ImportDataModal {...defaultProps} />)

      await user.click(screen.getByText('Paste table/JSON'))
      const textarea = screen.getByPlaceholderText(
        'Paste JSON, CSV, or plain text data...',
      )
      await user.type(textarea, 'text\nhello\nworld')

      const importButton = screen.getByRole('button', { name: /Import Data/i })
      await user.click(importButton)

      await waitFor(() => {
        expect(projectsAPI.runNestedImportJob).toHaveBeenCalled()
      })
    })

    it('detects TSV format from pasted content', async () => {
      const user = userEvent.setup()
      render(<ImportDataModal {...defaultProps} />)

      await user.click(screen.getByText('Paste table/JSON'))
      const textarea = screen.getByPlaceholderText(
        'Paste JSON, CSV, or plain text data...',
      )
      fireEvent.change(textarea, {
        target: { value: 'text\thello\nworld\ttest' },
      })

      const importButton = screen.getByRole('button', { name: /Import Data/i })
      await user.click(importButton)

      await waitFor(() => {
        expect(projectsAPI.runNestedImportJob).toHaveBeenCalled()
      })
    })
  })

  describe('Structured exam tab', () => {
    const { registerSlot } = jest.requireActual('@/lib/extensions/slots')
    const examConfig =
      '<View><Text name="sachverhalt" value="$sachverhalt"/>' +
      '<Loesung name="loesung" toName="sachverhalt"/></View>'

    beforeEach(() => {
      registerSlot(
        'ImportDataStructuredEntry',
        ({ projectId, onPastedDataChange }: any) => (
          <button
            data-testid="structured-entry-stub"
            data-project-id={projectId}
            onClick={() =>
              onPastedDataChange(
                JSON.stringify([{ sachverhalt: 'Fall', musterloesung: 'Lsg' }]),
              )
            }
          >
            exam form
          </button>
        ),
      )
    })

    afterEach(() => {
      registerSlot('ImportDataStructuredEntry', null as any)
    })

    it('leads with the structured tab on exam projects and imports its task', async () => {
      const user = userEvent.setup()
      mockFetchProject.mockResolvedValue({
        ...mockProject,
        label_config: examConfig,
      })
      render(<ImportDataModal {...defaultProps} projectKind="exam" />)

      const stub = await screen.findByTestId('structured-entry-stub')
      expect(stub).toHaveAttribute('data-project-id', 'test-project-123')
      await user.click(stub)
      await user.click(screen.getByRole('button', { name: /Import Data/i }))

      await waitFor(() =>
        expect(projectsAPI.runNestedImportJob).toHaveBeenCalled(),
      )
      const envelope = await uploadedImportEnvelope()
      expect(JSON.stringify(envelope)).toContain('"sachverhalt":"Fall"')
    })

    it('offers the tab when only the label config is exam-shaped', async () => {
      mockFetchProject.mockResolvedValue({
        ...mockProject,
        label_config: examConfig,
      })
      render(<ImportDataModal {...defaultProps} />)

      expect(
        await screen.findByTestId('import-modal-structured-tab'),
      ).toBeInTheDocument()
    })

    it('has no structured tab on non-exam projects', async () => {
      render(<ImportDataModal {...defaultProps} projectKind="generic" />)

      await waitFor(() => expect(mockFetchProject).toHaveBeenCalled())
      expect(
        screen.queryByTestId('import-modal-structured-tab'),
      ).not.toBeInTheDocument()
    })
  })
})
