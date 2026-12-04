'use client'

import { useI18n } from '@/contexts/I18nContext'
import { useNotifications } from '@/hooks/useNotifications'
import { BellIcon } from '@heroicons/react/24/outline'
import { useEffect, useRef, useState } from 'react'
import { NotificationDropdown } from './NotificationDropdown'

export function NotificationBell() {
  const { t } = useI18n()
  const [isOpen, setIsOpen] = useState(false)
  const containerRef = useRef<HTMLDivElement>(null)
  const buttonRef = useRef<HTMLButtonElement>(null)
  const {
    unreadCount,
    notifications,
    markAsRead,
    markAllAsRead,
    refreshNotifications,
  } = useNotifications()

  // Auto-refresh notifications periodically
  useEffect(() => {
    const interval = setInterval(() => {
      refreshNotifications()
    }, 30000) // Refresh every 30 seconds

    return () => clearInterval(interval)
  }, [refreshNotifications])

  // Close like the app's other overlays: Escape (focus back on the bell) or
  // a click anywhere outside the bell and its dropdown.
  useEffect(() => {
    if (!isOpen) return

    function onKeyDown(event: KeyboardEvent) {
      if (event.key === 'Escape' && !event.defaultPrevented) {
        setIsOpen(false)
        buttonRef.current?.focus()
      }
    }
    function onPointerDown(event: PointerEvent) {
      if (!containerRef.current?.contains(event.target as Node)) {
        setIsOpen(false)
      }
    }

    document.addEventListener('keydown', onKeyDown)
    document.addEventListener('pointerdown', onPointerDown)
    return () => {
      document.removeEventListener('keydown', onKeyDown)
      document.removeEventListener('pointerdown', onPointerDown)
    }
  }, [isOpen])

  const hasUnread = unreadCount > 0

  return (
    <div ref={containerRef} className="relative">
      {/* Bell Icon Button */}
      <button
        ref={buttonRef}
        type="button"
        className="relative flex size-6 items-center justify-center rounded-md transition hover:bg-zinc-900/5 dark:hover:bg-white/5"
        onClick={() => setIsOpen(!isOpen)}
        aria-expanded={isOpen}
        aria-label={
          hasUnread
            ? t('notifications.bellAriaLabelUnread', { count: unreadCount })
            : t('notifications.bellAriaLabel')
        }
      >
        <span className="absolute size-12 pointer-fine:hidden" />
        <BellIcon className="h-4 w-4 stroke-zinc-900 dark:stroke-white" />

        {/* Unread Count Badge */}
        {hasUnread && (
          <span className="absolute -top-1 -right-1 flex h-4 min-w-[16px] items-center justify-center rounded-full bg-red-500 px-1 text-xs font-medium text-white">
            {unreadCount > 99 ? '99+' : unreadCount}
          </span>
        )}
      </button>

      {/* Notification Dropdown */}
      {isOpen && (
        <>
          {/* Backdrop for mobile */}
          <div
            className="fixed inset-0 z-40 lg:hidden"
            onClick={() => setIsOpen(false)}
            aria-hidden="true"
          />

          {/* Dropdown Panel */}
          <div className="absolute right-0 z-50 mt-2">
            <NotificationDropdown
              isOpen={isOpen}
              notifications={notifications}
              unreadCount={unreadCount}
              onClose={() => setIsOpen(false)}
              onMarkAsRead={markAsRead}
              onMarkAllAsRead={markAllAsRead}
              onRefresh={refreshNotifications}
            />
          </div>
        </>
      )}
    </div>
  )
}
