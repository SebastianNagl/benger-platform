'use client'

import { Alert } from '@/components/shared/Alert'
import { Badge } from '@/components/shared/Badge'
import { Card } from '@/components/shared/Card'
import { Label } from '@/components/shared/Label'
import {
  Tabs,
  TabsContent,
  TabsList,
  TabsTrigger,
} from '@/components/shared/Tabs'
import { Textarea } from '@/components/shared/Textarea'
import { useI18n } from '@/contexts/I18nContext'
import { cn } from '@/lib/utils'
import { LabelingTemplate } from './types'

interface StepLabelingSetupProps {
  labelingConfig: LabelingTemplate | null
  onChange: (config: LabelingTemplate | null) => void
  nlpTemplates: LabelingTemplate[]
}

export function StepLabelingSetup({
  labelingConfig,
  onChange,
  nlpTemplates,
}: StepLabelingSetupProps) {
  const { t } = useI18n()

  return (
    <div className="space-y-6">
      <div>
        <h2 className="mb-2 text-2xl font-semibold text-zinc-900 dark:text-white">
          {t('projects.creation.wizard.step3.title')}
        </h2>
        <p className="text-zinc-600 dark:text-zinc-400">
          {t('projects.creation.wizard.step3.subtitle')}
        </p>
      </div>

      <Tabs
        defaultValue="templates"
        className="w-full"
        data-testid="project-create-labeling-tabs"
      >
        <TabsList className="grid w-full grid-cols-2">
          <TabsTrigger
            value="templates"
            className="min-w-0"
            data-testid="project-create-templates-tab"
          >
            <span className="min-w-0 truncate">
              {t('projects.creation.wizard.step3.tabs.templates')}
            </span>
          </TabsTrigger>
          <TabsTrigger
            value="custom"
            className="min-w-0"
            data-testid="project-create-custom-tab"
          >
            <span className="min-w-0 truncate">
              {t('projects.creation.wizard.step3.tabs.custom')}
            </span>
          </TabsTrigger>
        </TabsList>

        <TabsContent value="templates" className="mt-6">
          <div className="space-y-4">
            <div>
              <Label as="span" id="project-create-templates-title">
                {t('projects.creation.wizard.step3.templates.label')}
              </Label>
              <p
                id="project-create-templates-description"
                className="mt-1 text-sm text-zinc-600 dark:text-zinc-400"
              >
                {t('projects.creation.wizard.step3.templates.description')}
              </p>
            </div>

            <div
              className="grid grid-cols-1 gap-4 md:grid-cols-2 lg:grid-cols-3"
              role="group"
              aria-labelledby="project-create-templates-title"
              aria-describedby="project-create-templates-description"
            >
              {nlpTemplates.map((template) => {
                const selected = labelingConfig?.id === template.id
                return (
                  <Card
                    key={template.id}
                    className={cn(
                      'transition-colors hover:border-emerald-600',
                      selected && 'ring-2 ring-emerald-500',
                    )}
                  >
                    {/* A real button, so a template can be picked with the
                        keyboard and a screen reader hears whether it is the
                        chosen one. */}
                    <button
                      type="button"
                      onClick={() => onChange(template)}
                      aria-pressed={selected}
                      className="flex h-full w-full cursor-pointer flex-col justify-start rounded-lg p-4 text-left focus:outline-none focus-visible:ring-2 focus-visible:ring-emerald-500"
                      data-testid={`project-create-template-${template.id}`}
                    >
                      <span className="mb-3 flex items-start gap-3">
                        <span className="text-2xl" aria-hidden="true">
                          {template.icon}
                        </span>
                        <span className="flex-1">
                          <span className="mb-1 block font-medium text-zinc-900 dark:text-white">
                            {template.name}
                          </span>
                          <span className="block text-sm text-zinc-600 dark:text-zinc-400">
                            {template.description}
                          </span>
                        </span>
                      </span>
                      {selected && (
                        <span className="block border-t border-zinc-200 pt-2 dark:border-zinc-700">
                          <Badge variant="default" className="text-xs">
                            {t(
                              'projects.creation.wizard.step3.templates.selected',
                            )}
                          </Badge>
                        </span>
                      )}
                    </button>
                  </Card>
                )
              })}
            </div>
          </div>
        </TabsContent>

        <TabsContent value="custom" className="mt-6">
          <div className="space-y-4">
            <div>
              <Label htmlFor="project-create-custom-config">
                {t('projects.creation.wizard.step3.custom.label')}
              </Label>
              <p
                id="project-create-custom-config-description"
                className="mt-1 text-sm text-zinc-600 dark:text-zinc-400"
              >
                {t('projects.creation.wizard.step3.custom.description')}
              </p>
            </div>

            <Textarea
              id="project-create-custom-config"
              aria-describedby="project-create-custom-config-description"
              placeholder={`<View>
  <Text name="text" value="$text"/>
  <Labels name="label" toName="text">
    <Label value="Category1" background="red"/>
    <Label value="Category2" background="blue"/>
  </Labels>
</View>`}
              rows={12}
              className="font-mono text-sm"
              value={labelingConfig?.config || ''}
              onChange={(e) =>
                onChange({
                  id: 'custom',
                  name: t('projects.wizard.customConfigName'),
                  description: t('projects.wizard.customConfigDescription'),
                  icon: '',
                  category: 'Custom',
                  config: e.target.value,
                })
              }
              data-testid="project-create-custom-config-textarea"
            />

            <Alert variant="info">
              <p className="mb-1 text-sm font-medium">
                {t('projects.creation.wizard.step3.custom.helpTitle')}
              </p>
              <p className="text-sm">
                {t('projects.creation.wizard.step3.custom.helpText')}{' '}
                <a
                  href="https://labelstud.io/tags/"
                  target="_blank"
                  rel="noopener noreferrer"
                  className="underline hover:no-underline"
                >
                  {t('projects.wizard.labelStudioDocs')}
                </a>
                .
              </p>
            </Alert>
          </div>
        </TabsContent>
      </Tabs>

      {/* Preview */}
      {labelingConfig && (
        <div>
          <Label as="span">
            {t('projects.creation.wizard.step3.preview.title')}
          </Label>
          <Card className="mt-2">
            <div className="p-4">
              <div className="mb-3 flex items-center gap-3">
                <span className="text-2xl">{labelingConfig.icon}</span>
                <div>
                  <h4 className="font-medium text-zinc-900 dark:text-white">
                    {labelingConfig.name}
                  </h4>
                  <p className="text-sm text-zinc-600 dark:text-zinc-400">
                    {labelingConfig.description}
                  </p>
                </div>
              </div>
              <details className="group">
                <summary className="cursor-pointer text-sm font-medium text-zinc-700 hover:text-emerald-600 dark:text-zinc-300 dark:hover:text-emerald-400">
                  {t('projects.creation.wizard.step3.preview.viewXml')}
                </summary>
                <pre className="mt-2 overflow-x-auto rounded-md bg-zinc-100 p-3 text-xs text-zinc-800 dark:bg-zinc-800 dark:text-zinc-200">
                  {labelingConfig.config}
                </pre>
              </details>
            </div>
          </Card>
        </div>
      )}
    </div>
  )
}
