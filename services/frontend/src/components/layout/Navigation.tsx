'use client'

import clsx from 'clsx'
import { AnimatePresence, motion, useIsPresent } from 'framer-motion'
import Link from 'next/link'
import { usePathname } from 'next/navigation'
import React, { useEffect, useRef, useState } from 'react'

import { useComplianceSlot } from '@/components/compliance/ComplianceSlot'
import { useIsInsideMobileNavigation } from '@/components/layout/MobileNavigation'
import { useSectionStore } from '@/components/layout/SectionProvider'
import { Tag } from '@/components/shared/Tag'
import { useAuth } from '@/contexts/AuthContext'
import { useI18n } from '@/contexts/I18nContext'
import { useSlot } from '@/lib/extensions/slots'
import { useFeatureFlag, useFeatureFlagStatus } from '@/lib/featureFlags'
import {
  COMPLIANCE_RECORDS,
  LEADERBOARDS,
} from '@/lib/featureFlags/platformFlags'
import { remToPx } from '@/lib/remToPx'
import { bestOrgRole } from '@/utils/permissions'
import { CloseButton } from '@headlessui/react'
import { AcademicCapIcon } from '@heroicons/react/24/outline'

interface NavGroup {
  title: string
  links: Array<{
    title: string
    href: string
    icon?: React.ReactNode
    disabled?: boolean
  }>
}

function useInitialValue<T>(value: T, condition = true) {
  // eslint-disable-next-line react-hooks/refs -- Valid pattern: capturing initial value on first render
  let initialValue = useRef(value).current
  return condition ? value : initialValue
}

// Icon components for navigation items
const DashboardIcon = () => (
  <svg
    className="h-4 w-4"
    fill="none"
    stroke="currentColor"
    viewBox="0 0 24 24"
  >
    <path
      strokeLinecap="round"
      strokeLinejoin="round"
      strokeWidth={2}
      d="M4 6a2 2 0 012-2h2a2 2 0 012 2v2a2 2 0 01-2 2H6a2 2 0 01-2-2V6zM14 6a2 2 0 012-2h2a2 2 0 012 2v2a2 2 0 01-2 2h-2a2 2 0 01-2-2V6zM4 16a2 2 0 012-2h2a2 2 0 012 2v2a2 2 0 01-2 2H6a2 2 0 01-2-2v-2zM14 16a2 2 0 012-2h2a2 2 0 012 2v2a2 2 0 01-2 2h-2a2 2 0 01-2-2v-2z"
    />
  </svg>
)

// Shield with a check mark (heroicons shield-check, outline).
const ComplianceIcon = () => (
  <svg
    className="h-4 w-4"
    fill="none"
    stroke="currentColor"
    viewBox="0 0 24 24"
  >
    <path
      strokeLinecap="round"
      strokeLinejoin="round"
      strokeWidth={2}
      d="M9 12.75 11.25 15 15 9.75m-3-7.036A11.959 11.959 0 0 1 3.598 6 11.99 11.99 0 0 0 3 9.749c0 5.592 3.824 10.29 9 11.623 5.176-1.332 9-6.03 9-11.622 0-1.31-.21-2.571-.598-3.751h-.152c-3.196 0-6.1-1.248-8.25-3.285Z"
    />
  </svg>
)

const LearningStatsIcon = () => (
  <svg
    className="h-4 w-4"
    fill="none"
    stroke="currentColor"
    viewBox="0 0 24 24"
  >
    <path
      strokeLinecap="round"
      strokeLinejoin="round"
      strokeWidth={2}
      d="M2.25 18L9 11.25l4.306 4.306a11.95 11.95 0 015.814-5.518l2.74-1.22m0 0l-5.94-2.281m5.94 2.28l-2.28 5.941"
    />
  </svg>
)

const ReportsIcon = () => (
  <svg
    className="h-4 w-4"
    fill="none"
    stroke="currentColor"
    viewBox="0 0 24 24"
  >
    <path
      strokeLinecap="round"
      strokeLinejoin="round"
      strokeWidth={2}
      d="M3 13.125C3 12.504 3.504 12 4.125 12h2.25c.621 0 1.125.504 1.125 1.125v6.75C7.5 20.496 6.996 21 6.375 21h-2.25A1.125 1.125 0 013 19.875v-6.75zM9.75 8.625c0-.621.504-1.125 1.125-1.125h2.25c.621 0 1.125.504 1.125 1.125v11.25c0 .621-.504 1.125-1.125 1.125h-2.25a1.125 1.125 0 01-1.125-1.125V8.625zM16.5 4.125c0-.621.504-1.125 1.125-1.125h2.25C20.496 3 21 3.504 21 4.125v15.75c0 .621-.504 1.125-1.125 1.125h-2.25a1.125 1.125 0 01-1.125-1.125V4.125z"
    />
  </svg>
)

const PublicationsIcon = () => (
  <AcademicCapIcon className="h-4 w-4" aria-hidden="true" />
)

const ArchitectureIcon = () => (
  <svg
    className="h-4 w-4"
    fill="none"
    stroke="currentColor"
    viewBox="0 0 24 24"
  >
    <path
      strokeLinecap="round"
      strokeLinejoin="round"
      strokeWidth={2}
      d="M19 11H5m14 0a2 2 0 012 2v6a2 2 0 01-2 2H5a2 2 0 01-2-2v-6a2 2 0 012-2m14 0V9a2 2 0 00-2-2M5 11V9a2 2 0 012-2m0 0V5a2 2 0 012-2h6a2 2 0 012 2M7 7h10"
    />
  </svg>
)

const ProjectsIcon = () => (
  <svg
    className="h-4 w-4"
    fill="none"
    stroke="currentColor"
    viewBox="0 0 24 24"
  >
    <path
      strokeLinecap="round"
      strokeLinejoin="round"
      strokeWidth={2}
      d="M3 7v10a2 2 0 002 2h14a2 2 0 002-2V9a2 2 0 00-2-2h-6l-2-2H5a2 2 0 00-2 2z"
    />
  </svg>
)

const DataIcon = () => (
  <svg
    className="h-4 w-4"
    fill="none"
    stroke="currentColor"
    viewBox="0 0 24 24"
  >
    <path
      strokeLinecap="round"
      strokeLinejoin="round"
      strokeWidth={2}
      d="M4 7v10c0 2.21 3.582 4 8 4s8-1.79 8-4V7M4 7c0 2.21 3.582 4 8 4s8-1.79 8-4M4 7c0-2.21 3.582-4 8-4s8 1.79 8 4"
    />
  </svg>
)

const GenerationIcon = () => (
  <svg
    className="h-4 w-4"
    fill="none"
    stroke="currentColor"
    viewBox="0 0 24 24"
  >
    <path
      strokeLinecap="round"
      strokeLinejoin="round"
      strokeWidth={2}
      d="M13 10V3L4 14h7v7l9-11h-7z"
    />
  </svg>
)

const EvaluationIcon = () => (
  <svg
    className="h-4 w-4"
    fill="none"
    stroke="currentColor"
    viewBox="0 0 24 24"
  >
    <path
      strokeLinecap="round"
      strokeLinejoin="round"
      strokeWidth={2}
      d="M9 19v-6a2 2 0 00-2-2H5a2 2 0 00-2 2v6a2 2 0 002 2h2a2 2 0 002-2zm0 0V9a2 2 0 012-2h2a2 2 0 012 2v10m-6 0a2 2 0 002 2h2a2 2 0 002-2m0 0V5a2 2 0 012-2h2a2 2 0 012 2v14a2 2 0 01-2 2h-2a2 2 0 01-2-2z"
    />
  </svg>
)

const KnowledgeIcon = () => (
  <svg
    className="h-4 w-4"
    fill="none"
    stroke="currentColor"
    viewBox="0 0 24 24"
  >
    <path
      strokeLinecap="round"
      strokeLinejoin="round"
      strokeWidth={2}
      d="M12 6.253v13m0-13C10.832 5.477 9.246 5 7.5 5S4.168 5.477 3 6.253v13C4.168 18.477 5.754 18 7.5 18s3.332.477 4.5 1.253m0-13C13.168 5.477 14.754 5 16.5 5c1.747 0 3.332.477 4.5 1.253v13C19.832 18.477 18.247 18 16.5 18c-1.746 0-3.332.477-4.5 1.253"
    />
  </svg>
)

const HowToIcon = () => (
  <svg
    className="h-4 w-4"
    fill="none"
    stroke="currentColor"
    viewBox="0 0 24 24"
  >
    <path
      strokeLinecap="round"
      strokeLinejoin="round"
      strokeWidth={2}
      d="M8.228 9c.549-1.165 2.03-2 3.772-2 2.21 0 4 1.343 4 3 0 1.4-1.278 2.575-3.006 2.907-.542.104-.994.54-.994 1.093m0 3h.01M21 12a9 9 0 11-18 0 9 9 0 0118 0z"
    />
  </svg>
)

const ModelsIcon = () => (
  <svg
    className="h-4 w-4"
    fill="none"
    stroke="currentColor"
    viewBox="0 0 24 24"
  >
    <path
      strokeLinecap="round"
      strokeLinejoin="round"
      strokeWidth={2}
      d="M9.75 17L9 20l-1 1h8l-1-1-.75-3M3 13h18M5 17h14a2 2 0 002-2V5a2 2 0 00-2-2H5a2 2 0 00-2 2v10a2 2 0 002 2z"
    />
  </svg>
)

const LeaderboardIcon = () => (
  <svg
    className="h-4 w-4"
    fill="none"
    stroke="currentColor"
    viewBox="0 0 24 24"
  >
    <path
      strokeLinecap="round"
      strokeLinejoin="round"
      strokeWidth={2}
      d="M16 4v12l-4-2-4 2V4M6 20h12a2 2 0 002-2V6a2 2 0 00-2-2H6a2 2 0 00-2 2v12a2 2 0 002 2z"
    />
  </svg>
)

const OrganizationsIcon = () => (
  <svg
    className="h-4 w-4"
    fill="none"
    stroke="currentColor"
    viewBox="0 0 24 24"
  >
    <path
      strokeLinecap="round"
      strokeLinejoin="round"
      strokeWidth={2}
      d="M19 21V5a2 2 0 00-2-2H7a2 2 0 00-2 2v16m14 0h2m-2 0h-5m-9 0H3m2 0h5M9 7h1m-1 4h1m4-4h1m-1 4h1m-5 10v-5a1 1 0 011-1h2a1 1 0 011 1v5m-4 0h4"
    />
  </svg>
)

// User and profile icons moved to AuthButton dropdown

function NavLink({
  href,
  children,
  tag,
  active = false,
  isAnchorLink = false,
  icon,
  disabled = false,
}: {
  href: string
  children: React.ReactNode
  tag?: string
  active?: boolean
  isAnchorLink?: boolean
  icon?: React.ReactNode
  disabled?: boolean
}) {
  const isInsideMobileNavigation = useIsInsideMobileNavigation()

  // Disable prefetch for client component routes that cause RSC 404 errors
  const shouldDisablePrefetch = href.includes('/data')
  // Stable anchor for the extended onboarding tour, e.g. "nav-projects".
  const tourAnchor = isAnchorLink ? undefined : `nav${href.replace(/\//g, '-')}`

  if (disabled) {
    return (
      <div
        data-tour={tourAnchor}
        className={clsx(
          'flex cursor-not-allowed items-center gap-2 py-1 text-sm opacity-50',
          isAnchorLink ? 'pl-7' : 'pr-3 pl-4',
          'text-zinc-400 dark:text-zinc-500',
        )}
      >
        {icon && !isAnchorLink && <span className="shrink-0">{icon}</span>}
        <span className="truncate">{children}</span>
      </div>
    )
  }

  return (
    <CloseButton
      as={Link}
      href={href}
      prefetch={shouldDisablePrefetch ? false : undefined}
      aria-current={active ? 'page' : undefined}
      data-tour={tourAnchor}
      className={clsx(
        'group relative flex items-center gap-2 py-1 text-sm transition',
        isAnchorLink ? 'pl-7' : 'pr-3 pl-4',
        active
          ? 'text-zinc-900 dark:text-white'
          : 'text-zinc-600 hover:text-zinc-900 dark:text-zinc-400 dark:hover:text-white',
      )}
    >
      {icon && !isAnchorLink && <span className="shrink-0">{icon}</span>}
      <span className="truncate">{children}</span>
      {tag && (
        <Tag variant="small" color="zinc">
          {tag}
        </Tag>
      )}
    </CloseButton>
  )
}

function VisibleSectionHighlight({
  group,
  pathname,
}: {
  group: NavGroup
  pathname: string
}) {
  // useInitialValue returns the live value when its condition holds. The
  // desktop sidebar follows the scroll position; the mobile dialog keeps the
  // value it opened with so nothing moves during its close animation.
  let [sections, visibleSections] = useInitialValue(
    [
      useSectionStore((s) => s.sections),
      useSectionStore((s) => s.visibleSections),
    ],
    !useIsInsideMobileNavigation(),
  )

  let isPresent = useIsPresent()
  let firstVisibleSectionIndex = Math.max(
    0,
    [{ id: '_top' }, ...sections].findIndex(
      (section) => section.id === visibleSections[0],
    ),
  )
  let itemHeight = remToPx(2)
  let height = isPresent
    ? Math.max(1, visibleSections.length) * itemHeight
    : itemHeight
  let top =
    group.links.findIndex((link) => link.href === pathname) * itemHeight +
    firstVisibleSectionIndex * itemHeight

  return (
    <motion.div
      layout
      initial={{ opacity: 0 }}
      animate={{ opacity: 1, transition: { delay: 0.2 } }}
      exit={{ opacity: 0 }}
      className="absolute inset-x-0 top-0 bg-zinc-800/2.5 will-change-transform dark:bg-white/2.5"
      style={{ borderRadius: 8, height, top }}
    />
  )
}

function ActivePageMarker({
  group,
  pathname,
}: {
  group: NavGroup
  pathname: string
}) {
  let itemHeight = remToPx(2)
  let offset = remToPx(0.25)
  let activePageIndex = group.links.findIndex((link) => link.href === pathname)
  let top = offset + activePageIndex * itemHeight

  return (
    <motion.div
      layout
      className="absolute left-2 h-6 w-px bg-emerald-500"
      initial={{ opacity: 0 }}
      animate={{ opacity: 1, transition: { delay: 0.2 } }}
      exit={{ opacity: 0 }}
      style={{ top }}
    />
  )
}

/** Anchor link to a section of a page; the home page is `/#id`, not `//#id`. */
function sectionHref(pageHref: string, sectionId: string) {
  return pageHref === '/' ? `/#${sectionId}` : `${pageHref}#${sectionId}`
}

function NavigationGroup({
  group,
  className,
}: {
  group: NavGroup
  className?: string
}) {
  // If this is the mobile navigation then we always render the initial
  // state, so that the state does not change during the close animation.
  // The state will still update when we re-open (re-render) the navigation.
  let isInsideMobileNavigation = useIsInsideMobileNavigation()
  // Always call hooks, but conditionally use their values
  let currentPathname = usePathname()
  let currentSections = useSectionStore((s) => s.sections)
  let [initialPathname, initialSections] = useInitialValue(
    [currentPathname, currentSections],
    true,
  )

  // For mobile navigation, use initial values to prevent changes during animations
  // For desktop navigation, use current values so active links update properly
  let pathname = isInsideMobileNavigation ? initialPathname : currentPathname
  let sections = isInsideMobileNavigation ? initialSections : currentSections

  let isActiveGroup =
    group.links.findIndex((link) => link.href === pathname) !== -1

  return (
    <li className={clsx('relative mt-6', className)}>
      <motion.h2
        layout="position"
        className="text-xs font-semibold text-zinc-900 dark:text-white"
      >
        {group.title}
      </motion.h2>
      <div className="relative mt-3 pl-2">
        <AnimatePresence initial={!isInsideMobileNavigation}>
          {isActiveGroup && (
            <VisibleSectionHighlight group={group} pathname={pathname || '/'} />
          )}
        </AnimatePresence>
        <motion.div
          layout
          className="absolute inset-y-0 left-2 w-px bg-zinc-900/10 dark:bg-white/5"
        />
        <AnimatePresence initial={false}>
          {isActiveGroup && (
            <ActivePageMarker group={group} pathname={pathname || '/'} />
          )}
        </AnimatePresence>
        <ul role="list" className="border-l border-transparent">
          {group.links.map((link) => {
            return (
              <motion.li key={link.href} layout="position" className="relative">
                <NavLink
                  href={link.href}
                  active={link.href === pathname}
                  icon={link.icon}
                  disabled={link.disabled}
                >
                  {link.title}
                </NavLink>
                <AnimatePresence mode="popLayout" initial={false}>
                  {link.href === pathname && sections.length > 0 && (
                    <motion.ul
                      role="list"
                      initial={{ opacity: 0 }}
                      animate={{
                        opacity: 1,
                        transition: { delay: 0.1 },
                      }}
                      exit={{
                        opacity: 0,
                        transition: { duration: 0.15 },
                      }}
                    >
                      {sections.map((section) => (
                        <li key={section.id}>
                          <NavLink
                            href={sectionHref(link.href, section.id)}
                            tag={section.tag}
                            isAnchorLink
                          >
                            {section.title}
                          </NavLink>
                        </li>
                      ))}
                    </motion.ul>
                  )}
                </AnimatePresence>
              </motion.li>
            )
          })}
        </ul>
      </div>
    </li>
  )
}

export function Navigation(props: React.ComponentPropsWithoutRef<'nav'>) {
  const { user, organizations } = useAuth()
  const { t } = useI18n()
  // Extended edition: the personal learning-statistics page (slot-backed;
  // community edition registers nothing and the entry stays hidden).
  const hasLearningStats = !!useSlot('PersonalAnalyticsPage')
  // Compliance overlay: its dashboard entry shows only while the overlay is
  // active for the viewer and registers the dashboard.
  // The /compliance shells are behind the compliance_records flag too.
  const complianceRecords = useFeatureFlag(COMPLIANCE_RECORDS)
  // On by default: the entry only goes once the answer is off.
  const leaderboards = useFeatureFlagStatus(LEADERBOARDS) !== 'off'
  const hasCompliance =
    useComplianceSlot('ComplianceDashboard').status === 'on' &&
    complianceRecords

  // Helper function to check if user has access to specific routes. The
  // host (apex or org subdomain) plays no part: the data-management
  // surfaces need an elevated role in at least one of the user's orgs (the
  // API resolves access per project across all memberships); the rest is
  // open to every signed-in user.
  const hasAccessToRoute = (href: string) => {
    if (!user) return true // Allow public routes when not logged in
    if (user.is_superadmin) return true
    if (['/data', '/generations', '/evaluations', '/runs'].includes(href)) {
      const best = bestOrgRole(organizations)
      return best === 'ORG_ADMIN' || best === 'CONTRIBUTOR'
    }
    return true
  }

  // Core pages are always on; an entry is disabled only by a role gate.
  const buildNavigation = () => {
    const bengerLinks = [
      {
        title: t('navigation.dashboard'),
        href: '/dashboard',
        icon: <DashboardIcon />,
      },
      {
        title: t('navigation.reports'),
        href: '/reports',
        icon: <ReportsIcon />,
      },
      ...(hasLearningStats
        ? [
            {
              title: t('navigation.learningStats'),
              href: '/learning-stats',
              icon: <LearningStatsIcon />,
            },
          ]
        : []),
      ...(leaderboards
        ? [
            {
              title: t('navigation.leaderboards'),
              href: '/leaderboards',
              icon: <LeaderboardIcon />,
            },
          ]
        : []),
    ]

    const projectsAndDataLinks = [
      {
        title: t('navigation.projects'),
        href: '/projects',
        icon: <ProjectsIcon />,
      },
      {
        title: t('navigation.dataManagement'),
        href: '/data',
        icon: <DataIcon />,
        disabled: !hasAccessToRoute('/data'),
      },
      {
        title: t('navigation.generation'),
        href: '/generations',
        icon: <GenerationIcon />,
        disabled: !hasAccessToRoute('/generations'),
      },
      {
        title: t('navigation.evaluation'),
        href: '/evaluations',
        icon: <EvaluationIcon />,
        disabled: !hasAccessToRoute('/evaluations'),
      },
      ...(hasCompliance
        ? [
            {
              title: t('navigation.compliance'),
              href: '/compliance',
              icon: <ComplianceIcon />,
            },
          ]
        : []),
    ]

    const knowledgeLinks = [
      {
        title: t('navigation.howTo'),
        href: '/how-to',
        icon: <HowToIcon />,
      },
      {
        title: t('navigation.models'),
        href: '/models',
        icon: <ModelsIcon />,
      },
      {
        title: t('navigation.architecture'),
        href: '/architecture',
        icon: <ArchitectureIcon />,
      },
      {
        title: t('navigation.publications'),
        href: '/publications',
        icon: <PublicationsIcon />,
      },
    ]

    const navigationGroups = [
      {
        title: t('navigation.quickStart'),
        links: bengerLinks,
      },
    ]

    // Only add Projects & Data group if user has access to any of its links
    if (projectsAndDataLinks.length > 0) {
      navigationGroups.push({
        title: t('navigation.projectsAndData'),
        links: projectsAndDataLinks,
      })
    }

    // Add Knowledge section
    navigationGroups.push({
      title: t('navigation.knowledge'),
      links: knowledgeLinks,
    })

    return navigationGroups
  }

  const baseNavigation = buildNavigation()

  // User and admin navigation moved to header dropdown for cleaner sidebar

  return (
    <nav {...props}>
      <ul role="list">
        {baseNavigation.map((group, groupIndex) => (
          <NavigationGroup
            key={group.title}
            group={group}
            className={groupIndex === 0 ? 'md:mt-0' : ''}
          />
        ))}
      </ul>
    </nav>
  )
}

// Export navigation data for Footer and Search components.
// Static export: `title` holds the catalog key, consumers translate it.
export const navigation: Array<NavGroup> = [
  {
    title: 'navigation.quickStart',
    links: [
      { title: 'navigation.dashboard', href: '/dashboard' },
      { title: 'navigation.reports', href: '/reports' },
      { title: 'navigation.leaderboards', href: '/leaderboards' },
    ],
  },
  {
    title: 'navigation.projectsAndData',
    links: [
      { title: 'navigation.projects', href: '/projects' },
      { title: 'navigation.dataManagement', href: '/data' },
      { title: 'navigation.generation', href: '/generations' },
      { title: 'navigation.evaluation', href: '/evaluations' },
    ],
  },
  {
    title: 'navigation.knowledge',
    links: [
      { title: 'navigation.howTo', href: '/how-to' },
      { title: 'navigation.models', href: '/models' },
      { title: 'navigation.architecture', href: '/architecture' },
      { title: 'navigation.publications', href: '/publications' },
    ],
  },
]
