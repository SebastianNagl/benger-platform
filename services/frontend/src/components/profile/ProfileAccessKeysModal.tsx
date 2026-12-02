'use client'

/**
 * Personal access keys, opened from the "API access" button in the profile
 * header: keys that act as the user on the whole API (never more than the
 * user may see). Same list, create form, show-once panel, test, renewal and
 * revocation as the organization dialog, without role, group and project
 * allowlist. Not to be confused with the "API keys" dialog next to it, which
 * holds the user's keys for LLM providers.
 */

import { Dialog } from '@headlessui/react'
import { XMarkIcon } from '@heroicons/react/24/outline'

import { AccessKeyManager } from '@/components/accessKeys/AccessKeyManager'
import { useOptionalAuth } from '@/contexts/AuthContext'
import { useI18n } from '@/contexts/I18nContext'

interface ProfileAccessKeysModalProps {
  isOpen: boolean
  onClose: () => void
}

export function ProfileAccessKeysModal({
  isOpen,
  onClose,
}: ProfileAccessKeysModalProps) {
  const { t } = useI18n()
  // Only a superadmin's personal keys may carry admin:platform.
  const isSuperadmin = useOptionalAuth()?.user?.is_superadmin === true
  return (
    <Dialog open={isOpen} onClose={onClose} className="relative z-50">
      <div
        className="fixed inset-0 bg-black/30 dark:bg-black/50"
        aria-hidden="true"
      />
      <div className="fixed inset-0 flex items-center justify-center p-4">
        <Dialog.Panel
          className="mx-auto w-full max-w-3xl rounded-2xl bg-white shadow-xl dark:bg-zinc-800"
          data-testid="profile-access-keys"
        >
          <div className="flex items-center justify-between border-b border-zinc-200 px-6 py-4 dark:border-zinc-700">
            <div>
              <Dialog.Title className="text-lg font-semibold text-zinc-900 dark:text-white">
                {t('profile.accessKeys')}
              </Dialog.Title>
              <p className="mt-1 text-sm text-zinc-500 dark:text-zinc-400">
                {t('accessKeys.personalDescription')}
              </p>
            </div>
            <button
              type="button"
              onClick={onClose}
              className="rounded-md p-2 text-zinc-400 transition-colors hover:text-zinc-500 dark:text-zinc-500 dark:hover:text-zinc-400"
              aria-label={t('accessKeys.close')}
            >
              <XMarkIcon className="h-5 w-5" />
            </button>
          </div>
          <div className="max-h-[75vh] overflow-y-auto px-6 py-4">
            {isOpen && (
              <AccessKeyManager mode="personal" isSuperadmin={isSuperadmin} />
            )}
          </div>
        </Dialog.Panel>
      </div>
    </Dialog>
  )
}

export default ProfileAccessKeysModal
