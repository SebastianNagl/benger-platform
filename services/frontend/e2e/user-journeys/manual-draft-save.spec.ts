/**
 * @extended: the real answer modal is supplied by the extended overlay.
 * Oracle: after explicit Save confirms, task_drafts must already contain the
 * exact typed answer. A local-only save or a delayed timer write must fail.
 */
import { expect, test } from '@playwright/test'
import { execFileSync } from 'node:child_process'
import { APISeedingHelper } from '../helpers/api-seeding'

const answer = 'A hat einen Anspruch aus § 433 Abs. 2 BGB. Letztes Wort.'
const dbContainer = process.env.E2E_DB_CONTAINER || 'benger-test-test-db-1'
function storedDraft(taskId: string): unknown[] {
  // taskId comes from the API, never from test prose or a shell expression.
  if (!/^[0-9a-f-]{36}$/.test(taskId)) throw new Error('Invalid task ID')
  const result = execFileSync(
    'docker',
    [
      'exec',
      dbContainer,
      'psql',
      '-U',
      'postgres',
      '-d',
      'test_benger',
      '-tAc',
      `SELECT draft_result::text FROM task_drafts WHERE task_id = '${taskId}'`,
    ],
    { encoding: 'utf8' },
  ).trim()
  return result ? JSON.parse(result) : []
}

for (const locale of ['de', 'en'] as const) {
  const copy =
    locale === 'de'
      ? {
          save: 'Speichern',
          saved: 'Änderungen in Datenbank gespeichert',
          failed: 'Speichern fehlgeschlagen',
        }
      : {
          save: 'Save',
          saved: 'Changes saved to database',
          failed: 'Save failed',
        }
  test.describe(`Manual draft persistence ${locale} @extended`, () => {
    let projectId: string
    let taskId: string
    test.beforeEach(async ({ page }) => {
      // Keep the first randomized background tick at the end of its 30s
      // window. These checks occur immediately, while the server response is
      // held explicitly; no waiting for background persistence is allowed.
      await page.addInitScript((locale) => {
        Math.random = () => 0.99999
        localStorage.setItem('preferred-locale', locale)
      }, locale)
      await page.goto('/login')
      await page.getByTestId('auth-login-email-input').fill('admin')
      await page.getByTestId('auth-login-password-input').fill('admin')
      await page.getByTestId('auth-login-submit-button').click()
      await page.waitForURL((url) => !url.pathname.startsWith('/login'))
      const seeder = new APISeedingHelper(page)
      projectId = await seeder.createProject(`Manual draft ${Date.now()}`)
      await seeder.setLabelConfig(
        projectId,
        '<View><Text name="sachverhalt" value="$text"/><Loesung name="loesung" toName="sachverhalt"/></View>',
      )
      const tasks = await seeder.importTasks(projectId, [
        { data: { text: 'A und B schließen einen Kaufvertrag.' } },
      ])
      taskId = tasks[0].id
      await page.goto(`/projects/${projectId}/label`)
      await page.getByText('Lösung anlegen', { exact: true }).click()
      await page
        .locator('[contenteditable=true]')
        .first()
        .pressSequentially(answer)
    })
    test.afterEach(async ({ page }) => {
      if (projectId) {
        const cleanup = page.isClosed() ? await page.context().newPage() : page
        if (page.isClosed()) await cleanup.goto('/')
        await new APISeedingHelper(cleanup).deleteProject(projectId)
      }
    })

    test('Save waits for confirmation and writes the database before the success toast', async ({
      page,
    }) => {
      let release!: () => void
      const held = new Promise<void>((resolve) => {
        release = resolve
      })
      let requestStarted = false
      await page.route(`**/tasks/${taskId}/draft`, async (route) => {
        if (route.request().method() !== 'PUT') return route.continue()
        requestStarted = true
        await held
        await route.continue()
      })
      await page.getByRole('button', { name: copy.save, exact: true }).click()
      try {
        // A local-only Save resolves and displays success without ever sending
        // this request, so this assertion fails on the original implementation.
        await expect.poll(() => requestStarted).toBe(true)
        await expect(page.getByText(copy.saved, { exact: true })).toHaveCount(0)
        expect(storedDraft(taskId)).toEqual([])
      } finally {
        release()
      }
      await expect(page.getByText(copy.saved, { exact: true })).toBeVisible()
      expect(storedDraft(taskId)).toEqual([
        {
          from_name: 'loesung',
          to_name: 'sachverhalt',
          type: 'loesung',
          value: { markdown: `${answer}\n` },
        },
      ])
      // Close the tab immediately after the confirmation; storage already exists.
      await page.close()
    })

    test('a rejected write shows an error and retains the local answer', async ({
      page,
    }) => {
      await page.route(`**/tasks/${taskId}/draft`, (route) =>
        route.fulfill({
          status: 500,
          body: '{"detail":"unavailable"}',
          contentType: 'application/json',
        }),
      )
      await page.getByRole('button', { name: copy.save, exact: true }).click()
      await expect(page.getByText(copy.failed, { exact: true })).toBeVisible()
      await expect(page.getByText(copy.saved, { exact: true })).toHaveCount(0)
      expect(storedDraft(taskId)).toEqual([])
      const local = await page.evaluate((taskId) => {
        const entry = Object.keys(localStorage).find(
          (key) =>
            key.startsWith('benger_draft_') && key.endsWith(`_${taskId}`),
        )
        return entry ? JSON.parse(localStorage.getItem(entry)!) : null
      }, taskId)
      expect(local.componentValues.loesung).toContain(answer)
      expect(local.annotations[0].value.markdown).toContain(answer)
      await page.getByText('Lösung bearbeiten', { exact: true }).click()
      await expect(
        page.locator('[contenteditable=true]').first(),
      ).toContainText(answer)
    })
  })
}
