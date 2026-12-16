import { render, screen } from '@testing-library/react'
import { LogoPlate } from '../LogoPlate'

jest.mock('next/image', () => {
  function MockImage({ alt, fill, ...props }: any) {
    return <img alt={alt} data-fill={fill ? 'true' : undefined} {...props} />
  }
  return MockImage
})

describe('LogoPlate', () => {
  it('shows the logo with the given alt text', () => {
    render(<LogoPlate name="TUM" logo="/tum.svg" alt="TUM Logo" />)
    const img = screen.getByRole('img', { name: 'TUM Logo' })
    expect(img).toHaveAttribute('src', '/tum.svg')
    expect(screen.queryByText('TUM')).not.toBeInTheDocument()
  })

  it('sizes the logo from the plate instead of fixed pixel dimensions', () => {
    const { container } = render(<LogoPlate name="TUM" logo="/tum.svg" />)
    const img = container.querySelector('img')
    expect(img).toHaveAttribute('data-fill', 'true')
    expect(img).not.toHaveAttribute('width')
    expect(img).not.toHaveAttribute('height')
  })

  it('treats the logo as decorative without alt text', () => {
    const { container } = render(<LogoPlate name="TUM" logo="/tum.svg" />)
    expect(container.querySelector('img')).toHaveAttribute('alt', '')
    expect(screen.queryByRole('img')).not.toBeInTheDocument()
  })

  it('shows the name as text hidden from screen readers without a logo', () => {
    const { container } = render(<LogoPlate name="Text Only University" />)
    expect(container.querySelector('img')).toBeNull()
    const text = screen.getByText('Text Only University')
    expect(text).toHaveAttribute('aria-hidden', 'true')
  })

  it('keeps a white plate of the same size with and without a logo', () => {
    render(
      <>
        <LogoPlate name="A" logo="/a.svg" />
        <LogoPlate name="B" />
      </>,
    )
    const [withLogo, withText] = screen.getAllByTestId('logo-plate')
    expect(withLogo.className).toBe(withText.className)
    expect(withLogo).toHaveClass('bg-white', 'h-16')
  })
})
