/**
 * @jest-environment node
 *
 * Every route handler that proxies to the API answers 502 when the API
 * cannot be reached (a refused or reset connection while an api pod is
 * replaced), never 500. The browser client repeats a 502/503 (lib/api/base.ts)
 * and gives up on a 500, so a 500 here turned each deploy blip into an error
 * on the page. A route added later that proxies to the API belongs in this
 * list too.
 */

jest.mock('@/lib/utils/logger', () => ({
  logger: {
    debug: jest.fn(),
    error: jest.fn(),
    warn: jest.fn(),
    info: jest.fn(),
  },
}))

const undici = jest.requireActual('undici')
Object.assign(global, {
  Request: undici.Request,
  Response: undici.Response,
  Headers: undici.Headers,
  FormData: undici.FormData,
})
const { NextRequest } = require('next/server')

type Case = [route: string, method: string, url: string, params?: object]

const CASES: Case[] = [
  ['auth/change-password', 'POST', '/api/auth/change-password'],
  ['auth/confirm-profile', 'POST', '/api/auth/confirm-profile'],
  ['auth/login', 'POST', '/api/auth/login'],
  ['auth/logout', 'POST', '/api/auth/logout'],
  [
    'auth/mandatory-profile-status',
    'GET',
    '/api/auth/mandatory-profile-status',
  ],
  ['auth/me/contexts', 'GET', '/api/auth/me/contexts'],
  ['auth/me/exam-layout', 'PUT', '/api/auth/me/exam-layout'],
  ['auth/me/onboarding', 'PUT', '/api/auth/me/onboarding'],
  ['auth/me', 'GET', '/api/auth/me'],
  ['auth/me/ui-mode', 'PUT', '/api/auth/me/ui-mode'],
  [
    'auth/me/vertretbar-onboarding',
    'POST',
    '/api/auth/me/vertretbar-onboarding',
  ],
  ['auth/profile-history', 'GET', '/api/auth/profile-history'],
  ['auth/profile', 'GET', '/api/auth/profile'],
  ['auth/profile', 'PUT', '/api/auth/profile'],
  ['auth/refresh', 'POST', '/api/auth/refresh'],
  ['auth/resend-verification', 'POST', '/api/auth/resend-verification'],
  ['auth/signup', 'POST', '/api/auth/signup'],
  ['auth/token', 'POST', '/api/auth/token'],
  [
    'auth/verify-email-enhanced/[token]',
    'POST',
    '/api/auth/verify-email-enhanced/tok',
    { token: 'tok' },
  ],
  ['auth/verify-email', 'POST', '/api/auth/verify-email'],
  ['auth/verify', 'GET', '/api/auth/verify'],
  [
    'evaluations/stream/[evaluationId]',
    'GET',
    '/api/evaluations/stream/e1',
    { evaluationId: 'e1' },
  ],
  ['notifications/stream', 'GET', '/api/notifications/stream'],
  ['lti/[...path]', 'POST', '/api/lti/ags/scores', { path: ['ags', 'scores'] }],
  ['[...path]', 'POST', '/api/projects', { path: ['projects'] }],
]

function fetchFailed(): TypeError {
  return new TypeError('fetch failed', {
    cause: Object.assign(new Error('connect ECONNREFUSED 10.0.0.1:8000'), {
      code: 'ECONNREFUSED',
    }),
  })
}

describe('proxy routes when the API is unreachable', () => {
  const originalEnv = { ...process.env }
  let fetchMock: jest.Mock

  beforeEach(() => {
    process.env = { ...originalEnv, API_BASE_URL: 'http://api:8000' }
    fetchMock = jest.fn().mockRejectedValue(fetchFailed())
    global.fetch = fetchMock as unknown as typeof fetch
    jest.spyOn(console, 'error').mockImplementation(() => {})
    jest.spyOn(console, 'log').mockImplementation(() => {})
  })

  afterEach(() => {
    process.env = originalEnv
    jest.restoreAllMocks()
  })

  // Rest parameters: with a fourth named parameter jest-each would wait for a
  // `done` callback on the three-element rows.
  it.each(CASES)(
    '%s %s answers 502',
    async (...[route, method, url, params]: Case) => {
      const handlers = require(`../${route}/route`)
      const body =
        method === 'GET'
          ? undefined
          : '{"email":"a@example.com","password":"x"}'
      const request = new NextRequest(`http://localhost:3000${url}`, {
        method,
        headers: {
          'content-type': 'application/json',
          cookie: 'access_token=a; refresh_token=r',
          ...(body ? { 'content-length': String(body.length) } : {}),
        },
        body,
      })
      const response = await handlers[method](request, {
        params: Promise.resolve(params ?? {}),
      })

      expect(fetchMock).toHaveBeenCalled()
      expect(response.status).toBe(502)
    },
  )
})
