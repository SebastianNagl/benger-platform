/**
 * GradingReleaseModeChoice: one radio group per release mode. The automatic
 * kind (projects.grading_release_mode) keeps its keys, radio name and test
 * ids; the human kind (projects.human_grade_release_mode) has its own, so
 * both groups can sit on one page without sharing a radio name.
 *
 * @jest-environment jsdom
 */

import { GradingReleaseModeChoice } from '@/components/projects/GradingReleaseModeChoice'
import { fireEvent, render, screen, within } from '@testing-library/react'

const t = (key: string) => key

describe('GradingReleaseModeChoice', () => {
  it('keeps the automatic kind as the default, with its keys and ids', () => {
    const onChange = jest.fn()
    render(
      <GradingReleaseModeChoice t={t} value="review" onChange={onChange} />,
    )
    const group = screen.getByTestId('grading-release-mode')
    expect(group).toHaveAttribute('role', 'radiogroup')
    expect(group).toHaveAttribute('aria-label', 'project.gradingRelease.title')
    const review = within(group).getByRole('radio', {
      name: /project\.gradingRelease\.review\b/,
    })
    expect(review).toBeChecked()
    expect(review).toHaveAttribute('name', 'grading-release-mode')
    expect(
      screen.getByTestId('grading-release-mode-immediate'),
    ).toHaveTextContent('project.gradingRelease.immediateHint')
    fireEvent.click(
      within(group).getByRole('radio', {
        name: /project\.gradingRelease\.immediate\b/,
      }),
    )
    expect(onChange).toHaveBeenCalledWith('immediate')
  })

  it('renders the human kind with its own keys, radio name and ids', () => {
    const onChange = jest.fn()
    render(
      <GradingReleaseModeChoice
        t={t}
        kind="human"
        value="immediate"
        onChange={onChange}
      />,
    )
    const group = screen.getByTestId('human-grade-release-mode')
    expect(group).toHaveAttribute(
      'aria-label',
      'project.humanGradeRelease.title',
    )
    const immediate = within(group).getByRole('radio', {
      name: /project\.humanGradeRelease\.immediate\b/,
    })
    expect(immediate).toBeChecked()
    expect(immediate).toHaveAttribute('name', 'human-grade-release-mode')
    expect(
      screen.getByTestId('human-grade-release-mode-review'),
    ).toHaveTextContent('project.humanGradeRelease.reviewHint')
    fireEvent.click(
      within(group).getByRole('radio', {
        name: /project\.humanGradeRelease\.review\b/,
      }),
    )
    expect(onChange).toHaveBeenCalledWith('review')
  })

  it('keeps two groups on one page independent', () => {
    const onAutomatic = jest.fn()
    const onHuman = jest.fn()
    render(
      <>
        <GradingReleaseModeChoice t={t} value="review" onChange={onAutomatic} />
        <GradingReleaseModeChoice
          t={t}
          kind="human"
          value="immediate"
          onChange={onHuman}
        />
      </>,
    )
    fireEvent.click(
      screen.getByRole('radio', {
        name: /project\.humanGradeRelease\.review\b/,
      }),
    )
    expect(onHuman).toHaveBeenCalledWith('review')
    expect(onAutomatic).not.toHaveBeenCalled()
    // Different radio names: the automatic choice stays checked.
    expect(
      screen.getByRole('radio', { name: /project\.gradingRelease\.review\b/ }),
    ).toBeChecked()
  })

  it('disables both radios when asked', () => {
    render(
      <GradingReleaseModeChoice
        t={t}
        kind="human"
        value="immediate"
        onChange={jest.fn()}
        disabled
      />,
    )
    for (const radio of screen.getAllByRole('radio')) {
      expect(radio).toBeDisabled()
    }
  })
})
