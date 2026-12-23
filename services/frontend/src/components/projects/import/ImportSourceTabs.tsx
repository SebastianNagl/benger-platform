'use client'

/**
 * ImportSourceTabs - shared data-source picker for project data imports.
 *
 * Presentational component owning the tab DOM shared by the project-creation
 * wizard (step 2) and the project-page ImportDataModal: a file-upload
 * dropzone (data files as-is; .docx/.pdf/.md documents go through the text
 * extractor and become one `{text}` row, like the paste tab's extract
 * button), a paste textarea with text extraction / validate / clear, an
 * injected cloud-storage panel, and an optional injected structured-entry tab
 * (the extended edition's typed exam editor). Kind-aware ordering: exam
 * projects lead with the structured tab.
 */

import { ExtractTextButton } from '@/components/projects/ExtractTextButton'
import { Button } from '@/components/shared/Button'
import { Label } from '@/components/shared/Label'
import {
  Tabs,
  TabsContent,
  TabsList,
  TabsTrigger,
} from '@/components/shared/Tabs'
import { Textarea } from '@/components/shared/Textarea'
import { useToast } from '@/components/shared/Toast'
import { useI18n } from '@/contexts/I18nContext'
import { extractTextErrorText } from '@/lib/api/extractTextErrors'
import { filesAPI } from '@/lib/api/files'
import { detectFormat, extractColumns } from '@/lib/import/parseImportData'
import { CheckCircleIcon, CloudArrowUpIcon } from '@heroicons/react/24/outline'
import React, { ReactNode, useCallback, useState } from 'react'

/** Data files the import parser reads directly. */
const DATA_FILE_ACCEPT = '.json,.csv,.tsv,.txt'
/** Documents whose text is extracted server-side into a single task row. */
const DOCUMENT_EXTENSIONS = ['docx', 'pdf', 'md']
const UPLOAD_ACCEPT = [
  DATA_FILE_ACCEPT,
  ...DOCUMENT_EXTENSIONS.map((ext) => `.${ext}`),
].join(',')

export function isExtractableDocument(file: File): boolean {
  const ext = file.name.split('.').pop()?.toLowerCase() ?? ''
  return DOCUMENT_EXTENSIONS.includes(ext)
}

export type ImportTabId = 'upload' | 'paste' | 'cloud' | 'structured'

/**
 * Tab order + default for a given project kind. Exam projects lead with the
 * structured Klausur editor; everything else is upload-first with the
 * structured tab (when present) appended last.
 */
export function getImportTabConfig(
  kind: string | undefined,
  hasStructured: boolean,
): { order: ImportTabId[]; defaultTab: ImportTabId } {
  if (hasStructured && kind === 'exam') {
    return {
      order: ['structured', 'upload', 'paste', 'cloud'],
      defaultTab: 'structured',
    }
  }
  const order: ImportTabId[] = ['upload', 'paste', 'cloud']
  if (hasStructured) order.push('structured')
  return { order, defaultTab: 'upload' }
}

interface ImportSourceTabsProps {
  selectedFile: File | null
  pastedData: string
  onFileChange: (file: File | null) => void
  onPastedDataChange: (data: string) => void
  /** When provided, columns are extracted from pasted/uploaded content and
   *  reported here (wizard detected-columns chips). */
  onColumnsDetected?: (columns: string[]) => void
  /** Project kind steering tab order + default (exam leads structured). */
  projectKind?: string
  /** Extended structured-entry tab; omitted → no fourth tab. */
  structuredTab?: { label: ReactNode; content: ReactNode }
  /** Cloud tab body (CloudImportPanel in select or immediate mode). */
  cloudPanel?: ReactNode
  /** Prefix for every data-testid (e.g. "project-create", "import-modal"). */
  testIdPrefix: string
}

export function ImportSourceTabs({
  selectedFile,
  pastedData,
  onFileChange,
  onPastedDataChange,
  onColumnsDetected,
  projectKind,
  structuredTab,
  cloudPanel,
  testIdPrefix,
}: ImportSourceTabsProps) {
  const { t } = useI18n()
  const { addToast } = useToast()
  const p = testIdPrefix
  const fileInputId = `${p}-file-upload`
  const [extracting, setExtracting] = useState(false)

  const { order, defaultTab } = getImportTabConfig(projectKind, !!structuredTab)
  // Only the user's pick is stored, so the tab follows a changed defaultTab
  // until the user chooses one, and the upload hint can open the structured tab.
  const [pickedTab, setPickedTab] = useState<ImportTabId | null>(null)
  const activeTab =
    pickedTab && order.includes(pickedTab) ? pickedTab : defaultTab

  const handlePastedDataChange = useCallback(
    (data: string) => {
      onPastedDataChange(data)
      onColumnsDetected?.(extractColumns(data))
    },
    [onPastedDataChange, onColumnsDetected],
  )

  const handleFileWithColumns = useCallback(
    (file: File | null) => {
      onFileChange(file)
      if (!onColumnsDetected) return
      if (file) {
        const reader = new FileReader()
        reader.onload = (e) => {
          const content = e.target?.result as string
          if (content) onColumnsDetected(extractColumns(content))
        }
        reader.readAsText(file.slice(0, 10000)) // first 10KB for column detection
      } else {
        onColumnsDetected([])
      }
    },
    [onFileChange, onColumnsDetected],
  )

  // A document becomes a JSON file holding one `{text}` row. It keeps the
  // document's name for display; detectFormat sniffs the JSON content since
  // the extension names no data format.
  const acceptFile = useCallback(
    async (file: File) => {
      if (!isExtractableDocument(file)) {
        handleFileWithColumns(file)
        return
      }
      setExtracting(true)
      try {
        const res = await filesAPI.extractText(file)
        const rows = JSON.stringify([{ text: res.text }], null, 2)
        handleFileWithColumns(
          new File([rows], file.name, { type: 'application/json' }),
        )
        if (res.warnings?.length) addToast(res.warnings.join(' '), 'warning')
      } catch (err: any) {
        addToast(
          extractTextErrorText(t, err) ||
            err?.message ||
            t('tasks.importModal.extractText.failed'),
          'error',
        )
      } finally {
        setExtracting(false)
      }
    },
    [handleFileWithColumns, addToast, t],
  )

  const handleFileSelect = useCallback(
    (e: React.ChangeEvent<HTMLInputElement>) => {
      const file = e.target.files?.[0]
      e.target.value = ''
      if (file) {
        acceptFile(file)
      }
    },
    [acceptFile],
  )

  const handleDrop = useCallback(
    (e: React.DragEvent<HTMLDivElement>) => {
      e.preventDefault()
      const file = e.dataTransfer.files?.[0]
      if (file && !extracting) {
        acceptFile(file)
      }
    },
    [acceptFile, extracting],
  )

  const handleDragOver = useCallback((e: React.DragEvent<HTMLDivElement>) => {
    e.preventDefault()
  }, [])

  const tabLabels: Record<ImportTabId, ReactNode> = {
    upload: t('dataImport.tabs.upload'),
    paste: t('dataImport.tabs.paste'),
    cloud: t('dataImport.tabs.cloud'),
    structured: structuredTab?.label,
  }

  return (
    <Tabs
      defaultValue={defaultTab}
      value={activeTab}
      onValueChange={(tab) => setPickedTab(tab as ImportTabId)}
      data-testid={`${p}-data-tabs`}
    >
      {/* TabsList is inline-flex, so the row is laid out by flex direction:
          below sm the labels do not fit side by side (390 px phone), so the
          triggers stack in one column instead of widening the page. */}
      <TabsList className="w-full flex-col max-sm:items-stretch max-sm:rounded-2xl sm:flex-row">
        {order.map((tabId) => (
          <TabsTrigger
            key={tabId}
            value={tabId}
            data-testid={`${p}-${tabId}-tab`}
            className="sm:flex-1"
          >
            {tabLabels[tabId]}
          </TabsTrigger>
        ))}
      </TabsList>

      {structuredTab && (
        <TabsContent value="structured" className="mt-6">
          {structuredTab.content}
        </TabsContent>
      )}

      <TabsContent value="upload" className="mt-6">
        {/* This tab takes machine-readable data. Angabe, Musterlösung and
            similar documents belong in the structured exam tab. */}
        {structuredTab && (
          <p
            className="mb-4 text-sm text-zinc-600 dark:text-zinc-400"
            data-testid={`${p}-upload-structured-hint`}
          >
            {t('dataImport.uploadStructuredHint')}{' '}
            <button
              type="button"
              onClick={() => setPickedTab('structured')}
              className="font-medium text-emerald-700 underline hover:text-emerald-800 dark:text-emerald-400 dark:hover:text-emerald-300"
              data-testid={`${p}-upload-structured-link`}
            >
              {structuredTab.label}
            </button>
            .
          </p>
        )}
        <div
          className={
            selectedFile
              ? // eslint-disable-next-line no-restricted-syntax -- drag-and-drop zone for the upload, not a card
                'rounded-lg border border-solid border-emerald-500 bg-emerald-50 transition-colors dark:bg-emerald-950/30'
              : // eslint-disable-next-line no-restricted-syntax -- drag-and-drop zone for the upload, not a card
                'cursor-pointer rounded-lg border border-dashed border-zinc-300 transition-colors hover:border-emerald-500 dark:border-zinc-700'
          }
          onDrop={handleDrop}
          onDragOver={handleDragOver}
          onClick={() =>
            !selectedFile &&
            !extracting &&
            document.getElementById(fileInputId)?.click()
          }
          // A drop target, not a button: a click anywhere opens the file
          // picker for the mouse, while the keyboard and screen readers use
          // the one real button inside ("Dateien auswählen"). A focusable
          // role="button" around that button nested one button in another.
          role="group"
          aria-label={t('projects.creation.wizard.step2.upload.dropzone')}
          data-testid={`${p}-dropzone`}
        >
          <div className="p-12 text-center">
            {selectedFile ? (
              <CheckCircleIcon className="mx-auto mb-4 h-12 w-12 text-emerald-500" />
            ) : (
              <CloudArrowUpIcon className="mx-auto mb-4 h-12 w-12 text-zinc-400 dark:text-zinc-500" />
            )}
            <p className="mb-2 text-lg font-medium">
              {t('projects.creation.wizard.step2.upload.dropzone')}
            </p>
            <p className="mb-4 text-sm text-zinc-600 dark:text-zinc-400">
              {t('projects.creation.wizard.step2.upload.supportedFormats')}
            </p>
            {selectedFile ? (
              <div className="mb-4">
                <p className="text-sm text-emerald-600 dark:text-emerald-400">
                  {t('projects.creation.wizard.step2.upload.selectedFile', {
                    filename: selectedFile.name,
                  })}
                </p>
                <Button
                  variant="outline"
                  onClick={(e) => {
                    e.stopPropagation()
                    handleFileWithColumns(null)
                  }}
                  className="mt-2"
                  data-testid={`${p}-remove-file-button`}
                >
                  {t('projects.creation.wizard.step2.upload.removeFile')}
                </Button>
              </div>
            ) : (
              <Button
                variant="outline"
                disabled={extracting}
                onClick={(e) => {
                  e.stopPropagation()
                  document.getElementById(fileInputId)?.click()
                }}
                data-testid={`${p}-choose-files-button`}
              >
                {extracting
                  ? t('tasks.importModal.extractText.busy')
                  : t('projects.creation.wizard.step2.upload.chooseFiles')}
              </Button>
            )}
            <input
              id={fileInputId}
              type="file"
              accept={UPLOAD_ACCEPT}
              className="hidden"
              onChange={handleFileSelect}
              data-testid={`${p}-file-input`}
            />
          </div>
        </div>
      </TabsContent>

      <TabsContent value="paste" className="mt-6">
        <div className="space-y-4">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <Label htmlFor={`${p}-paste-data`}>
              {t('projects.creation.wizard.step2.paste.label')}
            </Label>
            <ExtractTextButton
              onText={(text) =>
                handlePastedDataChange(JSON.stringify([{ text }], null, 2))
              }
            />
          </div>
          <Textarea
            id={`${p}-paste-data`}
            placeholder={t('projects.creation.wizard.step2.paste.placeholder')}
            rows={10}
            className="font-mono text-sm"
            value={pastedData}
            onChange={(e) => handlePastedDataChange(e.target.value)}
            data-testid={`${p}-paste-data-textarea`}
          />
          <div className="flex items-center justify-between">
            <div
              className="text-sm text-zinc-600 dark:text-zinc-400"
              data-testid={`${p}-paste-line-count`}
              data-line-count={
                pastedData.trim() ? pastedData.trim().split('\n').length : 0
              }
            >
              {!pastedData.trim()
                ? t('projects.creation.wizard.step2.paste.noData')
                : pastedData.trim().split('\n').length === 1
                  ? t('projects.creation.wizard.step2.paste.linesOne')
                  : t('projects.creation.wizard.step2.paste.lines', {
                      count: pastedData.trim().split('\n').length,
                    })}
            </div>
            <div className="flex gap-2">
              <Button
                variant="outline"
                onClick={() => handlePastedDataChange('')}
                disabled={!pastedData.trim()}
                data-testid={`${p}-clear-data-button`}
              >
                {t('projects.creation.wizard.step2.paste.clear')}
              </Button>
              <Button
                variant="outline"
                disabled={!pastedData.trim()}
                data-testid={`${p}-validate-data-button`}
                onClick={() => {
                  try {
                    const format = detectFormat(pastedData.trim())
                    addToast(
                      t('projects.creation.wizard.step2.paste.formatDetected', {
                        format: format.toUpperCase(),
                      }),
                      'success',
                    )
                  } catch {
                    addToast(
                      t('projects.creation.wizard.step2.paste.invalidFormat'),
                      'error',
                    )
                  }
                }}
              >
                {t('projects.creation.wizard.step2.paste.validate')}
              </Button>
            </div>
          </div>
        </div>
      </TabsContent>

      <TabsContent value="cloud" className="mt-6">
        {cloudPanel}
      </TabsContent>
    </Tabs>
  )
}
