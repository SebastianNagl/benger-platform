'use client'

import { AccessWindowFields } from '@/components/projects/AccessWindowFields'
import {
  GradingReleaseModeChoice,
  useHumanGradeReleaseAvailable,
} from '@/components/projects/GradingReleaseModeChoice'
import { Alert } from '@/components/shared/Alert'
import { Collapsible } from '@/components/shared/Collapsible'
import { Input } from '@/components/shared/Input'
import { Label } from '@/components/shared/Label'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/shared/Select'
import { useI18n } from '@/contexts/I18nContext'
import type { EvaluationConfig } from '@/lib/api/evaluation-types'
import { projectLimitSeconds } from '@/utils/taskSchedule'
import { ProjectSettings } from './types'
import { WizardToggleRow } from './WizardToggleRow'

interface StepSettingsProps {
  settings: ProjectSettings
  onSettingsChange: (settings: ProjectSettings) => void
  /** The evaluation methods the wizard saves with the project. */
  evaluationConfigs?: readonly EvaluationConfig[]
}

export function StepSettings({
  settings,
  onSettingsChange,
  evaluationConfigs,
}: StepSettingsProps) {
  const { t } = useI18n()
  const showHumanRelease = useHumanGradeReleaseAvailable(evaluationConfigs)

  const update = (partial: Partial<ProjectSettings>) => {
    onSettingsChange({ ...settings, ...partial })
  }

  return (
    <div className="space-y-6">
      <div>
        <h2 className="mb-2 text-2xl font-semibold text-zinc-900 dark:text-white">
          {t('projects.creation.wizard.stepSettings.title')}
        </h2>
        <p className="text-zinc-600 dark:text-zinc-400">
          {t('projects.creation.wizard.stepSettings.subtitle')}
        </p>
      </div>

      <div className="space-y-4">
        {/* Assignment mode and annotation counts, collapsed: most projects
            keep the defaults. The header shows the current mode. */}
        <Collapsible
          title={t('projects.creation.wizard.stepSettings.assignmentMode')}
          badge={t(
            `projects.creation.wizard.stepSettings.modes.${settings.assignment_mode}`,
          )}
          data-testid="wizard-setting-assignment-section"
        >
          <div className="space-y-4">
            <div>
              <p className="mb-1 text-xs text-zinc-500 dark:text-zinc-400">
                {t('projects.creation.wizard.stepSettings.assignmentModeHint')}
              </p>
              <Select
                value={settings.assignment_mode}
                onValueChange={(value) =>
                  update({
                    assignment_mode: value as 'open' | 'manual' | 'auto',
                  })
                }
              >
                <SelectTrigger
                  data-testid="wizard-setting-mode"
                  aria-label={t(
                    'projects.creation.wizard.stepSettings.assignmentMode',
                  )}
                >
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="open">
                    {t('projects.creation.wizard.stepSettings.modes.open')}
                  </SelectItem>
                  <SelectItem value="manual">
                    {t('projects.creation.wizard.stepSettings.modes.manual')}
                  </SelectItem>
                  <SelectItem value="auto">
                    {t('projects.creation.wizard.stepSettings.modes.auto')}
                  </SelectItem>
                </SelectContent>
              </Select>
            </div>

            {/* Max / Min Annotations */}
            <div className="grid grid-cols-2 gap-4">
              <div>
                <Label htmlFor="wizard-setting-max-annotations">
                  {t('projects.creation.wizard.stepSettings.maxAnnotations')}
                </Label>
                <Select
                  value={settings.maximum_annotations.toString()}
                  onValueChange={(value) =>
                    update({ maximum_annotations: parseInt(value) })
                  }
                  displayValue={
                    settings.maximum_annotations === 0
                      ? t('projects.creation.wizard.stepSettings.unlimited')
                      : undefined
                  }
                >
                  <SelectTrigger
                    id="wizard-setting-max-annotations"
                    data-testid="wizard-setting-max-annotations"
                  >
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value="0">
                      {t('projects.creation.wizard.stepSettings.unlimited')}
                    </SelectItem>
                    <SelectItem value="1">1</SelectItem>
                    <SelectItem value="2">2</SelectItem>
                    <SelectItem value="3">3</SelectItem>
                    <SelectItem value="5">5</SelectItem>
                    <SelectItem value="10">10</SelectItem>
                  </SelectContent>
                </Select>
              </div>

              <div>
                <Label htmlFor="wizard-setting-min-annotations">
                  {t('projects.creation.wizard.stepSettings.minAnnotations')}
                </Label>
                <Select
                  value={settings.min_annotations_per_task.toString()}
                  onValueChange={(value) =>
                    update({
                      min_annotations_per_task: parseInt(value),
                    })
                  }
                >
                  <SelectTrigger
                    id="wizard-setting-min-annotations"
                    data-testid="wizard-setting-min-annotations"
                  >
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value="1">1</SelectItem>
                    <SelectItem value="2">2</SelectItem>
                    <SelectItem value="3">3</SelectItem>
                    <SelectItem value="4">4</SelectItem>
                    <SelectItem value="5">5</SelectItem>
                  </SelectContent>
                </Select>
              </div>
            </div>
          </div>
        </Collapsible>

        {/* Toggle settings */}
        <div className="space-y-4">
          <WizardToggleRow
            label={t('projects.creation.wizard.stepSettings.requireConfirm')}
            hint={t('projects.creation.wizard.stepSettings.requireConfirmHint')}
            checked={settings.require_confirm_before_submit}
            onChange={(checked) =>
              update({ require_confirm_before_submit: checked })
            }
            data-testid="wizard-setting-require-confirm"
          />

          <WizardToggleRow
            label={t('projects.creation.wizard.stepSettings.revealSolution')}
            hint={t('projects.creation.wizard.stepSettings.revealSolutionHint')}
            checked={settings.annotator_full_visibility_after_submit}
            onChange={(checked) =>
              update({
                annotator_full_visibility_after_submit: checked,
              })
            }
            data-testid="wizard-setting-reveal-solution"
          />

          <WizardToggleRow
            label={t('projects.creation.wizard.stepSettings.revealStepDetail')}
            hint={t(
              'projects.creation.wizard.stepSettings.revealStepDetailHint',
            )}
            checked={settings.annotator_step_detail_after_submit ?? true}
            onChange={(checked) =>
              update({
                annotator_step_detail_after_submit: checked,
              })
            }
            data-testid="wizard-setting-reveal-step-detail"
          />

          <WizardToggleRow
            label={t('projects.creation.wizard.stepSettings.randomizeOrder')}
            hint={t('projects.creation.wizard.stepSettings.randomizeOrderHint')}
            checked={settings.randomize_task_order}
            onChange={(checked) => update({ randomize_task_order: checked })}
            data-testid="wizard-setting-randomize"
          />
        </div>

        {/* Timer settings */}
        <div className="space-y-3 border-t border-zinc-200 pt-4 dark:border-zinc-700">
          <WizardToggleRow
            label={t('projects.creation.wizard.stepSettings.timeLimit')}
            hint={t('projects.creation.wizard.stepSettings.timeLimitHint')}
            checked={settings.annotation_time_limit_enabled}
            onChange={(checked) =>
              update({
                annotation_time_limit_enabled: checked,
                annotation_time_limit_seconds: checked ? 1800 : null,
                strict_timer_enabled: false,
              })
            }
          />

          {settings.annotation_time_limit_enabled && (
            <>
              <div className="ml-4 flex items-center gap-2">
                <Input
                  id="wizard-setting-time-limit-minutes"
                  type="number"
                  min={1}
                  max={360}
                  value={
                    settings.annotation_time_limit_seconds
                      ? Math.round(settings.annotation_time_limit_seconds / 60)
                      : 30
                  }
                  onChange={(e) =>
                    update({
                      annotation_time_limit_seconds:
                        (parseInt(e.target.value) || 30) * 60,
                    })
                  }
                  className="w-20 text-sm"
                  aria-label={`${t('projects.creation.wizard.stepSettings.timeLimit')} (${t('projects.creation.wizard.stepSettings.minutes')})`}
                />
                <span className="text-sm text-zinc-500">
                  {t('projects.creation.wizard.stepSettings.minutes')}
                </span>
              </div>

              <WizardToggleRow
                className="ml-4"
                label={t('projects.creation.wizard.stepSettings.strictTimer')}
                hint={t(
                  'projects.creation.wizard.stepSettings.strictTimerHint',
                )}
                checked={settings.strict_timer_enabled}
                onChange={(checked) =>
                  update({ strict_timer_enabled: checked })
                }
              />
            </>
          )}
        </div>

        {/* Release of automatic gradings and of the Korrektur grades */}
        <div className="border-t border-zinc-200 pt-4 dark:border-zinc-700">
          <Label as="span">{t('project.settings.groups.release')}</Label>
          <div className="space-y-4">
            <div data-testid="wizard-release-automatic">
              <Label as="span">{t('project.gradingRelease.title')}</Label>
              <p className="mb-2 text-sm text-zinc-500 dark:text-zinc-400">
                {t('project.gradingRelease.description')}
              </p>
              <GradingReleaseModeChoice
                t={t}
                value={settings.grading_release_mode ?? 'immediate'}
                onChange={(grading_release_mode) =>
                  update({
                    grading_release_mode,
                    grading_release_mode_chosen: true,
                  })
                }
              />
            </div>
            {showHumanRelease ? (
              <div data-testid="wizard-release-human">
                <Label as="span">{t('project.humanGradeRelease.title')}</Label>
                <p className="mb-2 text-sm text-zinc-500 dark:text-zinc-400">
                  {t('project.humanGradeRelease.description')}
                </p>
                <GradingReleaseModeChoice
                  t={t}
                  kind="human"
                  value={settings.human_grade_release_mode ?? 'immediate'}
                  onChange={(human_grade_release_mode) =>
                    update({ human_grade_release_mode })
                  }
                />
              </div>
            ) : null}
          </div>
        </div>

        {/* Timed access window (annotate / generate / evaluate) */}
        <div className="border-t border-zinc-200 pt-4 dark:border-zinc-700">
          <AccessWindowFields
            value={{
              window_start_at: settings.window_start_at,
              window_end_at: settings.window_end_at,
            }}
            onChange={update}
            timeLimitSeconds={projectLimitSeconds(settings)}
            strictTimer={!!settings.strict_timer_enabled}
          />
        </div>

        <Alert variant="info">
          <p className="text-sm">
            {t('projects.creation.wizard.stepSettings.advancedNote')}
          </p>
        </Alert>
      </div>
    </div>
  )
}
