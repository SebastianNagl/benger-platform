/**
 * Feature flags for component tests.
 *
 *   jest.mock('@/lib/featureFlags', () =>
 *     jest.requireActual('@/test-utils/featureFlagsMock').featureFlagsMockModule(),
 *   )
 *   beforeEach(() => setMockFeatureFlags({ variant_experiments: true }))
 *
 * The flag hooks then answer from the map set here, without the auth
 * context or a request to /feature-flags/me: every flag is off by default,
 * as for a viewer the server gave no flags, except the flags the platform
 * registers on for everyone (DEFAULT_ON_FLAGS), which stay on unless a test
 * sets them to false.
 */

/** Platform flags registered with the default state `everyone`. */
export const DEFAULT_ON_FLAGS: Readonly<Record<string, boolean>> =
  Object.freeze({
    leaderboards: true,
  })

let flags: Record<string, boolean> = { ...DEFAULT_ON_FLAGS }

// Every test starts with the defaults; a describe block's own beforeEach
// (registered later, so it runs after this one) may turn some on or off.
if (typeof beforeEach === 'function') {
  beforeEach(() => {
    flags = { ...DEFAULT_ON_FLAGS }
  })
}

/** Replace the viewer's flags for the following renders (over the defaults). */
export function setMockFeatureFlags(next: Record<string, boolean> = {}): void {
  flags = { ...DEFAULT_ON_FLAGS, ...next }
}

/** The module `jest.mock('@/lib/featureFlags', ...)` should return. */
export function featureFlagsMockModule() {
  const actual = jest.requireActual('@/lib/featureFlags')
  return {
    ...actual,
    getFeatureFlag: (name: string) => flags[name] === true,
    useFeatureFlag: (name: string) => flags[name] === true,
    useFeatureFlagStatus: (name: string) =>
      flags[name] === true ? 'on' : 'off',
    useFeatureFlagMap: () => flags,
    useFeatureFlagsReady: () => true,
    useFeatureFlagsSync: () => undefined,
    FeatureFlagsSync: () => null,
  }
}
