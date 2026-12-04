/**
 * Projects table width.
 *
 * The project name cell kept its title, badges and description on one line,
 * so a long title (up to 28rem) plus its badges set the column's minimum
 * width. The table then grew wider than its scroll container: at about
 * 1905 px the table was 1591 px in a 1535 px container and the ERSTELLT
 * column was cut off; at 1280 and 1440 px most columns sat behind a
 * scrollbar at the bottom of the list. The title, description and
 * organisation now truncate to whatever the column gets, so on desktop
 * widths the whole table fits; on a phone it scrolls inside its own
 * container and never widens the page.
 */

import { expect, Page, test } from '@playwright/test'
import { APISeedingHelper } from '../helpers/api-seeding'
import { TestHelpers } from '../helpers/test-helpers'

const LONG_TITLE =
  'Breitenprüfung Probeklausur Grundkurs II im Bürgerlichen Recht (WiSe 2026/27) mit Bewertungsbogen'
const LONG_DESCRIPTION =
  'Übungsklausur zum Bürgerlichen Recht mit ausführlicher Musterlösung und Bewertungsbogen für die Korrektur'

async function measure(page: Page) {
  return page.evaluate(() => {
    const table = document.querySelector<HTMLTableElement>(
      '[data-testid="projects-table"]',
    )!
    const container = table.parentElement!
    const headers = [...table.querySelectorAll('thead th')]
    const last = headers[headers.length - 1].getBoundingClientRect()
    return {
      tableWidth: table.scrollWidth,
      containerWidth: container.clientWidth,
      containerRight: container.getBoundingClientRect().right,
      lastHeaderRight: last.right,
      documentWidth: document.documentElement.scrollWidth,
      viewportWidth: window.innerWidth,
    }
  })
}

test.describe('Projects table width', () => {
  test.describe.configure({ timeout: 90000 })

  let projectId: string | undefined

  test.beforeEach(async ({ page }) => {
    await new TestHelpers(page).login('admin', 'admin')
    projectId = await new APISeedingHelper(page).createProject(
      LONG_TITLE,
      LONG_DESCRIPTION,
    )
  })

  test.afterEach(async ({ page }) => {
    if (projectId) {
      await new APISeedingHelper(page).cleanupTestProject(projectId)
    }
  })

  for (const width of [1280, 1440, 1905, 1920]) {
    test(`every column fits at ${width} px`, async ({ page }) => {
      await page.setViewportSize({ width, height: 900 })
      await page.goto('/projects')
      const title = page.getByTestId(`project-title-${projectId}`)
      await expect(title).toBeVisible({ timeout: 20000 })

      const m = await measure(page)
      expect(m.tableWidth, 'table width').toBeLessThanOrEqual(m.containerWidth)
      expect(m.lastHeaderRight, 'last header right edge').toBeLessThanOrEqual(
        m.containerRight + 1,
      )
      expect(m.documentWidth, 'document width').toBeLessThanOrEqual(
        m.viewportWidth,
      )
      // The long title is shortened with an ellipsis, not clipped by the
      // container: its full text stays available on hover.
      await expect(title).toHaveAttribute('title', LONG_TITLE)
    })
  }

  test('scrolls inside its container on a phone', async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 844 })
    await page.goto('/projects')
    const title = page.getByTestId(`project-title-${projectId}`)
    await expect(title).toBeVisible({ timeout: 20000 })

    const m = await measure(page)
    expect(m.documentWidth, 'document width').toBeLessThanOrEqual(
      m.viewportWidth,
    )
    expect(m.tableWidth, 'table scrolls sideways').toBeGreaterThan(
      m.containerWidth,
    )
    // The project column keeps a readable width instead of shrinking to
    // the width of its badges.
    const cell = await title
      .locator('xpath=ancestor::td[1]')
      .evaluate((td) => td.getBoundingClientRect().width)
    expect(cell, 'project column width').toBeGreaterThanOrEqual(192)
  })
})
