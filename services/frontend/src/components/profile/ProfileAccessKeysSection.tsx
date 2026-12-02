'use client'

/**
 * Personal access keys, the second tab of the profile's "API keys" dialog:
 * keys that act as the user on the whole API (never more than the user may
 * see). Same list, create form, show-once panel, test, renewal and
 * revocation as the organization dialog, without role, group and project
 * allowlist. Not to be confused with the first tab, which holds the user's
 * keys for external model providers.
 */

import { AccessKeyManager } from '@/components/accessKeys/AccessKeyManager'
import { useOptionalAuth } from '@/contexts/AuthContext'
import { useI18n } from '@/contexts/I18nContext'

export function ProfileAccessKeysSection() {
  const { t } = useI18n()
  // Only a superadmin's personal keys may carry admin:platform.
  const isSuperadmin = useOptionalAuth()?.user?.is_superadmin === true
  return (
    <div data-testid="profile-access-keys">
      <p className="mb-4 text-sm text-zinc-500 dark:text-zinc-400">
        {t('accessKeys.personalDescription')}
      </p>
      <AccessKeyManager mode="personal" isSuperadmin={isSuperadmin} />
    </div>
  )
}

export default ProfileAccessKeysSection
