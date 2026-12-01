'use client'

/**
 * The real-name switches of an organization and of its groups.
 *
 * Both are off by default. With the organization's switch on, its admins
 * see the real names of its members wherever the app would show a
 * pseudonym; with a group's switch on, the group's admins see the real
 * names of the group's members in the group's projects. Everyone else
 * keeps seeing pseudonyms. The server decides who sees what
 * (`shared/real_name_access.py`); these components only set the switch,
 * show who changed it, and mark names shown because of it.
 */

import { useEffect, useState } from 'react'

import { useToast } from '@/components/shared/Toast'
import { ToggleSwitch } from '@/components/shared/ToggleSwitch'
import { useI18n } from '@/contexts/I18nContext'
import {
  organizationsAPI,
  type OrganizationSettingEvent,
} from '@/lib/api/organizations'
import { intlTag } from '@/lib/i18n/locales'

const KEY = 'admin.organizations.realNames'

/** Small "real name" tag next to a name shown only because of a switch. */
export function RealNameMarker({
  shown,
  'data-testid': testId,
}: {
  shown?: boolean
  'data-testid'?: string
}) {
  const { t } = useI18n()
  if (!shown) return null
  return (
    <span
      data-testid={testId ?? 'real-name-marker'}
      title={t(`${KEY}.markerTitle`)}
      className="ml-2 inline-flex items-center rounded-full bg-amber-100 px-2 py-0.5 text-xs font-medium text-amber-800 dark:bg-amber-900/40 dark:text-amber-200"
    >
      {t(`${KEY}.marker`)}
    </span>
  )
}

/** The switch with its explanation; saves on change. */
function RealNamesSwitch({
  enabled,
  help,
  testId,
  onChange,
}: {
  enabled: boolean
  help: string
  testId: string
  onChange: (next: boolean) => Promise<void>
}) {
  const { t } = useI18n()
  const { addToast } = useToast()
  const [saving, setSaving] = useState(false)

  const change = async (next: boolean) => {
    setSaving(true)
    try {
      await onChange(next)
      addToast(t(next ? `${KEY}.savedOn` : `${KEY}.savedOff`), 'success')
    } catch (error) {
      console.error('Failed to change the real-name switch:', error)
      addToast(t(`${KEY}.failed`), 'error')
    } finally {
      setSaving(false)
    }
  }

  return (
    <div className="space-y-2" data-testid={testId}>
      <ToggleSwitch
        enabled={enabled}
        onChange={(next) => void change(next)}
        disabled={saving}
        label={t(`${KEY}.label`)}
      />
      <p className="text-sm text-zinc-500 dark:text-zinc-400">{help}</p>
    </div>
  )
}

function EventLine({ event }: { event: OrganizationSettingEvent }) {
  const { t, locale } = useI18n()
  const actor = event.actor_name || t(`${KEY}.unknownActor`)
  // A deleted group keeps its name snapshot (group_id is then null).
  const scope =
    event.group_id || event.group_name
      ? t(`${KEY}.scopeGroup`, { group: event.group_name || '' })
      : t(`${KEY}.scopeOrganization`)
  const when = new Date(event.created_at).toLocaleString(intlTag(locale))
  return (
    <li className="text-sm text-zinc-600 dark:text-zinc-300">
      <span className="text-zinc-500 dark:text-zinc-400">{when}</span>
      {' · '}
      {t(event.new_value === true ? `${KEY}.eventOn` : `${KEY}.eventOff`, {
        actor,
        scope,
      })}
    </li>
  )
}

/**
 * The organization's switch (org admins and superadmins) and the history
 * of every real-name switch of the organization and its groups.
 */
export function OrgRealNamesSetting({
  organizationId,
}: {
  organizationId: string
}) {
  const { t } = useI18n()
  const [enabled, setEnabled] = useState<boolean | null>(null)
  const [events, setEvents] = useState<OrganizationSettingEvent[]>([])
  const [showHistory, setShowHistory] = useState(false)

  useEffect(() => {
    let cancelled = false
    // Inside .then, so any failure (also a synchronous one) lands in .catch.
    Promise.resolve()
      .then(() =>
        Promise.all([
          organizationsAPI.getOrganization(organizationId),
          organizationsAPI.getOrganizationSettingEvents(organizationId),
        ]),
      )
      .then(([organization, history]) => {
        if (cancelled) return
        setEnabled(Boolean(organization.admins_see_real_names))
        setEvents(history)
      })
      .catch((error) => {
        console.error('Failed to load the real-name switch:', error)
        if (!cancelled) setEnabled(null)
      })
    return () => {
      cancelled = true
    }
  }, [organizationId])

  if (enabled === null) return null

  return (
    <div className="space-y-3 p-4" data-testid="org-real-names">
      <RealNamesSwitch
        enabled={enabled}
        help={t(`${KEY}.orgHelp`)}
        testId="org-real-names-switch"
        onChange={async (next) => {
          await organizationsAPI.updateOrganizationRealNames(
            organizationId,
            next,
          )
          setEnabled(next)
          setEvents(
            await organizationsAPI.getOrganizationSettingEvents(organizationId),
          )
        }}
      />
      <div>
        <button
          type="button"
          onClick={() => setShowHistory((v) => !v)}
          className="text-sm font-medium text-emerald-700 hover:text-emerald-600 dark:text-emerald-400"
          data-testid="org-real-names-history-toggle"
          aria-expanded={showHistory}
        >
          {t(showHistory ? `${KEY}.hideHistory` : `${KEY}.showHistory`)}
        </button>
        {showHistory &&
          (events.length === 0 ? (
            <p className="mt-2 text-sm text-zinc-500 dark:text-zinc-400">
              {t(`${KEY}.noHistory`)}
            </p>
          ) : (
            <ul className="mt-2 space-y-1" data-testid="org-real-names-history">
              {events.map((event) => (
                <EventLine key={event.id} event={event} />
              ))}
            </ul>
          ))}
      </div>
    </div>
  )
}

/** A group's switch (its admins, the org's admins and superadmins). */
export function GroupRealNamesSetting({
  organizationId,
  groupId,
  enabled,
  onSaved,
}: {
  organizationId: string
  groupId: string
  enabled: boolean
  onSaved: (enabled: boolean) => void
}) {
  const { t } = useI18n()
  return (
    <RealNamesSwitch
      enabled={enabled}
      help={t(`${KEY}.groupHelp`)}
      testId="group-real-names-switch"
      onChange={async (next) => {
        await organizationsAPI.updateGroupRealNames(
          organizationId,
          groupId,
          next,
        )
        onSaved(next)
      }}
    />
  )
}
