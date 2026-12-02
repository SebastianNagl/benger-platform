/**
 * CustomModelFormModal — register/edit form for custom models (BYOM).
 */

import { customModelsAPI } from '@/lib/api/customModels'
import type { CustomModel } from '@/lib/api/types'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { CustomModelFormModal } from '../CustomModelFormModal'

jest.mock('@/lib/api/customModels', () => ({
  customModelsAPI: {
    create: jest.fn(),
    update: jest.fn(),
    testConnection: jest.fn(),
  },
}))

const createdModel: CustomModel = {
  id: 'custom-new',
  name: 'My Model',
  description: 'Desc',
  provider: 'Custom',
  model_type: 'chat',
  capabilities: ['text-generation'],
  base_url: 'https://api.example.com/v1',
  endpoint_model_name: 'llama-x',
  requires_api_key: true,
  input_cost_per_million: 1.5,
  output_cost_per_million: 2,
  parameter_constraints: null,
  is_active: true,
  is_official: false,
  created_by: 'user-1',
  created_by_username: 'me',
  is_private: true,
  is_public: false,
  organization_ids: [],
  has_credential: true,
  can_edit: true,
  created_at: '2026-01-01T00:00:00Z',
  updated_at: null,
}

const existingModel: CustomModel = {
  ...createdModel,
  id: 'custom-42',
  name: 'Old Name',
  description: '',
  input_cost_per_million: null,
  output_cost_per_million: null,
}

describe('CustomModelFormModal', () => {
  const mockOnClose = jest.fn()
  const mockOnSaved = jest.fn()

  beforeEach(() => {
    jest.clearAllMocks()
    ;(customModelsAPI.create as jest.Mock).mockResolvedValue(createdModel)
    ;(customModelsAPI.update as jest.Mock).mockResolvedValue(existingModel)
    ;(customModelsAPI.testConnection as jest.Mock).mockResolvedValue({
      status: 'success',
      message: 'Connection ok',
    })
  })

  const fillRequired = async (
    user: ReturnType<typeof userEvent.setup>,
    baseUrl = 'https://api.example.com/v1',
  ) => {
    await user.type(screen.getByTestId('custom-model-name-input'), 'My Model')
    await user.type(screen.getByTestId('custom-model-base-url-input'), baseUrl)
    await user.type(
      screen.getByTestId('custom-model-endpoint-name-input'),
      'llama-x',
    )
  }

  describe('Validation', () => {
    it('rejects an empty form and does not call create', async () => {
      const user = userEvent.setup()
      render(<CustomModelFormModal isOpen onClose={mockOnClose} />)

      await user.click(screen.getByTestId('custom-model-form-submit'))

      expect(screen.getByTestId('custom-model-error-name')).toBeInTheDocument()
      expect(
        screen.getByTestId('custom-model-error-base_url'),
      ).toBeInTheDocument()
      expect(
        screen.getByTestId('custom-model-error-endpoint_model_name'),
      ).toBeInTheDocument()
      expect(customModelsAPI.create).not.toHaveBeenCalled()
    })

    it('rejects a non-URL base_url', async () => {
      const user = userEvent.setup()
      render(<CustomModelFormModal isOpen onClose={mockOnClose} />)

      await fillRequired(user, 'not-a-url')
      await user.click(screen.getByTestId('custom-model-form-submit'))

      expect(
        screen.getByTestId('custom-model-error-base_url'),
      ).toBeInTheDocument()
      expect(customModelsAPI.create).not.toHaveBeenCalled()
    })

    it('rejects a non-http(s) scheme', async () => {
      const user = userEvent.setup()
      render(<CustomModelFormModal isOpen onClose={mockOnClose} />)

      await fillRequired(user, 'ftp://x')
      await user.click(screen.getByTestId('custom-model-form-submit'))

      expect(
        screen.getByTestId('custom-model-error-base_url'),
      ).toBeInTheDocument()
      expect(customModelsAPI.create).not.toHaveBeenCalled()
    })

    it('accepts http://localhost URLs', async () => {
      const user = userEvent.setup()
      render(<CustomModelFormModal isOpen onClose={mockOnClose} />)

      await fillRequired(user, 'http://localhost:8000/v1')

      expect(
        screen.queryByTestId('custom-model-http-warning'),
      ).not.toBeInTheDocument()

      await user.click(screen.getByTestId('custom-model-form-submit'))

      await waitFor(() => {
        expect(customModelsAPI.create).toHaveBeenCalled()
      })
      expect(
        screen.queryByTestId('custom-model-error-base_url'),
      ).not.toBeInTheDocument()
    })

    it('warns about plain http to a non-localhost host', async () => {
      const user = userEvent.setup()
      render(<CustomModelFormModal isOpen onClose={mockOnClose} />)

      await user.type(
        screen.getByTestId('custom-model-base-url-input'),
        'http://myserver.example.com/v1',
      )

      expect(
        screen.getByTestId('custom-model-http-warning'),
      ).toBeInTheDocument()
    })

    it('escalates the http warning when an API key is required', async () => {
      const user = userEvent.setup()
      render(<CustomModelFormModal isOpen onClose={mockOnClose} />)

      await user.type(
        screen.getByTestId('custom-model-base-url-input'),
        'http://myserver.example.com/v1',
      )

      // requires_api_key defaults to true → the bearer-in-plaintext warning
      // shows (issue #274 item 2: warn, don't block)
      expect(
        screen.getByTestId('custom-model-http-key-warning'),
      ).toBeInTheDocument()

      // Turning the key requirement off drops the escalated warning but
      // keeps the generic http one
      const toggle = screen
        .getByTestId('custom-model-requires-key-toggle')
        .querySelector('button')
      await user.click(toggle!)

      expect(
        screen.queryByTestId('custom-model-http-key-warning'),
      ).not.toBeInTheDocument()
      expect(
        screen.getByTestId('custom-model-http-warning'),
      ).toBeInTheDocument()
    })

    it('does not show the key warning for https endpoints', async () => {
      const user = userEvent.setup()
      render(<CustomModelFormModal isOpen onClose={mockOnClose} />)

      await user.type(
        screen.getByTestId('custom-model-base-url-input'),
        'https://myserver.example.com/v1',
      )

      expect(
        screen.queryByTestId('custom-model-http-key-warning'),
      ).not.toBeInTheDocument()
    })

    it('enforces both-or-neither pricing', async () => {
      const user = userEvent.setup()
      render(<CustomModelFormModal isOpen onClose={mockOnClose} />)

      await fillRequired(user)
      await user.type(
        screen.getByTestId('custom-model-input-cost-input'),
        '1.5',
      )
      await user.click(screen.getByTestId('custom-model-form-submit'))

      expect(
        screen.getByTestId('custom-model-error-input_cost'),
      ).toBeInTheDocument()
      expect(customModelsAPI.create).not.toHaveBeenCalled()
    })
  })

  describe('Create', () => {
    it('POSTs the full payload and shows the success step', async () => {
      const user = userEvent.setup()
      render(
        <CustomModelFormModal
          isOpen
          onClose={mockOnClose}
          onSaved={mockOnSaved}
        />,
      )

      await fillRequired(user)
      await user.type(
        screen.getByTestId('custom-model-description-input'),
        'Desc',
      )
      await user.type(
        screen.getByTestId('custom-model-input-cost-input'),
        '1.5',
      )
      await user.type(screen.getByTestId('custom-model-output-cost-input'), '2')
      await user.type(
        screen.getByTestId('custom-model-api-key-input'),
        'sk-abc',
      )
      await user.click(screen.getByTestId('custom-model-form-submit'))

      await waitFor(() => {
        expect(customModelsAPI.create).toHaveBeenCalledWith({
          name: 'My Model',
          description: 'Desc',
          base_url: 'https://api.example.com/v1',
          endpoint_model_name: 'llama-x',
          requires_api_key: true,
          input_cost_per_million: 1.5,
          output_cost_per_million: 2,
          api_key: 'sk-abc',
        })
      })

      // Success step with test-connection offer; modal stays open.
      expect(
        screen.getByTestId('custom-model-form-success'),
      ).toBeInTheDocument()
      expect(mockOnSaved).toHaveBeenCalledWith(createdModel)
      expect(mockOnClose).not.toHaveBeenCalled()

      await user.click(screen.getByTestId('custom-model-form-test-button'))

      await waitFor(() => {
        expect(customModelsAPI.testConnection).toHaveBeenCalledWith(
          'custom-new',
        )
      })
      expect(
        screen.getByTestId('custom-model-form-test-result'),
      ).toHaveTextContent('Connection ok')

      await user.click(screen.getByTestId('custom-model-form-close-button'))
      expect(mockOnClose).toHaveBeenCalled()
    })
  })

  describe('Edit', () => {
    it('prefills the form and PATCHes only the changed fields', async () => {
      const user = userEvent.setup()
      render(
        <CustomModelFormModal
          isOpen
          onClose={mockOnClose}
          model={existingModel}
          onSaved={mockOnSaved}
        />,
      )

      const nameInput = screen.getByTestId(
        'custom-model-name-input',
      ) as HTMLInputElement
      expect(nameInput.value).toBe('Old Name')
      expect(
        (screen.getByTestId('custom-model-base-url-input') as HTMLInputElement)
          .value,
      ).toBe('https://api.example.com/v1')

      // No api_key field in edit mode - credentials live in the row.
      expect(
        screen.queryByTestId('custom-model-api-key-input'),
      ).not.toBeInTheDocument()

      await user.clear(nameInput)
      await user.type(nameInput, 'New Name')
      await user.click(screen.getByTestId('custom-model-form-submit'))

      await waitFor(() => {
        expect(customModelsAPI.update).toHaveBeenCalledWith('custom-42', {
          name: 'New Name',
        })
      })
      expect(mockOnClose).toHaveBeenCalled()
    })
  })

  describe('Error handling', () => {
    it('flattens a FastAPI 422 detail array into a string instead of crashing', async () => {
      const user = userEvent.setup()
      // FastAPI 422: detail is an array of {loc, msg, ...} objects. Rendering
      // that array as a JSX child would throw; the form must show a string.
      ;(customModelsAPI.create as jest.Mock).mockRejectedValue({
        response: {
          data: {
            detail: [
              {
                loc: ['body', 'endpoint_model_name'],
                msg: 'String should have at most 255 characters',
                type: 'string_too_long',
              },
            ],
          },
        },
      })
      render(
        <CustomModelFormModal
          isOpen
          onClose={mockOnClose}
          onSaved={mockOnSaved}
        />,
      )
      await fillRequired(user)
      await user.click(screen.getByTestId('custom-model-form-submit'))

      const banner = await screen.findByTestId('custom-model-form-error')
      expect(banner).toHaveTextContent(
        'String should have at most 255 characters',
      )
      // The banner is a plain string node — no React "Objects are not valid
      // as a React child" crash (the test would have thrown on render).
    })

    it('rejects an over-255-char endpoint model name before hitting the API', async () => {
      const user = userEvent.setup()
      render(
        <CustomModelFormModal
          isOpen
          onClose={mockOnClose}
          onSaved={mockOnSaved}
        />,
      )
      await user.type(screen.getByTestId('custom-model-name-input'), 'M')
      await user.type(
        screen.getByTestId('custom-model-base-url-input'),
        'https://api.example.com/v1',
      )
      // maxLength on the input caps typed length, so set the value directly
      // to simulate a paste of an over-long identifier.
      const endpointInput = screen.getByTestId(
        'custom-model-endpoint-name-input',
      ) as HTMLInputElement
      endpointInput.setAttribute('maxlength', '10000')
      await user.type(endpointInput, 'x'.repeat(256))
      await user.click(screen.getByTestId('custom-model-form-submit'))

      await waitFor(() => {
        expect(
          screen.getByTestId('custom-model-error-endpoint_model_name'),
        ).toBeInTheDocument()
      })
      expect(customModelsAPI.create).not.toHaveBeenCalled()
    })
  })

  describe('Reasoning parameter (default_config.reasoning_config)', () => {
    it('create: default None sends no default_config', async () => {
      const user = userEvent.setup()
      render(
        <CustomModelFormModal
          isOpen
          onClose={mockOnClose}
          onSaved={mockOnSaved}
        />,
      )
      await fillRequired(user)
      await user.click(screen.getByTestId('custom-model-form-submit'))
      await waitFor(() => expect(customModelsAPI.create).toHaveBeenCalled())
      const payload = (customModelsAPI.create as jest.Mock).mock.calls[0][0]
      expect(payload.default_config).toBeUndefined()
    })

    it('create: selecting an effort knob declares reasoning_config', async () => {
      const user = userEvent.setup()
      render(
        <CustomModelFormModal
          isOpen
          onClose={mockOnClose}
          onSaved={mockOnSaved}
        />,
      )
      await fillRequired(user)
      await user.selectOptions(
        screen.getByTestId('custom-model-reasoning-select'),
        'reasoning_effort',
      )
      await user.click(screen.getByTestId('custom-model-form-submit'))
      await waitFor(() => expect(customModelsAPI.create).toHaveBeenCalled())
      const payload = (customModelsAPI.create as jest.Mock).mock.calls[0][0]
      // Full shape (#274 item 1): a bare {parameter} declared the knob but
      // rendered no control, so no value ever reached the payload.
      expect(payload.default_config).toEqual({
        reasoning_config: {
          parameter: 'reasoning_effort',
          type: 'select',
          values: ['low', 'medium', 'high'],
          default: 'medium',
          label: 'Thinking/Reasoning Level',
        },
      })
    })

    it('create: the thinking switch is declared off', async () => {
      const user = userEvent.setup()
      render(
        <CustomModelFormModal
          isOpen
          onClose={mockOnClose}
          onSaved={mockOnSaved}
        />,
      )
      await fillRequired(user)
      await user.selectOptions(
        screen.getByTestId('custom-model-reasoning-select'),
        'enable_thinking',
      )
      await user.click(screen.getByTestId('custom-model-form-submit'))
      await waitFor(() => expect(customModelsAPI.create).toHaveBeenCalled())
      const payload = (customModelsAPI.create as jest.Mock).mock.calls[0][0]
      expect(payload.default_config).toEqual({
        reasoning_config: {
          parameter: 'enable_thinking',
          type: 'select',
          values: ['off', 'on'],
          default: 'off',
          label: 'Thinking',
        },
      })
    })

    it('edit: changing the knob merges with other default_config keys', async () => {
      const user = userEvent.setup()
      const modelWithConfig: CustomModel = {
        ...existingModel,
        default_config: {
          reasoning_config: { parameter: 'reasoning_effort' },
          some_other_key: 'kept',
        },
      }
      render(
        <CustomModelFormModal
          isOpen
          model={modelWithConfig}
          onClose={mockOnClose}
          onSaved={mockOnSaved}
        />,
      )
      const select = screen.getByTestId(
        'custom-model-reasoning-select',
      ) as HTMLSelectElement
      expect(select.value).toBe('reasoning_effort')
      await user.selectOptions(select, 'thinking_budget')
      await user.click(screen.getByTestId('custom-model-form-submit'))
      await waitFor(() => expect(customModelsAPI.update).toHaveBeenCalled())
      const payload = (customModelsAPI.update as jest.Mock).mock.calls[0][1]
      expect(payload.default_config).toEqual({
        reasoning_config: {
          parameter: 'thinking_budget',
          type: 'budget',
          presets: [
            { label: 'Low', value: 2048 },
            { label: 'Medium', value: 8192 },
            { label: 'High', value: 24576 },
          ],
          min: 1024,
          max: 128000,
          default: 8192,
          label: 'Thinking/Reasoning Budget (tokens)',
        },
        some_other_key: 'kept',
      })
    })

    it('edit: a customized full config for the same param is preserved', async () => {
      const user = userEvent.setup()
      const customized = {
        parameter: 'reasoning_effort',
        type: 'select',
        values: ['minimal', 'max'],
        default: 'max',
        label: 'Custom label',
      }
      const modelWithConfig: CustomModel = {
        ...existingModel,
        default_config: { reasoning_config: customized },
      }
      render(
        <CustomModelFormModal
          isOpen
          model={modelWithConfig}
          onClose={mockOnClose}
          onSaved={mockOnSaved}
        />,
      )
      // Same param stays selected; a template must NOT clobber the
      // customized declaration.
      await user.type(screen.getByTestId('custom-model-name-input'), '2')
      await user.click(screen.getByTestId('custom-model-form-submit'))
      await waitFor(() => expect(customModelsAPI.update).toHaveBeenCalled())
      const payload = (customModelsAPI.update as jest.Mock).mock.calls[0][1]
      expect('default_config' in payload).toBe(false)
    })

    it('edit: switching to None clears reasoning_config but keeps other keys', async () => {
      const user = userEvent.setup()
      const modelWithConfig: CustomModel = {
        ...existingModel,
        default_config: {
          reasoning_config: { parameter: 'reasoning_effort' },
          some_other_key: 'kept',
        },
      }
      render(
        <CustomModelFormModal
          isOpen
          model={modelWithConfig}
          onClose={mockOnClose}
          onSaved={mockOnSaved}
        />,
      )
      await user.selectOptions(
        screen.getByTestId('custom-model-reasoning-select'),
        'none',
      )
      await user.click(screen.getByTestId('custom-model-form-submit'))
      await waitFor(() => expect(customModelsAPI.update).toHaveBeenCalled())
      const payload = (customModelsAPI.update as jest.Mock).mock.calls[0][1]
      expect(payload.default_config).toEqual({ some_other_key: 'kept' })
    })

    it('edit: unchanged knob sends no default_config field', async () => {
      const user = userEvent.setup()
      render(
        <CustomModelFormModal
          isOpen
          model={existingModel}
          onClose={mockOnClose}
          onSaved={mockOnSaved}
        />,
      )
      await user.type(screen.getByTestId('custom-model-name-input'), '2')
      await user.click(screen.getByTestId('custom-model-form-submit'))
      await waitFor(() => expect(customModelsAPI.update).toHaveBeenCalled())
      const payload = (customModelsAPI.update as jest.Mock).mock.calls[0][1]
      expect('default_config' in payload).toBe(false)
    })
  })

  describe('Concurrent requests (max_concurrent_requests)', () => {
    const limitInput = () =>
      screen.getByTestId(
        'custom-model-max-concurrent-requests-input',
      ) as HTMLInputElement

    it('create: an empty field sends no limit (the default applies)', async () => {
      const user = userEvent.setup()
      render(<CustomModelFormModal isOpen onClose={mockOnClose} />)

      await fillRequired(user)
      await user.click(screen.getByTestId('custom-model-form-submit'))

      await waitFor(() => expect(customModelsAPI.create).toHaveBeenCalled())
      const payload = (customModelsAPI.create as jest.Mock).mock.calls[0][0]
      expect('max_concurrent_requests' in payload).toBe(false)
    })

    it('create: sends the typed limit', async () => {
      const user = userEvent.setup()
      render(<CustomModelFormModal isOpen onClose={mockOnClose} />)

      await fillRequired(user)
      await user.type(limitInput(), '3')
      await user.click(screen.getByTestId('custom-model-form-submit'))

      await waitFor(() => expect(customModelsAPI.create).toHaveBeenCalled())
      const payload = (customModelsAPI.create as jest.Mock).mock.calls[0][0]
      expect(payload.max_concurrent_requests).toBe(3)
    })

    it.each(['0', '257', '1.5'])(
      'rejects %s before calling the API',
      async (value) => {
        const user = userEvent.setup()
        render(<CustomModelFormModal isOpen onClose={mockOnClose} />)

        await fillRequired(user)
        await user.type(limitInput(), value)
        await user.click(screen.getByTestId('custom-model-form-submit'))

        expect(
          await screen.findByText(
            'customModels.form.maxConcurrentRequestsInvalid',
          ),
        ).toBeInTheDocument()
        expect(customModelsAPI.create).not.toHaveBeenCalled()
      },
    )

    it('edit: prefills the stored limit and clearing it resets to the default', async () => {
      const user = userEvent.setup()
      render(
        <CustomModelFormModal
          isOpen
          onClose={mockOnClose}
          model={{ ...existingModel, max_concurrent_requests: 4 }}
        />,
      )

      expect(limitInput().value).toBe('4')
      await user.clear(limitInput())
      await user.click(screen.getByTestId('custom-model-form-submit'))

      await waitFor(() =>
        expect(customModelsAPI.update).toHaveBeenCalledWith('custom-42', {
          max_concurrent_requests: null,
        }),
      )
    })

    it('edit: an unchanged limit is not sent', async () => {
      const user = userEvent.setup()
      render(
        <CustomModelFormModal
          isOpen
          onClose={mockOnClose}
          model={{ ...existingModel, max_concurrent_requests: 4 }}
        />,
      )

      await user.clear(screen.getByTestId('custom-model-name-input'))
      await user.type(screen.getByTestId('custom-model-name-input'), 'Renamed')
      await user.click(screen.getByTestId('custom-model-form-submit'))

      await waitFor(() => expect(customModelsAPI.update).toHaveBeenCalled())
      const payload = (customModelsAPI.update as jest.Mock).mock.calls[0][1]
      expect('max_concurrent_requests' in payload).toBe(false)
    })
  })

  describe('Request timeout (request_timeout_seconds)', () => {
    const timeoutInput = () =>
      screen.getByTestId(
        'custom-model-request-timeout-seconds-input',
      ) as HTMLInputElement

    it('create: an empty field sends no timeout (the default applies)', async () => {
      const user = userEvent.setup()
      render(<CustomModelFormModal isOpen onClose={mockOnClose} />)

      expect(timeoutInput().placeholder).toBe('300')
      await fillRequired(user)
      await user.click(screen.getByTestId('custom-model-form-submit'))

      await waitFor(() => expect(customModelsAPI.create).toHaveBeenCalled())
      const payload = (customModelsAPI.create as jest.Mock).mock.calls[0][0]
      expect('request_timeout_seconds' in payload).toBe(false)
    })

    it('create: sends the typed timeout', async () => {
      const user = userEvent.setup()
      render(<CustomModelFormModal isOpen onClose={mockOnClose} />)

      await fillRequired(user)
      await user.type(timeoutInput(), '1200')
      await user.click(screen.getByTestId('custom-model-form-submit'))

      await waitFor(() => expect(customModelsAPI.create).toHaveBeenCalled())
      const payload = (customModelsAPI.create as jest.Mock).mock.calls[0][0]
      expect(payload.request_timeout_seconds).toBe(1200)
    })

    it.each(['29', '1501', '600.5'])(
      'rejects %s before calling the API',
      async (value) => {
        const user = userEvent.setup()
        render(<CustomModelFormModal isOpen onClose={mockOnClose} />)

        await fillRequired(user)
        await user.type(timeoutInput(), value)
        await user.click(screen.getByTestId('custom-model-form-submit'))

        expect(
          await screen.findByText(
            'customModels.form.requestTimeoutSecondsInvalid',
          ),
        ).toBeInTheDocument()
        expect(customModelsAPI.create).not.toHaveBeenCalled()
      },
    )

    it('edit: prefills the stored timeout and clearing it resets to the default', async () => {
      const user = userEvent.setup()
      render(
        <CustomModelFormModal
          isOpen
          onClose={mockOnClose}
          model={{ ...existingModel, request_timeout_seconds: 900 }}
        />,
      )

      expect(timeoutInput().value).toBe('900')
      await user.clear(timeoutInput())
      await user.click(screen.getByTestId('custom-model-form-submit'))

      await waitFor(() =>
        expect(customModelsAPI.update).toHaveBeenCalledWith('custom-42', {
          request_timeout_seconds: null,
        }),
      )
    })

    it('edit: an unchanged timeout is not sent', async () => {
      const user = userEvent.setup()
      render(
        <CustomModelFormModal
          isOpen
          onClose={mockOnClose}
          model={{ ...existingModel, request_timeout_seconds: 900 }}
        />,
      )

      await user.clear(screen.getByTestId('custom-model-name-input'))
      await user.type(screen.getByTestId('custom-model-name-input'), 'Renamed')
      await user.click(screen.getByTestId('custom-model-form-submit'))

      await waitFor(() => expect(customModelsAPI.update).toHaveBeenCalled())
      const payload = (customModelsAPI.update as jest.Mock).mock.calls[0][1]
      expect('request_timeout_seconds' in payload).toBe(false)
    })
  })
})
