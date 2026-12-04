/**
 * @jest-environment jsdom
 *
 * Community-edition smoke tests for the platform student host routes
 * (Issue #35). With no extended slot registered, every route must render the
 * graceful "not available in the community edition" fallback and never crash —
 * mirroring src/app/projects/[id]/review/page.tsx.
 */

import { render, screen, waitFor } from '@testing-library/react'
import React from 'react'

// The flag store answers from a map (leaderboards on, as registered).
jest.mock('@/lib/featureFlags', () =>
  jest.requireActual('@/test-utils/featureFlagsMock').featureFlagsMockModule(),
)
// Stable param mock for the dynamic detail routes (id) and the share route (token).
jest.mock('next/navigation', () => ({
  useParams: () => ({ id: 'abc-123', token: 'tok-123' }),
}))

// Use the REAL i18n so the fallback copy resolves to the actual German string
// from the bundled common.json (the global stub lacks the student namespace).
jest.unmock('@/contexts/I18nContext')

import { I18nProvider } from '@/contexts/I18nContext'
import { setMockFeatureFlags } from '@/test-utils/featureFlagsMock'
import ShareJoinPage from '../../shares/[token]/page'
import StudentBuilderPage from '../builder/page'
import StudentDeckDetailPage from '../decks/[id]/page'
import StudentDecksPage from '../decks/page'
import StudentDiscoverPage from '../discover/page'
import StudentExamDetailPage from '../exams/[id]/page'
import StudentExamsListPage from '../exams/page'
import StudentLeaderboardPage from '../leaderboard/page'
import StudentDashboardPage from '../page'

const FALLBACK = 'Diese Funktion ist in der Community-Edition nicht verfügbar.'

const wrap = (ui: React.ReactElement) =>
  render(<I18nProvider>{ui}</I18nProvider>)

describe('student host routes (community edition fallback)', () => {
  it.each([
    ['dashboard', StudentDashboardPage],
    ['exams list', StudentExamsListPage],
    ['exam detail', StudentExamDetailPage],
    ['builder', StudentBuilderPage],
    ['decks', StudentDecksPage],
    ['deck detail', StudentDeckDetailPage],
    ['leaderboard', StudentLeaderboardPage],
    ['discover', StudentDiscoverPage],
    ['share join', ShareJoinPage],
  ])(
    'renders the community fallback for %s without crashing',
    async (_name, Page) => {
      wrap(<Page />)
      await waitFor(() =>
        expect(screen.getByText(FALLBACK)).toBeInTheDocument(),
      )
    },
  )
})

describe('student leaderboard behind the leaderboards flag', () => {
  it('is not found while the flag is off for the viewer', async () => {
    setMockFeatureFlags({ leaderboards: false })
    wrap(<StudentLeaderboardPage />)
    await waitFor(() => expect(screen.getByText('404')).toBeInTheDocument())
    expect(screen.queryByText(FALLBACK)).not.toBeInTheDocument()
  })
})
