'use client'

/**
 * Invite links (and their QR codes) into an organization or one of its
 * groups: create one with the role it grants, an expiry date and an
 * optional cap on uses and an optional short name (`/join/<alias>`, easy to
 * type from a flyer), then copy it, show or download its QR code, see how
 * often it was used, change its short name, and revoke it.
 *
 * The API decides who may do what (org admins for the organization, a
 * group's admins for their group, never a role above the creator's); this
 * component only offers what fits the place it is shown in.
 */

import { Badge } from '@/components/shared/Badge'
import { Button } from '@/components/shared/Button'
import { Checkbox } from '@/components/shared/Checkbox'
import { Collapsible } from '@/components/shared/Collapsible'
import { Input } from '@/components/shared/Input'
import { ItemGroup } from '@/components/shared/ItemGroup'
import { Label } from '@/components/shared/Label'
import { QrCode } from '@/components/shared/QrCode'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/shared/Select'
import { useI18n } from '@/contexts/I18nContext'
import { useRefreshOnActivity } from '@/hooks/useRefreshOnActivity'
import {
  INVITE_LINK_ALIAS_MAX_LENGTH,
  inviteLinkAliasRefusal,
  inviteLinksAPI,
  inviteLinkUrl,
  isWellFormedInviteLinkAlias,
  type InviteLink,
} from '@/lib/api/inviteLinks'
import type { OrganizationRole } from '@/lib/api/types'
import { intlTag } from '@/lib/i18n/locales'
import {
  ClipboardDocumentIcon,
  LinkIcon,
  QrCodeIcon,
} from '@heroicons/react/24/outline'
import { useCallback, useEffect, useId, useState } from 'react'

const ROLES: OrganizationRole[] = ['ANNOTATOR', 'CONTRIBUTOR', 'ORG_ADMIN']
const ROLE_LABEL_KEYS: Record<OrganizationRole, string> = {
  ANNOTATOR: 'admin.organizations.roleAnnotator',
  CONTRIBUTOR: 'admin.organizations.roleContributor',
  ORG_ADMIN: 'admin.organizations.roleAdmin',
}
const DEFAULT_VALIDITY_DAYS = 14
// The API's shortest validity of an expiry date (services/link_expiry.py):
// the earliest date to choose is tomorrow.
const MIN_VALIDITY_DAYS = 1
// The API's cap (invite_link_service.MAX_USES_LIMIT).
const MAX_USES_LIMIT = 100_000
// A join through a link notifies the organization's admins: the use counts
// below are refreshed when that notification arrives.
const JOIN_NOTIFICATION_TYPES = ['organization_invitation_accepted']

const ALIAS_ERROR_KEYS = {
  invalid: 'inviteLinks.errors.aliasInvalid',
  reserved: 'inviteLinks.errors.aliasReserved',
  taken: 'inviteLinks.errors.aliasTaken',
  ended: 'inviteLinks.errors.aliasEnded',
} as const

/** The address to hand out: the short name's when the link has one. */
function shareUrl(link: InviteLink): string | null {
  if (link.alias) return inviteLinkUrl(link.alias)
  return link.token ? inviteLinkUrl(link.token) : null
}

function isoDate(date: Date): string {
  const y = date.getFullYear()
  const m = String(date.getMonth() + 1).padStart(2, '0')
  const d = String(date.getDate()).padStart(2, '0')
  return `${y}-${m}-${d}`
}

function daysFromToday(days: number): string {
  const date = new Date()
  date.setDate(date.getDate() + days)
  return isoDate(date)
}

/** The end of the chosen day in the viewer's time zone, as ISO. */
function endOfDayIso(day: string): string {
  const [y, m, d] = day.split('-').map(Number)
  return new Date(y, m - 1, d, 23, 59, 59).toISOString()
}

interface InviteLinksProps {
  organizationId: string
  /** Links into this group (the group's members view). */
  groupId?: string | null
  /** Name used for the QR download file, e.g. the org or group name. */
  targetName: string
  'data-testid'?: string
}

export function InviteLinks({
  organizationId,
  groupId = null,
  targetName,
  'data-testid': testId = 'invite-links',
}: InviteLinksProps) {
  const { t, locale } = useI18n()
  const formId = useId()
  const [links, setLinks] = useState<InviteLink[]>([])
  const [loading, setLoading] = useState(true)
  // A translation key, so the loader below does not depend on `t`.
  const [message, setMessage] = useState<{
    type: 'success' | 'error'
    key: string
    vars?: Record<string, string | number>
  } | null>(null)

  const [label, setLabel] = useState('')
  const [role, setRole] = useState<OrganizationRole>('ANNOTATOR')
  const [expiresOn, setExpiresOn] = useState(
    daysFromToday(DEFAULT_VALIDITY_DAYS),
  )
  // On: the link has no expiry date (valid until revoked or used up).
  const [noExpiry, setNoExpiry] = useState(false)
  const [maxUses, setMaxUses] = useState('')
  const [alias, setAlias] = useState('')
  const [creating, setCreating] = useState(false)

  // The link whose short name is being edited, and the draft.
  const [aliasEditing, setAliasEditing] = useState<string | null>(null)
  const [aliasDraft, setAliasDraft] = useState('')
  const [aliasSaving, setAliasSaving] = useState(false)

  const [qrOpen, setQrOpen] = useState<string | null>(null)
  const [copied, setCopied] = useState<string | null>(null)
  const [confirmRevoke, setConfirmRevoke] = useState<string | null>(null)
  const [revoking, setRevoking] = useState<string | null>(null)

  const roleLabel = (r: OrganizationRole) => t(ROLE_LABEL_KEYS[r])
  const formatDate = (iso: string) =>
    new Date(iso).toLocaleDateString(intlTag(locale), {
      year: 'numeric',
      month: 'long',
      day: 'numeric',
    })

  // `silent`: a background refresh keeps the shown list (no loading text,
  // no error over a list that is still there).
  const load = useCallback(
    async (silent = false) => {
      if (!silent) setLoading(true)
      try {
        setLinks(await inviteLinksAPI.list(organizationId, groupId))
      } catch {
        if (silent) return
        setLinks([])
        setMessage({ type: 'error', key: 'inviteLinks.errors.loadFailed' })
      } finally {
        if (!silent) setLoading(false)
      }
    },
    [organizationId, groupId],
  )

  useEffect(() => {
    void load()
  }, [load])

  // Use counts change while the page stays open (people join through the
  // link): refresh on returning to the tab and after a join notification.
  const refreshSilently = useCallback(() => void load(true), [load])
  useRefreshOnActivity(refreshSilently, {
    notificationTypes: JOIN_NOTIFICATION_TYPES,
  })

  const handleCreate = async (e: React.FormEvent) => {
    e.preventDefault()
    setMessage(null)
    const uses = maxUses.trim() ? parseInt(maxUses, 10) : null
    if (
      uses !== null &&
      (!Number.isFinite(uses) || uses < 1 || uses > MAX_USES_LIMIT)
    ) {
      setMessage({
        type: 'error',
        key: 'inviteLinks.errors.maxUses',
        vars: { max: MAX_USES_LIMIT.toLocaleString(intlTag(locale)) },
      })
      return
    }
    if (
      !noExpiry &&
      (!expiresOn || expiresOn < daysFromToday(MIN_VALIDITY_DAYS))
    ) {
      setMessage({ type: 'error', key: 'inviteLinks.errors.expiry' })
      return
    }
    const newAlias = alias.trim()
    if (newAlias && !isWellFormedInviteLinkAlias(newAlias)) {
      setMessage({ type: 'error', key: ALIAS_ERROR_KEYS.invalid })
      return
    }
    setCreating(true)
    try {
      const created = await inviteLinksAPI.create({
        organization_id: organizationId,
        ...(groupId
          ? { group_id: groupId, group_role: role, role: 'ANNOTATOR' }
          : { role }),
        expires_at: noExpiry ? null : endOfDayIso(expiresOn),
        max_uses: uses,
        label: label.trim() || null,
        alias: newAlias || null,
      })
      setLinks((prev) => [created, ...prev])
      setQrOpen(created.id)
      setLabel('')
      setMaxUses('')
      setAlias('')
      setMessage({ type: 'success', key: 'inviteLinks.created' })
    } catch (error: any) {
      const code = error?.response?.data?.detail?.code
      const refusal = inviteLinkAliasRefusal(error)
      setMessage(
        code === 'expiry_too_soon' || code === 'expiry_in_past'
          ? { type: 'error', key: 'inviteLinks.errors.expiry' }
          : refusal
            ? { type: 'error', key: ALIAS_ERROR_KEYS[refusal] }
            : { type: 'error', key: 'inviteLinks.errors.createFailed' },
      )
    } finally {
      setCreating(false)
    }
  }

  const handleCopy = async (link: InviteLink) => {
    const url = shareUrl(link)
    if (!url) return
    try {
      await navigator.clipboard.writeText(url)
      setCopied(link.id)
      setTimeout(() => setCopied((id) => (id === link.id ? null : id)), 2000)
    } catch {
      setMessage({ type: 'error', key: 'inviteLinks.errors.copyFailed' })
    }
  }

  const handleRevoke = async (link: InviteLink) => {
    setRevoking(link.id)
    setMessage(null)
    try {
      const updated = await inviteLinksAPI.revoke(link.id)
      setLinks((prev) => prev.map((l) => (l.id === link.id ? updated : l)))
      setConfirmRevoke(null)
      if (qrOpen === link.id) setQrOpen(null)
      if (aliasEditing === link.id) setAliasEditing(null)
      setMessage({ type: 'success', key: 'inviteLinks.revoked' })
    } catch {
      setMessage({ type: 'error', key: 'inviteLinks.errors.revokeFailed' })
    } finally {
      setRevoking(null)
    }
  }

  const startAliasEdit = (link: InviteLink) => {
    setMessage(null)
    setAliasEditing(link.id)
    setAliasDraft(link.alias ?? '')
  }

  // `next`: the new short name, or null to remove it.
  const handleSaveAlias = async (link: InviteLink, next: string | null) => {
    setMessage(null)
    if (next !== null && !isWellFormedInviteLinkAlias(next)) {
      setMessage({ type: 'error', key: ALIAS_ERROR_KEYS.invalid })
      return
    }
    setAliasSaving(true)
    try {
      const updated = await inviteLinksAPI.setAlias(link.id, next)
      setLinks((prev) => prev.map((l) => (l.id === link.id ? updated : l)))
      setAliasEditing(null)
      setMessage({
        type: 'success',
        key: updated.alias
          ? 'inviteLinks.aliasSaved'
          : 'inviteLinks.aliasRemoved',
      })
    } catch (error) {
      const refusal = inviteLinkAliasRefusal(error)
      setMessage({
        type: 'error',
        key: refusal
          ? ALIAS_ERROR_KEYS[refusal]
          : 'inviteLinks.errors.aliasFailed',
      })
    } finally {
      setAliasSaving(false)
    }
  }

  const active = links.filter((l) => l.status === 'active')
  const ended = links.filter((l) => l.status !== 'active')

  const statusBadge = (link: InviteLink) => (
    <Badge
      variant={link.status === 'active' ? 'success' : 'secondary'}
      data-testid={`invite-link-status-${link.id}`}
    >
      {t(`inviteLinks.status.${link.status}`)}
    </Badge>
  )

  const usesText = (link: InviteLink) =>
    link.max_uses
      ? t('inviteLinks.usesOf', { count: link.use_count, max: link.max_uses })
      : link.use_count === 1
        ? t('inviteLinks.usesOne')
        : t('inviteLinks.uses', { count: link.use_count })

  const pendingText = (count: number) =>
    count === 1
      ? t('inviteLinks.pendingOne')
      : t('inviteLinks.pending', { count })

  // What a link grants: a group link names its group (in the organization's
  // list, where links into several groups stand side by side) and both
  // roles, since a newcomer also joins the organization.
  const grantsText = (link: InviteLink) =>
    link.group_id && link.group_role
      ? [
          !groupId && link.group_name
            ? t('inviteLinks.grantsGroup', { group: link.group_name })
            : null,
          t('inviteLinks.grantsGroupRole', {
            role: roleLabel(link.group_role),
          }),
          t('inviteLinks.grantsOrgRole', { role: roleLabel(link.role) }),
        ]
          .filter(Boolean)
          .join(' · ')
      : t('inviteLinks.grantsRole', { role: roleLabel(link.role) })

  const renderLink = (link: InviteLink) => (
    <ItemGroup key={link.id} data-testid={`invite-link-${link.id}`}>
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div className="min-w-0 space-y-1">
          <p className="flex flex-wrap items-center gap-2 text-sm font-medium text-zinc-900 dark:text-white">
            <LinkIcon className="h-4 w-4 text-zinc-400" />
            {link.label || t('inviteLinks.unnamed')}
            {statusBadge(link)}
          </p>
          <p
            className="text-xs text-zinc-500 dark:text-zinc-400"
            data-testid={`invite-link-grants-${link.id}`}
          >
            {grantsText(link)}
            {' · '}
            {link.expires_at
              ? t('inviteLinks.validUntil', {
                  date: formatDate(link.expires_at),
                })
              : t('inviteLinks.noExpiry')}
          </p>
          <p
            className="text-xs text-zinc-500 dark:text-zinc-400"
            data-testid={`invite-link-uses-${link.id}`}
          >
            {usesText(link)}
            {link.pending_count > 0 && ` · ${pendingText(link.pending_count)}`}
            {link.created_by_name &&
              ` · ${t('inviteLinks.createdBy', { name: link.created_by_name })}`}
          </p>
        </div>
        {link.status === 'active' && link.token && (
          <div className="flex flex-wrap gap-2">
            <Button
              type="button"
              variant="outline"
              onClick={() => void handleCopy(link)}
              data-testid={`invite-link-copy-${link.id}`}
            >
              <ClipboardDocumentIcon className="h-4 w-4" />
              {copied === link.id
                ? t('inviteLinks.copied')
                : t('inviteLinks.copy')}
            </Button>
            <Button
              type="button"
              variant="outline"
              aria-expanded={qrOpen === link.id}
              onClick={() =>
                setQrOpen((id) => (id === link.id ? null : link.id))
              }
              data-testid={`invite-link-qr-toggle-${link.id}`}
            >
              <QrCodeIcon className="h-4 w-4" />
              {qrOpen === link.id
                ? t('inviteLinks.hideQr')
                : t('inviteLinks.showQr')}
            </Button>
            <Button
              type="button"
              variant="outline"
              aria-expanded={aliasEditing === link.id}
              onClick={() =>
                aliasEditing === link.id
                  ? setAliasEditing(null)
                  : startAliasEdit(link)
              }
              data-testid={`invite-link-alias-edit-${link.id}`}
            >
              {link.alias
                ? t('inviteLinks.aliasChange')
                : t('inviteLinks.aliasSet')}
            </Button>
            {confirmRevoke === link.id ? (
              <>
                <Button
                  type="button"
                  variant="dangerFilled"
                  disabled={revoking === link.id}
                  onClick={() => void handleRevoke(link)}
                  data-testid={`invite-link-revoke-confirm-${link.id}`}
                >
                  {t('inviteLinks.revokeConfirm')}
                </Button>
                <Button
                  type="button"
                  variant="outline"
                  onClick={() => setConfirmRevoke(null)}
                >
                  {t('common.cancel')}
                </Button>
              </>
            ) : (
              <Button
                type="button"
                variant="danger"
                onClick={() => setConfirmRevoke(link.id)}
                data-testid={`invite-link-revoke-${link.id}`}
              >
                {t('inviteLinks.revoke')}
              </Button>
            )}
          </div>
        )}
      </div>
      {link.status === 'invalid' && (
        <p
          className="mt-2 text-xs text-amber-700 dark:text-amber-400"
          data-testid={`invite-link-invalid-${link.id}`}
        >
          {t('inviteLinks.invalidHint')}
        </p>
      )}
      {link.status === 'active' && link.alias && (
        <p
          className="mt-2 text-xs break-all text-zinc-600 dark:text-zinc-300"
          data-testid={`invite-link-alias-url-${link.id}`}
        >
          {inviteLinkUrl(link.alias)}
        </p>
      )}
      {link.status === 'active' && link.token && (
        <p
          className={`text-xs break-all text-zinc-600 dark:text-zinc-300 ${
            link.alias ? 'mt-1' : 'mt-2'
          }`}
          data-testid={`invite-link-url-${link.id}`}
        >
          {inviteLinkUrl(link.token)}
        </p>
      )}
      {aliasEditing === link.id && (
        <form
          className="mt-3 space-y-2"
          onSubmit={(e) => {
            e.preventDefault()
            const next = aliasDraft.trim()
            void handleSaveAlias(link, next || null)
          }}
          data-testid={`invite-link-alias-form-${link.id}`}
        >
          <Label htmlFor={`${formId}-alias-${link.id}`}>
            {t('inviteLinks.aliasField')}
          </Label>
          <Input
            id={`${formId}-alias-${link.id}`}
            value={aliasDraft}
            maxLength={INVITE_LINK_ALIAS_MAX_LENGTH}
            placeholder={t('inviteLinks.aliasPlaceholder')}
            autoComplete="off"
            spellCheck={false}
            onChange={(e) => setAliasDraft(e.target.value.toLowerCase())}
            data-testid={`invite-link-alias-input-${link.id}`}
          />
          <p className="text-xs text-zinc-500 dark:text-zinc-400">
            {aliasDraft.trim()
              ? t('inviteLinks.aliasPreview', {
                  url: inviteLinkUrl(aliasDraft.trim()),
                })
              : t('inviteLinks.aliasHint')}
          </p>
          <div className="flex flex-wrap gap-2">
            <Button
              type="submit"
              variant="filled"
              disabled={aliasSaving || aliasDraft.trim() === (link.alias ?? '')}
              data-testid={`invite-link-alias-save-${link.id}`}
            >
              {aliasSaving ? t('common.saving') : t('common.save')}
            </Button>
            {link.alias && (
              <Button
                type="button"
                variant="danger"
                disabled={aliasSaving}
                onClick={() => void handleSaveAlias(link, null)}
                data-testid={`invite-link-alias-remove-${link.id}`}
              >
                {t('inviteLinks.aliasRemove')}
              </Button>
            )}
            <Button
              type="button"
              variant="outline"
              onClick={() => setAliasEditing(null)}
            >
              {t('common.cancel')}
            </Button>
          </div>
        </form>
      )}
      {qrOpen === link.id && shareUrl(link) && (
        <div className="mt-3">
          <QrCode
            value={shareUrl(link) as string}
            fileName={`einladung-${targetName}${link.label ? `-${link.label}` : ''}`}
            data-testid={`invite-link-qr-${link.id}`}
          />
        </div>
      )}
    </ItemGroup>
  )

  return (
    <div className="space-y-4" data-testid={testId}>
      <p className="text-sm text-zinc-600 dark:text-zinc-400">
        {groupId
          ? t('inviteLinks.groupDescription')
          : t('inviteLinks.description')}
      </p>

      {message && (
        <p
          role={message.type === 'error' ? 'alert' : 'status'}
          className={`text-sm ${
            message.type === 'success'
              ? 'text-emerald-700 dark:text-emerald-400'
              : 'text-red-700 dark:text-red-400'
          }`}
          data-testid="invite-links-message"
        >
          {t(message.key, message.vars)}
        </p>
      )}

      <Collapsible
        title={t('inviteLinks.createTitle')}
        data-testid="invite-links-create"
      >
        <form onSubmit={handleCreate} className="space-y-3">
          <div className="grid gap-3 sm:grid-cols-2">
            <div className="space-y-1">
              <Label htmlFor={`${formId}-label`}>
                {t('inviteLinks.labelField')}
              </Label>
              <Input
                id={`${formId}-label`}
                value={label}
                maxLength={200}
                placeholder={t('inviteLinks.labelPlaceholder')}
                onChange={(e) => setLabel(e.target.value)}
                data-testid="invite-link-label-input"
              />
            </div>
            <div className="space-y-1">
              <Label as="span" id={`${formId}-role-label`}>
                {groupId
                  ? t('inviteLinks.groupRoleField')
                  : t('inviteLinks.roleField')}
              </Label>
              <Select
                value={role}
                onValueChange={(v) => setRole(v as OrganizationRole)}
                displayValue={roleLabel(role)}
              >
                <SelectTrigger
                  aria-labelledby={`${formId}-role-label`}
                  data-testid="invite-link-role-select"
                >
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {ROLES.map((r) => (
                    <SelectItem key={r} value={r}>
                      {roleLabel(r)}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>
            <div className="space-y-1">
              <Label htmlFor={`${formId}-expires`}>
                {t('inviteLinks.expiresField')}
              </Label>
              <Input
                id={`${formId}-expires`}
                type="date"
                required={!noExpiry}
                disabled={noExpiry}
                value={expiresOn}
                min={daysFromToday(MIN_VALIDITY_DAYS)}
                onChange={(e) => setExpiresOn(e.target.value)}
                data-testid="invite-link-expires-input"
              />
              <Checkbox
                id={`${formId}-no-expiry`}
                label={t('inviteLinks.noExpiryField')}
                checked={noExpiry}
                onChange={(e) => setNoExpiry(e.target.checked)}
                data-testid="invite-link-no-expiry-checkbox"
              />
            </div>
            <div className="space-y-1">
              <Label htmlFor={`${formId}-max-uses`}>
                {t('inviteLinks.maxUsesField')}
              </Label>
              <Input
                id={`${formId}-max-uses`}
                type="number"
                min={1}
                max={MAX_USES_LIMIT}
                step={1}
                inputMode="numeric"
                value={maxUses}
                placeholder={t('inviteLinks.maxUsesPlaceholder')}
                onChange={(e) => setMaxUses(e.target.value)}
                data-testid="invite-link-max-uses-input"
              />
            </div>
            <div className="space-y-1 sm:col-span-2">
              <Label htmlFor={`${formId}-alias`}>
                {t('inviteLinks.aliasField')}
              </Label>
              <Input
                id={`${formId}-alias`}
                value={alias}
                maxLength={INVITE_LINK_ALIAS_MAX_LENGTH}
                placeholder={t('inviteLinks.aliasPlaceholder')}
                autoComplete="off"
                spellCheck={false}
                onChange={(e) => setAlias(e.target.value.toLowerCase())}
                data-testid="invite-link-alias-input"
              />
              <p className="text-xs text-zinc-500 dark:text-zinc-400">
                {alias.trim()
                  ? t('inviteLinks.aliasPreview', {
                      url: inviteLinkUrl(alias.trim()),
                    })
                  : t('inviteLinks.aliasHint')}
              </p>
            </div>
          </div>
          {role === 'ORG_ADMIN' && (
            <p className="text-xs text-amber-700 dark:text-amber-400">
              {t('inviteLinks.adminRoleWarning')}
            </p>
          )}
          <Button
            type="submit"
            variant="filled"
            disabled={creating}
            data-testid="invite-link-create-submit"
          >
            {creating ? t('inviteLinks.creating') : t('inviteLinks.create')}
          </Button>
        </form>
      </Collapsible>

      {loading ? (
        <p className="text-sm text-zinc-500 dark:text-zinc-400">
          {t('inviteLinks.loading')}
        </p>
      ) : active.length === 0 ? (
        <p
          className="text-sm text-zinc-500 dark:text-zinc-400"
          data-testid="invite-links-empty"
        >
          {t('inviteLinks.noActive')}
        </p>
      ) : (
        <div className="space-y-3">{active.map(renderLink)}</div>
      )}

      {ended.length > 0 && (
        <Collapsible
          title={t('inviteLinks.ended')}
          badge={String(ended.length)}
          data-testid="invite-links-ended"
        >
          <div className="space-y-3">{ended.map(renderLink)}</div>
        </Collapsible>
      )}
    </div>
  )
}

export default InviteLinks
