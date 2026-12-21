'use client'

/**
 * The display names of the user's organizations that pass a check, for a
 * hint such as "your organization X holds a working key; share the project
 * with it". A private project spends only its creator's own keys, so a key
 * check can report "no key" while an organization the user belongs to holds
 * a working one; the caller's `check` answers that per organization (a key
 * check in the organization's scope, say).
 *
 * Only real memberships count (an organization the user has a role in):
 * `/auth/me/contexts` lists every organization for a superadmin, and an
 * organization key is spent for active members only. The list is empty while
 * `enabled` is off, while the checks run, and leaves out every organization
 * whose check failed. `check` may change identity between renders; the
 * checks run again when `enabled` or the memberships change.
 */

import { useAuth } from '@/contexts/AuthContext'
import { useEffect, useMemo, useRef, useState } from 'react'

interface Organization {
  id: string
  name: string
  display_name?: string | null
  role?: string | null
}

export function useMemberOrganizationsPassing(options: {
  /** Only check while the hint is actually on screen. */
  enabled: boolean
  /** Whether the organization passes; a rejection counts as no. */
  check: (organizationId: string) => Promise<boolean>
}): string[] {
  const { organizations } = useAuth() as {
    organizations?: Organization[] | null
  }
  const memberships = useMemo(
    () => (organizations ?? []).filter((o) => Boolean(o.role)),
    [organizations],
  )
  const membershipKey = memberships.map((o) => o.id).join(',')
  const checkRef = useRef(options.check)
  useEffect(() => {
    checkRef.current = options.check
  })
  const [answer, setAnswer] = useState<{ key: string; names: string[] }>({
    key: '',
    names: [],
  })

  useEffect(() => {
    if (!options.enabled || memberships.length === 0) return
    let cancelled = false
    void Promise.all(
      memberships.map((organization) =>
        checkRef.current(organization.id).then(
          (passes) => (passes ? organization : null),
          () => null,
        ),
      ),
    ).then((found) => {
      if (cancelled) return
      setAnswer({
        key: membershipKey,
        names: found
          .filter((o): o is Organization => o !== null)
          .map((o) => o.display_name || o.name),
      })
    })
    return () => {
      cancelled = true
    }
  }, [options.enabled, memberships, membershipKey])

  return options.enabled && answer.key === membershipKey ? answer.names : []
}
