/**
 * @jest-environment jsdom
 *
 * AssignmentFormBody: member roles are shown as translated labels, and a
 * caller (the Korrektur dialog) can name its own member list and notes
 * placeholder instead of the annotation wording.
 */

import '@testing-library/jest-dom'
import { render, screen } from '@testing-library/react'
import {
  AssignmentFormBody,
  EMPTY_ASSIGNMENT_FORM,
} from '../AssignmentFormBody'

jest.mock('@/contexts/I18nContext', () => ({
  useI18n: () => ({ t: (key: string) => `t:${key}` }),
}))

const members = [
  { user_id: 'u1', name: 'Ada', role: 'ORG_ADMIN' },
  { user_id: 'u2', name: 'Bert', role: 'contributor' },
  { user_id: 'u3', name: 'Cleo', role: 'ANNOTATOR' },
]

function renderBody(extra: Record<string, unknown> = {}) {
  return render(
    <AssignmentFormBody
      members={members}
      value={EMPTY_ASSIGNMENT_FORM}
      onChange={jest.fn()}
      {...extra}
    />,
  )
}

describe('AssignmentFormBody', () => {
  it('shows organization roles as catalog labels, whatever their case', () => {
    renderBody()
    expect(screen.getByText('t:profile.roles.orgAdmin')).toBeInTheDocument()
    expect(screen.getByText('t:profile.roles.contributor')).toBeInTheDocument()
    expect(screen.getByText('t:profile.roles.annotator')).toBeInTheDocument()
    expect(screen.queryByText('ORG_ADMIN')).not.toBeInTheDocument()
    expect(screen.queryByText('contributor')).not.toBeInTheDocument()
  })

  it('shows a role the catalog does not know as given', () => {
    renderBody({
      members: [{ user_id: 'u4', name: 'Dora', role: 'Studierende' }],
      eligibleRoles: new Set(['Studierende']),
    })
    expect(screen.getByText('Studierende')).toBeInTheDocument()
  })

  it("names each member's checkbox after the member", () => {
    renderBody()
    for (const name of ['Ada', 'Bert', 'Cleo']) {
      expect(screen.getByRole('checkbox', { name })).toBeInTheDocument()
    }
    expect(screen.getAllByRole('checkbox')).toHaveLength(3)
  })

  it('uses the annotation wording by default', () => {
    renderBody()
    expect(
      screen.getByText('t:projects.taskAssignment.selectAnnotators'),
    ).toBeInTheDocument()
    expect(screen.getByRole('textbox')).toHaveAttribute(
      'placeholder',
      't:projects.taskAssignment.notesPlaceholder',
    )
  })

  it("takes the caller's member list heading and notes placeholder", () => {
    renderBody({
      memberListLabel: 'Korrigierende auswählen',
      notesPlaceholder: 'Hinweise für die Korrigierenden...',
    })
    expect(screen.getByText('Korrigierende auswählen')).toBeInTheDocument()
    expect(
      screen.queryByText('t:projects.taskAssignment.selectAnnotators'),
    ).not.toBeInTheDocument()
    expect(screen.getByRole('textbox')).toHaveAttribute(
      'placeholder',
      'Hinweise für die Korrigierenden...',
    )
  })
})
