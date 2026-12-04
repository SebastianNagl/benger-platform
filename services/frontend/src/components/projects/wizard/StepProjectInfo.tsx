'use client'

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
import { Textarea } from '@/components/shared/Textarea'
import { useOptionalAuth } from '@/contexts/AuthContext'
import { useI18n } from '@/contexts/I18nContext'
import {
  organizationsAPI,
  type OrganizationGroup,
} from '@/lib/api/organizations'
import { useSlot } from '@/lib/extensions/slots'
import { canScopeOrgWide, scopeableGroups } from '@/lib/permissions/groupScope'
import { defaultIconForKind } from '@/lib/projectKind'
import { cn } from '@/lib/utils'
import { useEffect, useState } from 'react'
import { PublicContributorConfirmDialog } from '../PublicContributorConfirmDialog'
import { wizardDataJurisdictions } from './jurisdictions'
import { IconPickerModal, ProjectTypeSelector } from './ProjectTypeAndIcon'
import {
  WizardData,
  WizardFeatures,
  WizardPublicRole,
  WizardVisibility,
} from './types'

// Select item for "whole organization" (a null group id).
const ORG_WIDE = '__org__'

interface StepProjectInfoProps {
  data: WizardData
  onChange: (partial: Partial<WizardData>) => void
  errors: Record<string, string>
  /** The organization the wizard preselected (the user's only organization
   * with project-creation rights), so this step can say why the choice is
   * already made. */
  preselectedOrganization?: {
    id: string
    name: string
    display_name?: string
  } | null
}

const FEATURE_CHECKBOXES: {
  key: keyof WizardFeatures
  labelKey: string
  descriptionKey: string
  /** Shown (indented) only while this feature is on. */
  requires?: keyof WizardFeatures
}[] = [
  {
    key: 'dataImport',
    labelKey: 'projects.creation.wizard.features.dataImport',
    descriptionKey: 'projects.creation.wizard.features.dataImportDescription',
  },
  {
    key: 'annotation',
    labelKey: 'projects.creation.wizard.features.annotation',
    descriptionKey: 'projects.creation.wizard.features.annotationDescription',
  },
  // The instructions step is part of annotation and off by default: few
  // projects fill it in. Shown only while annotation is on.
  {
    key: 'annotationInstructions',
    labelKey: 'projects.creation.wizard.features.annotationInstructions',
    descriptionKey:
      'projects.creation.wizard.features.annotationInstructionsDescription',
    requires: 'annotation',
  },
  {
    key: 'llmGeneration',
    labelKey: 'projects.creation.wizard.features.llmGeneration',
    descriptionKey:
      'projects.creation.wizard.features.llmGenerationDescription',
  },
  {
    key: 'evaluation',
    labelKey: 'projects.creation.wizard.features.evaluation',
    descriptionKey: 'projects.creation.wizard.features.evaluationDescription',
  },
]

export function StepProjectInfo({
  data,
  onChange,
  errors,
  preselectedOrganization,
}: StepProjectInfoProps) {
  const { t } = useI18n()
  // Optional: the step also renders without an AuthProvider (tests).
  const auth = useOptionalAuth()
  const isSuperadmin = Boolean(auth?.user?.is_superadmin)
  const jurisdictions = wizardDataJurisdictions(auth?.organizations ?? [], data)
  const [iconPickerOpen, setIconPickerOpen] = useState(false)
  // Choosing the public CONTRIBUTOR role needs an explicit confirmation.
  const [confirmPublicContributor, setConfirmPublicContributor] =
    useState(false)
  const [orgs, setOrgs] = useState<
    Array<{
      id: string
      name: string
      role?: 'ORG_ADMIN' | 'CONTRIBUTOR' | 'ANNOTATOR'
    }>
  >([])
  // Organization groups per org id (undefined = not fetched yet, [] =
  // fetched and empty / fetch failed). Fetched lazily for checked orgs.
  const [groupsByOrg, setGroupsByOrg] = useState<
    Record<string, OrganizationGroup[]>
  >({})
  // Extended-edition feature row rendered below the core feature checkboxes:
  // the experimental KI-Generator, styled like the rows above and toggling
  // `features.synthetic` (which adds the synthetic step to the wizard). Null
  // in the community edition.
  const SyntheticEntry = useSlot('ProjectWizardSyntheticEntry')
  // Extended-edition feature row: the experimental AI-Bewertungsbogen step
  // (per-task rubric generation as a second evaluation method). It gets the
  // wizard state too, so it can step aside where the project type decides
  // the step itself. Null in the community edition.
  const RubricEntry = useSlot('ProjectWizardRubricEntry')

  useEffect(() => {
    let cancelled = false
    if (data.visibility !== 'organization') return
    let p: Promise<unknown>
    try {
      p = Promise.resolve(organizationsAPI.getOrganizations())
    } catch {
      setOrgs([])
      return
    }
    p.then((rows) => {
      if (cancelled) return
      setOrgs(Array.isArray(rows) ? rows : [])
    }).catch(() => {
      if (!cancelled) setOrgs([])
    })
    return () => {
      cancelled = true
    }
  }, [data.visibility])

  // Fetch the group list of every checked org once (mirrors the defensive
  // orgs fetch above: a failing/absent groups endpoint yields no groups).
  useEffect(() => {
    let cancelled = false
    if (data.visibility !== 'organization') return
    const missing = data.organizationIds.filter(
      (orgId) => groupsByOrg[orgId] === undefined,
    )
    if (missing.length === 0) return
    missing.forEach((orgId) => {
      let p: Promise<unknown>
      try {
        p = Promise.resolve(organizationsAPI.getGroups(orgId))
      } catch {
        setGroupsByOrg((prev) => ({ ...prev, [orgId]: [] }))
        return
      }
      p.then((rows) => {
        if (cancelled) return
        setGroupsByOrg((prev) => ({
          ...prev,
          [orgId]: Array.isArray(rows) ? (rows as OrganizationGroup[]) : [],
        }))
      }).catch(() => {
        if (!cancelled) {
          setGroupsByOrg((prev) => ({ ...prev, [orgId]: [] }))
        }
      })
    })
    return () => {
      cancelled = true
    }
  }, [data.visibility, data.organizationIds, groupsByOrg])

  // Default group scope. Where the user may not create org-wide projects
  // (org role Annotator) but may create in groups, pin the first such group:
  // there is no org-wide option for them. Otherwise, when the user belongs
  // to exactly one group they may create in, preselect it; else the org
  // stays org-wide (implicit null). Only fires while the org has no valid
  // choice yet.
  useEffect(() => {
    if (data.visibility !== 'organization') return
    const defaults: Record<string, string | null> = {}
    for (const orgId of data.organizationIds) {
      const groups = groupsByOrg[orgId]
      if (groups === undefined) continue
      const org = orgs.find((o) => o.id === orgId)
      if (!org) continue
      const options = scopeableGroups(groups, org.role, isSuperadmin)
      const current = data.organizationGroupIds[orgId]
      if (!canScopeOrgWide(org.role, isSuperadmin)) {
        if (
          options.length > 0 &&
          !options.some((group) => group.id === current)
        ) {
          defaults[orgId] = options[0].id
        }
        continue
      }
      if (current !== undefined) continue
      const memberGroups = options.filter((group) => group.is_member)
      if (memberGroups.length === 1) {
        defaults[orgId] = memberGroups[0].id
      }
    }
    if (Object.keys(defaults).length > 0) {
      onChange({
        organizationGroupIds: { ...data.organizationGroupIds, ...defaults },
      })
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [
    data.visibility,
    data.organizationIds,
    data.organizationGroupIds,
    groupsByOrg,
    orgs,
    isSuperadmin,
  ])

  const toggleFeature = (key: keyof WizardFeatures) => {
    onChange({
      features: { ...data.features, [key]: !data.features[key] },
    })
  }

  const toggleOrg = (orgId: string) => {
    const next = data.organizationIds.includes(orgId)
      ? data.organizationIds.filter((id) => id !== orgId)
      : [...data.organizationIds, orgId]
    onChange({ organizationIds: next })
  }

  const setOrgGroup = (orgId: string, groupId: string | null) => {
    onChange({
      organizationGroupIds: { ...data.organizationGroupIds, [orgId]: groupId },
    })
  }

  // Groups offered for one org: org admins pick any active group, everyone
  // else the active groups where their group role is Contributor or Admin
  // (independent of the org role).
  const groupOptionsFor = (org: {
    id: string
    role?: 'ORG_ADMIN' | 'CONTRIBUTOR' | 'ANNOTATOR'
  }): OrganizationGroup[] =>
    scopeableGroups(groupsByOrg[org.id] ?? [], org.role, isSuperadmin)

  return (
    <div className="space-y-6">
      <div className="flex items-start justify-between gap-4">
        <div>
          <h2 className="mb-2 text-2xl font-semibold text-zinc-900 dark:text-white">
            {t('projects.creation.wizard.step1.title')}
          </h2>
          <p className="text-zinc-600 dark:text-zinc-400">
            {t('projects.creation.wizard.step1.subtitle')}
          </p>
        </div>
        {/* Project icon: pre-filled with the type default; click to pick. */}
        <div className="flex shrink-0 flex-col items-center gap-1">
          <button
            type="button"
            onClick={() => setIconPickerOpen(true)}
            title={t('projects.creation.wizard.step1.icon.title')}
            data-testid="project-icon-button"
            className="flex h-14 w-14 items-center justify-center rounded-xl border border-zinc-200 text-3xl transition-colors hover:border-emerald-400 hover:bg-emerald-50 focus:outline-none focus-visible:ring-2 focus-visible:ring-emerald-500 dark:border-zinc-700 dark:hover:bg-emerald-900/20"
          >
            {data.icon ||
              defaultIconForKind(
                data.projectKind === 'generic' ? null : data.projectKind,
              )}
          </button>
          <span className="text-[11px] text-zinc-500 dark:text-zinc-400">
            {t('projects.creation.wizard.step1.icon.clickToEdit')}
          </span>
        </div>
        <IconPickerModal
          isOpen={iconPickerOpen}
          onClose={() => setIconPickerOpen(false)}
          icon={data.icon}
          projectKind={data.projectKind}
          onPick={(icon) => onChange({ icon })}
        />
      </div>

      <div className="space-y-4">
        <div>
          <Label htmlFor="title">
            {t('projects.creation.wizard.step1.projectName')}{' '}
            <span className="text-red-600 dark:text-red-400">*</span>
          </Label>
          <Input
            id="title"
            placeholder={t(
              'projects.creation.wizard.step1.projectNamePlaceholder',
            )}
            value={data.title}
            onChange={(e) => onChange({ title: e.target.value })}
            className={cn(errors.title && 'ring-red-500 dark:ring-red-400')}
            data-testid="project-create-name-input"
          />
          {errors.title && (
            <p className="mt-1 text-sm text-red-600 dark:text-red-400">
              {errors.title}
            </p>
          )}
        </div>

        <Collapsible
          title={
            <>
              {t('projects.creation.wizard.step1.description')}{' '}
              <span className="ml-1 font-normal text-zinc-500 dark:text-zinc-400">
                {t('projects.creation.wizard.step1.optional')}
              </span>
            </>
          }
          // A description restored from a draft, also after mount, opens the section.
          defaultOpen={Boolean(data.description.trim())}
          data-testid="project-create-description-section"
        >
          <Label htmlFor="description" className="sr-only">
            {t('projects.creation.wizard.step1.description')}
          </Label>
          <Textarea
            id="description"
            placeholder={t(
              'projects.creation.wizard.step1.descriptionPlaceholder',
            )}
            value={data.description}
            onChange={(e) => onChange({ description: e.target.value })}
            rows={4}
            data-testid="project-create-description-textarea"
          />
        </Collapsible>

        <ProjectTypeSelector
          projectKind={data.projectKind}
          projectTypeId={data.projectTypeId}
          jurisdictions={jurisdictions}
          onChange={onChange}
        />
      </div>

      <hr className="border-zinc-200 dark:border-zinc-700" />

      {/* Feature Checkboxes */}
      <div className="space-y-3">
        <Label as="span" id="wizard-features-title">
          {t('projects.creation.wizard.features.title')}{' '}
          <span className="font-normal text-zinc-500 dark:text-zinc-400">
            ({t('projects.creation.wizard.features.editLater')})
          </span>
        </Label>

        <div
          className="space-y-4"
          role="group"
          aria-labelledby="wizard-features-title"
        >
          {FEATURE_CHECKBOXES.map(
            ({ key, labelKey, descriptionKey, requires }) =>
              requires && !data.features[requires] ? null : (
                <div
                  key={key}
                  className={cn(
                    'flex items-center justify-between',
                    requires &&
                      'ml-4 border-l-2 border-zinc-200 pl-4 dark:border-zinc-700',
                  )}
                  data-testid={`wizard-feature-${key}`}
                >
                  <div>
                    <Label htmlFor={`wizard-feature-${key}-toggle`}>
                      {t(labelKey)}
                    </Label>
                    <p
                      id={`wizard-feature-${key}-description`}
                      className="text-sm text-zinc-500 dark:text-zinc-400"
                    >
                      {t(descriptionKey)}
                    </p>
                  </div>
                  <input
                    id={`wizard-feature-${key}-toggle`}
                    aria-describedby={`wizard-feature-${key}-description`}
                    type="checkbox"
                    checked={data.features[key]}
                    onChange={() => toggleFeature(key)}
                    className="h-4 w-4 rounded border-zinc-300 accent-emerald-600 focus:ring-emerald-500 dark:border-zinc-600 dark:accent-emerald-500"
                    data-testid={`wizard-feature-${key}-toggle`}
                  />
                </div>
              ),
          )}

          {SyntheticEntry && (
            <SyntheticEntry
              checked={data.features.synthetic}
              onToggle={() => toggleFeature('synthetic')}
            />
          )}

          {RubricEntry && (
            <RubricEntry
              checked={data.features.rubric}
              onToggle={() => toggleFeature('rubric')}
              data={data}
            />
          )}
        </div>
      </div>

      <hr className="border-zinc-200 dark:border-zinc-700" />

      {/* Visibility */}
      <div className="space-y-3">
        <Label as="span" id="wizard-visibility-title">
          {t('projects.creation.wizard.step1.visibilityLabel')}
        </Label>
        <p
          id="wizard-visibility-description"
          className="text-sm text-zinc-500 dark:text-zinc-400"
        >
          {t('projects.creation.wizard.step1.visibilityDescription')}
        </p>
        <div
          className="space-y-2"
          role="radiogroup"
          aria-labelledby="wizard-visibility-title"
          aria-describedby="wizard-visibility-description"
        >
          {(
            [
              {
                value: 'private',
                labelKey: 'projects.creation.wizard.step1.visibility.private',
                descKey:
                  'projects.creation.wizard.step1.visibility.privateDescription',
              },
              {
                value: 'organization',
                labelKey:
                  'projects.creation.wizard.step1.visibility.organization',
                descKey:
                  'projects.creation.wizard.step1.visibility.organizationDescription',
              },
              {
                value: 'public',
                labelKey: 'projects.creation.wizard.step1.visibility.public',
                descKey:
                  'projects.creation.wizard.step1.visibility.publicDescription',
              },
            ] as Array<{
              value: WizardVisibility
              labelKey: string
              descKey: string
            }>
          ).map(({ value, labelKey, descKey }) => (
            <label
              key={value}
              className="flex cursor-pointer items-center justify-between"
              data-testid={`wizard-visibility-${value}-option`}
            >
              {/* The whole row selects; the radio is named by the title
                  and described by the hint. */}
              <div>
                <Label as="span" id={`wizard-visibility-${value}-label`}>
                  {t(labelKey)}
                </Label>
                <p
                  id={`wizard-visibility-${value}-description`}
                  className="text-sm text-zinc-500 dark:text-zinc-400"
                >
                  {t(descKey)}
                </p>
              </div>
              <input
                type="radio"
                id={`wizard-visibility-${value}-radio`}
                aria-labelledby={`wizard-visibility-${value}-label`}
                aria-describedby={`wizard-visibility-${value}-description`}
                name="wizard-visibility"
                checked={data.visibility === value}
                onChange={() => onChange({ visibility: value })}
                className="h-4 w-4 border-zinc-300 accent-emerald-600 focus:ring-emerald-500 dark:border-zinc-600 dark:accent-emerald-500"
                data-testid={`wizard-visibility-${value}-radio`}
              />
            </label>
          ))}
        </div>

        {data.visibility === 'organization' && (
          <div
            className="ml-6 space-y-2"
            data-testid="wizard-organization-section"
          >
            <Label as="span" id="wizard-organizations-title">
              {t('projects.creation.wizard.step1.assignedOrganizations')}
              <span className="ml-2 text-sm text-red-600 dark:text-red-400">
                *
              </span>
            </Label>
            <p
              id="wizard-organizations-help"
              className="text-sm text-zinc-500 dark:text-zinc-400"
            >
              {t('projects.creation.wizard.step1.assignedOrganizationsHelp')}
            </p>
            {preselectedOrganization &&
              data.organizationIds.includes(preselectedOrganization.id) && (
                <p
                  className="text-sm text-zinc-500 dark:text-zinc-400"
                  data-testid="wizard-org-preselected-hint"
                >
                  {t('projects.creation.wizard.step1.orgPreselectedHint', {
                    name:
                      preselectedOrganization.display_name ||
                      preselectedOrganization.name,
                  })}
                </p>
              )}
            {orgs.length === 0 ? (
              <p className="text-sm text-zinc-500 dark:text-zinc-400">
                {t('projects.creation.wizard.step1.noOrganizationsAvailable')}
              </p>
            ) : (
              <div
                className="space-y-2"
                role="group"
                aria-labelledby="wizard-organizations-title"
                aria-describedby="wizard-organizations-help"
                data-testid="wizard-organization-list"
              >
                {orgs.map((org) => {
                  const isChecked = data.organizationIds.includes(org.id)
                  const groupOptions = isChecked ? groupOptionsFor(org) : []
                  // The org-wide option needs org role Contributor or Admin.
                  const orgWideAllowed = canScopeOrgWide(org.role, isSuperadmin)
                  const noCreateRights =
                    isChecked &&
                    !orgWideAllowed &&
                    groupsByOrg[org.id] !== undefined &&
                    groupOptions.length === 0
                  return (
                    <div key={org.id}>
                      <label
                        className="flex cursor-pointer items-center space-x-3 rounded-lg border border-zinc-200 p-3 transition-colors hover:bg-zinc-50 dark:border-zinc-700 dark:hover:bg-zinc-800/50"
                        data-testid={`wizard-organization-${org.id}-option`}
                      >
                        <input
                          type="checkbox"
                          id={`wizard-organization-${org.id}-checkbox`}
                          checked={isChecked}
                          onChange={() => toggleOrg(org.id)}
                          className="h-4 w-4 rounded border-zinc-300 accent-emerald-600 focus:ring-emerald-500 dark:border-zinc-600 dark:accent-emerald-500"
                          data-testid={`wizard-organization-${org.id}-checkbox`}
                        />
                        <span className="text-sm font-medium text-zinc-900 dark:text-white">
                          {org.name}
                        </span>
                      </label>
                      {isChecked && groupOptions.length > 0 && (
                        <div
                          className="mt-2 ml-7"
                          data-testid={`wizard-organization-group-section-${org.id}`}
                        >
                          <label
                            htmlFor={`wizard-organization-group-${org.id}`}
                            className="block text-xs font-medium text-zinc-600 dark:text-zinc-400"
                          >
                            {t(
                              'projects.creation.wizard.step1.groupScopeLabel',
                            )}
                          </label>
                          <Select
                            searchable
                            value={
                              data.organizationGroupIds[org.id] ||
                              (orgWideAllowed ? ORG_WIDE : '')
                            }
                            onValueChange={(v) =>
                              setOrgGroup(org.id, v === ORG_WIDE ? null : v)
                            }
                          >
                            <SelectTrigger
                              id={`wizard-organization-group-${org.id}`}
                              data-testid={`wizard-organization-group-select-${org.id}`}
                              className="mt-1"
                            >
                              <SelectValue />
                            </SelectTrigger>
                            <SelectContent>
                              {orgWideAllowed && (
                                <SelectItem pinned value={ORG_WIDE}>
                                  {t(
                                    'projects.creation.wizard.step1.groupScopeOrgWide',
                                  )}
                                </SelectItem>
                              )}
                              {groupOptions.map((group) => (
                                <SelectItem key={group.id} value={group.id}>
                                  {group.name}
                                </SelectItem>
                              ))}
                            </SelectContent>
                          </Select>
                          <p className="mt-1 text-xs text-zinc-500 dark:text-zinc-400">
                            {t('projects.creation.wizard.step1.groupScopeHelp')}
                          </p>
                        </div>
                      )}
                      {noCreateRights && (
                        <p
                          className="mt-2 ml-7 text-xs text-amber-700 dark:text-amber-400"
                          data-testid={`wizard-organization-no-rights-${org.id}`}
                        >
                          {t(
                            'projects.creation.wizard.step1.groupScopeNoRights',
                          )}
                        </p>
                      )}
                    </div>
                  )
                })}
              </div>
            )}
            {errors.organizationIds && (
              <p className="text-sm text-red-600 dark:text-red-400">
                {errors.organizationIds}
              </p>
            )}
          </div>
        )}

        {data.visibility === 'public' && (
          <div
            className="ml-6 space-y-2"
            data-testid="wizard-public-role-section"
          >
            <Label as="span" id="wizard-public-role-title">
              {t('projects.creation.wizard.step1.publicRoleLabel')}
            </Label>
            <p
              id="wizard-public-role-description"
              className="text-sm text-zinc-500 dark:text-zinc-400"
            >
              {t('projects.creation.wizard.step1.publicRoleDescription')}
            </p>
            <div
              className="space-y-2"
              role="radiogroup"
              aria-labelledby="wizard-public-role-title"
              aria-describedby="wizard-public-role-description"
            >
              {(['ANNOTATOR', 'CONTRIBUTOR'] as WizardPublicRole[]).map(
                (role) => (
                  <label
                    key={role}
                    className="flex cursor-pointer items-center justify-between"
                    data-testid={`wizard-public-role-${role.toLowerCase()}-option`}
                  >
                    <div>
                      <Label
                        as="span"
                        id={`wizard-public-role-${role.toLowerCase()}-label`}
                      >
                        {t(
                          `projects.creation.wizard.step1.publicRole.${role.toLowerCase()}`,
                        )}
                      </Label>
                      <p
                        id={`wizard-public-role-${role.toLowerCase()}-description`}
                        className="text-sm text-zinc-500 dark:text-zinc-400"
                      >
                        {t(
                          `projects.creation.wizard.step1.publicRole.${role.toLowerCase()}Description`,
                        )}
                      </p>
                    </div>
                    <input
                      type="radio"
                      id={`wizard-public-role-${role.toLowerCase()}-radio`}
                      aria-labelledby={`wizard-public-role-${role.toLowerCase()}-label`}
                      aria-describedby={`wizard-public-role-${role.toLowerCase()}-description`}
                      name="wizard-public-role"
                      checked={data.publicRole === role}
                      onChange={() =>
                        role === 'CONTRIBUTOR'
                          ? setConfirmPublicContributor(true)
                          : onChange({ publicRole: role })
                      }
                      className="h-4 w-4 border-zinc-300 accent-emerald-600 focus:ring-emerald-500 dark:border-zinc-600 dark:accent-emerald-500"
                      data-testid={`wizard-public-role-${role.toLowerCase()}-radio`}
                    />
                  </label>
                ),
              )}
            </div>
            <PublicContributorConfirmDialog
              isOpen={confirmPublicContributor}
              onClose={() => setConfirmPublicContributor(false)}
              onConfirm={() => onChange({ publicRole: 'CONTRIBUTOR' })}
            />
          </div>
        )}
      </div>
    </div>
  )
}
