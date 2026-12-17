'use client'

/**
 * A QR code for a link, with downloads as PNG and SVG.
 *
 * Generated in the browser (`qrcode`), so the link never leaves the page.
 * The code sits on a white plate in light and dark mode alike: scanners need
 * dark modules on a light ground. The PNG is rendered large (1024 px) so it
 * stays sharp on a slide or a printed sheet; the SVG scales freely.
 *
 * Used for invite links into organizations and groups, and by the extended
 * edition for project share links (`@/components/shared/QrCode`).
 */

import { Button } from '@/components/shared/Button'
import { useI18n } from '@/contexts/I18nContext'
import { ArrowDownTrayIcon } from '@heroicons/react/24/outline'
import QRCode from 'qrcode'
import { useEffect, useState } from 'react'

export interface QrCodeProps {
  /** The text the code encodes, usually a full URL. */
  value: string
  /** Download name without extension, e.g. `einladung-lehrstuhl`. */
  fileName: string
  /** Displayed edge length in px. */
  size?: number
  /** Accessible name of the image; defaults to a generic label. */
  alt?: string
  'data-testid'?: string
}

const PNG_WIDTH = 1024

function safeFileName(name: string): string {
  const cleaned = name
    .normalize('NFKD')
    .replace(/[̀-ͯ]/g, '')
    .replace(/[^A-Za-z0-9_-]+/g, '-')
    .replace(/^-+|-+$/g, '')
  return cleaned || 'qr-code'
}

function download(href: string, fileName: string) {
  const anchor = document.createElement('a')
  anchor.href = href
  anchor.download = fileName
  document.body.appendChild(anchor)
  anchor.click()
  anchor.remove()
}

export function QrCode({
  value,
  fileName,
  size = 176,
  alt,
  'data-testid': testId = 'qr-code',
}: QrCodeProps) {
  const { t } = useI18n()
  const [svg, setSvg] = useState<string | null>(null)
  const [failed, setFailed] = useState(false)

  useEffect(() => {
    let cancelled = false
    QRCode.toString(value, {
      type: 'svg',
      margin: 1,
      errorCorrectionLevel: 'M',
    })
      .then((markup) => {
        if (cancelled) return
        setSvg(markup)
        setFailed(false)
      })
      .catch(() => {
        if (!cancelled) setFailed(true)
      })
    return () => {
      cancelled = true
    }
  }, [value])

  const base = safeFileName(fileName)

  const downloadSvg = () => {
    if (!svg) return
    const url = URL.createObjectURL(new Blob([svg], { type: 'image/svg+xml' }))
    download(url, `${base}.svg`)
    URL.revokeObjectURL(url)
  }

  const downloadPng = async () => {
    const dataUrl = await QRCode.toDataURL(value, {
      width: PNG_WIDTH,
      margin: 2,
      errorCorrectionLevel: 'M',
    })
    download(dataUrl, `${base}.png`)
  }

  if (failed) {
    return (
      <p
        className="text-sm text-red-600 dark:text-red-400"
        data-testid={testId}
      >
        {t('shared.qrCode.failed')}
      </p>
    )
  }

  return (
    <div className="flex flex-col items-start gap-3" data-testid={testId}>
      <div
        className="rounded-md bg-white p-2"
        style={{ width: size + 16, height: size + 16 }}
      >
        {svg && (
          // eslint-disable-next-line @next/next/no-img-element -- a data URL of a locally generated SVG; next/image adds nothing here
          <img
            src={`data:image/svg+xml;charset=utf-8,${encodeURIComponent(svg)}`}
            alt={alt ?? t('shared.qrCode.alt')}
            width={size}
            height={size}
            data-testid={`${testId}-image`}
          />
        )}
      </div>
      <div className="flex flex-wrap gap-2">
        <Button
          type="button"
          variant="outline"
          onClick={() => void downloadPng()}
          disabled={!svg}
          data-testid={`${testId}-download-png`}
        >
          <ArrowDownTrayIcon className="h-4 w-4" />
          {t('shared.qrCode.downloadPng')}
        </Button>
        <Button
          type="button"
          variant="outline"
          onClick={downloadSvg}
          disabled={!svg}
          data-testid={`${testId}-download-svg`}
        >
          <ArrowDownTrayIcon className="h-4 w-4" />
          {t('shared.qrCode.downloadSvg')}
        </Button>
      </div>
    </div>
  )
}

export default QrCode
