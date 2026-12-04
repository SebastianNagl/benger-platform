import { render, screen } from '@testing-library/react'
import { ItemGroup } from '../ItemGroup'

describe('ItemGroup', () => {
  it('renders its children inside the shared bordered group', () => {
    render(
      <ItemGroup data-testid="group">
        <span>Variant 1</span>
      </ItemGroup>,
    )
    const group = screen.getByTestId('group')
    expect(group).toContainElement(screen.getByText('Variant 1'))
    expect(group).toHaveClass(
      'rounded-lg',
      'border',
      'border-zinc-200',
      'p-4',
      'dark:border-zinc-700',
    )
  })

  it('adds layout classes without dropping the border style', () => {
    render(
      <ItemGroup data-testid="group" className="space-y-2">
        <span>Row</span>
      </ItemGroup>,
    )
    const group = screen.getByTestId('group')
    expect(group).toHaveClass('space-y-2', 'rounded-lg', 'border')
  })
})
