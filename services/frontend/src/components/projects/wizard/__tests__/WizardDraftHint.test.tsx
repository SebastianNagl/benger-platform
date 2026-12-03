/**
 * The projects-page hint for unfinished wizard drafts: nothing without drafts
 * or on a failed load, a direct resume link for one draft, the list on
 * /projects/create for several, and the deletion date only near expiry.
 * Without a registered draft policy (community edition) there is no hint and
 * no draft route is called, since the list it links to is not shown there.
 *
 * @jest-environment jsdom
 */

import {
  _resetWizardDraftRegistry,
  registerWizardDraftPolicy,
} from '@/lib/extensions/wizardDraft'
import '@testing-library/jest-dom'
import { render, screen, waitFor } from '@testing-library/react'
import { WizardDraftHint } from '../WizardDraftHint'

jest.mock('@/contexts/I18nContext', () => ({
  useI18n: () => ({
    t: (key: string, vars?: Record<string, unknown>) =>
      vars ? `${key} ${JSON.stringify(vars)}` : key,
    locale: 'en',
  }),
}))

jest.mock('@/lib/api/wizardDrafts', () => ({
  wizardDraftsAPI: { list: jest.fn() },
}))

const api = () => require('@/lib/api/wizardDrafts').wizardDraftsAPI

const DAY = 24 * 60 * 60 * 1000
const inDays = (days: number) => new Date(Date.now() + days * DAY).toISOString()

const draft = (id: string, title: string, expiresInDays = 25) => ({
  project_id: id,
  title,
  kind: null,
  icon: null,
  step_id: 'dataImport',
  target_organization_id: null,
  target_group_id: null,
  created_at: null,
  touched_at: null,
  expires_at: inDays(expiresInDays),
})

beforeEach(() => {
  jest.clearAllMocks()
  _resetWizardDraftRegistry()
  registerWizardDraftPolicy({ applies: () => true })
})

it('renders nothing and loads no drafts without a registered draft policy', async () => {
  _resetWizardDraftRegistry()
  api().list.mockResolvedValue([draft('p1', 'Alpha'), draft('p2', 'Beta')])
  render(<WizardDraftHint />)
  await new Promise((resolve) => setTimeout(resolve, 0))
  expect(api().list).not.toHaveBeenCalled()
  expect(screen.queryByTestId('wizard-draft-hint')).not.toBeInTheDocument()
})

it('renders nothing when the caller has no draft', async () => {
  api().list.mockResolvedValue([])
  render(<WizardDraftHint />)
  await waitFor(() => expect(api().list).toHaveBeenCalled())
  expect(screen.queryByTestId('wizard-draft-hint')).not.toBeInTheDocument()
})

it('renders nothing when the drafts cannot be loaded', async () => {
  api().list.mockRejectedValue(new Error('offline'))
  render(<WizardDraftHint />)
  await waitFor(() => expect(api().list).toHaveBeenCalled())
  expect(screen.queryByTestId('wizard-draft-hint')).not.toBeInTheDocument()
})

it('links a single draft straight to its resume in the wizard', async () => {
  api().list.mockResolvedValue([draft('p 1', 'test')])
  render(<WizardDraftHint />)
  const hint = await screen.findByTestId('wizard-draft-hint')
  expect(hint).toHaveTextContent('projects.creation.wizard.draft.hintOne: test')
  expect(hint).not.toHaveTextContent('expiresOn')
  expect(screen.getByTestId('wizard-draft-hint-continue')).toHaveAttribute(
    'href',
    '/projects/create?draft=p%201',
  )
})

it('names several drafts and links to the list on the create page', async () => {
  api().list.mockResolvedValue([
    draft('p1', 'Alpha'),
    draft('p2', 'Beta'),
    draft('p3', 'Gamma'),
    draft('p4', 'Delta'),
    draft('p5', 'Epsilon'),
  ])
  render(<WizardDraftHint />)
  const hint = await screen.findByTestId('wizard-draft-hint')
  expect(hint).toHaveTextContent(
    'projects.creation.wizard.draft.hintMany {"count":5}: Alpha, Beta, Gamma projects.creation.wizard.draft.hintMore {"count":2}',
  )
  expect(hint).not.toHaveTextContent('Delta')
  expect(screen.getByTestId('wizard-draft-hint-continue')).toHaveAttribute(
    'href',
    '/projects/create',
  )
})

it('names the deletion date only for drafts close to expiry', async () => {
  const soon = draft('p1', 'Soon', 3)
  api().list.mockResolvedValue([soon, draft('p2', 'Later', 20)])
  render(<WizardDraftHint />)
  const hint = await screen.findByTestId('wizard-draft-hint')
  const date = new Date(soon.expires_at).toLocaleDateString('en-GB', {
    day: 'numeric',
    month: 'long',
  })
  expect(hint).toHaveTextContent(
    `Soon (projects.creation.wizard.draft.expiresOn {"date":"${date}"}), Later`,
  )
  expect(hint.textContent).not.toMatch(/Later \(/)
})

it('names drafts close to expiry first so the cut never hides them', async () => {
  api().list.mockResolvedValue([
    draft('p1', 'Alpha'),
    draft('p2', 'Beta'),
    draft('p3', 'Gamma'),
    draft('p4', 'Later soon', 5),
    draft('p5', 'Soonest', 2),
  ])
  render(<WizardDraftHint />)
  const hint = await screen.findByTestId('wizard-draft-hint')
  expect(hint.textContent).toMatch(
    /: Soonest \(.*\), Later soon \(.*\), Alpha /,
  )
  expect(hint).not.toHaveTextContent('Beta')
})
