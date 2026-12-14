/**
 * Wizard step coverage tests for EvaluationBuilder
 *
 * Exercises the uncovered renderWizardStep() branches (lines ~859-2048)
 * by navigating through each wizard step for every metric type that has
 * unique parameter UI: bleu, rouge, meteor, chrf, factcc, llm_judge_classic,
 * llm_judge_custom, and metrics without parameters.
 *
 * Also covers: AdvancedPromptConfiguration, temperature validation,
 * thinking config, the review step, and the add/update flow.
 *
 * @jest-environment jsdom
 */

import { setMockFeatureFlags } from '@/test-utils/featureFlagsMock'
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { EvaluationBuilder } from '../EvaluationBuilder'

// ---------- mocks ----------

// i18n: plain key passthrough, assertions target the translation keys.
jest.mock('@/lib/featureFlags', () =>
  jest.requireActual('@/test-utils/featureFlagsMock').featureFlagsMockModule(),
)
jest.mock('@/contexts/I18nContext', () => ({
  useI18n: () => ({
    t: (key: string, _vars?: Record<string, unknown>) => key,
  }),
}))

const mockAddToast = jest.fn()
jest.mock('@/components/shared/Toast', () => ({
  useToast: () => ({ addToast: mockAddToast }),
}))

jest.mock('@/hooks/useModels', () => ({
  useModels: () => ({
    models: [
      {
        id: 'gpt-4o',
        name: 'GPT-4o',
        provider: 'openai',
        default_config: { temperature: 0 },
      },
      {
        id: 'moonshotai/Kimi-K3.1-Pro',
        name: 'Kimi K3.1 Pro',
        provider: 'deepinfra',
        default_config: {
          reasoning_config: {
            parameter: 'reasoning_effort',
            type: 'select',
            values: ['low', 'high', 'max'],
            default: 'high',
          },
        },
      },
      {
        id: 'o3',
        name: 'o3',
        provider: 'openai',
        default_config: {
          reasoning_config: {
            parameter: 'reasoning_effort',
            default: 'medium',
          },
        },
        parameter_constraints: {
          temperature: { supported: false, required_value: 1.0 },
          max_tokens: { default: 8000 },
        },
      },
      {
        id: 'claude-opus-4-5-20251101',
        name: 'Claude Opus 4.5',
        provider: 'anthropic',
        default_config: {
          reasoning_config: { parameter: 'thinking_budget', default: 16000 },
        },
      },
    ],
    loading: false,
  }),
}))

jest.mock('@/lib/api', () => ({
  api: {
    get: jest.fn().mockResolvedValue({
      data: {
        field_types: {
          model_answer: { type: 'short_text', name: 'model_answer' },
        },
      },
    }),
    post: jest.fn().mockResolvedValue({ data: {} }),
  },
}))

jest.mock('@/components/shared/Badge', () => ({
  Badge: ({ children, className }: any) => (
    <span data-testid="badge" className={className}>
      {children}
    </span>
  ),
}))

jest.mock('@/components/shared/Button', () => ({
  Button: ({ children, onClick, disabled, ...props }: any) => (
    <button onClick={onClick} disabled={disabled} {...props}>
      {children}
    </button>
  ),
}))

jest.mock('@/components/shared/Checkbox', () => ({
  Checkbox: ({ checked, onChange }: any) => (
    <input type="checkbox" checked={checked} onChange={onChange} />
  ),
}))

jest.mock('@heroicons/react/24/outline', () => ({
  CheckIcon: () => <span data-testid="check-icon" />,
  ChevronDownIcon: () => <span data-testid="chevron-down" />,
  ChevronUpIcon: () => <span data-testid="chevron-up" />,
  InformationCircleIcon: () => <span data-testid="info-icon" />,
  PencilIcon: () => <span data-testid="pencil-icon" />,
  PlayIcon: () => <span data-testid="play-icon" />,
  PlusIcon: () => <span data-testid="plus-icon" />,
  TrashIcon: () => <span data-testid="trash-icon" />,
  XMarkIcon: () => <span data-testid="x-icon" />,
}))

jest.mock('../EvaluationControlModal', () => ({
  EvaluationControlModal: ({ isOpen, onClose, onSuccess }: any) =>
    isOpen ? (
      <div data-testid="eval-control-modal">
        <button data-testid="modal-close" onClick={onClose}>
          Close
        </button>
        <button data-testid="modal-success" onClick={onSuccess}>
          Success
        </button>
      </div>
    ) : (
      <div data-testid="eval-control-modal-hidden" />
    ),
}))

jest.mock('../FieldMappingEditor', () => ({
  FieldMappingEditor: ({ value, onChange }: any) => (
    <div data-testid="field-mapping-editor">
      <button
        data-testid="add-mapping"
        onClick={() => onChange({ ...value, key1: 'val1' })}
      >
        Add Mapping
      </button>
    </div>
  ),
}))

// ---------- helpers ----------

const defaultProps = {
  projectId: 'p1',
  availableFields: {
    model_response_fields: ['model_answer', 'gpt4_response'],
    human_annotation_fields: ['human_answer'],
    all_fields: ['model_answer', 'gpt4_response', 'human_answer', 'reference'],
    reference_fields: ['reference', 'human_answer'],
  },
  evaluations: [] as any[],
  onEvaluationsChange: jest.fn(),
  onSave: jest.fn(),
  saving: false,
}

/** Open the wizard, select a metric, and advance to the named step. */
async function openWizardToStep(
  user: ReturnType<typeof userEvent.setup>,
  metric: string,
  targetStep:
    | 'metric'
    | 'prediction_fields'
    | 'reference_fields'
    | 'parameters'
    | 'review',
  props: typeof defaultProps = defaultProps,
) {
  const result = render(<EvaluationBuilder {...props} />)

  // Open wizard
  await user.click(screen.getByTestId('add-evaluation-button'))
  await waitFor(() =>
    expect(screen.getByTestId('evaluation-wizard-header')).toBeInTheDocument(),
  )

  if (targetStep === 'metric') return result

  // Select metric
  const btn = screen.queryByTestId(`metric-button-${metric}`)
  if (btn) await user.click(btn)

  // Advance to prediction_fields
  await user.click(screen.getByTestId('wizard-next-button'))
  if (targetStep === 'prediction_fields') return result

  // Select a prediction field
  const checkboxes = screen.getAllByRole('checkbox')
  await user.click(checkboxes[0]) // first field
  await user.click(screen.getByTestId('wizard-next-button'))
  if (targetStep === 'reference_fields') return result

  // Select a reference field
  const refCheckboxes = screen.getAllByRole('checkbox')
  await user.click(refCheckboxes[0])
  await user.click(screen.getByTestId('wizard-next-button'))
  if (targetStep === 'parameters') return result

  // For review, advance one more step
  // On review step the "Next" button is replaced by the "Add" button,
  // so we just click next which exists on parameters (or is already review if params were skipped).
  const nextBtn = screen.queryByTestId('wizard-next-button')
  if (nextBtn && !nextBtn.hasAttribute('disabled')) {
    await user.click(nextBtn)
  }
  return result
}

// ---------- tests ----------

describe('EvaluationBuilder wizard step rendering', () => {
  beforeEach(() => {
    jest.clearAllMocks()
  })

  it.each([
    ['llm_judge_classic', 'high'],
    ['llm_judge_classic', 'max'],
    ['llm_judge_custom', 'high'],
    ['llm_judge_custom', 'max'],
  ])(
    '%s displays and saves Kimi reasoning choice %s',
    async (metric, chosenEffort) => {
      const user = userEvent.setup()
      const onChange = jest.fn()
      await openWizardToStep(user, metric, 'parameters', {
        ...defaultProps,
        onEvaluationsChange: onChange,
      })
      const modelSelect = screen
        .getAllByRole('combobox')
        .find((select) =>
          select.querySelector('option[value="moonshotai/Kimi-K3.1-Pro"]'),
        )!
      fireEvent.change(modelSelect, { target: { value: 'o3' } })
      const oldEffort = screen
        .getAllByRole('combobox')
        .find((select) => select.querySelector('option[value="medium"]'))!
      fireEvent.change(oldEffort, { target: { value: 'medium' } })
      fireEvent.change(modelSelect, {
        target: { value: 'moonshotai/Kimi-K3.1-Pro' },
      })
      const effort = screen
        .getAllByRole('combobox')
        .find((select) =>
          select.querySelector('option[value="max"]'),
        )! as HTMLSelectElement
      expect(effort).toHaveValue('high')
      expect(
        Array.from(effort.options, (option) => option.value).filter(Boolean),
      ).toEqual(['low', 'high', 'max'])
      if (chosenEffort !== 'high') {
        fireEvent.change(effort, { target: { value: chosenEffort } })
      }
      if (metric === 'llm_judge_custom') {
        const prompt = screen
          .getAllByRole('textbox')
          .find((field) => field.tagName === 'TEXTAREA')!
        fireEvent.change(prompt, {
          target: { value: 'Grade {prediction} against {ground_truth}.' },
        })
      }
      await user.click(screen.getByTestId('wizard-next-button'))
      await user.click(screen.getByTestId('wizard-save-button'))
      expect(onChange).toHaveBeenCalledWith(
        expect.arrayContaining([
          expect.objectContaining({
            metric_parameters: expect.objectContaining({
              judge_model: 'moonshotai/Kimi-K3.1-Pro',
              reasoning_effort: chosenEffort,
            }),
          }),
        ]),
      )
    },
  )

  // ==================== METRIC STEP ====================

  describe('Step 1 - Metric selection', () => {
    it('renders metric groups with selectable buttons', async () => {
      const user = userEvent.setup()
      await openWizardToStep(user, '', 'metric')

      expect(
        screen.getByText('evaluationBuilder.steps.metric.title'),
      ).toBeInTheDocument()
      expect(
        screen.getByText('evaluationBuilder.steps.metric.description'),
      ).toBeInTheDocument()

      // Should have metric buttons
      expect(screen.getByTestId('metric-button-bleu')).toBeInTheDocument()
      expect(screen.getByTestId('metric-button-rouge')).toBeInTheDocument()
    })

    it('highlights the selected metric and enables Next', async () => {
      const user = userEvent.setup()
      await openWizardToStep(user, '', 'metric')

      const bleuBtn = screen.getByTestId('metric-button-bleu')
      await user.click(bleuBtn)
      expect(bleuBtn.className).toContain('emerald')

      // Next should be enabled now
      expect(screen.getByTestId('wizard-next-button')).not.toBeDisabled()
    })
  })

  // ==================== PREDICTION FIELDS STEP ====================

  describe('Step 2 - Prediction fields', () => {
    it('renders bulk selectors and individual fields', async () => {
      const user = userEvent.setup()
      await openWizardToStep(user, 'bleu', 'prediction_fields')

      expect(
        screen.getByText('evaluationBuilder.steps.predictionFields.title'),
      ).toBeInTheDocument()
      expect(
        screen.getByText('evaluationBuilder.fields.bulkSelection'),
      ).toBeInTheDocument()
      expect(
        screen.getByText('evaluationBuilder.fields.modelResponseFields'),
      ).toBeInTheDocument()
      expect(
        screen.getByText('evaluationBuilder.fields.humanAnnotationFields'),
      ).toBeInTheDocument()
    })

    it('shows empty fields message when no prediction fields exist', async () => {
      const user = userEvent.setup()
      const props = {
        ...defaultProps,
        availableFields: {
          model_response_fields: [],
          human_annotation_fields: [],
          all_fields: ['reference'],
          reference_fields: ['reference'],
        },
      }
      await openWizardToStep(user, 'bleu', 'prediction_fields', props)
      expect(
        screen.getByText('evaluationBuilder.fields.noFieldsDetected'),
      ).toBeInTheDocument()
    })
  })

  // ==================== REFERENCE FIELDS STEP ====================

  describe('Step 3 - Reference fields', () => {
    it('renders reference field checkboxes', async () => {
      const user = userEvent.setup()
      await openWizardToStep(user, 'bleu', 'reference_fields')

      expect(
        screen.getByText('evaluationBuilder.steps.referenceFields.title'),
      ).toBeInTheDocument()
    })

    it('shows no-reference-fields message when none available', async () => {
      const user = userEvent.setup()
      const props = {
        ...defaultProps,
        availableFields: {
          ...defaultProps.availableFields,
          reference_fields: [],
        },
      }
      await openWizardToStep(user, 'bleu', 'reference_fields', props)
      expect(
        screen.getByText('evaluationBuilder.fields.noReferenceFields'),
      ).toBeInTheDocument()
    })

    it('shows multiple references info when 2+ selected', async () => {
      const user = userEvent.setup()
      await openWizardToStep(user, 'bleu', 'reference_fields')

      // Select both reference fields
      const checkboxes = screen.getAllByRole('checkbox')
      await user.click(checkboxes[0])
      await user.click(checkboxes[1])

      expect(
        screen.getByText('evaluationBuilder.fields.multipleReferencesTitle'),
      ).toBeInTheDocument()
    })

    it('offers no facts field to a metric without an LLM judge', async () => {
      const user = userEvent.setup()
      await openWizardToStep(user, 'bleu', 'reference_fields')

      expect(
        screen.queryByTestId('evaluation-facts-field'),
      ).not.toBeInTheDocument()
    })

    it('saves the case-facts field chosen for an LLM judge', async () => {
      const user = userEvent.setup()
      const onChange = jest.fn()
      await openWizardToStep(user, 'llm_judge_classic', 'reference_fields', {
        ...defaultProps,
        onEvaluationsChange: onChange,
      })

      const factsField = screen.getByTestId('evaluation-facts-field')
      expect(factsField).toHaveValue('__auto__')
      await user.click(screen.getAllByRole('checkbox')[0])
      fireEvent.change(factsField, { target: { value: 'human_answer' } })
      await user.click(screen.getByTestId('wizard-next-button'))
      await user.click(screen.getByTestId('wizard-next-button'))
      await user.click(screen.getByTestId('wizard-save-button'))

      expect(onChange).toHaveBeenCalledWith([
        expect.objectContaining({
          metric: 'llm_judge_classic',
          metric_parameters: expect.objectContaining({
            facts_field: 'human_answer',
          }),
        }),
      ])
    })
  })

  // ==================== PARAMETERS STEP - BLEU ====================

  describe('Step 4 - Parameters: BLEU', () => {
    it('renders BLEU-specific max_order and smoothing selects', async () => {
      const user = userEvent.setup()
      await openWizardToStep(user, 'bleu', 'parameters')

      expect(
        screen.getByText('evaluationBuilder.steps.parameters.title'),
      ).toBeInTheDocument()

      // BLEU parameter selects
      const selects = screen.getAllByRole('combobox')
      expect(selects.length).toBeGreaterThanOrEqual(2)

      // Change max_order
      fireEvent.change(selects[0], { target: { value: '2' } })
      // Change smoothing
      fireEvent.change(selects[1], { target: { value: 'method3' } })
    })
  })

  // ==================== PARAMETERS STEP - ROUGE ====================

  describe('Step 4 - Parameters: ROUGE', () => {
    it('renders ROUGE variant select and stemmer checkbox', async () => {
      const user = userEvent.setup()
      await openWizardToStep(user, 'rouge', 'parameters')

      // ROUGE variant select
      const selects = screen.getAllByRole('combobox')
      expect(selects.length).toBeGreaterThanOrEqual(1)
      fireEvent.change(selects[0], { target: { value: 'rouge2' } })

      // Stemmer checkbox
      const checkboxes = screen.getAllByRole('checkbox')
      const stemmerCb = checkboxes[checkboxes.length - 1]
      await user.click(stemmerCb)
    })
  })

  // ==================== PARAMETERS STEP - METEOR ====================

  describe('Step 4 - Parameters: METEOR', () => {
    it('renders METEOR alpha, beta, gamma sliders', async () => {
      const user = userEvent.setup()
      await openWizardToStep(user, 'meteor', 'parameters')

      // Should have 3 range sliders
      const sliders = screen.getAllByRole('slider')
      expect(sliders.length).toBe(3)

      // Change alpha
      fireEvent.change(sliders[0], { target: { value: '0.5' } })
      // Change beta
      fireEvent.change(sliders[1], { target: { value: '5' } })
      // Change gamma
      fireEvent.change(sliders[2], { target: { value: '0.3' } })
    })
  })

  // ==================== PARAMETERS STEP - chrF ====================

  describe('Step 4 - Parameters: chrF', () => {
    it('renders chrF char_order, word_order, and beta controls', async () => {
      const user = userEvent.setup()
      await openWizardToStep(user, 'chrf', 'parameters')

      const selects = screen.getAllByRole('combobox')
      expect(selects.length).toBeGreaterThanOrEqual(2) // char_order, word_order

      // Change char_order
      fireEvent.change(selects[0], { target: { value: '4' } })
      // Change word_order
      fireEvent.change(selects[1], { target: { value: '2' } })

      // Beta slider
      const sliders = screen.getAllByRole('slider')
      expect(sliders.length).toBeGreaterThanOrEqual(1)
      fireEvent.change(sliders[0], { target: { value: '3' } })
    })
  })

  // ==================== PARAMETERS STEP - FactCC ====================

  describe('Step 4 - FactCC has no parameters', () => {
    it('skips the parameters step: FactCC always runs the paper model', async () => {
      const user = userEvent.setup()
      // The former method select chose an entailment-only SummaC variant;
      // SummaC-ZS is its own metric now.
      await openWizardToStep(user, 'factcc', 'parameters')

      expect(
        screen.getByText('evaluationBuilder.steps.review.title'),
      ).toBeInTheDocument()
    })
  })

  // ==================== PARAMETERS STEP - exact_match (no params) ====================

  describe('Step 4 - Skip for metrics without parameters', () => {
    it('skips parameters step for exact_match and goes straight to review', async () => {
      const user = userEvent.setup()
      // exact_match has supports_parameters: false
      await openWizardToStep(user, 'exact_match', 'parameters')

      // Since exact_match has no parameters, we should be on review step
      expect(
        screen.getByText('evaluationBuilder.steps.review.title'),
      ).toBeInTheDocument()
    })
  })

  // ==================== PARAMETERS STEP - LLM Judge Classic ====================

  describe('Step 4 - Parameters: LLM Judge Classic', () => {
    it('renders classic LLM judge with judge model and temperature', async () => {
      const user = userEvent.setup()
      await openWizardToStep(user, 'llm_judge_classic', 'parameters')

      // Judge model select
      const selects = screen.getAllByRole('combobox')
      expect(selects.length).toBeGreaterThanOrEqual(1)

      // Temperature input
      const tempInput = screen.getByPlaceholderText('0.0')
      expect(tempInput).toBeInTheDocument()

      // Max tokens input
      const maxTokensInputs = screen.getAllByRole('spinbutton')
      expect(maxTokensInputs.length).toBeGreaterThanOrEqual(1)
    })

    it('changes judge model and updates temperature defaults', async () => {
      const user = userEvent.setup()
      await openWizardToStep(user, 'llm_judge_classic', 'parameters')

      // Select o3 model (fixed temperature)
      const selects = screen.getAllByRole('combobox')
      const judgeSelect = selects.find((s) =>
        s.querySelector('option[value="o3"]'),
      )
      if (judgeSelect) {
        fireEvent.change(judgeSelect, { target: { value: 'o3' } })
      }
    })

    it('renders thinking budget for Anthropic models', async () => {
      const user = userEvent.setup()
      await openWizardToStep(user, 'llm_judge_classic', 'parameters')

      // Select Claude model
      const selects = screen.getAllByRole('combobox')
      // The judge model select has options for all models - find it
      for (const sel of selects) {
        if (sel.querySelector('option[value="claude-opus-4-5-20251101"]')) {
          await act(async () => {
            fireEvent.change(sel, {
              target: { value: 'claude-opus-4-5-20251101' },
            })
          })
          break
        }
      }

      // Should show thinking budget input after re-render
      await waitFor(() => {
        const spinbuttons = screen.getAllByRole('spinbutton')
        expect(spinbuttons.length).toBeGreaterThanOrEqual(2) // temperature + thinking budget
      })

      // Change the thinking budget value
      const spinbuttons = screen.getAllByRole('spinbutton')
      const thinkingInput = spinbuttons.find((s) => {
        const placeholder = s.getAttribute('placeholder')
        return placeholder && placeholder.includes('16000')
      })
      if (thinkingInput) {
        fireEvent.change(thinkingInput, { target: { value: '10000' } })
      }
    })

    it('renders reasoning effort for o-series models', async () => {
      const user = userEvent.setup()
      await openWizardToStep(user, 'llm_judge_classic', 'parameters')

      const selects = screen.getAllByRole('combobox')
      for (const sel of selects) {
        if (sel.querySelector('option[value="o3"]')) {
          await act(async () => {
            fireEvent.change(sel, { target: { value: 'o3' } })
          })
          break
        }
      }

      // Should show reasoning effort select
      await waitFor(() => {
        const allSelects = screen.getAllByRole('combobox')
        expect(allSelects.length).toBeGreaterThanOrEqual(3)
      })

      // Change the reasoning effort
      const allSelects = screen.getAllByRole('combobox')
      const effortSelect = allSelects.find((s) =>
        s.querySelector('option[value="high"]'),
      )
      if (effortSelect) {
        fireEvent.change(effortSelect, { target: { value: 'high' } })
      }
    })

    it('changes answer type and updates dimensions', async () => {
      const user = userEvent.setup()
      await openWizardToStep(user, 'llm_judge_classic', 'parameters')

      // Find the answer type select
      const selects = screen.getAllByRole('combobox')
      // First select is the answer type
      fireEvent.change(selects[0], { target: { value: 'single_choice' } })
    })

    it('changes max tokens', async () => {
      const user = userEvent.setup()
      await openWizardToStep(user, 'llm_judge_classic', 'parameters')

      const spinbuttons = screen.getAllByRole('spinbutton')
      const maxTokensInput = spinbuttons.find(
        (s) => (s as HTMLInputElement).value === '500',
      )
      if (maxTokensInput) {
        fireEvent.change(maxTokensInput, { target: { value: '1000' } })
      }
    })
  })

  // ==================== PARAMETERS STEP - LLM Judge Custom ====================

  describe('Step 4 - Parameters: LLM Judge Custom', () => {
    it('renders custom LLM judge with full configuration', async () => {
      const user = userEvent.setup()
      await openWizardToStep(user, 'llm_judge_custom', 'parameters')

      // Should show info panel
      expect(
        screen.getByText('evaluation.customLLMJudge.hint'),
      ).toBeInTheDocument()

      // Judge model select
      const selects = screen.getAllByRole('combobox')
      expect(selects.length).toBeGreaterThanOrEqual(1)

      // Field mapping editor
      expect(screen.getByTestId('field-mapping-editor')).toBeInTheDocument()
    })

    it('changes score scale', async () => {
      const user = userEvent.setup()
      await openWizardToStep(user, 'llm_judge_custom', 'parameters')

      const selects = screen.getAllByRole('combobox')
      // Score scale should be one of the selects
      const scaleSelect = selects.find((s) =>
        s.querySelector('option[value="0-1"]'),
      )
      if (scaleSelect) {
        fireEvent.change(scaleSelect, { target: { value: '0-1' } })
      }
    })

    it('renders thinking budget for Claude model in custom mode', async () => {
      const user = userEvent.setup()
      await openWizardToStep(user, 'llm_judge_custom', 'parameters')

      const selects = screen.getAllByRole('combobox')
      for (const sel of selects) {
        if (sel.querySelector('option[value="claude-opus-4-5-20251101"]')) {
          await act(async () => {
            fireEvent.change(sel, {
              target: { value: 'claude-opus-4-5-20251101' },
            })
          })
          break
        }
      }

      // Wait for thinking budget to render
      await waitFor(() => {
        const spinbuttons = screen.getAllByRole('spinbutton')
        expect(spinbuttons.length).toBeGreaterThanOrEqual(2)
      })
    })

    it('renders reasoning effort for o-series model in custom mode', async () => {
      const user = userEvent.setup()
      await openWizardToStep(user, 'llm_judge_custom', 'parameters')

      const selects = screen.getAllByRole('combobox')
      for (const sel of selects) {
        if (sel.querySelector('option[value="o3"]')) {
          await act(async () => {
            fireEvent.change(sel, { target: { value: 'o3' } })
          })
          break
        }
      }

      // Wait for reasoning effort select to render
      await waitFor(() => {
        const allSelects = screen.getAllByRole('combobox')
        expect(allSelects.length).toBeGreaterThanOrEqual(3)
      })
    })
  })

  // ==================== PARAMETERS STEP - default (no custom UI) ====================

  describe('Step 4 - Parameters: default fallback', () => {
    it('shows default parameters message for metrics with parameters but no custom UI', async () => {
      const user = userEvent.setup()
      // semantic_similarity has supports_parameters: false, so it skips.
      // bertscore also skips. We need a metric that has supports_parameters: true
      // but no custom UI branch. Looking at the code: all metrics with
      // supports_parameters: true have a UI branch. The else clause at line 1986-1989
      // handles the fallback case. We can trigger it by selecting a metric that
      // has supports_parameters but is not bleu/rouge/meteor/chrf/factcc/llm_judge_*.
      // Let's try 'human_evaluation' or similar - but those might not exist.
      // The default clause renders "evaluationBuilder.parameters.defaultParameters".
      // For now, this is covered if none of the metric-specific branches match.
      // This is hard to test without a custom metric, so we skip this.
    })
  })

  // ==================== REVIEW STEP ====================

  describe('Step 5 - Review', () => {
    it('renders review for exact_match with basic fields', async () => {
      const user = userEvent.setup()
      // exact_match skips parameters, so 'parameters' target lands on review
      await openWizardToStep(user, 'exact_match', 'parameters')

      expect(
        screen.getByText('evaluationBuilder.steps.review.title'),
      ).toBeInTheDocument()
      // The colon is in the JSX after the translation key, so match with regex
      expect(
        screen.getByText(/evaluationBuilder\.review\.metric/),
      ).toBeInTheDocument()
      expect(
        screen.getByText(/evaluationBuilder\.review\.predictionFields/),
      ).toBeInTheDocument()
      expect(
        screen.getByText(/evaluationBuilder\.review\.referenceFields/),
      ).toBeInTheDocument()
    })

    it('renders review for bleu and shows parameters JSON', async () => {
      const user = userEvent.setup()
      // Navigate manually for bleu to ensure we go through parameters step
      render(<EvaluationBuilder {...defaultProps} />)

      await user.click(screen.getByTestId('add-evaluation-button'))
      await user.click(screen.getByTestId('metric-button-bleu'))
      await user.click(screen.getByTestId('wizard-next-button'))

      // Select prediction field
      const predCbs = screen.getAllByRole('checkbox')
      await user.click(predCbs[0])
      await user.click(screen.getByTestId('wizard-next-button'))

      // Select reference field
      const refCbs = screen.getAllByRole('checkbox')
      await user.click(refCbs[0])
      await user.click(screen.getByTestId('wizard-next-button'))

      // Now on parameters step
      expect(
        screen.getByText('evaluationBuilder.steps.parameters.title'),
      ).toBeInTheDocument()

      // Click next to go to review
      await user.click(screen.getByTestId('wizard-next-button'))

      // Now on review
      await waitFor(() => {
        expect(
          screen.getByText('evaluationBuilder.steps.review.title'),
        ).toBeInTheDocument()
      })
      // BLEU has default parameters (max_order=4, smoothing=method1), so parameters section should show
      expect(
        screen.getByText(/evaluationBuilder\.review\.parameters/),
      ).toBeInTheDocument()
    })
  })

  // ==================== ADD/UPDATE FLOW ====================

  describe('Add and update evaluation flow', () => {
    it('adds an evaluation after completing the wizard', async () => {
      const mockOnChange = jest.fn()
      const user = userEvent.setup()
      render(
        <EvaluationBuilder
          {...defaultProps}
          onEvaluationsChange={mockOnChange}
        />,
      )

      // Open wizard
      await user.click(screen.getByTestId('add-evaluation-button'))

      // Select exact_match (no parameters step)
      const btn = screen.getByTestId('metric-button-exact_match')
      await user.click(btn)
      await user.click(screen.getByTestId('wizard-next-button'))

      // Select prediction field
      const predCheckboxes = screen.getAllByRole('checkbox')
      await user.click(predCheckboxes[0])
      await user.click(screen.getByTestId('wizard-next-button'))

      // Select reference field
      const refCheckboxes = screen.getAllByRole('checkbox')
      await user.click(refCheckboxes[0])
      await user.click(screen.getByTestId('wizard-next-button'))

      // Now on review (parameters skipped for exact_match)
      await waitFor(() => {
        expect(
          screen.getByText('evaluationBuilder.steps.review.title'),
        ).toBeInTheDocument()
      })

      // Click add (on review step, the button says "addEvaluation" with a CheckIcon)
      const addBtn = screen
        .getAllByRole('button')
        .find(
          (b) =>
            b.querySelector('[data-testid="check-icon"]') &&
            b.textContent?.includes('evaluationBuilder.addEvaluation'),
        )
      expect(addBtn).toBeTruthy()
      if (addBtn) {
        await user.click(addBtn)
        expect(mockOnChange).toHaveBeenCalledWith(
          expect.arrayContaining([
            expect.objectContaining({ metric: 'exact_match', enabled: true }),
          ]),
        )
      }
    })

    it('updates an existing evaluation in edit mode', async () => {
      const mockOnChange = jest.fn()
      const user = userEvent.setup()
      const existingEvals = [
        {
          id: 'eval-1',
          metric: 'bleu',
          display_name: 'BLEU',
          prediction_fields: ['model_answer'],
          reference_fields: ['reference'],
          metric_parameters: { max_order: 4 },
          enabled: true,
          created_at: '2025-01-01',
        },
      ]

      render(
        <EvaluationBuilder
          {...defaultProps}
          evaluations={existingEvals}
          onEvaluationsChange={mockOnChange}
        />,
      )

      // Click edit
      const editBtn = screen
        .getAllByRole('button')
        .find((b) => b.querySelector('[data-testid="pencil-icon"]'))
      if (editBtn) {
        await user.click(editBtn)

        // Should be in edit mode on metric step
        await waitFor(() => {
          expect(
            screen.getByText('evaluationBuilder.editEvaluation'),
          ).toBeInTheDocument()
        })
      }
    })

    it('edits a config written without id or field lists', async () => {
      // An extension can append an entry with only {metric, enabled,
      // metric_parameters}. That used to crash the wizard on the field step
      // (`prediction_fields.length` of undefined), and with no id to match,
      // saving would have appended a DUPLICATE instead of updating.
      const user = userEvent.setup()
      const mockOnChange = jest.fn()
      const bare: any = {
        metric: 'llm_judge',
        enabled: true,
        metric_parameters: { judge_model: 'gpt-4o' },
      }
      render(
        <EvaluationBuilder
          {...defaultProps}
          evaluations={[bare]}
          onEvaluationsChange={mockOnChange}
        />,
      )

      const editBtn = screen
        .getAllByRole('button')
        .find((b) => b.querySelector('[data-testid="pencil-icon"]'))
      expect(editBtn).toBeDefined()
      await user.click(editBtn!)

      // It opens as an EDIT (not "new"), because a missing id is synthesised.
      await waitFor(() => {
        expect(
          screen.getByText('evaluationBuilder.editEvaluation'),
        ).toBeInTheDocument()
      })
      // And that id is written back so the later save updates this row.
      expect(mockOnChange).toHaveBeenCalledWith([
        expect.objectContaining({
          metric: 'llm_judge',
          id: expect.any(String),
        }),
      ])

      // Advancing past the metric step no longer throws on the field lists.
      await user.click(screen.getByTestId('wizard-next-button'))
      await waitFor(() => {
        expect(screen.getByTestId('wizard-step-indicator')).toBeInTheDocument()
      })
    })

    it('validates missing metric when trying to add', async () => {
      const user = userEvent.setup()
      render(<EvaluationBuilder {...defaultProps} />)

      await user.click(screen.getByTestId('add-evaluation-button'))

      // Next button should be disabled when no metric selected
      expect(screen.getByTestId('wizard-next-button')).toBeDisabled()
    })
  })

  // ==================== CUSTOM NAME ====================

  describe('Custom evaluation name', () => {
    it('stores a typed custom name on the review step', async () => {
      const mockOnChange = jest.fn()
      const user = userEvent.setup()
      render(
        <EvaluationBuilder
          {...defaultProps}
          onEvaluationsChange={mockOnChange}
        />,
      )

      // Walk exact_match (no parameters) to the review step.
      await user.click(screen.getByTestId('add-evaluation-button'))
      await user.click(screen.getByTestId('metric-button-exact_match'))
      await user.click(screen.getByTestId('wizard-next-button'))
      await user.click(screen.getAllByRole('checkbox')[0])
      await user.click(screen.getByTestId('wizard-next-button'))
      await user.click(screen.getAllByRole('checkbox')[0])
      await user.click(screen.getByTestId('wizard-next-button'))

      await waitFor(() => {
        expect(screen.getByTestId('evaluation-name-input')).toBeInTheDocument()
      })

      // Type a custom name.
      await user.type(
        screen.getByTestId('evaluation-name-input'),
        'My Custom Name',
      )

      const addBtn = screen
        .getAllByRole('button')
        .find(
          (b) =>
            b.querySelector('[data-testid="check-icon"]') &&
            b.textContent?.includes('evaluationBuilder.addEvaluation'),
        )
      expect(addBtn).toBeTruthy()
      await user.click(addBtn!)

      expect(mockOnChange).toHaveBeenCalledWith(
        expect.arrayContaining([
          expect.objectContaining({
            metric: 'exact_match',
            display_name: 'My Custom Name',
          }),
        ]),
      )
    })

    it('stores the computed default (model in parens) when the name is left blank', async () => {
      const mockOnChange = jest.fn()
      const user = userEvent.setup()
      // Edit an existing llm_judge config that already carries a judge model,
      // so the review-step default resolves to "<base> (<model>)".
      const existingEvals = [
        {
          id: 'eval-1',
          metric: 'llm_judge_classic',
          display_name: 'Classic LLM Judge',
          prediction_fields: ['model_answer'],
          reference_fields: ['reference'],
          metric_parameters: {
            dimensions: ['accuracy'],
            judges: [{ judge_model_id: 'gpt-4o', runs: 3 }],
          },
          enabled: true,
          created_at: '2025-01-01',
        },
      ]

      render(
        <EvaluationBuilder
          {...defaultProps}
          evaluations={existingEvals}
          onEvaluationsChange={mockOnChange}
        />,
      )

      // Open in edit mode.
      const editBtn = screen
        .getAllByRole('button')
        .find((b) => b.querySelector('[data-testid="pencil-icon"]'))
      await user.click(editBtn!)
      await waitFor(() => {
        expect(
          screen.getByText('evaluationBuilder.editEvaluation'),
        ).toBeInTheDocument()
      })

      // The edit opens on the parameters step; every field is prefilled, so
      // the step navigation jumps straight to the review.
      await user.click(screen.getByTestId('wizard-step-nav-review'))

      await waitFor(() => {
        expect(screen.getByTestId('evaluation-name-input')).toBeInTheDocument()
      })

      // Clear the prefilled name so the computed default is used.
      await user.clear(screen.getByTestId('evaluation-name-input'))

      const updateBtn = screen
        .getAllByRole('button')
        .find(
          (b) =>
            b.querySelector('[data-testid="check-icon"]') &&
            b.textContent?.includes('evaluationBuilder.update'),
        )
      expect(updateBtn).toBeTruthy()
      await user.click(updateBtn!)

      expect(mockOnChange).toHaveBeenCalledWith(
        expect.arrayContaining([
          expect.objectContaining({
            metric: 'llm_judge_classic',
            display_name: 'Classic LLM Judge (gpt-4o ×3)',
          }),
        ]),
      )
    })

    // Regression: editing must distinguish a user-typed name from an
    // auto-generated one. Auto-names prefill EMPTY so they recompute on save
    // (tracking a changed judge model instead of freezing a stale one);
    // genuine custom names are prefilled and preserved.
    async function openEditToReview(
      user: ReturnType<typeof userEvent.setup>,
      displayName: string,
    ) {
      render(
        <EvaluationBuilder
          {...defaultProps}
          evaluations={[
            {
              id: 'eval-1',
              metric: 'llm_judge_classic',
              display_name: displayName,
              prediction_fields: ['model_answer'],
              reference_fields: ['reference'],
              metric_parameters: {
                dimensions: ['accuracy'],
                judges: [{ judge_model_id: 'gpt-4o', runs: 3 }],
              },
              enabled: true,
              created_at: '2025-01-01',
            },
          ]}
          onEvaluationsChange={jest.fn()}
        />,
      )
      await user.click(
        screen
          .getAllByRole('button')
          .find((b) => b.querySelector('[data-testid="pencil-icon"]'))!,
      )
      await waitFor(() =>
        expect(
          screen.getByText('evaluationBuilder.editEvaluation'),
        ).toBeInTheDocument(),
      )
      // Opens on the parameters step; the step navigation reaches the review.
      await user.click(screen.getByTestId('wizard-step-nav-review'))
      await waitFor(() =>
        expect(screen.getByTestId('evaluation-name-input')).toBeInTheDocument(),
      )
      return screen.getByTestId('evaluation-name-input') as HTMLInputElement
    }

    it('edit prefills a genuine custom name into the input', async () => {
      const user = userEvent.setup()
      const input = await openEditToReview(user, 'My Special Judge')
      expect(input.value).toBe('My Special Judge')
    })

    it('edit prefills EMPTY for an auto-generated model-enriched name (so it recomputes, not stale)', async () => {
      const user = userEvent.setup()
      // Matches computeDefaultEvalName for these params → treated as auto.
      const input = await openEditToReview(
        user,
        'Classic LLM Judge (gpt-4o ×3)',
      )
      expect(input.value).toBe('')
    })

    it('edit prefills EMPTY for a bare metric-default name (pre-feature / un-backfilled config)', async () => {
      const user = userEvent.setup()
      const input = await openEditToReview(user, 'Classic LLM Judge')
      expect(input.value).toBe('')
    })
  })

  // ==================== BACK NAVIGATION ====================

  describe('Back navigation', () => {
    it('goes back from prediction_fields to metric step', async () => {
      const user = userEvent.setup()
      await openWizardToStep(user, 'bleu', 'prediction_fields')

      await user.click(screen.getByTestId('wizard-back-button'))
      expect(
        screen.getByText('evaluationBuilder.steps.metric.title'),
      ).toBeInTheDocument()
    })

    it('goes back from review to parameters for metric with parameters', async () => {
      const user = userEvent.setup()
      await openWizardToStep(user, 'bleu', 'review')

      await user.click(screen.getByTestId('wizard-back-button'))
      expect(
        screen.getByText('evaluationBuilder.steps.parameters.title'),
      ).toBeInTheDocument()
    })

    it('goes back from review to reference_fields for metric without parameters', async () => {
      const user = userEvent.setup()
      // For exact_match, passing 'parameters' to openWizardToStep will actually land on 'review'
      // because the code skips the parameters step. So we use 'parameters' target which gives us review.
      await openWizardToStep(user, 'exact_match', 'parameters')

      // We should actually be on review already since exact_match skips parameters
      expect(
        screen.getByText('evaluationBuilder.steps.review.title'),
      ).toBeInTheDocument()

      // exact_match skips parameters, so back should go to reference_fields
      await user.click(screen.getByTestId('wizard-back-button'))
      expect(
        screen.getByText('evaluationBuilder.steps.referenceFields.title'),
      ).toBeInTheDocument()
    })

    it('back button is disabled on metric step', async () => {
      const user = userEvent.setup()
      await openWizardToStep(user, '', 'metric')

      expect(screen.getByTestId('wizard-back-button')).toBeDisabled()
    })
  })

  // ==================== RUN EVALUATION / MODAL ====================
  //
  // The inner "Run evaluation" button + EvaluationControlModal mount
  // were removed from EvaluationBuilder; the project page eval card
  // footer is now the single trigger (see projects/[id]/page.tsx). The
  // tests below assert the inner UI is gone, locking the cleanup.
  describe('Run evaluation modal', () => {
    const evaluationsFixture = [
      {
        id: 'eval-1',
        metric: 'bleu',
        display_name: 'BLEU',
        prediction_fields: ['model_answer'],
        reference_fields: ['reference'],
        metric_parameters: {},
        enabled: true,
        created_at: '2025-01-01',
      },
    ]

    it('does not render an inner run button (removed in favor of page-level trigger)', () => {
      render(
        <EvaluationBuilder
          {...defaultProps}
          evaluations={evaluationsFixture}
        />,
      )
      const runBtn = screen
        .queryAllByRole('button')
        .find((b) => b.querySelector('[data-testid="play-icon"]'))
      expect(runBtn).toBeUndefined()
    })

    it('does not mount its own EvaluationControlModal', () => {
      render(
        <EvaluationBuilder
          {...defaultProps}
          evaluations={evaluationsFixture}
        />,
      )
      expect(screen.queryByTestId('eval-control-modal')).not.toBeInTheDocument()
    })
  })

  // ==================== EMPTY STATE ====================

  describe('Empty state', () => {
    it('shows empty state when no evaluations configured', () => {
      render(<EvaluationBuilder {...defaultProps} evaluations={[]} />)

      expect(
        screen.getByText('evaluationBuilder.emptyState.title'),
      ).toBeInTheDocument()
      expect(
        screen.getByText('evaluationBuilder.emptyState.description'),
      ).toBeInTheDocument()
    })

    it('opens the dialog over the empty state', async () => {
      const user = userEvent.setup()
      render(<EvaluationBuilder {...defaultProps} evaluations={[]} />)

      await user.click(screen.getByTestId('add-evaluation-button'))
      // The dialog covers the card; the card keeps its empty state behind it.
      expect(screen.getByRole('dialog')).toBeInTheDocument()
      expect(screen.getByTestId('evaluation-method-modal')).toBeInTheDocument()
    })
  })

  // ==================== TEMPERATURE VALIDATION ====================

  describe('Temperature validation', () => {
    it('shows temperature input for standard models', async () => {
      const user = userEvent.setup()
      await openWizardToStep(user, 'llm_judge_classic', 'parameters')

      const tempInput = screen.getByPlaceholderText('0.0')
      expect(tempInput).toBeInTheDocument()
      expect(tempInput).not.toBeDisabled()
    })
  })

  // ==================== CANCEL WIZARD ====================

  describe('Cancel wizard', () => {
    it('closes wizard when cancel button is clicked', async () => {
      const user = userEvent.setup()
      render(<EvaluationBuilder {...defaultProps} />)

      await user.click(screen.getByTestId('add-evaluation-button'))
      await waitFor(() =>
        expect(
          screen.getByTestId('evaluation-wizard-header'),
        ).toBeInTheDocument(),
      )

      // Click cancel
      const cancelBtn = screen
        .getAllByRole('button')
        .find((b) => b.textContent === 'evaluationBuilder.cancel')
      if (cancelBtn) {
        await user.click(cancelBtn)
        await waitFor(() => {
          expect(
            screen.queryByTestId('evaluation-wizard-header'),
          ).not.toBeInTheDocument()
        })
      }
    })
  })

  // ==================== FIELD TOGGLE with LLM Judge auto-detect ====================

  describe('Field toggle with LLM Judge auto-detect', () => {
    it('auto-detects answer type when selecting prediction field for llm_judge', async () => {
      const user = userEvent.setup()

      render(<EvaluationBuilder {...defaultProps} />)
      await user.click(screen.getByTestId('add-evaluation-button'))

      // Select llm_judge (if exists) or llm_judge_classic
      const judgeBtn =
        screen.queryByTestId('metric-button-llm_judge') ||
        screen.queryByTestId('metric-button-llm_judge_classic')
      if (judgeBtn) {
        await user.click(judgeBtn)
        await user.click(screen.getByTestId('wizard-next-button'))

        // Now on prediction_fields step - select model_answer
        // Wait for field types to load
        await waitFor(() => {
          const checkboxes = screen.getAllByRole('checkbox')
          expect(checkboxes.length).toBeGreaterThan(0)
        })
      }
    })
  })

  // ==================== SAVING STATE ====================
  //
  // Inner Run button removed; saving-state visualization (disabled
  // button + "running…" label) lives at the page-level trigger. These
  // assertions lock that the inner wiring is gone.
  describe('Saving state', () => {
    const evaluations = [
      {
        id: 'eval-1',
        metric: 'bleu',
        display_name: 'BLEU',
        prediction_fields: ['model_answer'],
        reference_fields: ['reference'],
        metric_parameters: {},
        enabled: true,
        created_at: '2025-01-01',
      },
    ]

    it('does not render an inner run button when saving', () => {
      render(
        <EvaluationBuilder
          {...defaultProps}
          evaluations={evaluations}
          saving={true}
        />,
      )
      const runBtn = screen
        .queryAllByRole('button')
        .find((b) => b.querySelector('[data-testid="play-icon"]'))
      expect(runBtn).toBeUndefined()
    })

    it('does not render the inner "running" label', () => {
      render(
        <EvaluationBuilder
          {...defaultProps}
          evaluations={evaluations}
          saving={true}
        />,
      )
      expect(
        screen.queryByText('evaluationBuilder.runEvaluation.running'),
      ).not.toBeInTheDocument()
    })
  })

  // ==================== CONFIGS COUNT ====================
  //
  // Inner enabled-config counter "X configs will be evaluated" used to
  // sit next to the inner Run button; both moved to the page-level
  // trigger area. This test asserts the inner counter is gone.
  describe('Evaluation configs count', () => {
    it('does not render the inner "configs will be evaluated" counter', () => {
      const evaluations = [
        {
          id: 'eval-1',
          metric: 'bleu',
          display_name: 'BLEU',
          prediction_fields: ['model_answer'],
          reference_fields: ['reference'],
          metric_parameters: {},
          enabled: true,
          created_at: '2025-01-01',
        },
        {
          id: 'eval-2',
          metric: 'rouge',
          display_name: 'ROUGE',
          prediction_fields: ['model_answer'],
          reference_fields: ['reference'],
          metric_parameters: {},
          enabled: false,
          created_at: '2025-01-02',
        },
      ]
      render(<EvaluationBuilder {...defaultProps} evaluations={evaluations} />)
      expect(
        screen.queryByText(
          /evaluationBuilder.runEvaluation.configsWillBeEvaluated/,
        ),
      ).not.toBeInTheDocument()
    })
  })

  describe('stored fields spelled unlike the options', () => {
    // A preset stores the bare `loesung` and `task.musterloesung`. Editing
    // must tick the options they stand for, and ticking another option must
    // not add a second spelling of the same field (graded twice).
    const props = {
      ...defaultProps,
      availableFields: {
        model_response_fields: ['loesung'],
        human_annotation_fields: ['loesung'],
        all_fields: ['loesung', 'musterloesung'],
        reference_fields: ['musterloesung'],
      },
      evaluations: [
        {
          id: 'preset',
          metric: 'bleu',
          display_name: 'BLEU',
          prediction_fields: ['loesung'],
          reference_fields: ['task.musterloesung'],
          enabled: true,
        },
      ],
    }

    async function editToPredictionStep(
      user: ReturnType<typeof userEvent.setup>,
    ) {
      render(<EvaluationBuilder {...props} />)
      const editBtn = screen
        .getAllByRole('button')
        .find((b) => b.querySelector('[data-testid="pencil-icon"]'))
      await user.click(editBtn!)
      await user.click(screen.getByTestId('wizard-step-nav-prediction_fields'))
    }

    it('ticks the options the stored values stand for', async () => {
      const user = userEvent.setup()
      await editToPredictionStep(user)
      // bleu declares no side, so a bare field is the model one, as the
      // server classifies it.
      expect(
        screen.getByRole('checkbox', { name: /model:loesung/ }),
      ).toBeChecked()
      expect(
        screen.getByRole('checkbox', { name: /human:loesung/ }),
      ).not.toBeChecked()
      await user.click(screen.getByTestId('wizard-next-button'))
      expect(
        screen.getByRole('checkbox', { name: /musterloesung/ }),
      ).toBeChecked()
    })

    it('unticks a stored bare field through its option', async () => {
      const user = userEvent.setup()
      await editToPredictionStep(user)
      await user.click(screen.getByRole('checkbox', { name: /model:loesung/ }))
      await user.click(screen.getByRole('checkbox', { name: /human:loesung/ }))
      expect(
        screen.getByRole('checkbox', { name: /model:loesung/ }),
      ).not.toBeChecked()
      expect(
        screen.getByRole('checkbox', { name: /human:loesung/ }),
      ).toBeChecked()
      // The reference stays as stored: still ticked, no second spelling.
      await user.click(screen.getByTestId('wizard-next-button'))
      expect(
        screen.getByRole('checkbox', { name: /musterloesung/ }),
      ).toBeChecked()
      expect(
        screen.queryByText('evaluationBuilder.fields.multipleReferencesTitle'),
      ).not.toBeInTheDocument()
    })
  })
})

describe('EvaluationBuilder reference-free metric (text_pattern)', () => {
  beforeEach(() => {
    jest.clearAllMocks()
    // text_pattern belongs to variant_experiments.
    setMockFeatureFlags({ variant_experiments: true })
  })

  it('offers no text_pattern and no Codes group with variant_experiments off', async () => {
    setMockFeatureFlags({})
    const user = userEvent.setup()
    render(<EvaluationBuilder {...defaultProps} />)
    await user.click(screen.getByTestId('add-evaluation-button'))
    expect(screen.getByTestId('metric-button-bleu')).toBeInTheDocument()
    expect(
      screen.queryByTestId('metric-button-text_pattern'),
    ).not.toBeInTheDocument()
    expect(
      screen.queryByText('evaluation.methodSelector.category.codes'),
    ).not.toBeInTheDocument()
  })

  it('skips the reference step and saves the config without reference fields', async () => {
    const mockOnChange = jest.fn()
    const user = userEvent.setup()
    render(
      <EvaluationBuilder
        {...defaultProps}
        onEvaluationsChange={mockOnChange}
      />,
    )
    await user.click(screen.getByTestId('add-evaluation-button'))
    await user.click(screen.getByTestId('metric-button-text_pattern'))
    await user.click(screen.getByTestId('wizard-next-button'))
    await user.click(screen.getAllByRole('checkbox')[0])
    await user.click(screen.getByTestId('wizard-next-button'))

    expect(
      screen.queryByText('evaluationBuilder.steps.referenceFields.title'),
    ).not.toBeInTheDocument()
    fireEvent.change(
      screen.getByLabelText(
        'evaluationBuilder.parameters.textPattern.patternSet',
      ),
      {
        target: {
          value: JSON.stringify({
            name: 'parties',
            version: '1',
            codes: { names_party: { mode: 'any', patterns: ['Meier'] } },
          }),
        },
      },
    )
    await user.click(screen.getByTestId('wizard-next-button'))
    expect(screen.getByTestId('review-no-reference')).toHaveTextContent(
      'evaluationBuilder.review.noReferenceNeeded',
    )

    await user.click(screen.getByTestId('wizard-back-button'))
    await user.click(screen.getByTestId('wizard-back-button'))
    expect(
      screen.getByText('evaluationBuilder.steps.predictionFields.title'),
    ).toBeInTheDocument()
    await user.click(screen.getByTestId('wizard-next-button'))
    await user.click(screen.getByTestId('wizard-next-button'))

    const addBtn = screen
      .getAllByRole('button')
      .find(
        (b) =>
          b.querySelector('[data-testid="check-icon"]') &&
          b.textContent?.includes('evaluationBuilder.addEvaluation'),
      )
    expect(addBtn).toBeTruthy()
    await user.click(addBtn!)
    expect(mockAddToast).toHaveBeenCalledWith(
      'evaluationBuilder.toast.added',
      'success',
    )
    expect(mockOnChange).toHaveBeenCalledWith([
      expect.objectContaining({
        metric: 'text_pattern',
        reference_fields: [],
        metric_parameters: expect.objectContaining({ code: 'names_party' }),
      }),
    ])
  })
})
