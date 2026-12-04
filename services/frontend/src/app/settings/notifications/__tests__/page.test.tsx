/**
 * Unit tests for Notification Settings page
 * @jest-environment jsdom
 */

import { useAuth } from '@/contexts/AuthContext'
import { useI18n } from '@/contexts/I18nContext'
import { api } from '@/lib/api'
import '@testing-library/jest-dom'
import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import NotificationSettingsPage from '../page'

// Mock API
jest.mock('@/lib/api', () => ({
  api: {
    getNotificationPreferences: jest.fn(),
    updateNotificationPreferences: jest.fn(),
    notifications: {
      getEmailStatus: jest.fn(),
      sendTestEmail: jest.fn(),
    },
  },
}))

// Mock shared components
jest.mock('@/components/shared/Breadcrumb', () => ({
  Breadcrumb: ({ items }: any) => (
    <div data-testid="breadcrumb">
      {items.map((item: any, index: number) => (
        <span key={index}>{item.label}</span>
      ))}
    </div>
  ),
}))

jest.mock('@/components/shared/Button', () => ({
  Button: ({
    children,
    onClick,
    disabled,
    className,
    variant,
    ...props
  }: any) => (
    <button
      onClick={onClick}
      disabled={disabled}
      className={className}
      data-variant={variant}
      {...props}
    >
      {children}
    </button>
  ),
}))

jest.mock('@/components/shared/ResponsiveContainer', () => ({
  ResponsiveContainer: ({ children }: any) => <div>{children}</div>,
}))

// Mock icons
jest.mock('@heroicons/react/24/outline', () => ({
  ArrowPathIcon: ({ className }: any) => (
    <div className={className}>ArrowPathIcon</div>
  ),
  ArrowUturnLeftIcon: ({ className }: any) => (
    <div className={className}>ArrowUturnLeftIcon</div>
  ),
  BellIcon: ({ className }: any) => <div className={className}>BellIcon</div>,
  CheckCircleIcon: ({ className }: any) => (
    <div className={className}>CheckCircleIcon</div>
  ),
  ClockIcon: ({ className }: any) => <div className={className}>ClockIcon</div>,
  EnvelopeIcon: ({ className }: any) => (
    <div className={className}>EnvelopeIcon</div>
  ),
  ExclamationTriangleIcon: ({ className }: any) => (
    <div className={className}>ExclamationTriangleIcon</div>
  ),
  GlobeAltIcon: ({ className }: any) => (
    <div className={className}>GlobeAltIcon</div>
  ),
  InformationCircleIcon: ({ className }: any) => (
    <div className={className}>InformationCircleIcon</div>
  ),
  UserPlusIcon: ({ className }: any) => (
    <div className={className}>UserPlusIcon</div>
  ),
  XCircleIcon: ({ className }: any) => (
    <div className={className}>XCircleIcon</div>
  ),
}))

const mockUser = {
  id: '1',
  username: 'testuser',
  email: 'test@example.com',
  name: 'Test User',
  is_superadmin: false,
  is_active: true,
  created_at: '2025-01-01T00:00:00Z',
  updated_at: '2025-01-01T00:00:00Z',
}

const mockTranslations = {
  'settings.notifications.title': 'Notification Settings',
  'settings.notifications.subtitle': 'Manage your notification preferences',
  'settings.notifications.types.projectCreated': 'Project Created',
  'settings.notifications.types.projectCreatedDesc':
    'Receive notifications when new projects are created',
  'settings.notifications.types.projectUpdated': 'Project Updated',
  'settings.notifications.types.projectUpdatedDesc':
    'Receive notifications when projects are updated',
  'settings.notifications.types.projectShared': 'Project Shared',
  'settings.notifications.types.projectSharedDesc':
    'Receive notifications when projects are shared',
  'settings.notifications.types.evaluationCompleted': 'Evaluation Completed',
  'settings.notifications.types.evaluationCompletedDesc':
    'Receive notifications when evaluations complete',
  'settings.notifications.types.evaluationFailed': 'Evaluation Failed',
  'settings.notifications.types.evaluationFailedDesc':
    'Receive notifications when evaluations fail',
  'settings.notifications.types.evaluationReceivedHuman': 'New human grading',
  'settings.notifications.types.evaluationReceivedImmediate':
    'AI grading ready',
  'settings.notifications.types.evaluationReceivedBatch': 'New evaluation run',
  'settings.notifications.types.evaluationReleased': 'Released grading',
  'settings.notifications.types.peerFeedbackReceived': 'Peer feedback',
  'settings.notifications.types.dataUploadCompleted': 'Data Upload Completed',
  'settings.notifications.types.dataUploadCompletedDesc':
    'Receive notifications when data uploads complete',
  'settings.notifications.types.llmGenerationCompleted':
    'LLM Generation Completed',
  'settings.notifications.types.llmGenerationCompletedDesc':
    'Receive notifications when LLM generations complete',
  'settings.notifications.types.annotationCompleted': 'Annotation Completed',
  'settings.notifications.types.annotationCompletedDesc':
    'Receive notifications when annotations are completed',
  'settings.notifications.types.annotationAssigned': 'Annotation Assigned',
  'settings.notifications.types.annotationAssignedDesc':
    'Receive notifications when annotations are assigned',
  'settings.notifications.types.orgInvitationSent':
    'Organization Invitation Sent',
  'settings.notifications.types.orgInvitationSentDesc':
    'Receive notifications when invitations are sent',
  'settings.notifications.types.orgInvitationAccepted':
    'Organization Invitation Accepted',
  'settings.notifications.types.orgInvitationAcceptedDesc':
    'Receive notifications when invitations are accepted',
  'settings.notifications.types.memberJoined': 'Member Joined',
  'settings.notifications.types.memberJoinedDesc':
    'Receive notifications when members join',
  'settings.notifications.types.systemAlert': 'System Alert',
  'settings.notifications.types.systemAlertDesc': 'Receive system alerts',
  'settings.notifications.types.errorOccurred': 'Error Occurred',
  'settings.notifications.types.errorOccurredDesc':
    'Receive notifications when errors occur',
  'settings.notifications.categories.projects': 'Projects',
  'settings.notifications.categories.evaluations': 'Evaluations',
  'settings.notifications.categories.data': 'Data',
  'settings.notifications.categories.llm': 'LLM',
  'settings.notifications.categories.annotation': 'Annotation',
  'settings.notifications.categories.organization': 'Organization',
  'settings.notifications.categories.system': 'System',
  'settings.notifications.email.available': 'Email notifications available',
  'settings.notifications.email.configured': 'Email service is configured',
  'settings.notifications.email.configuredDesc':
    'You can enable email notifications',
  'settings.notifications.email.notConfigured': 'Email not configured',
  'settings.notifications.email.notConfiguredDesc':
    'Email service is not configured',
  'settings.notifications.ui.loading': 'Loading...',
  'settings.notifications.ui.saving': 'Saving...',
  'settings.notifications.ui.sending': 'Sending...',
  'settings.notifications.ui.notificationType': 'Notification Type',
  'settings.notifications.ui.enabled': 'Enabled',
  'settings.notifications.ui.inApp': 'In-App',
  'settings.notifications.ui.email': 'Email',
  'settings.notifications.ui.disableAll': 'Disable All',
  'settings.notifications.ui.enableAll': 'Enable All',
  'settings.notifications.ui.savePreferences': 'Save Preferences',
  'settings.notifications.ui.sendTestEmail': 'Send Test Email',
  'settings.notifications.ui.authRequired': 'Authentication Required',
  'settings.notifications.ui.authRequiredDesc':
    'Please log in to access notification settings',
  'settings.notifications.ui.enabledCount':
    '{enabled} of {total} notification types enabled',
  'settings.notifications.ui.preferencesSaved':
    'Notification preferences saved successfully!',
  'settings.notifications.ui.saveFailed':
    'Failed to save notification preferences',
  'settings.notifications.ui.loadFailed':
    'Failed to load notification preferences',
  'settings.notifications.ui.initFailed':
    'Failed to initialize notification settings',
  'settings.notifications.breadcrumb.settings': 'Settings',
  'settings.notifications.breadcrumb.notifications': 'Notifications',
  'settings.notifications.help.title': 'About Notifications',
  'settings.notifications.help.inAppTitle': 'In-app notifications',
  'settings.notifications.help.inAppDesc':
    "appear in the notification bell and on the notifications page. You'll see them in real-time while using BenGER.",
  'settings.notifications.help.emailTitle': 'Email notifications',
  'settings.notifications.help.emailDescBefore': 'are sent to',
  'settings.notifications.help.emailDescAfter':
    'You can send a test email to verify your settings are working.',
  'settings.notifications.help.roleBasedDesc':
    "Notifications are sent based on your role and organization membership. You'll only receive notifications for tasks and organizations you have access to.",
  'settings.notifications.help.preferencesDesc':
    'Changes to your notification preferences are saved immediately and apply to all future notifications.',
  'settings.notifications.timezone.utc': 'UTC',
}

const mockT = (key: string, params?: Record<string, any>) => {
  let translation =
    mockTranslations[key as keyof typeof mockTranslations] || key
  if (params) {
    Object.entries(params).forEach(([k, v]) => {
      translation = translation.replace(
        new RegExp(`\\{${k}\\}`, 'g'),
        String(v),
      )
    })
  }
  return translation
}

const mockEmailStatus = {
  available: true,
  configured: true,
  message: 'Email service is configured',
}

const mockPreferences = {
  project_created: { enabled: true, in_app: true, email: false },
  project_updated: { enabled: true, in_app: true, email: true },
  project_shared: { enabled: false, in_app: false, email: false },
  evaluation_completed: { enabled: true, in_app: true, email: false },
  annotation_assigned: { enabled: true, in_app: true, email: false },
}

jest.mock('@/contexts/AuthContext', () => {
  const mockUseAuth = jest.fn()
  return {
    useAuth: mockUseAuth,
    AuthProvider: ({ children }: any) => children,
  }
})

jest.mock('@/contexts/I18nContext', () => {
  const mockUseI18n = jest.fn()
  return {
    useI18n: mockUseI18n,
    I18nProvider: ({ children }: any) => children,
  }
})

const mockUiMode = jest.fn(() => 'expert')
jest.mock('@/hooks/useResolvedUiMode', () => ({
  useResolvedUiMode: () => mockUiMode(),
}))

describe('NotificationSettingsPage', () => {
  beforeEach(() => {
    jest.clearAllMocks()

    // Reset all mocks to default values
    mockUiMode.mockReturnValue('expert')

    // Mock auth context
    ;(useAuth as jest.Mock).mockReturnValue({
      user: mockUser,
    })

    // Mock i18n context
    ;(useI18n as jest.Mock).mockReturnValue({
      t: mockT,
      changeLanguage: jest.fn(),
      currentLanguage: 'en',
    })

    // Mock API responses
    ;(api.getNotificationPreferences as jest.Mock).mockResolvedValue(
      mockPreferences,
    )
    ;(api.notifications.getEmailStatus as jest.Mock).mockResolvedValue(
      mockEmailStatus,
    )
    ;(api.updateNotificationPreferences as jest.Mock).mockResolvedValue({})
    ;(api.notifications.sendTestEmail as jest.Mock).mockResolvedValue({
      message: 'Test email sent successfully!',
    })
  })

  describe('Grading notifications', () => {
    // GET /preferences returns every type with its server default.
    const gradingDefaults = {
      evaluation_received_human: { enabled: true, in_app: true, email: true },
      evaluation_received_immediate: {
        enabled: false,
        in_app: false,
        email: false,
      },
      evaluation_received_batch: {
        enabled: false,
        in_app: false,
        email: false,
      },
      evaluation_released: { enabled: true, in_app: true, email: true },
      peer_feedback_received: { enabled: true, in_app: true, email: true },
    }

    beforeEach(() => {
      ;(api.getNotificationPreferences as jest.Mock).mockResolvedValue({
        ...mockPreferences,
        ...gradingDefaults,
      })
    })

    it('lists the grading types next to the expert types', async () => {
      render(<NotificationSettingsPage />)

      await waitFor(() => {
        expect(screen.getByText('New human grading')).toBeInTheDocument()
      })
      expect(screen.getByText('AI grading ready')).toBeInTheDocument()
      expect(screen.getByText('New evaluation run')).toBeInTheDocument()
      expect(screen.getByText('Released grading')).toBeInTheDocument()
      expect(screen.getByText('Peer feedback')).toBeInTheDocument()
      expect(screen.getByText('Project Created')).toBeInTheDocument()
    })

    it('shows only the own-submission types in the student shell', async () => {
      mockUiMode.mockReturnValue('student')
      render(<NotificationSettingsPage />)

      await waitFor(() => {
        expect(screen.getByText('New human grading')).toBeInTheDocument()
      })
      expect(
        screen.getByTestId(
          'settings-notification-toggle-evaluation_received_immediate',
        ),
      ).toBeInTheDocument()
      expect(
        screen.getByTestId(
          'settings-notification-toggle-evaluation_received_batch',
        ),
      ).toBeInTheDocument()
      expect(
        screen.getByTestId('settings-notification-toggle-evaluation_released'),
      ).toBeInTheDocument()
      expect(
        screen.getByTestId(
          'settings-notification-toggle-peer_feedback_received',
        ),
      ).toBeInTheDocument()
      // A returned submission concerns the student's own work too.
      expect(
        screen.getByTestId('settings-notification-toggle-submission_returned'),
      ).toBeInTheDocument()
      expect(screen.queryByText('Project Created')).not.toBeInTheDocument()
      expect(
        screen.queryByTestId('settings-notification-toggle-project_created'),
      ).not.toBeInTheDocument()
      // Human gradings, teacher releases, peer feedback and returned
      // submissions are on by default.
      expect(
        screen.getByText('4 of 6 notification types enabled'),
      ).toBeInTheDocument()
    })

    it('turning on an AI grading type saves it with in-app on', async () => {
      const user = userEvent.setup()
      render(<NotificationSettingsPage />)

      await waitFor(() => {
        expect(
          screen.getByTestId(
            'settings-notification-toggle-evaluation_received_immediate',
          ),
        ).toBeInTheDocument()
      })
      await user.click(
        screen.getByTestId(
          'settings-notification-toggle-evaluation_received_immediate',
        ),
      )
      await user.click(screen.getByText('Save Preferences'))

      await waitFor(() => {
        expect(api.updateNotificationPreferences).toHaveBeenCalledWith(
          expect.objectContaining({
            evaluation_received_immediate: {
              enabled: true,
              in_app: true,
              email: false,
            },
            evaluation_received_human:
              gradingDefaults.evaluation_received_human,
          }),
        )
      })
    })

    it('a student keeps peer feedback in the app but turns its email off', async () => {
      const user = userEvent.setup()
      mockUiMode.mockReturnValue('student')
      render(<NotificationSettingsPage />)

      await waitFor(() => {
        expect(
          screen.getByTestId(
            'settings-notification-email-peer_feedback_received',
          ),
        ).toBeInTheDocument()
      })
      await user.click(
        screen.getByTestId(
          'settings-notification-email-peer_feedback_received',
        ),
      )
      await user.click(screen.getByText('Save Preferences'))

      await waitFor(() => {
        expect(api.updateNotificationPreferences).toHaveBeenCalledWith(
          expect.objectContaining({
            peer_feedback_received: {
              enabled: true,
              in_app: true,
              email: false,
            },
          }),
        )
      })
    })

    it('a student switches the release notice off on both channels', async () => {
      const user = userEvent.setup()
      mockUiMode.mockReturnValue('student')
      render(<NotificationSettingsPage />)

      await waitFor(() => {
        expect(
          screen.getByTestId(
            'settings-notification-toggle-evaluation_released',
          ),
        ).toBeInTheDocument()
      })
      await user.click(
        screen.getByTestId('settings-notification-toggle-evaluation_released'),
      )
      await user.click(screen.getByText('Save Preferences'))

      await waitFor(() => {
        expect(api.updateNotificationPreferences).toHaveBeenCalledWith(
          expect.objectContaining({
            evaluation_released: expect.objectContaining({ enabled: false }),
          }),
        )
      })
    })

    it('Disable All in the student shell keeps the hidden expert preferences', async () => {
      const user = userEvent.setup()
      mockUiMode.mockReturnValue('student')
      render(<NotificationSettingsPage />)

      await waitFor(() => {
        expect(
          screen.getByTestId('settings-disable-all-notifications-button'),
        ).toBeInTheDocument()
      })
      await user.click(
        screen.getByTestId('settings-disable-all-notifications-button'),
      )
      await user.click(screen.getByText('Save Preferences'))

      const off = { enabled: false, in_app: false, email: false }
      await waitFor(() => {
        expect(api.updateNotificationPreferences).toHaveBeenCalledWith(
          expect.objectContaining({
            project_created: mockPreferences.project_created,
            project_updated: mockPreferences.project_updated,
            evaluation_received_human: off,
            evaluation_received_immediate: off,
            evaluation_received_batch: off,
            evaluation_released: off,
            peer_feedback_received: off,
          }),
        )
      })
    })
  })

  describe('Page Rendering', () => {
    it('renders the page with title and subtitle', async () => {
      render(<NotificationSettingsPage />)

      await waitFor(() => {
        expect(screen.getByText('Notification Settings')).toBeInTheDocument()
        expect(
          screen.getByText('Manage your notification preferences'),
        ).toBeInTheDocument()
      })
    })

    it('renders breadcrumb navigation', async () => {
      render(<NotificationSettingsPage />)

      await waitFor(() => {
        const breadcrumb = screen.getByTestId('breadcrumb')
        expect(breadcrumb).toBeInTheDocument()
        expect(within(breadcrumb).getByText('Settings')).toBeInTheDocument()
        expect(
          within(breadcrumb).getByText('Notifications'),
        ).toBeInTheDocument()
      })
    })

    it('shows loading state initially', () => {
      render(<NotificationSettingsPage />)

      expect(screen.getByText('Loading...')).toBeInTheDocument()
    })

    it('loads and displays notification preferences', async () => {
      render(<NotificationSettingsPage />)

      await waitFor(() => {
        expect(screen.getByText('Project Created')).toBeInTheDocument()
        expect(screen.getByText('Project Updated')).toBeInTheDocument()
      })

      expect(api.getNotificationPreferences).toHaveBeenCalled()
    })

    it('requires authentication to view settings', async () => {
      ;(useAuth as jest.Mock).mockReturnValue({ user: null })

      render(<NotificationSettingsPage />)

      await waitFor(() => {
        expect(screen.getByText('Authentication Required')).toBeInTheDocument()
        expect(
          screen.getByText('Please log in to access notification settings'),
        ).toBeInTheDocument()
      })
    })

    it('handles translation loading', async () => {
      ;(useI18n as jest.Mock).mockReturnValue({
        t: null,
        changeLanguage: jest.fn(),
        currentLanguage: 'en',
      })

      render(<NotificationSettingsPage />)

      await waitFor(() => {
        // Without t() the page falls back to translate() (default locale).
        expect(
          screen.getByText('Übersetzungen werden geladen...'),
        ).toBeInTheDocument()
      })
    })
  })

  describe('Notification Preferences Display', () => {
    it('displays all notification types', async () => {
      render(<NotificationSettingsPage />)

      await waitFor(() => {
        expect(screen.getByText('Project Created')).toBeInTheDocument()
        expect(screen.getByText('Project Updated')).toBeInTheDocument()
        expect(screen.getByText('Annotation Assigned')).toBeInTheDocument()
        expect(screen.getByText('Evaluation Completed')).toBeInTheDocument()
      })
    })

    it('displays notification descriptions', async () => {
      render(<NotificationSettingsPage />)

      await waitFor(() => {
        expect(
          screen.getByText(
            'Receive notifications when new projects are created',
          ),
        ).toBeInTheDocument()
        expect(
          screen.getByText('Receive notifications when projects are updated'),
        ).toBeInTheDocument()
      })
    })

    it('displays category badges', async () => {
      render(<NotificationSettingsPage />)

      await waitFor(() => {
        const projectsElements = screen.getAllByText('Projects')
        expect(projectsElements.length).toBeGreaterThan(0)
        const annotationElements = screen.getAllByText('Annotation')
        expect(annotationElements.length).toBeGreaterThan(0)
      })
    })

    it('shows correct toggle states for enabled notifications', async () => {
      render(<NotificationSettingsPage />)

      await waitFor(() => {
        const projectCreatedToggle = screen.getByTestId(
          'settings-notification-toggle-project_created',
        )
        expect(projectCreatedToggle).toHaveClass('bg-emerald-600')
      })
    })

    it('shows correct toggle states for disabled notifications', async () => {
      render(<NotificationSettingsPage />)

      await waitFor(() => {
        const projectSharedToggle = screen.getByTestId(
          'settings-notification-toggle-project_shared',
        )
        expect(projectSharedToggle).not.toHaveClass('bg-emerald-600')
      })
    })
  })

  describe('Toggle Email Notifications', () => {
    it('toggles email notifications on', async () => {
      const user = userEvent.setup()
      render(<NotificationSettingsPage />)

      await waitFor(() => {
        expect(screen.getByText('Project Created')).toBeInTheDocument()
      })

      const emailToggle = screen.getByTestId(
        'settings-notification-email-project_created',
      )
      await user.click(emailToggle)

      await waitFor(() => {
        expect(emailToggle).toHaveClass('bg-emerald-600')
      })
    })

    it('toggles email notifications off', async () => {
      const user = userEvent.setup()
      render(<NotificationSettingsPage />)

      await waitFor(() => {
        expect(screen.getByText('Project Updated')).toBeInTheDocument()
      })

      const emailToggle = screen.getByTestId(
        'settings-notification-email-project_updated',
      )
      await user.click(emailToggle)

      await waitFor(() => {
        expect(emailToggle).not.toHaveClass('bg-emerald-600')
      })
    })

    it('disables email toggle when email is not configured', async () => {
      ;(api.notifications.getEmailStatus as jest.Mock).mockResolvedValue({
        available: false,
        configured: false,
        message: 'Email service not configured',
      })

      render(<NotificationSettingsPage />)

      await waitFor(() => {
        const emailToggle = screen.getByTestId(
          'settings-notification-email-project_created',
        )
        expect(emailToggle).toBeDisabled()
      })
    })

    it('disables email toggle when main toggle is off', async () => {
      render(<NotificationSettingsPage />)

      await waitFor(() => {
        const emailToggle = screen.getByTestId(
          'settings-notification-email-project_shared',
        )
        expect(emailToggle).toBeDisabled()
      })
    })
  })

  describe('Toggle In-App Notifications', () => {
    it('toggles in-app notifications on', async () => {
      const user = userEvent.setup()
      render(<NotificationSettingsPage />)

      await waitFor(() => {
        expect(screen.getByText('Project Created')).toBeInTheDocument()
      })

      // Toggle in-app off first
      const inAppToggle = screen.getByTestId(
        'settings-notification-inapp-project_created',
      )
      await user.click(inAppToggle)

      await waitFor(() => {
        expect(inAppToggle).not.toHaveClass('bg-emerald-600')
      })

      // Then toggle it back on
      await user.click(inAppToggle)

      await waitFor(() => {
        expect(inAppToggle).toHaveClass('bg-emerald-600')
      })
    })

    it('toggles in-app notifications off', async () => {
      const user = userEvent.setup()
      render(<NotificationSettingsPage />)

      await waitFor(() => {
        expect(screen.getByText('Project Created')).toBeInTheDocument()
      })

      const inAppToggle = screen.getByTestId(
        'settings-notification-inapp-project_created',
      )
      await user.click(inAppToggle)

      await waitFor(() => {
        expect(inAppToggle).not.toHaveClass('bg-emerald-600')
      })
    })

    it('disables in-app toggle when main toggle is off', async () => {
      render(<NotificationSettingsPage />)

      await waitFor(() => {
        const inAppToggle = screen.getByTestId(
          'settings-notification-inapp-project_shared',
        )
        expect(inAppToggle).toBeDisabled()
      })
    })
  })

  describe('Toggle Main Notification Switch', () => {
    it('enables notification type', async () => {
      const user = userEvent.setup()
      render(<NotificationSettingsPage />)

      await waitFor(() => {
        expect(screen.getByText('Project Shared')).toBeInTheDocument()
      })

      const mainToggle = screen.getByTestId(
        'settings-notification-toggle-project_shared',
      )

      // Verify it starts disabled
      expect(mainToggle).not.toHaveClass('bg-emerald-600')

      await user.click(mainToggle)

      // After clicking, it should be enabled
      expect(mainToggle).toHaveClass('bg-emerald-600')
    })

    it('disables notification type', async () => {
      const user = userEvent.setup()
      render(<NotificationSettingsPage />)

      await waitFor(() => {
        expect(screen.getByText('Project Created')).toBeInTheDocument()
      })

      const mainToggle = screen.getByTestId(
        'settings-notification-toggle-project_created',
      )

      // Verify it starts enabled
      expect(mainToggle).toHaveClass('bg-emerald-600')

      await user.click(mainToggle)

      // After clicking, it should be disabled
      expect(mainToggle).not.toHaveClass('bg-emerald-600')
    })

    it('disables in-app and email when main toggle is disabled', async () => {
      const user = userEvent.setup()
      render(<NotificationSettingsPage />)

      await waitFor(() => {
        expect(screen.getByText('Project Created')).toBeInTheDocument()
      })

      const mainToggle = screen.getByTestId(
        'settings-notification-toggle-project_created',
      )
      await user.click(mainToggle)

      await waitFor(() => {
        const inAppToggle = screen.getByTestId(
          'settings-notification-inapp-project_created',
        )
        const emailToggle = screen.getByTestId(
          'settings-notification-email-project_created',
        )
        expect(inAppToggle).toBeDisabled()
        expect(emailToggle).toBeDisabled()
      })
    })
  })

  describe('Save Settings', () => {
    it('saves notification preferences successfully', async () => {
      const user = userEvent.setup()
      render(<NotificationSettingsPage />)

      await waitFor(() => {
        expect(
          screen.getByTestId('settings-save-notifications-button'),
        ).toBeInTheDocument()
      })

      const saveButton = screen.getByTestId(
        'settings-save-notifications-button',
      )
      await user.click(saveButton)

      await waitFor(() => {
        expect(api.updateNotificationPreferences).toHaveBeenCalled()
        expect(
          screen.getByText('Notification preferences saved successfully!'),
        ).toBeInTheDocument()
      })
    })

    it('shows saving state during save', async () => {
      const user = userEvent.setup()
      // The save stays pending until the test has seen the saving state; a
      // timer-resolved save could finish before the assertion on a loaded
      // runner.
      let finishSave: (value?: unknown) => void = () => {}
      ;(api.updateNotificationPreferences as jest.Mock).mockImplementation(
        () =>
          new Promise((resolve) => {
            finishSave = resolve
          }),
      )

      render(<NotificationSettingsPage />)

      await waitFor(() => {
        expect(
          screen.getByTestId('settings-save-notifications-button'),
        ).toBeInTheDocument()
      })

      const saveButton = screen.getByTestId(
        'settings-save-notifications-button',
      )
      await user.click(saveButton)

      expect(screen.getByText('Saving...')).toBeInTheDocument()
      expect(saveButton).toBeDisabled()

      finishSave()
      await waitFor(() => expect(saveButton).not.toBeDisabled())
    })

    it('handles save error', async () => {
      const user = userEvent.setup()
      ;(api.updateNotificationPreferences as jest.Mock).mockRejectedValue(
        new Error('Failed to save'),
      )

      render(<NotificationSettingsPage />)

      await waitFor(() => {
        expect(
          screen.getByTestId('settings-save-notifications-button'),
        ).toBeInTheDocument()
      })

      const saveButton = screen.getByTestId(
        'settings-save-notifications-button',
      )
      await user.click(saveButton)

      await waitFor(() => {
        expect(
          screen.getByText('Failed to save notification preferences'),
        ).toBeInTheDocument()
      })
    })

    it('sends per-channel preferences object when saving', async () => {
      const user = userEvent.setup()
      render(<NotificationSettingsPage />)

      await waitFor(() => {
        expect(
          screen.getByTestId('settings-save-notifications-button'),
        ).toBeInTheDocument()
      })

      const saveButton = screen.getByTestId(
        'settings-save-notifications-button',
      )
      await user.click(saveButton)

      await waitFor(() => {
        expect(api.updateNotificationPreferences).toHaveBeenCalledWith(
          expect.objectContaining({
            project_created: { enabled: true, in_app: true, email: false },
            project_updated: { enabled: true, in_app: true, email: true },
            project_shared: { enabled: false, in_app: false, email: false },
          }),
        )
      })
    })
  })

  describe('Bulk Actions', () => {
    it('disables all notifications', async () => {
      const user = userEvent.setup()
      render(<NotificationSettingsPage />)

      await waitFor(() => {
        expect(
          screen.getByTestId('settings-disable-all-notifications-button'),
        ).toBeInTheDocument()
      })

      const disableAllButton = screen.getByTestId(
        'settings-disable-all-notifications-button',
      )
      await user.click(disableAllButton)

      await waitFor(() => {
        const projectCreatedToggle = screen.getByTestId(
          'settings-notification-toggle-project_created',
        )
        expect(projectCreatedToggle).not.toHaveClass('bg-emerald-600')
      })
    })

    it('enables all notifications', async () => {
      const user = userEvent.setup()
      render(<NotificationSettingsPage />)

      await waitFor(() => {
        expect(
          screen.getByTestId('settings-enable-all-notifications-button'),
        ).toBeInTheDocument()
      })

      const enableAllButton = screen.getByTestId(
        'settings-enable-all-notifications-button',
      )
      await user.click(enableAllButton)

      await waitFor(() => {
        const projectSharedToggle = screen.getByTestId(
          'settings-notification-toggle-project_shared',
        )
        expect(projectSharedToggle).toHaveClass('bg-emerald-600')
      })
    })

    it('shows count of enabled notifications', async () => {
      render(<NotificationSettingsPage />)

      await waitFor(() => {
        expect(
          screen.getByText(/of.*notification types enabled/),
        ).toBeInTheDocument()
      })
    })
  })

  describe('Error Handling', () => {
    it('handles API error when loading preferences', async () => {
      ;(api.getNotificationPreferences as jest.Mock).mockRejectedValue(
        new Error('Failed to load preferences'),
      )

      render(<NotificationSettingsPage />)

      await waitFor(() => {
        expect(
          screen.getByText('Failed to load notification preferences'),
        ).toBeInTheDocument()
      })
    })

    it('handles translation loading error', async () => {
      ;(useI18n as jest.Mock).mockReturnValue({
        t: () => {
          throw new Error('Translation error')
        },
        changeLanguage: jest.fn(),
        currentLanguage: 'en',
      })

      render(<NotificationSettingsPage />)

      await waitFor(() => {
        expect(
          screen.getByText('Error loading notification settings'),
        ).toBeInTheDocument()
      })
    })

    it('shows reload button on configuration error', async () => {
      ;(useI18n as jest.Mock).mockReturnValue({
        t: () => {
          throw new Error('Translation error')
        },
        changeLanguage: jest.fn(),
        currentLanguage: 'en',
      })

      render(<NotificationSettingsPage />)

      await waitFor(() => {
        expect(screen.getByText('Reload Page')).toBeInTheDocument()
        expect(
          screen.getByText('Error loading notification settings'),
        ).toBeInTheDocument()
      })

      // Verify the button exists and can be interacted with
      const reloadButton = screen.getByText('Reload Page')
      expect(reloadButton).toBeInTheDocument()
    })

    it('handles email status loading failure gracefully', async () => {
      ;(api.notifications.getEmailStatus as jest.Mock).mockRejectedValue(
        new Error('Failed to load email status'),
      )

      render(<NotificationSettingsPage />)

      await waitFor(() => {
        // Should still load preferences even if email status fails
        expect(screen.getByText('Project Created')).toBeInTheDocument()
      })
    })

    it('clears success message after timeout', async () => {
      jest.useFakeTimers()
      const user = userEvent.setup({ delay: null })

      render(<NotificationSettingsPage />)

      await waitFor(() => {
        expect(
          screen.getByTestId('settings-save-notifications-button'),
        ).toBeInTheDocument()
      })

      const saveButton = screen.getByTestId(
        'settings-save-notifications-button',
      )
      await user.click(saveButton)

      await waitFor(() => {
        expect(
          screen.getByText('Notification preferences saved successfully!'),
        ).toBeInTheDocument()
      })

      jest.advanceTimersByTime(3000)

      await waitFor(() => {
        expect(
          screen.queryByText('Notification preferences saved successfully!'),
        ).not.toBeInTheDocument()
      })

      jest.useRealTimers()
    })
  })

  describe('Notification Type Display', () => {
    it('shows all notification types including evaluations', async () => {
      render(<NotificationSettingsPage />)

      await waitFor(() => {
        expect(screen.getByText('Evaluation Completed')).toBeInTheDocument()
        expect(screen.getByText('Evaluation Failed')).toBeInTheDocument()
      })
    })

    it('shows all notification types including generation', async () => {
      render(<NotificationSettingsPage />)

      await waitFor(() => {
        expect(screen.getByText('LLM Generation Completed')).toBeInTheDocument()
      })
    })

    it('shows all notification types including data upload', async () => {
      render(<NotificationSettingsPage />)

      await waitFor(() => {
        expect(screen.getByText('Data Upload Completed')).toBeInTheDocument()
      })
    })

    it('shows all notification types', async () => {
      render(<NotificationSettingsPage />)

      await waitFor(() => {
        expect(screen.getByText('Project Created')).toBeInTheDocument()
        expect(screen.getByText('Evaluation Completed')).toBeInTheDocument()
        expect(screen.getByText('LLM Generation Completed')).toBeInTheDocument()
        expect(screen.getByText('Data Upload Completed')).toBeInTheDocument()
      })
    })
  })

  describe('Legacy Preference Conversion', () => {
    it('converts legacy boolean preferences to new format', async () => {
      ;(api.getNotificationPreferences as jest.Mock).mockResolvedValue({
        project_created: true,
        project_updated: false,
      })

      render(<NotificationSettingsPage />)

      await waitFor(() => {
        const projectCreatedToggle = screen.getByTestId(
          'settings-notification-toggle-project_created',
        )
        const projectUpdatedToggle = screen.getByTestId(
          'settings-notification-toggle-project_updated',
        )

        expect(projectCreatedToggle).toHaveClass('bg-emerald-600')
        expect(projectUpdatedToggle).not.toHaveClass('bg-emerald-600')
      })
    })
  })

  describe('Help Section', () => {
    it('displays help information', async () => {
      render(<NotificationSettingsPage />)

      await waitFor(() => {
        expect(screen.getByText('About Notifications')).toBeInTheDocument()
        expect(screen.getByText(/In-app notifications/)).toBeInTheDocument()
      })
    })

    it('shows user email in help section', async () => {
      render(<NotificationSettingsPage />)

      await waitFor(() => {
        expect(screen.getByText('test@example.com')).toBeInTheDocument()
      })
    })

    it('hides email help when email is not configured', async () => {
      ;(api.notifications.getEmailStatus as jest.Mock).mockResolvedValue({
        available: false,
        configured: false,
        message: 'Email service not configured',
      })

      render(<NotificationSettingsPage />)

      await waitFor(() => {
        expect(
          screen.queryByText(/Email notifications are sent to/),
        ).not.toBeInTheDocument()
      })
    })
  })
})
