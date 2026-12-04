'use client'

import { Alert } from '@/components/shared/Alert'
import { Button } from '@/components/shared/Button'
import { Input } from '@/components/shared/Input'
import { useAuth } from '@/contexts/AuthContext'
import { useI18n } from '@/contexts/I18nContext'
import { rateLimitMessage } from '@/lib/api/errors'
import { Dialog, DialogBackdrop, DialogPanel } from '@headlessui/react'
import Link from 'next/link'
import React, { useState } from 'react'

interface LoginModalProps {
  isOpen: boolean
  onClose: () => void
}

export function LoginModal({ isOpen, onClose }: LoginModalProps) {
  const [username, setUsername] = useState('')
  const [password, setPassword] = useState('')
  const [error, setError] = useState<string | null>(null)
  const [isLoading, setIsLoading] = useState(false)
  const { login } = useAuth()
  const { t } = useI18n()

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault()
    setIsLoading(true)
    setError(null)

    try {
      await login(username, password)
      onClose()
      setUsername('')
      setPassword('')
    } catch (err) {
      setError(
        rateLimitMessage(err, t) ??
          (err instanceof Error ? err.message : t('loginModal.loginFailed')),
      )
    } finally {
      setIsLoading(false)
    }
  }

  const handleClose = () => {
    if (!isLoading) {
      onClose()
      setUsername('')
      setPassword('')
      setError(null)
    }
  }

  return (
    <Dialog open={isOpen} onClose={handleClose} className="relative z-50">
      <DialogBackdrop className="fixed inset-0 bg-black/30 dark:bg-black/50" />

      <div className="fixed inset-0 flex items-center justify-center p-4">
        <DialogPanel className="w-full max-w-md rounded-2xl bg-white p-6 shadow-xl dark:bg-zinc-800">
          <div className="mb-6">
            <h2 className="text-xl font-semibold text-zinc-900 dark:text-white">
              {t('loginModal.title')}
            </h2>
            <p className="mt-1 text-sm text-zinc-600 dark:text-zinc-400">
              {t('loginModal.subtitle')}
            </p>
          </div>

          {error && (
            <Alert variant="error" className="mb-4">
              <p className="text-sm text-red-800 dark:text-red-200">{error}</p>
            </Alert>
          )}

          <form onSubmit={handleSubmit} className="space-y-4">
            <div>
              <label
                htmlFor="username"
                className="block text-sm font-medium text-zinc-700 dark:text-zinc-300"
              >
                {t('loginModal.usernameLabel')}
              </label>
              <Input
                id="username"
                type="text"
                value={username}
                onChange={(e) => setUsername(e.target.value)}
                required
                disabled={isLoading}
                autoComplete="username"
                className="mt-1"
                placeholder={t('loginModal.usernamePlaceholder')}
              />
            </div>

            <div>
              <label
                htmlFor="password"
                className="block text-sm font-medium text-zinc-700 dark:text-zinc-300"
              >
                {t('loginModal.passwordLabel')}
              </label>
              <Input
                id="password"
                type="password"
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                required
                disabled={isLoading}
                autoComplete="current-password"
                className="mt-1"
                placeholder={t('loginModal.passwordPlaceholder')}
              />
            </div>

            <div className="text-sm">
              <Link
                href="/reset-password"
                onClick={handleClose}
                className="font-medium text-emerald-600 hover:text-emerald-500 dark:text-emerald-400 dark:hover:text-emerald-300"
                data-testid="auth-login-forgot-password-link"
              >
                {t('login.forgotPassword')}
              </Link>
            </div>

            <div className="flex gap-3 pt-4">
              <Button
                type="button"
                variant="outline"
                onClick={handleClose}
                disabled={isLoading}
                className="flex-1"
              >
                {t('loginModal.cancel')}
              </Button>
              <Button
                type="submit"
                variant="filled"
                disabled={isLoading || !username || !password}
                className="flex-1"
              >
                {isLoading ? t('loginModal.signingIn') : t('loginModal.signIn')}
              </Button>
            </div>
          </form>
        </DialogPanel>
      </div>
    </Dialog>
  )
}
