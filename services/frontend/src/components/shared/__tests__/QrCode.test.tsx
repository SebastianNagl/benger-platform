/**
 * @jest-environment jsdom
 */

import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import QRCode from 'qrcode'
import { QrCode } from '../QrCode'

jest.mock('@/contexts/I18nContext', () => ({
  useI18n: () => ({ t: (key: string) => key }),
}))

describe('QrCode', () => {
  const url = 'https://benger.example/join/abc123'
  let clicked: { href: string; download: string }[]

  beforeEach(() => {
    clicked = []
    jest
      .spyOn(HTMLAnchorElement.prototype, 'click')
      .mockImplementation(function (this: HTMLAnchorElement) {
        clicked.push({ href: this.href, download: this.download })
      })
    // jsdom has no object URLs.
    ;(URL as any).createObjectURL = jest.fn(() => 'blob:qr')
    ;(URL as any).revokeObjectURL = jest.fn()
  })

  afterEach(() => jest.restoreAllMocks())

  it('renders a scannable SVG of exactly the given link', async () => {
    render(<QrCode value={url} fileName="einladung" />)
    const img = await screen.findByTestId('qr-code-image')
    const src = img.getAttribute('src') ?? ''
    expect(src.startsWith('data:image/svg+xml')).toBe(true)
    const expected = await QRCode.toString(url, {
      type: 'svg',
      margin: 1,
      errorCorrectionLevel: 'M',
    })
    expect(decodeURIComponent(src.split(',')[1])).toBe(expected)
    expect(img).toHaveAttribute('alt', 'shared.qrCode.alt')
  })

  it('downloads the SVG under a safe file name', async () => {
    render(<QrCode value={url} fileName="Einladung Lehrstuhl Müller/WS" />)
    await screen.findByTestId('qr-code-image')
    fireEvent.click(screen.getByTestId('qr-code-download-svg'))
    expect(clicked).toEqual([
      { href: 'blob:qr', download: 'Einladung-Lehrstuhl-Muller-WS.svg' },
    ])
  })

  it('downloads a PNG data URL', async () => {
    render(<QrCode value={url} fileName="einladung" />)
    await screen.findByTestId('qr-code-image')
    fireEvent.click(screen.getByTestId('qr-code-download-png'))
    // Encoding the 1024 px PNG in pure JS takes a few seconds under jsdom,
    // well past waitFor's 1 s default.
    await waitFor(() => expect(clicked).toHaveLength(1), { timeout: 15000 })
    expect(clicked[0].download).toBe('einladung.png')
    expect(clicked[0].href.startsWith('data:image/png;base64,')).toBe(true)
  }, 20000)

  it('redraws when the link changes', async () => {
    const { rerender } = render(<QrCode value={url} fileName="a" />)
    const first = (await screen.findByTestId('qr-code-image')).getAttribute(
      'src',
    )
    rerender(<QrCode value={`${url}-neu`} fileName="a" />)
    await waitFor(() =>
      expect(screen.getByTestId('qr-code-image').getAttribute('src')).not.toBe(
        first,
      ),
    )
  })
})
