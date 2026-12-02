'use client'

import { Dialog } from '@headlessui/react'
import { XMarkIcon } from '@heroicons/react/24/outline'
import { useEffect, useState } from 'react'

import { ProfileAccessKeysSection } from '@/components/profile/ProfileAccessKeysSection'
import {
  Tabs,
  TabsContent,
  TabsList,
  TabsTrigger,
} from '@/components/shared/Tabs'
import UserApiKeys from '@/components/shared/UserApiKeys'
import { useAuth } from '@/contexts/AuthContext'
import { useI18n } from '@/contexts/I18nContext'
import { usePublicApiEnabled } from '@/hooks/usePublicApiEnabled'
import { organizationsAPI } from '@/lib/api/organizations'

interface APIKeysModalProps {
  isOpen: boolean
  onClose: () => void
}

export function APIKeysModal({ isOpen, onClose }: APIKeysModalProps) {
  const { t } = useI18n()
  const { organizations } = useAuth()
  // The access-key tab exists only while the public API is on; with it off
  // (or still unknown) the dialog is just the provider keys.
  const showAccessKeys = usePublicApiEnabled() === true
  // The organizations that provide their own keys for their projects. The
  // personal keys stay editable regardless: they apply to private projects
  // and to organizations that require private keys.
  const [keyProvidingOrgs, setKeyProvidingOrgs] = useState<string[]>([])
  // Keyed by the membership ids, not the array identity: a context that
  // hands out a fresh array per render must not refetch (or loop) here.
  const organizationIds = organizations.map((org) => org.id).join(',')

  useEffect(() => {
    if (!isOpen || organizations.length === 0) {
      setKeyProvidingOrgs((prev) => (prev.length === 0 ? prev : []))
      return
    }
    let cancelled = false
    Promise.all(
      organizations.map((org) =>
        organizationsAPI
          .getOrgApiKeySettings(org.id)
          .then((data) => (data.require_private_keys ? null : org.name))
          .catch(() => null),
      ),
    ).then((names) => {
      if (!cancelled) {
        setKeyProvidingOrgs(names.filter((n): n is string => Boolean(n)))
      }
    })
    return () => {
      cancelled = true
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [isOpen, organizationIds])

  const providerKeys = (
    <>
      <p className="mb-4 text-sm text-zinc-500 dark:text-zinc-400">
        {t('profile.apiKeysDescription')}
      </p>
      {keyProvidingOrgs.length > 0 && (
        <p
          className="mb-4 rounded-md bg-zinc-50 px-3 py-2 text-sm text-zinc-600 dark:bg-zinc-700/50 dark:text-zinc-300"
          data-testid="api-keys-org-provided-note"
        >
          {t('profile.orgProvidesKeys', {
            names: keyProvidingOrgs.join(', '),
          })}
        </p>
      )}
      <UserApiKeys />
    </>
  )

  return (
    <Dialog open={isOpen} onClose={onClose} className="relative z-50">
      {/* Backdrop */}
      <div
        className="fixed inset-0 bg-black/30 dark:bg-black/50"
        aria-hidden="true"
      />

      {/* Full-screen container to center the panel */}
      <div className="fixed inset-0 flex items-center justify-center p-4">
        <Dialog.Panel className="mx-auto w-full max-w-3xl rounded-2xl bg-white shadow-xl dark:bg-zinc-800">
          {/* Header */}
          <div className="flex items-center justify-between border-b border-zinc-200 px-6 py-4 dark:border-zinc-700">
            <Dialog.Title className="text-lg font-semibold text-zinc-900 dark:text-white">
              {t('profile.apiKeysManagement')}
            </Dialog.Title>
            <button
              onClick={onClose}
              className="rounded-md p-2 text-zinc-400 transition-colors hover:text-zinc-500 dark:text-zinc-500 dark:hover:text-zinc-400"
              aria-label={t('shared.alertDialog.close')}
            >
              <XMarkIcon className="h-5 w-5" />
            </button>
          </div>

          {/* Content */}
          <div className="max-h-[70vh] overflow-y-auto px-6 py-4">
            {showAccessKeys ? (
              <Tabs defaultValue="providers">
                <TabsList
                  className="mb-4 max-w-full"
                  aria-label={t('profile.apiKeysManagement')}
                >
                  <TabsTrigger
                    value="providers"
                    data-testid="api-keys-tab-providers"
                  >
                    {t('profile.apiKeysTabProviders')}
                  </TabsTrigger>
                  <TabsTrigger value="access" data-testid="api-keys-tab-access">
                    {t('profile.apiKeysTabAccess')}
                  </TabsTrigger>
                </TabsList>
                <TabsContent value="providers" className="mt-0">
                  {providerKeys}
                </TabsContent>
                <TabsContent value="access" className="mt-0">
                  {isOpen && <ProfileAccessKeysSection />}
                </TabsContent>
              </Tabs>
            ) : (
              providerKeys
            )}
          </div>

          {/* Footer */}
          <div className="flex items-center justify-end border-t border-zinc-200 px-6 py-4 dark:border-zinc-700">
            <button
              onClick={onClose}
              className="h-8 rounded-full bg-zinc-900 px-4 text-sm font-medium text-white transition-colors hover:bg-zinc-700 dark:bg-emerald-500 dark:hover:bg-emerald-400"
            >
              {t('common.done')}
            </button>
          </div>
        </Dialog.Panel>
      </div>
    </Dialog>
  )
}
