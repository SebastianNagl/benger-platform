'use client'

import { toast } from '@/components/shared/Toast'
import { useAuth } from '@/contexts/AuthContext'
import { useI18n } from '@/contexts/I18nContext'
import { announceNotification } from '@/hooks/useRefreshOnActivity'
import { getTranslatedNotification } from '@/lib/notificationTranslation'
import { useCallback, useEffect, useRef, useState } from 'react'

export interface Notification {
  id: string
  type: string
  title: string
  message: string
  data?: Record<string, any>
  is_read: boolean
  created_at: string
  organization_id?: string
}

export interface NotificationPreferences {
  [key: string]: boolean
}

// Mirrors the cap used by the three project-progress WS clients.
const MAX_RECONNECT_ATTEMPTS = 5
const RETRY_PAUSE_MS = 30_000
const MAX_RETRY_PAUSE_MS = 300_000

/** Notification types that report a failure and toast as an error. */
export function isFailureNotificationType(type: string | undefined): boolean {
  return type === 'error_occurred' || (!!type && type.endsWith('_failed'))
}

export function useNotifications() {
  const { apiClient, user } = useAuth()
  const { t } = useI18n()
  // Keep the latest `t` in a ref so the memoized callbacks below (whose deps
  // intentionally omit `t` to avoid churn — the SSE effect never re-runs) always
  // translate toasts with the current locale instead of the locale captured when
  // the callback was created. Fixes German toasts leaking under an English UI
  // (and vice-versa) after a live language switch without a page reload.
  const tRef = useRef(t)
  useEffect(() => {
    tRef.current = t
  }, [t])
  const [notifications, setNotifications] = useState<Notification[]>([])
  const [unreadCount, setUnreadCount] = useState(0)
  const [isLoading, setIsLoading] = useState(false)
  const [preferences, setPreferences] = useState<NotificationPreferences>({})

  // SSE connection management
  const eventSourceRef = useRef<EventSource | null>(null)
  const isConnectedRef = useRef(false)
  const reconnectAttemptsRef = useRef(0)
  const retryPausesRef = useRef(0)
  const reconnectTimeoutRef = useRef<NodeJS.Timeout | null>(null)
  const sessionCheckInFlightRef = useRef(false)

  // Fetch notifications from API
  const fetchNotifications = useCallback(
    async (limit = 20, offset = 0, unreadOnly = false) => {
      if (!apiClient || !user) {
        return []
      }

      try {
        const params = new URLSearchParams({
          limit: limit.toString(),
          offset: offset.toString(),
        })

        if (unreadOnly) {
          params.append('read_status', 'false')
        }

        // The bell refreshes every 30 s; a cached copy would hide new
        // notifications for up to another 30 s.
        const response = await apiClient.getNotifications(params.toString(), {
          cache: 'no-store',
        })
        return response || []
      } catch (error) {
        console.error('Error fetching notifications:', error)
        return []
      }
    },
    [apiClient, user],
  )

  // Fetch unread count
  const fetchUnreadCount = useCallback(async () => {
    if (!apiClient || !user) {
      return 0
    }

    try {
      const response = await apiClient.getUnreadNotificationCount({
        cache: 'no-store',
      })
      return response.count || 0
    } catch (error) {
      console.error('Error fetching unread count:', error)
      return 0
    }
  }, [apiClient, user])

  // Mark notification as read
  const markAsRead = useCallback(
    async (notificationId: string) => {
      if (!apiClient || !user) return

      try {
        await apiClient.markNotificationAsRead(notificationId)

        // Update local state
        setNotifications((prev) =>
          prev.map((notification) =>
            notification.id === notificationId
              ? { ...notification, is_read: true }
              : notification,
          ),
        )

        // Update unread count
        setUnreadCount((prev) => Math.max(0, prev - 1))
      } catch (error) {
        console.error('Error marking notification as read:', error)
        toast(tRef.current('notifications.markReadError'), 'error')
      }
    },
    [apiClient, user],
  )

  // Mark all notifications as read
  const markAllAsRead = useCallback(async () => {
    if (!apiClient || !user) return

    try {
      const response = await apiClient.markAllNotificationsAsRead()

      // Update local state optimistically
      setNotifications((prev) =>
        prev.map((notification) => ({ ...notification, is_read: true })),
      )
      setUnreadCount(0)

      const markedCount = response?.count ?? 0
      const messageKey =
        markedCount === 1
          ? 'notifications.markAllReadSuccessOne'
          : 'notifications.markAllReadSuccess'
      toast(tRef.current(messageKey, { count: markedCount }), 'success')

      // Refetch to sync with server and prevent SSE race conditions
      const [fetchedNotifications, count] = await Promise.all([
        fetchNotifications(),
        fetchUnreadCount(),
      ])
      setNotifications(fetchedNotifications)
      setUnreadCount(count)
    } catch (error) {
      console.error('Error marking all notifications as read:', error)
      toast(tRef.current('notifications.markAllReadError'), 'error')
    }
  }, [apiClient, user, fetchNotifications, fetchUnreadCount])

  // Fetch notification preferences
  const fetchPreferences = useCallback(async () => {
    if (!apiClient || !user) return {}

    try {
      return await apiClient.getNotificationPreferences()
    } catch (error) {
      console.error('Error fetching notification preferences:', error)
      return {}
    }
  }, [apiClient, user])

  // Update notification preferences
  const updatePreferences = useCallback(
    async (newPreferences: NotificationPreferences) => {
      if (!apiClient || !user) return false

      try {
        await apiClient.updateNotificationPreferences(newPreferences)

        setPreferences(newPreferences)
        toast(tRef.current('notifications.preferencesUpdated'), 'success')
        return true
      } catch (error) {
        console.error('Error updating notification preferences:', error)
        toast(tRef.current('notifications.preferencesUpdateFailed'), 'error')
        return false
      }
    },
    [apiClient, user],
  )

  // Refresh all notification data
  const refreshNotifications = useCallback(async () => {
    if (!user) return

    setIsLoading(true)
    try {
      const [fetchedNotifications, count] = await Promise.all([
        fetchNotifications(),
        fetchUnreadCount(),
      ])

      setNotifications(fetchedNotifications)
      setUnreadCount(count)
    } catch (error) {
      console.error('Error refreshing notifications:', error)
    } finally {
      setIsLoading(false)
    }
  }, [user, fetchNotifications, fetchUnreadCount])

  // Stop the stream for good: no reconnect until the hook mounts again.
  const stopSSEConnection = useCallback(() => {
    if (eventSourceRef.current) {
      eventSourceRef.current.close()
      eventSourceRef.current = null
    }
    isConnectedRef.current = false
    if (reconnectTimeoutRef.current) {
      clearTimeout(reconnectTimeoutRef.current)
      reconnectTimeoutRef.current = null
    }
  }, [])

  // Ask the API whether the session still holds, through a normal request:
  // on a 401 the API client refreshes once and, when that fails, runs the
  // app's auth-failure handler (redirect to /login with the session-expired
  // notice). An EventSource error carries no status, so this is how the
  // stream learns that its session has ended. Succeeding, it re-syncs the
  // unread count the stream may have missed.
  const verifySession = useCallback(async () => {
    if (!apiClient || sessionCheckInFlightRef.current) return
    sessionCheckInFlightRef.current = true
    try {
      const response = await apiClient.getUnreadNotificationCount({
        cache: 'no-store',
      })
      setUnreadCount(response?.count || 0)
    } catch (error: any) {
      if (error?.response?.status === 401) {
        stopSSEConnection()
      }
    } finally {
      sessionCheckInFlightRef.current = false
    }
  }, [apiClient, stopSSEConnection])

  // Create SSE connection helper
  const createSSEConnection = useCallback(() => {
    if (
      !apiClient ||
      !user ||
      isConnectedRef.current ||
      eventSourceRef.current
    ) {
      return null
    }

    try {
      const eventSource = apiClient.createNotificationStream()

      eventSource.onopen = () => {
        // The attempt counter is reset only by a message from the backend
        // (below): a proxy can open the stream and then fail behind it.
        isConnectedRef.current = true
      }

      eventSource.onmessage = (event: any) => {
        try {
          const data = JSON.parse(event.data)

          switch (data.type) {
            case 'connected':
              reconnectAttemptsRef.current = 0
              retryPausesRef.current = 0
              break

            case 'proxy_connected':
              break

            case 'new_notification':
              const newNotification = data.notification
              setNotifications((prev) => [newNotification, ...prev])
              setUnreadCount((prev) => prev + 1)
              // Lists that change with it (members, invite link counts)
              // refresh themselves.
              announceNotification(newNotification)
              const { title: translatedToastTitle } = getTranslatedNotification(
                tRef.current,
                newNotification,
              )
              // Failures (generation / evaluation runs) toast as errors.
              toast(
                translatedToastTitle,
                isFailureNotificationType(newNotification.type)
                  ? 'error'
                  : 'success',
              )
              break

            case 'unread_count':
              reconnectAttemptsRef.current = 0
              retryPausesRef.current = 0
              setUnreadCount(data.count)
              break

            case 'error':
              if (data.message?.includes('Authentication required')) {
                stopSSEConnection()
                verifySession()
              } else {
                console.error('Notification stream error:', data.message)
              }
              break
          }
        } catch (error) {
          console.error('Error parsing SSE data:', error)
        }
      }

      eventSource.onerror = () => {
        // A stream this hook already replaced or closed.
        if (eventSourceRef.current !== eventSource) return

        // CLOSED here means the server refused the stream (a response other
        // than a 200 event stream, such as the proxy's 401 for an ended
        // session); CONNECTING means the browser is about to reconnect by
        // itself. Either way the hook takes over: it closes the stream, so
        // the browser's own reconnect (every 3 s, forever) never runs, and
        // reconnects with its capped backoff instead.
        const refused = eventSource.readyState === 2
        eventSource.close()
        eventSourceRef.current = null
        isConnectedRef.current = false

        if (reconnectTimeoutRef.current) return

        if (refused) {
          verifySession()
        }

        if (!user || !apiClient) return

        // The project-progress WS clients (EvaluationResults,
        // GenerationTaskList) cap at 5 as well. Without a cap a tab whose
        // session ended kept reconnecting the stream every few seconds.
        // After the cap the session check decides: an ended session stops
        // the stream for good (stopSSEConnection cancels the timer below),
        // a live one, as during an API restart, starts a new round of
        // attempts after a pause that doubles up to five minutes.
        let delay: number
        if (reconnectAttemptsRef.current >= MAX_RECONNECT_ATTEMPTS) {
          delay = Math.min(
            RETRY_PAUSE_MS * 2 ** retryPausesRef.current,
            MAX_RETRY_PAUSE_MS,
          )
          console.warn(
            `Notification SSE: ${MAX_RECONNECT_ATTEMPTS} reconnect attempts failed, retrying in ${delay / 1000} s`,
          )
          if (!refused) verifySession()
          retryPausesRef.current++
          reconnectAttemptsRef.current = 0
        } else {
          reconnectAttemptsRef.current++
          delay = Math.min(1000 * reconnectAttemptsRef.current, 5000)
        }

        reconnectTimeoutRef.current = setTimeout(() => {
          reconnectTimeoutRef.current = null
          const newConnection = createSSEConnection()
          if (newConnection) {
            eventSourceRef.current = newConnection
          }
        }, delay)
      }

      return eventSource
    } catch (error) {
      console.error('Error creating SSE connection:', error)
      return null
    }
  }, [apiClient, user, stopSSEConnection, verifySession])

  // Cleanup SSE connection
  const cleanupSSEConnection = useCallback(() => {
    if (eventSourceRef.current) {
      eventSourceRef.current.close()
      eventSourceRef.current = null
      isConnectedRef.current = false
    }

    // Clear any pending reconnect timeout
    if (reconnectTimeoutRef.current) {
      clearTimeout(reconnectTimeoutRef.current)
      reconnectTimeoutRef.current = null
    }

    // Reset reconnect attempts
    reconnectAttemptsRef.current = 0
    retryPausesRef.current = 0
  }, [])

  // Initialize notifications on component mount
  useEffect(() => {
    if (user && apiClient) {
      // Always fetch fresh notification data on mount to avoid stale state issues
      // This prevents the cycling bug where cached values conflict with API data
      refreshNotifications()

      // Load preferences
      fetchPreferences().then(setPreferences)

      // Setup SSE connection for real-time updates
      if (!reconnectTimeoutRef.current) {
        const connection = createSSEConnection()
        if (connection) {
          eventSourceRef.current = connection
        }
      }
    }

    return () => {
      cleanupSSEConnection()
    }
    // Only depend on user and apiClient to prevent re-runs from callback recreations
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [user, apiClient])

  // Cleanup on unmount
  useEffect(() => {
    return () => {
      cleanupSSEConnection()
    }
  }, [cleanupSSEConnection])

  return {
    notifications,
    unreadCount,
    isLoading,
    preferences,
    markAsRead,
    markAllAsRead,
    refreshNotifications,
    updatePreferences,
    fetchNotifications,
    fetchUnreadCount,
  }
}
