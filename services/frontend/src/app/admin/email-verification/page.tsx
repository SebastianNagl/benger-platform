'use client'

import { Alert } from '@/components/shared/Alert'
import { Badge } from '@/components/shared/Badge'
import { Button } from '@/components/shared/Button'
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from '@/components/shared/Card'
import { ItemGroup } from '@/components/shared/ItemGroup'
import { useAuth } from '@/contexts/AuthContext'
import { useI18n } from '@/contexts/I18nContext'
import { intlTag } from '@/lib/i18n/locales'
import {
  Activity,
  AlertTriangle,
  BarChart3,
  CheckCircle,
  Clock,
  Mail,
  RefreshCw,
  Send,
  Trash2,
  Users,
  XCircle,
} from 'lucide-react'
import { useCallback, useEffect, useState } from 'react'

interface VerificationStatistics {
  total_users: number
  verified_users: number
  unverified_users: number
  verification_rate_percent: number
  recent_unverified: number
  pending_verification: number
  expired_tokens: number
  period_days: number
  generated_at: string
}

interface UnverifiedUser {
  id: string
  username: string
  email: string
  name: string
  created_at: string
  email_verification_sent_at: string | null
  has_verification_token: boolean
  days_since_registration: number
}

interface StatisticsReport {
  weekly_stats: VerificationStatistics
  monthly_stats: VerificationStatistics
  trends: {
    weekly_verification_rate: number
    monthly_verification_rate: number
    rate_trend: string
  }
  alerts: Array<{
    level: string
    message: string
  }>
}

export default function EmailVerificationManagement() {
  const { t, locale } = useI18n()
  const { user } = useAuth()
  const [statistics, setStatistics] = useState<VerificationStatistics | null>(
    null,
  )
  const [unverifiedUsers, setUnverifiedUsers] = useState<UnverifiedUser[]>([])
  const [statisticsReport, setStatisticsReport] =
    useState<StatisticsReport | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [success, setSuccess] = useState<string | null>(null)
  const [activeTab, setActiveTab] = useState<
    'overview' | 'users' | 'analytics' | 'maintenance'
  >('overview')

  const apiBase =
    process.env.NODE_ENV === 'production' ? '/api' : 'http://localhost:8000'

  const loadInitialData = useCallback(async () => {
    setLoading(true)
    setError(null)

    try {
      await Promise.all([
        loadStatistics(),
        loadUnverifiedUsers(),
        loadStatisticsReport(),
      ])
    } catch (err) {
      setError(t('emailVerification.admin.alerts.loadFailed'))
      console.error('Error loading data:', err)
    } finally {
      setLoading(false)
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps -- loadStatistics, loadUnverifiedUsers, loadStatisticsReport are stable functions defined in component
  }, [t])

  useEffect(() => {
    loadInitialData()
  }, [loadInitialData])

  // Superadmin self-gate (parity with /admin/lti — this page had
  // none; the API endpoints behind it are superadmin-gated, so non-admins
  // only ever saw a broken shell, but the page must deny like its siblings).
  if (!user?.is_superadmin) {
    return (
      <div className="py-16 text-center">
        <h1 className="text-2xl font-bold text-red-600">
          {t('admin.accessDenied')}
        </h1>
        <p className="mt-2 text-zinc-600 dark:text-zinc-400">
          {t('admin.accessDeniedDesc')}
        </p>
      </div>
    )
  }

  const loadStatistics = async () => {
    const response = await fetch(
      `${apiBase}/monitoring/email-verification/statistics`,
      {
        credentials: 'include',
      },
    )

    if (!response.ok) {
      throw new Error(`Failed to load statistics: ${response.status}`)
    }

    const data = await response.json()
    setStatistics(data)
  }

  const loadUnverifiedUsers = async () => {
    const response = await fetch(
      `${apiBase}/monitoring/email-verification/unverified-users?limit=20`,
      {
        credentials: 'include',
      },
    )

    if (!response.ok) {
      throw new Error(`Failed to load unverified users: ${response.status}`)
    }

    const data = await response.json()
    setUnverifiedUsers(data.users || [])
  }

  const loadStatisticsReport = async () => {
    const response = await fetch(
      `${apiBase}/monitoring/email-verification/statistics-report`,
      {
        credentials: 'include',
      },
    )

    if (!response.ok) {
      throw new Error(`Failed to load statistics report: ${response.status}`)
    }

    const data = await response.json()
    setStatisticsReport(data.report)
  }

  const handleCleanupTokens = async () => {
    setLoading(true)
    setError(null)
    setSuccess(null)

    try {
      const response = await fetch(
        `${apiBase}/monitoring/email-verification/run-cleanup`,
        {
          method: 'POST',
          credentials: 'include',
        },
      )

      if (!response.ok) {
        throw new Error(`Cleanup failed: ${response.status}`)
      }

      const result = await response.json()
      setSuccess(
        t('emailVerification.admin.alerts.cleanupSuccess', {
          count: result.tokens_cleaned || 0,
        }),
      )

      // Refresh data
      await loadInitialData()
    } catch (err) {
      setError(t('emailVerification.admin.alerts.cleanupFailed'))
      console.error('Cleanup error:', err)
    } finally {
      setLoading(false)
    }
  }

  const handleSendReminders = async () => {
    setLoading(true)
    setError(null)
    setSuccess(null)

    try {
      const response = await fetch(
        `${apiBase}/monitoring/email-verification/send-reminders`,
        {
          method: 'POST',
          credentials: 'include',
        },
      )

      if (!response.ok) {
        throw new Error(`Send reminders failed: ${response.status}`)
      }

      const result = await response.json()
      setSuccess(
        t('emailVerification.admin.alerts.remindersSuccess', {
          count: result.reminders_sent || 0,
        }),
      )

      // Refresh data
      await loadInitialData()
    } catch (err) {
      setError(t('emailVerification.admin.alerts.remindersFailed'))
      console.error('Reminder error:', err)
    } finally {
      setLoading(false)
    }
  }

  const handleResendVerification = async (userId: string) => {
    setLoading(true)
    setError(null)
    setSuccess(null)

    try {
      const response = await fetch(
        `${apiBase}/monitoring/email-verification/resend-verification/${userId}`,
        {
          method: 'POST',
          credentials: 'include',
        },
      )

      if (!response.ok) {
        throw new Error(`Resend failed: ${response.status}`)
      }

      const result = await response.json()
      if (result.success) {
        setSuccess(
          t('emailVerification.admin.alerts.resendSuccess', {
            email: result.user_email,
          }),
        )
      } else {
        setError(
          result.message || t('emailVerification.admin.alerts.resendFailed'),
        )
      }

      // Refresh unverified users
      await loadUnverifiedUsers()
    } catch (err) {
      setError(t('emailVerification.admin.alerts.resendFailed'))
      console.error('Resend error:', err)
    } finally {
      setLoading(false)
    }
  }

  const formatDate = (dateString: string | null) => {
    if (!dateString) return 'Never'
    return new Date(dateString).toLocaleDateString(intlTag(locale))
  }

  const getVerificationRateColor = (rate: number) => {
    if (rate >= 90) return 'text-emerald-600'
    if (rate >= 75) return 'text-amber-600'
    return 'text-red-600'
  }

  const renderOverviewTab = () => (
    <div className="grid grid-cols-1 gap-6 md:grid-cols-2 lg:grid-cols-4">
      {/* Key Metrics Cards */}
      <Card>
        <CardHeader className="pb-2">
          <CardTitle className="flex items-center text-sm font-medium">
            <Users className="mr-2 h-4 w-4" />
            {t('emailVerification.admin.metrics.totalUsers')}
          </CardTitle>
        </CardHeader>
        <CardContent>
          <div className="text-2xl font-bold">
            {statistics?.total_users || 0}
          </div>
          <p className="mt-1 text-xs text-zinc-500 dark:text-zinc-400">
            {t('emailVerification.admin.metrics.registeredUsers')}
          </p>
        </CardContent>
      </Card>

      <Card>
        <CardHeader className="pb-2">
          <CardTitle className="flex items-center text-sm font-medium">
            <CheckCircle className="mr-2 h-4 w-4 text-emerald-600" />
            {t('emailVerification.admin.metrics.verifiedUsers')}
          </CardTitle>
        </CardHeader>
        <CardContent>
          <div className="text-2xl font-bold text-emerald-600">
            {statistics?.verified_users || 0}
          </div>
          <p className="mt-1 text-xs text-zinc-500 dark:text-zinc-400">
            {t('emailVerification.admin.metrics.emailVerified')}
          </p>
        </CardContent>
      </Card>

      <Card>
        <CardHeader className="pb-2">
          <CardTitle className="flex items-center text-sm font-medium">
            <XCircle className="mr-2 h-4 w-4 text-red-600" />
            {t('emailVerification.admin.metrics.unverifiedUsers')}
          </CardTitle>
        </CardHeader>
        <CardContent>
          <div className="text-2xl font-bold text-red-600">
            {statistics?.unverified_users || 0}
          </div>
          <p className="mt-1 text-xs text-zinc-500 dark:text-zinc-400">
            {t('emailVerification.admin.metrics.needVerification')}
          </p>
        </CardContent>
      </Card>

      <Card>
        <CardHeader className="pb-2">
          <CardTitle className="flex items-center text-sm font-medium">
            <Activity className="mr-2 h-4 w-4" />
            {t('emailVerification.admin.metrics.verificationRate')}
          </CardTitle>
        </CardHeader>
        <CardContent>
          <div
            className={`text-2xl font-bold ${getVerificationRateColor(statistics?.verification_rate_percent || 0)}`}
          >
            {statistics?.verification_rate_percent || 0}%
          </div>
          <p className="mt-1 text-xs text-zinc-500 dark:text-zinc-400">
            {t('emailVerification.admin.metrics.overallRate')}
          </p>
        </CardContent>
      </Card>

      {/* Additional Status Cards */}
      <Card>
        <CardHeader className="pb-2">
          <CardTitle className="flex items-center text-sm font-medium">
            <Clock className="mr-2 h-4 w-4 text-amber-600" />
            {t('emailVerification.admin.metrics.pendingVerification')}
          </CardTitle>
        </CardHeader>
        <CardContent>
          <div className="text-2xl font-bold text-amber-600">
            {statistics?.pending_verification || 0}
          </div>
          <p className="mt-1 text-xs text-zinc-500 dark:text-zinc-400">
            {t('emailVerification.admin.metrics.awaitingClick')}
          </p>
        </CardContent>
      </Card>

      <Card>
        <CardHeader className="pb-2">
          <CardTitle className="flex items-center text-sm font-medium">
            <AlertTriangle className="mr-2 h-4 w-4 text-orange-600" />
            {t('emailVerification.admin.metrics.expiredTokens')}
          </CardTitle>
        </CardHeader>
        <CardContent>
          <div className="text-2xl font-bold text-orange-600">
            {statistics?.expired_tokens || 0}
          </div>
          <p className="mt-1 text-xs text-zinc-500 dark:text-zinc-400">
            {t('emailVerification.admin.metrics.needCleanup')}
          </p>
        </CardContent>
      </Card>

      <Card>
        <CardHeader className="pb-2">
          <CardTitle className="flex items-center text-sm font-medium">
            <Users className="mr-2 h-4 w-4 text-zinc-500 dark:text-zinc-400" />
            {t('emailVerification.admin.metrics.recentUnverified')}
          </CardTitle>
        </CardHeader>
        <CardContent>
          <div className="text-2xl font-bold text-zinc-900 dark:text-white">
            {statistics?.recent_unverified || 0}
          </div>
          <p className="mt-1 text-xs text-zinc-500 dark:text-zinc-400">
            {t('emailVerification.admin.metrics.lastSevenDays')}
          </p>
        </CardContent>
      </Card>

      {/* Alerts */}
      {statisticsReport?.alerts && statisticsReport.alerts.length > 0 && (
        <Card className="md:col-span-2 lg:col-span-4">
          <CardHeader>
            <CardTitle className="flex items-center text-lg">
              <AlertTriangle className="mr-2 h-5 w-5 text-amber-600" />
              {t('emailVerification.admin.alerts.systemAlerts')}
            </CardTitle>
          </CardHeader>
          <CardContent className="space-y-2">
            {statisticsReport.alerts.map((alert, index) => (
              <Alert
                key={index}
                variant={alert.level === 'warning' ? 'warning' : 'info'}
              >
                <p className="text-sm">{alert.message}</p>
              </Alert>
            ))}
          </CardContent>
        </Card>
      )}
    </div>
  )

  const renderUsersTab = () => (
    <div className="space-y-6">
      <Card>
        <CardHeader>
          <CardTitle className="flex items-center">
            <Users className="mr-2 h-5 w-5" />
            {t('emailVerification.admin.users.unverifiedCount', {
              count: unverifiedUsers.length,
            })}
          </CardTitle>
          <CardDescription>
            {t('emailVerification.admin.users.manageUnverified')}
          </CardDescription>
        </CardHeader>
        <CardContent>
          {unverifiedUsers.length === 0 ? (
            <div className="py-8 text-center text-zinc-500 dark:text-zinc-400">
              <CheckCircle className="mx-auto mb-4 h-12 w-12 text-emerald-600" />
              <p>{t('emailVerification.admin.users.allVerified')}</p>
            </div>
          ) : (
            <div className="space-y-4">
              {unverifiedUsers.map((user) => (
                <ItemGroup
                  key={user.id}
                  className="flex items-center justify-between"
                >
                  <div className="flex-1">
                    <div className="flex items-center space-x-2">
                      <h3 className="font-medium">{user.name}</h3>
                      <Badge
                        variant={
                          user.has_verification_token ? 'default' : 'secondary'
                        }
                      >
                        {user.has_verification_token
                          ? t('emailVerification.admin.users.tokenActive')
                          : t('emailVerification.admin.users.noToken')}
                      </Badge>
                    </div>
                    <p className="text-sm text-zinc-500 dark:text-zinc-400">
                      {user.email}
                    </p>
                    <div className="mt-2 flex items-center space-x-4 text-xs text-zinc-500 dark:text-zinc-400">
                      <span>
                        {t('emailVerification.admin.users.registered', {
                          date: formatDate(user.created_at),
                        })}
                      </span>
                      <span>
                        {t('emailVerification.admin.users.lastEmail', {
                          date: formatDate(user.email_verification_sent_at),
                        })}
                      </span>
                      <span>
                        {t('emailVerification.admin.users.daysAgo', {
                          days: user.days_since_registration,
                        })}
                      </span>
                    </div>
                  </div>
                  <div className="flex items-center space-x-2">
                    <Button
                      variant="outline"
                      onClick={() => handleResendVerification(user.id)}
                      disabled={loading}
                    >
                      <Mail className="mr-1 h-4 w-4" />
                      {t('emailVerification.admin.users.resend')}
                    </Button>
                  </div>
                </ItemGroup>
              ))}
            </div>
          )}
        </CardContent>
      </Card>
    </div>
  )

  const renderAnalyticsTab = () => (
    <div className="space-y-6">
      {statisticsReport && (
        <Card>
          <CardHeader>
            <CardTitle className="flex items-center">
              <BarChart3 className="mr-2 h-5 w-5" />
              {t('emailVerification.admin.analytics.trends')}
            </CardTitle>
          </CardHeader>
          <CardContent>
            <div className="grid grid-cols-1 gap-6 md:grid-cols-3">
              <div className="text-center">
                <div className="text-2xl font-bold text-zinc-900 dark:text-white">
                  {statisticsReport.trends.weekly_verification_rate}%
                </div>
                <p className="text-sm text-zinc-500 dark:text-zinc-400">
                  {t('emailVerification.admin.analytics.weeklyRate')}
                </p>
              </div>
              <div className="text-center">
                <div className="text-2xl font-bold text-emerald-600">
                  {statisticsReport.trends.monthly_verification_rate}%
                </div>
                <p className="text-sm text-zinc-500 dark:text-zinc-400">
                  {t('emailVerification.admin.analytics.monthlyRate')}
                </p>
              </div>
              <div className="text-center">
                <Badge
                  variant={
                    statisticsReport.trends.rate_trend === 'improving'
                      ? 'default'
                      : 'destructive'
                  }
                  className="text-sm"
                >
                  {statisticsReport.trends.rate_trend === 'improving'
                    ? `↗️ ${t('emailVerification.admin.analytics.improving')}`
                    : `↘️ ${t('emailVerification.admin.analytics.declining')}`}
                </Badge>
                <p className="mt-1 text-sm text-zinc-500 dark:text-zinc-400">
                  {t('emailVerification.admin.analytics.trend')}
                </p>
              </div>
            </div>
          </CardContent>
        </Card>
      )}
    </div>
  )

  const renderMaintenanceTab = () => (
    <div className="space-y-6">
      <Card>
        <CardHeader>
          <CardTitle className="flex items-center">
            <RefreshCw className="mr-2 h-5 w-5" />
            {t('emailVerification.admin.maintenance.operations')}
          </CardTitle>
          <CardDescription>
            {t('emailVerification.admin.maintenance.adminTasks')}
          </CardDescription>
        </CardHeader>
        <CardContent className="space-y-4">
          <ItemGroup className="flex items-center justify-between">
            <div>
              <h3 className="font-medium">
                {t('emailVerification.admin.maintenance.cleanupExpired')}
              </h3>
              <p className="text-sm text-zinc-500 dark:text-zinc-400">
                {t('emailVerification.admin.maintenance.cleanupDesc')}
              </p>
            </div>
            <Button
              onClick={handleCleanupTokens}
              disabled={loading}
              variant="outline"
            >
              <Trash2 className="mr-2 h-4 w-4" />
              {t('emailVerification.admin.maintenance.runCleanup')}
            </Button>
          </ItemGroup>

          <ItemGroup className="flex items-center justify-between">
            <div>
              <h3 className="font-medium">
                {t('emailVerification.admin.maintenance.sendReminders')}
              </h3>
              <p className="text-sm text-zinc-500 dark:text-zinc-400">
                {t('emailVerification.admin.maintenance.remindersDesc')}
              </p>
            </div>
            <Button
              onClick={handleSendReminders}
              disabled={loading}
              variant="outline"
            >
              <Send className="mr-2 h-4 w-4" />
              {t('emailVerification.admin.maintenance.sendRemindersBtn')}
            </Button>
          </ItemGroup>

          <ItemGroup className="flex items-center justify-between">
            <div>
              <h3 className="font-medium">
                {t('emailVerification.admin.maintenance.refreshData')}
              </h3>
              <p className="text-sm text-zinc-500 dark:text-zinc-400">
                {t('emailVerification.admin.maintenance.refreshDesc')}
              </p>
            </div>
            <Button
              onClick={loadInitialData}
              disabled={loading}
              variant="outline"
            >
              <RefreshCw className="mr-2 h-4 w-4" />
              {t('emailVerification.admin.maintenance.refresh')}
            </Button>
          </ItemGroup>
        </CardContent>
      </Card>
    </div>
  )

  return (
    <div className="min-h-screen bg-zinc-50 p-6">
      <div className="mx-auto max-w-7xl">
        {/* Header */}
        <div className="mb-8">
          <h1 className="text-3xl font-bold tracking-tight text-zinc-900 dark:text-white">
            {t('emailVerification.admin.title')}
          </h1>
          <p className="mt-2 text-zinc-600 dark:text-zinc-400">
            {t('emailVerification.admin.description')}
          </p>
        </div>

        {/* Status Messages */}
        {error && (
          <Alert variant="error" className="mb-6">
            <p className="text-sm text-red-800 dark:text-red-200">{error}</p>
          </Alert>
        )}

        {success && (
          <Alert variant="success" className="mb-6">
            <p className="text-sm text-emerald-800 dark:text-emerald-200">
              {success}
            </p>
          </Alert>
        )}

        {/* Tab Navigation */}
        <div className="mb-6 inline-flex max-w-full items-center gap-0.5 overflow-x-auto rounded-full bg-zinc-100 p-0.5 dark:bg-zinc-800">
          {[
            {
              key: 'overview',
              label: t('emailVerification.admin.tabs.overview'),
              icon: Activity,
            },
            {
              key: 'users',
              label: t('emailVerification.admin.tabs.users'),
              icon: Users,
            },
            {
              key: 'analytics',
              label: t('emailVerification.admin.tabs.analytics'),
              icon: BarChart3,
            },
            {
              key: 'maintenance',
              label: t('emailVerification.admin.tabs.maintenance'),
              icon: RefreshCw,
            },
          ].map(({ key, label, icon: Icon }) => (
            <button
              key={key}
              onClick={() => setActiveTab(key as any)}
              className={`flex h-7 items-center rounded-full px-3 text-sm font-medium whitespace-nowrap transition-colors ${
                activeTab === key
                  ? 'bg-white text-zinc-900 shadow-sm dark:bg-zinc-700 dark:text-white'
                  : 'text-zinc-600 hover:text-zinc-900 dark:text-zinc-400 dark:hover:text-white'
              } focus:outline-none focus-visible:ring-2 focus-visible:ring-emerald-500 focus-visible:ring-offset-2 dark:focus-visible:ring-offset-zinc-900`}
            >
              <Icon className="mr-2 h-4 w-4" />
              {label}
            </button>
          ))}
        </div>

        {/* Tab Content */}
        {loading && (
          <div className="flex items-center justify-center py-12">
            <RefreshCw className="mr-2 h-6 w-6 animate-spin" />
            <span>{t('emailVerification.admin.maintenance.loading')}</span>
          </div>
        )}

        {!loading && (
          <>
            {activeTab === 'overview' && renderOverviewTab()}
            {activeTab === 'users' && renderUsersTab()}
            {activeTab === 'analytics' && renderAnalyticsTab()}
            {activeTab === 'maintenance' && renderMaintenanceTab()}
          </>
        )}
      </div>
    </div>
  )
}
