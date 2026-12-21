/**
 * @jest-environment jsdom
 */
import { escapeHtml, printHtml } from '@/lib/print/printHtml'

/** The print iframe, with jsdom's unimplemented focus/print stubbed. */
function printFrame(): HTMLIFrameElement {
  const iframe = document.querySelector('iframe') as HTMLIFrameElement
  iframe.contentWindow!.focus = jest.fn()
  iframe.contentWindow!.print = jest.fn()
  return iframe
}

describe('printHtml', () => {
  beforeEach(() => {
    jest.useFakeTimers()
    document.head.innerHTML = ''
    document.body.innerHTML = ''
  })
  afterEach(() => {
    jest.useRealTimers()
  })

  it('writes the sheet into a hidden iframe and prints it', () => {
    printHtml({
      title: 'Abgabe <#7>',
      lang: 'de',
      bodyHtml: '<p>Text</p>',
      css: 'p { color: red; }',
    })
    const iframe = printFrame()
    expect(iframe).not.toBeNull()
    expect(iframe.getAttribute('aria-hidden')).toBe('true')
    const doc = iframe.contentDocument!
    expect(doc.title).toBe('Abgabe <#7>')
    expect(doc.documentElement.getAttribute('lang')).toBe('de')
    expect(doc.body.innerHTML.trim()).toBe('<p>Text</p>')
    expect(doc.head.textContent).toContain('p { color: red; }')

    const print = jest.fn()
    iframe.contentWindow!.print = print
    jest.advanceTimersByTime(50)
    expect(print).toHaveBeenCalledTimes(1)
  })

  it('copies the app stylesheets only when asked, and waits for them', () => {
    document.head.innerHTML =
      '<link rel="stylesheet" href="/app.css"><style>.x{color:blue}</style>'
    printHtml({
      title: 't',
      lang: 'en',
      bodyHtml: '',
      css: '',
      copyAppStyles: true,
    })
    const iframe = printFrame()
    const head = iframe.contentDocument!.head
    expect(head.querySelector('link[href="/app.css"]')).not.toBeNull()
    expect(head.innerHTML).toContain('.x{color:blue}')

    const print = jest.fn()
    iframe.contentWindow!.print = print
    jest.advanceTimersByTime(50)
    expect(print).not.toHaveBeenCalled()
    jest.advanceTimersByTime(400)
    expect(print).toHaveBeenCalledTimes(1)
  })

  it('does not copy app stylesheets by default', () => {
    document.head.innerHTML = '<style>.x{color:blue}</style>'
    printHtml({ title: 't', lang: 'en', bodyHtml: '', css: '' })
    const iframe = printFrame()
    expect(iframe.contentDocument!.head.innerHTML).not.toContain('.x{')
  })

  it('removes the iframe after printing and on the timeout fallback', () => {
    printHtml({ title: 't', lang: 'en', bodyHtml: '', css: '' })
    const iframe = printFrame()
    iframe.contentWindow!.dispatchEvent(new Event('afterprint'))
    expect(document.querySelector('iframe')).toBeNull()

    printHtml({ title: 't', lang: 'en', bodyHtml: '', css: '' })
    expect(document.querySelector('iframe')).not.toBeNull()
    jest.advanceTimersByTime(60_000)
    expect(document.querySelector('iframe')).toBeNull()
  })

  it('cleans up when printing throws', () => {
    printHtml({ title: 't', lang: 'en', bodyHtml: '', css: '' })
    const iframe = printFrame()
    iframe.contentWindow!.print = () => {
      throw new Error('blocked')
    }
    jest.advanceTimersByTime(50)
    expect(document.querySelector('iframe')).toBeNull()
  })

  it('drops the iframe when it has no document to write into', () => {
    const spy = jest
      .spyOn(HTMLIFrameElement.prototype, 'contentDocument', 'get')
      .mockReturnValue(null)
    printHtml({ title: 't', lang: 'en', bodyHtml: '', css: '' })
    expect(document.querySelector('iframe')).toBeNull()
    spy.mockRestore()
  })

  it('escapes HTML special characters', () => {
    expect(escapeHtml('a & <b> "c"')).toBe('a &amp; &lt;b&gt; &quot;c&quot;')
  })
})
