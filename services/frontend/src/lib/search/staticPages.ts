/**
 * The pages the nav-bar search lists, and the app routes it leaves out.
 *
 * Every route under src/app without a dynamic segment is in exactly one of
 * the two lists; a test walks src/app and fails for a route in neither, so a
 * new page cannot silently stay unsearchable. A page's copy lives in the
 * locale catalogs under `search.pages.<key>`: `title`, `description` and
 * `keywords` (extra search terms per language, matched in every locale). A
 * page with a heading of its own names that key instead (`titleKey`,
 * `descriptionKey`), so the result reads exactly like the page.
 * The sections of the content pages (architecture, publications, legal
 * pages, how-to categories) come from the same data the pages render; see
 * ./sections.ts.
 */

/** Group shown under a result; copy `search.categories.<id>`. */
export type PageCategory =
  | 'benger'
  | 'projectsAndData'
  | 'knowledge'
  | 'user'
  | 'organizations'
  | 'administration'
  | 'legal'

/** Who may open the page: everyone with the search, or a role. */
export type PageAccess = 'everyone' | 'signedIn' | 'orgAdmin' | 'superadmin'

/** Feature a page belongs to; while it is off the page is not listed. */
export type PageFeature = 'publicApi' | 'leaderboards' | 'bugReports'

export interface StaticPage {
  /** Route (with a query when the page is a tab of another route). */
  url: string
  /** Copy at `search.pages.<key>.{title,description,keywords}`. */
  key: string
  /** The page's own heading key, used instead of `search.pages.<key>.title`. */
  titleKey?: string
  /** The page's own intro key, used instead of `search.pages.<key>.description`. */
  descriptionKey?: string
  category: PageCategory
  access: PageAccess
  requires?: PageFeature
}

export const STATIC_PAGES: StaticPage[] = [
  // BenGER
  {
    url: '/dashboard',
    key: 'dashboard',
    category: 'benger',
    access: 'everyone',
  },
  { url: '/reports', key: 'reports', category: 'benger', access: 'everyone' },
  {
    url: '/leaderboards',
    key: 'leaderboards',
    category: 'benger',
    access: 'everyone',
    requires: 'leaderboards',
  },
  { url: '/runs', key: 'runs', category: 'benger', access: 'signedIn' },
  {
    url: '/learning-stats',
    key: 'learningStats',
    category: 'benger',
    access: 'signedIn',
  },
  {
    url: '/changelog',
    key: 'changelog',
    titleKey: 'changelog.title',
    category: 'benger',
    access: 'everyone',
  },

  // Projects & data
  {
    url: '/projects',
    key: 'projects',
    category: 'projectsAndData',
    access: 'everyone',
  },
  {
    url: '/projects/create',
    key: 'createProject',
    category: 'projectsAndData',
    access: 'everyone',
  },
  {
    url: '/projects/archived',
    key: 'archivedProjects',
    category: 'projectsAndData',
    access: 'everyone',
  },
  {
    url: '/data',
    key: 'dataManagement',
    category: 'projectsAndData',
    access: 'everyone',
  },
  {
    url: '/generations',
    key: 'generations',
    category: 'projectsAndData',
    access: 'everyone',
  },
  {
    url: '/evaluations',
    key: 'evaluations',
    category: 'projectsAndData',
    access: 'everyone',
  },
  {
    url: '/evaluations/human/likert',
    key: 'humanLikert',
    category: 'projectsAndData',
    access: 'everyone',
  },
  {
    url: '/evaluations/human/preference',
    key: 'humanPreference',
    category: 'projectsAndData',
    access: 'everyone',
  },

  // Knowledge
  {
    url: '/how-to',
    key: 'howTo',
    titleKey: 'howTo.title',
    category: 'knowledge',
    access: 'everyone',
  },
  { url: '/models', key: 'models', category: 'knowledge', access: 'everyone' },
  {
    url: '/architecture',
    key: 'architecture',
    titleKey: 'navigation.architecture',
    category: 'knowledge',
    access: 'everyone',
  },
  {
    url: '/publications',
    key: 'publications',
    titleKey: 'navigation.publications',
    category: 'knowledge',
    access: 'everyone',
  },

  // User
  { url: '/profile', key: 'profile', category: 'user', access: 'everyone' },
  {
    url: '/settings/notifications',
    key: 'notificationSettings',
    category: 'user',
    access: 'everyone',
  },
  {
    url: '/notifications',
    key: 'notifications',
    category: 'user',
    access: 'everyone',
  },
  {
    url: '/notifications/analytics',
    key: 'notificationAnalytics',
    titleKey: 'notifications.analyticsTitle',
    descriptionKey: 'notifications.analytics.subtitle',
    category: 'user',
    access: 'signedIn',
  },
  {
    url: '/settings/models',
    key: 'modelSettings',
    category: 'user',
    access: 'everyone',
  },

  // Organizations
  {
    url: '/users-organizations',
    key: 'usersOrganizations',
    category: 'organizations',
    access: 'everyone',
  },
  {
    url: '/organizations',
    key: 'organizations',
    category: 'organizations',
    access: 'orgAdmin',
  },

  // Administration
  {
    url: '/users-organizations?tab=users',
    key: 'userManagement',
    category: 'administration',
    access: 'superadmin',
  },
  {
    url: '/admin/users-organizations',
    key: 'adminUsersOrganizations',
    category: 'administration',
    access: 'superadmin',
  },
  {
    url: '/admin/lti',
    key: 'lti',
    category: 'administration',
    access: 'superadmin',
  },
  {
    url: '/admin/rubric-generation-jobs',
    key: 'rubricGenerationJobs',
    category: 'administration',
    access: 'superadmin',
  },
  {
    url: '/admin/access-keys',
    key: 'adminAccessKeys',
    category: 'administration',
    access: 'superadmin',
    requires: 'publicApi',
  },
  {
    url: '/admin/email-verification',
    key: 'emailVerification',
    category: 'administration',
    access: 'superadmin',
  },
  {
    url: '/admin/feature-flags',
    key: 'featureFlags',
    titleKey: 'admin.featureFlags',
    descriptionKey: 'admin.featureFlagsConsole.intro',
    category: 'administration',
    access: 'superadmin',
  },
  {
    url: '/admin/bug-reports',
    key: 'bugReports',
    titleKey: 'bugReport.admin.title',
    descriptionKey: 'bugReport.admin.description',
    category: 'administration',
    access: 'superadmin',
    requires: 'bugReports',
  },
  {
    url: '/admin/test-notifications',
    key: 'testNotifications',
    titleKey: 'admin.testNotifications.title',
    descriptionKey: 'admin.testNotifications.description',
    category: 'administration',
    access: 'superadmin',
  },
  {
    url: '/projects/deleted',
    key: 'deletedProjects',
    category: 'administration',
    access: 'superadmin',
  },

  // Legal
  {
    url: '/about/imprint',
    key: 'imprint',
    titleKey: 'legal.imprint.title',
    category: 'legal',
    access: 'everyone',
  },
  {
    url: '/about/data-protection',
    key: 'dataProtection',
    titleKey: 'legal.dataProtection.title',
    category: 'legal',
    access: 'everyone',
  },
]

/**
 * App routes deliberately not in the search, with the reason. Routes with a
 * dynamic segment ([id], [token]) are user data or one-time links and are
 * never listed.
 */
export const UNINDEXED_ROUTES: Record<string, string> = {
  '/': 'Visitor landing page: signed-in users, the only ones with the search, are sent on to the dashboard.',
  '/about': 'Redirects to the landing page.',
  '/admin': 'Redirects to the landing page.',
  '/admin/users':
    'Old address of the user list; redirects to /users-organizations?tab=users.',
  '/billing':
    'Hosts the billing slot of the extended edition; the community edition shows only a notice.',
  '/compliance':
    'Hosts the compliance overlay (flag compliance_records), which owns its entries.',
  '/complete-profile': 'Step of the sign-up flow.',
  '/login': 'Sign-in page.',
  '/register': 'Sign-up page.',
  '/reset-password': 'Password reset flow.',
  '/verify-email': 'E-mail verification flow.',
  '/lti/activity':
    'Step of a launch from a learning platform; needs the launch.',
  '/lti/consent':
    'Step of a launch from a learning platform; needs the launch.',
  '/lti/error': 'Error page of a launch from a learning platform.',
  '/lti/link': 'Step of a launch from a learning platform; needs the launch.',
  '/lti/link-account':
    'Step of a launch from a learning platform; needs the launch.',
  '/student': 'Student interface: a slot of the extended edition.',
  '/student/billing': 'Student interface: a slot of the extended edition.',
  '/student/builder': 'Student interface: a slot of the extended edition.',
  '/student/decks': 'Student interface: a slot of the extended edition.',
  '/student/discover': 'Student interface: a slot of the extended edition.',
  '/student/exams': 'Student interface: a slot of the extended edition.',
  '/student/leaderboard': 'Student interface: a slot of the extended edition.',
  '/vendor': 'Vendor dashboard: a slot of the extended edition.',
  '/vertretbar':
    'Landing page of the student product: a slot of the extended edition.',
}
