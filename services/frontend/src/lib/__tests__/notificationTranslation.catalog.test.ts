/**
 * Notification texts from the real catalogs, and their backend copy.
 *
 * The backend writes a notification's stored title and message (what the
 * emails show) from services/shared/notification_texts.json; the web app
 * shows notifications.content of the reader's catalog. Both must say the
 * same thing in German, English and French.
 */

import * as fs from 'fs'
import * as path from 'path'

import { translateKey } from '@/lib/i18n/catalog'
import type { Locale } from '@/lib/i18n/locales'

import { getTranslatedNotification } from '../notificationTranslation'

const LOCALES: Locale[] = ['de', 'en', 'fr']

const tFor = (locale: Locale) => (key: string, vars?: Record<string, any>) =>
  translateKey(locale, key, vars)

const notification = (type: string, data: Record<string, any>) => ({
  id: 'n1',
  type,
  title: 'raw title',
  message: 'raw message',
  data,
  is_read: false,
  created_at: '2026-12-04T00:00:00Z',
})

describe('notification catalog', () => {
  it('is the same text the backend stores, in every language', () => {
    const shared = JSON.parse(
      fs.readFileSync(
        path.resolve(__dirname, '../../../../shared/notification_texts.json'),
        'utf-8',
      ),
    )
    for (const locale of LOCALES) {
      const catalog = require(`../../locales/${locale}/common.json`)
      const content = catalog.notifications.content
      expect(Object.keys(content).sort()).toEqual(Object.keys(shared).sort())
      for (const key of Object.keys(shared)) {
        expect([key, content[key]]).toEqual([key, shared[key][locale]])
      }
    }
  })

  it('shows a deleted project in the reader’s language', () => {
    const data = { project_title: 'Akte A', deleted_by_username: 'Ann' }
    expect(
      getTranslatedNotification(
        tFor('de'),
        notification('project_deleted', data),
      ),
    ).toEqual({
      title: 'Projekt gelöscht: Akte A',
      message: "Ann hat das Projekt 'Akte A' gelöscht",
    })
    expect(
      getTranslatedNotification(
        tFor('en'),
        notification('project_deleted', data),
      ).title,
    ).toBe('Project Deleted: Akte A')
  })

  it('appends the extra sentences whose data is set', () => {
    const base = { project_title: 'Akte A', assigned_by: 'Ann', task_count: 2 }
    expect(
      getTranslatedNotification(
        tFor('de'),
        notification('task_assigned', { ...base, priority: 0 }),
      ).message,
    ).toBe("Ann hat dir 2 Aufgabe(n) im Projekt 'Akte A' zugewiesen.")
    expect(
      getTranslatedNotification(
        tFor('en'),
        notification('task_assigned', {
          ...base,
          priority: 3,
          due_on: '2026-12-24',
          notes: 'Bitte bis Freitag',
        }),
      ).message,
    ).toBe(
      "Ann assigned you 2 task(s) in project 'Akte A'. Priority: 3. Due: 2026-12-24.\nNotes: Bitte bis Freitag",
    )
  })

  it('reads the entry data.text_key names', () => {
    const data = {
      text_key: 'member_added_to_group',
      organization_name: 'TUM',
      group_name: 'Tutoren',
      group_role: 'member',
      added_by_name: 'Ann',
    }
    expect(
      getTranslatedNotification(tFor('fr'), notification('member_joined', data))
        .title,
    ).toBe('Ajout au groupe Tutoren')
  })

  it.each([
    ['de', 'Evaluierung abgeschlossen', '1 Antworten evaluiert.'],
    ['en', 'Evaluation completed', '1 responses evaluated.'],
    ['fr', 'Évaluation terminée', '1 réponses évaluées.'],
  ] as [Locale, string, string][])(
    'gives an evaluation row without project_title the %s fallback title',
    (locale, title, message) => {
      // Rows written before the worker sent project_title.
      const legacy = notification('evaluation_completed', {
        project_id: 'p1',
        evaluation_id: 'e1',
        samples_evaluated: 1,
        samples_errored: 0,
        pass_rate: 1,
      })
      expect(getTranslatedNotification(tFor(locale), legacy)).toEqual({
        title,
        message,
      })
    },
  )

  it('keeps the raw title of a type without a fallback title', () => {
    expect(
      getTranslatedNotification(
        tFor('de'),
        notification('project_deleted', { deleted_by_username: 'Ann' }),
      ).title,
    ).toBe('raw title')
  })

  it.each(LOCALES)(
    'renders the evaluation and generation summaries in %s',
    (locale) => {
      const evaluation = getTranslatedNotification(
        tFor(locale),
        notification('evaluation_completed', {
          project_title: 'Akte A',
          samples_evaluated: 10,
          samples_errored: 0,
          pass_rate_percent: '80',
        }),
      )
      expect(evaluation.title).toContain('Akte A')
      expect(evaluation.message).toContain('80')
      expect(evaluation.message).not.toBe('raw message')
      const generation = getTranslatedNotification(
        tFor(locale),
        notification('llm_generation_completed', {
          project_title: 'Akte A',
          responses_generated: 3,
          total_expected: 4,
        }),
      )
      expect(generation.title).toContain('Akte A')
      expect(generation.message).toMatch(/3.*4/)
    },
  )
})
