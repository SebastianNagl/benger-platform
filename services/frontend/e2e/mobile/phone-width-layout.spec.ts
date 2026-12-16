/**
 * Phone-width layout (rubric e2e D02).
 *
 * At 390 px the project wizard scrolled sideways on every step, with step dot
 * 1 off screen, and the task page was 594 px wide because of the breadcrumb
 * with the full task UUID and the unwrapped action row. The acceptance
 * criterion measured here: the document is never wider than the viewport and
 * dot 1 lies inside it.
 *
 * In French at 375 px the wizard footer later pushed Back, the draft controls
 * and Next past the right edge (layout viewport 388 px). The footer checks
 * below walk every step at 375 px and 320 px in French, the longest labels,
 * and require the document to fit and Back/Cancel and the primary action to
 * lie fully on screen.
 */

import { expect, Locator, Page, test } from '@playwright/test'
import { APISeedingHelper } from '../helpers/api-seeding'
import { TestHelpers } from '../helpers/test-helpers'
import { enableWizardFeatures } from '../helpers/wizard-helpers'

const PHONE = { width: 390, height: 844 }

test.use({ viewport: PHONE })

async function expectNoSidewaysScroll(
  page: Page,
  where: string,
  width = PHONE.width,
) {
  const { scrollWidth, innerWidth } = await page.evaluate(() => ({
    scrollWidth: document.documentElement.scrollWidth,
    innerWidth: window.innerWidth,
  }))
  expect(innerWidth, `viewport width on ${where}`).toBe(width)
  expect(scrollWidth, `document width on ${where}`).toBeLessThanOrEqual(
    innerWidth,
  )
}

async function expectOnScreen(locator: Locator, width: number, what: string) {
  await expect(locator, what).toBeVisible()
  const box = await locator.boundingBox()
  expect(box, what).not.toBeNull()
  expect(box!.x, `${what} left edge`).toBeGreaterThanOrEqual(0)
  expect(box!.x + box!.width, `${what} right edge`).toBeLessThanOrEqual(width)
}

test.describe('Phone width (390 px)', () => {
  test.describe.configure({ timeout: 90000 })

  test.beforeEach(async ({ page }) => {
    await new TestHelpers(page).login('admin', 'admin')
  })

  test('the project wizard fits on every step with dot 1 on screen', async ({
    page,
  }) => {
    await page.goto('/projects/create')
    await page
      .locator('[data-testid="project-create-name-input"]')
      .fill(`PhoneWidth_${Date.now()}`)
    await enableWizardFeatures(page, [
      'annotation',
      'dataImport',
      'llmGeneration',
      'evaluation',
    ])

    const indicator = page.locator(
      '[data-testid="project-create-step-indicator"]',
    )
    const next = page.locator('[data-testid="project-create-next-button"]')
    const total = Number(await indicator.getAttribute('data-total-steps'))
    expect(total).toBeGreaterThan(4)

    for (let step = 1; step <= total; step++) {
      await expect(indicator).toHaveAttribute('data-step', String(step))
      const stepId = await indicator.getAttribute('data-current-step-id')
      const where = `wizard step ${step} (${stepId})`

      await expectNoSidewaysScroll(page, where)
      const dot1 = await page
        .locator('[data-testid="wizard-step-dot-1"]')
        .boundingBox()
      expect(dot1, `dot 1 on ${where}`).not.toBeNull()
      expect(dot1!.x, `dot 1 left edge on ${where}`).toBeGreaterThanOrEqual(0)
      expect(
        dot1!.x + dot1!.width,
        `dot 1 right edge on ${where}`,
      ).toBeLessThanOrEqual(PHONE.width)

      if (step < total) await next.click()
    }
  })

  test('the task page fits with its short label, full UUID and action row', async ({
    page,
  }) => {
    const seeding = new APISeedingHelper(page)
    const projectId = await seeding.createProject(`PhoneWidth_${Date.now()}`)
    try {
      const [task] = await seeding.importTasks(projectId, [
        { data: { text: 'Sachverhalt für die Breitenprüfung' } },
      ])
      await page.evaluate(() => {
        localStorage.setItem('preferred-locale', 'en')
      })
      await page.goto(`/projects/${projectId}/tasks/${task.id}`)

      await expect(page.locator('html')).toHaveAttribute('lang', 'en')
      // The first imported task is numbered 1. Its readable label belongs
      // in the heading and breadcrumb; the complete UUID has its own line.
      // The heading holds the editable task title, so for an editor its
      // accessible name also carries the pencil button's "Edit title": check
      // the title text inside the level-2 heading, not the heading's name.
      const title = page
        .getByRole('heading', { level: 2 })
        .getByTestId('task-detail-title')
      await expect(title).toBeVisible({ timeout: 20000 })
      await expect(title).toHaveText('Task 1')
      const breadcrumb = page
        .getByRole('navigation', { name: 'Breadcrumb', exact: true })
        .getByText('Task 1', { exact: true })
      await expectOnScreen(breadcrumb, PHONE.width, 'breadcrumb')
      const fullId = page.getByTestId('task-detail-id')
      await expect(fullId).toHaveText(`ID: ${task.id}`)
      await expectOnScreen(fullId, PHONE.width, 'task UUID')

      for (const name of ['Start task', 'View Annotations', 'Skip Task']) {
        await expectOnScreen(
          page.getByRole('button', { name, exact: true }),
          PHONE.width,
          name,
        )
      }
      await expectNoSidewaysScroll(page, 'the task page')
    } finally {
      await seeding.cleanupTestProject(projectId)
    }
  })
})

for (const width of [375, 320]) {
  test.describe(`Wizard footer in French (${width} px)`, () => {
    test.describe.configure({ timeout: 90000 })
    test.use({ viewport: { width, height: 844 } })

    test.beforeEach(async ({ page }) => {
      await page.addInitScript(() => {
        localStorage.setItem('preferred-locale', 'fr')
      })
      await new TestHelpers(page).login('admin', 'admin')
    })

    test('Back and the primary action stay on screen on every step', async ({
      page,
    }) => {
      await page.goto('/projects/create')
      await expect(page.locator('html')).toHaveAttribute('lang', 'fr')
      await page
        .locator('[data-testid="project-create-name-input"]')
        .fill(`PhoneFooter_${Date.now()}`)
      await enableWizardFeatures(page, [
        'annotation',
        'dataImport',
        'llmGeneration',
        'evaluation',
      ])

      const indicator = page.locator(
        '[data-testid="project-create-step-indicator"]',
      )
      const next = page.locator('[data-testid="project-create-next-button"]')
      const total = Number(await indicator.getAttribute('data-total-steps'))
      expect(total).toBeGreaterThan(4)

      for (let step = 1; step <= total; step++) {
        await expect(indicator).toHaveAttribute('data-step', String(step))
        const stepId = await indicator.getAttribute('data-current-step-id')
        const where = `wizard step ${step} (${stepId})`

        await expectNoSidewaysScroll(page, where, width)
        await expectOnScreen(
          page.locator(
            step === 1
              ? '[data-testid="project-create-cancel-button"]'
              : '[data-testid="project-create-back-button"]',
          ),
          width,
          `${step === 1 ? 'Cancel' : 'Back'} on ${where}`,
        )
        await expectOnScreen(
          page.locator(
            step === total
              ? '[data-testid="project-create-submit-button"]'
              : '[data-testid="project-create-next-button"]',
          ),
          width,
          `primary action on ${where}`,
        )
        if (step === total) {
          await expectOnScreen(
            page.locator('[data-testid="project-create-target"]'),
            width,
            `creation target on ${where}`,
          )
        }

        if (step < total) await next.click()
      }
    })
  })
}
