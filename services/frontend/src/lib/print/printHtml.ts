/**
 * Print a self-contained HTML document through a throwaway hidden iframe.
 * The browser's print dialog also saves as PDF, so this is the export path
 * for every printable sheet (a case text, an answer preview, a grading sheet,
 * a submission export). The body must already be sanitized: it is written
 * verbatim.
 */

export function escapeHtml(text: string): string {
  return text
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
}

export interface PrintHtmlOptions {
  title: string
  lang: string
  bodyHtml: string
  /** Print CSS, appended after the copied app styles. */
  css: string
  /** Copy the app's stylesheets into the iframe so sheets rendered with the
   *  app's (Tailwind) classes look the same on paper. */
  copyAppStyles?: boolean
}

/** Outer HTML of the app's stylesheet nodes (`<link rel=stylesheet>`, `<style>`). */
function appStylesHtml(): string {
  return Array.from(document.querySelectorAll('link[rel="stylesheet"], style'))
    .map((node) => node.outerHTML)
    .join('\n')
}

export function printHtml({
  title,
  lang,
  bodyHtml,
  css,
  copyAppStyles = false,
}: PrintHtmlOptions): void {
  const iframe = document.createElement('iframe')
  iframe.style.position = 'fixed'
  iframe.style.right = '0'
  iframe.style.bottom = '0'
  iframe.style.width = '0'
  iframe.style.height = '0'
  iframe.style.border = '0'
  iframe.setAttribute('aria-hidden', 'true')
  document.body.appendChild(iframe)

  const doc = iframe.contentDocument
  const win = iframe.contentWindow
  if (!doc || !win) {
    document.body.removeChild(iframe)
    return
  }

  doc.open()
  doc.write(`<!DOCTYPE html>
<html lang="${escapeHtml(lang)}">
<head>
<meta charset="utf-8">
<title>${escapeHtml(title)}</title>
${copyAppStyles ? appStylesHtml() : ''}
<style>
${css}
</style>
</head>
<body>${bodyHtml}</body>
</html>`)
  doc.close()

  const cleanup = () => {
    if (iframe.parentNode) iframe.parentNode.removeChild(iframe)
  }
  win.addEventListener('afterprint', cleanup)
  // Fallback: some browsers never fire afterprint on iframes.
  setTimeout(cleanup, 60_000)

  // Copied stylesheets load asynchronously; give them (or, without them,
  // the freshly written document's layout) a moment before printing.
  setTimeout(
    () => {
      try {
        win.focus()
        win.print()
      } catch {
        cleanup()
      }
    },
    copyAppStyles ? 400 : 50,
  )
}
