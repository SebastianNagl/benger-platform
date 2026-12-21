/**
 * legalDraft — shared localStorage draft persistence for the legal editors.
 *
 * Regression coverage for the cross-project prefill bug:
 * drafts were keyed on taskData.id (non-unique import payload id), so a
 * solution written in one project surfaced in every project created from
 * the same dataset. The v2 store keyed on the DB task UUID; v3 adds the
 * signed-in user (a shared browser handed user A's draft to user B) and
 * purges every older key on first use.
 */

import { loadLegalDraft, saveLegalDraft } from '@/lib/labeling/legalDraft'

// The module runs its legacy purge only once per page load; reset between
// tests via the module registry so every test sees a fresh maintenance pass.
function freshModule() {
  jest.resetModules()
  return require('../legalDraft') as typeof import('@/lib/labeling/legalDraft')
}

const TASK_UUID = '9eda2dca-838f-4766-a19e-be7c734a0839'

describe('legalDraft', () => {
  beforeEach(() => {
    localStorage.clear()
    jest.restoreAllMocks()
  })

  it('round-trips a draft keyed by the task UUID', () => {
    saveLegalDraft(TASK_UUID, 'loesung', '**A.** Strafbarkeit')
    expect(loadLegalDraft(TASK_UUID, 'loesung')).toBe('**A.** Strafbarkeit')
    const raw = localStorage.getItem(
      `benger_legal_draft_v3_anon_${TASK_UUID}_loesung`,
    )
    expect(raw).not.toBeNull()
    expect(JSON.parse(raw as string)).toMatchObject({
      value: '**A.** Strafbarkeit',
    })
  })

  it('does not read or write without a taskId', () => {
    saveLegalDraft(undefined, 'loesung', 'inhalt')
    expect(localStorage.length).toBe(0)
    expect(loadLegalDraft(undefined, 'loesung')).toBeNull()
  })

  it('clears the entry when saving an empty value', () => {
    saveLegalDraft(TASK_UUID, 'loesung', 'inhalt')
    saveLegalDraft(TASK_UUID, 'loesung', '   ')
    expect(loadLegalDraft(TASK_UUID, 'loesung')).toBeNull()
    expect(localStorage.length).toBe(0)
  })

  it('expires drafts older than 7 days', () => {
    const stale = {
      value: 'alt',
      savedAt: Date.now() - 8 * 24 * 60 * 60 * 1000,
    }
    localStorage.setItem(
      `benger_legal_draft_v3_anon_${TASK_UUID}_loesung`,
      JSON.stringify(stale),
    )
    expect(loadLegalDraft(TASK_UUID, 'loesung')).toBeNull()
    expect(
      localStorage.getItem(`benger_legal_draft_v3_anon_${TASK_UUID}_loesung`),
    ).toBeNull()
  })

  it('ignores malformed entries', () => {
    localStorage.setItem(
      `benger_legal_draft_v3_anon_${TASK_UUID}_loesung`,
      'kein json',
    )
    expect(loadLegalDraft(TASK_UUID, 'loesung')).toBeNull()
  })

  it('purges legacy taskData.id-keyed drafts on first use (cross-project prefill bug)', () => {
    const mod = freshModule()
    // The exact shape of the leaked prod keys: dataset ids repeat per project.
    localStorage.setItem(
      'benger_legal_draft_1_loesung',
      '**1. TK: Lästereien** …',
    )
    localStorage.setItem('benger_legal_draft_1_gliederung', 'A. …')
    localStorage.setItem(
      'benger_angabe_draft_1_angabe',
      '{"spans":[],"comments":[]}',
    )
    // v2 entries (no user segment) go wholesale, even fresh and valid ones:
    // they may hold another account's text.
    localStorage.setItem(
      `benger_legal_draft_v2_${TASK_UUID}_loesung`,
      JSON.stringify({ value: 'fremder Entwurf', savedAt: Date.now() }),
    )
    // Expired and malformed v3 entries go too; fresh v3 entries survive.
    localStorage.setItem(
      'benger_legal_draft_v3_anon_other_loesung',
      JSON.stringify({
        value: 'alt',
        savedAt: Date.now() - 8 * 24 * 60 * 60 * 1000,
      }),
    )
    localStorage.setItem(
      'benger_legal_draft_v3_anon_broken_loesung',
      'kein json',
    )
    const valid = { value: 'bleibt', savedAt: Date.now() }
    localStorage.setItem(
      `benger_legal_draft_v3_anon_${TASK_UUID}_loesung`,
      JSON.stringify(valid),
    )

    // Any read triggers the one-shot maintenance pass.
    expect(mod.loadLegalDraft(TASK_UUID, 'loesung')).toBe('bleibt')
    expect(localStorage.getItem('benger_legal_draft_1_loesung')).toBeNull()
    expect(localStorage.getItem('benger_legal_draft_1_gliederung')).toBeNull()
    expect(localStorage.getItem('benger_angabe_draft_1_angabe')).toBeNull()
    expect(
      localStorage.getItem(`benger_legal_draft_v2_${TASK_UUID}_loesung`),
    ).toBeNull()
    expect(
      localStorage.getItem('benger_legal_draft_v3_anon_other_loesung'),
    ).toBeNull()
    expect(
      localStorage.getItem('benger_legal_draft_v3_anon_broken_loesung'),
    ).toBeNull()
  })

  it('binds a draft to the signed-in user: another account on the same browser sees nothing', () => {
    localStorage.setItem('benger_last_session_user', 'user-a')
    saveLegalDraft(TASK_UUID, 'loesung', 'Entwurf von A')
    expect(
      localStorage.getItem(`benger_legal_draft_v3_user-a_${TASK_UUID}_loesung`),
    ).not.toBeNull()
    expect(loadLegalDraft(TASK_UUID, 'loesung')).toBe('Entwurf von A')

    // User B logs in on the same browser (sessionManager rewrites the
    // marker): B must not inherit A's text on the same task.
    localStorage.setItem('benger_last_session_user', 'user-b')
    expect(loadLegalDraft(TASK_UUID, 'loesung')).toBeNull()
    saveLegalDraft(TASK_UUID, 'loesung', 'Entwurf von B')
    expect(loadLegalDraft(TASK_UUID, 'loesung')).toBe('Entwurf von B')

    // A's own draft is untouched by B's draft and comes back for A.
    localStorage.setItem('benger_last_session_user', 'user-a')
    expect(loadLegalDraft(TASK_UUID, 'loesung')).toBe('Entwurf von A')
  })

  it('fails silently when localStorage throws', () => {
    const mod = freshModule()
    jest.spyOn(Storage.prototype, 'getItem').mockImplementation(() => {
      throw new Error('storage disabled')
    })
    jest.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
      throw new Error('quota exceeded')
    })
    jest.spyOn(Storage.prototype, 'removeItem').mockImplementation(() => {
      throw new Error('storage disabled')
    })
    expect(() =>
      mod.saveLegalDraft(TASK_UUID, 'loesung', 'inhalt'),
    ).not.toThrow()
    expect(mod.loadLegalDraft(TASK_UUID, 'loesung')).toBeNull()
  })

  it('leaves unrelated keys untouched during maintenance', () => {
    const mod = freshModule()
    localStorage.setItem('benger_other_draft_x', '{"value":{},"savedAt":1}')
    localStorage.setItem('benger_draft_abc', '{}')
    mod.loadLegalDraft(TASK_UUID, 'loesung')
    expect(localStorage.getItem('benger_other_draft_x')).not.toBeNull()
    expect(localStorage.getItem('benger_draft_abc')).not.toBeNull()
  })
})
