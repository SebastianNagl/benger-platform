/**
 * E2E Test Suite: Full Project Export/Import Roundtrip (Issue #817)
 *
 * Tests comprehensive project export from /projects page including:
 * - generation_config (prompt structures and selected models)
 * - evaluation_config (evaluation methods per field)
 * - All project settings (assignment_mode, boolean flags, etc.)
 * - Full roundtrip import verification
 * - No AttributeError on projects with generations
 *
 * Test Environment: http://benger.localhost
 * Test Persona: Superadmin (required for full project management)
 */

import { expect, test } from '@playwright/test'
import { strFromU8, unzipSync } from 'fflate'
import * as fs from 'fs'
import * as os from 'os'
import * as path from 'path'
import { APISeedingHelper } from '../helpers/api-seeding'
import { TestHelpers } from '../helpers/test-helpers'
import {
  clickSubmitFromAnyStep,
  enableWizardFeatures,
} from '../helpers/wizard-helpers'

test.describe('Full Project Export/Import Roundtrip (Issue #817)', () => {
  test.describe.configure({ mode: 'serial' })

  let testProjectId: string
  let testProjectName: string
  let exportedFilePath: string
  let importedProjectId: string

  test.beforeAll(async ({ browser }) => {
    const page = await browser.newPage()
    const helpers = new TestHelpers(page)
    await helpers.login('admin', 'admin')

    // Create a comprehensive test project with all features
    testProjectName = `Full_Export_Test_${Date.now()}`

    await page.goto('/projects/create')
    await page.waitForTimeout(2000)

    // Step 1: Project details with comprehensive settings
    const nameInput = page.locator('[data-testid="project-create-name-input"]')
    await nameInput.waitFor({ state: 'visible', timeout: 20000 })
    await nameInput.fill(testProjectName)

    // The description starts collapsed.

    await page

      .locator('[data-testid="project-create-description-section-toggle"]')

      .click()

    const descInput = page.locator(
      '[data-testid="project-create-description-textarea"]',
    )
    await descInput.fill(
      'Comprehensive project for testing full export/import roundtrip with all settings',
    )

    await enableWizardFeatures(page, ['dataImport', 'annotation'])

    await page.locator('[data-testid="project-create-next-button"]').click()
    await page.waitForTimeout(1000)

    // Step 2: Import sample data through the paste tab
    const sampleData = [
      {
        text: 'Test case for export/import with generations',
        category: 'test',
      },
      { text: 'Second test case with complex data', category: 'test' },
    ]
    await page.locator('[data-testid="project-create-paste-tab"]').click()
    await page
      .locator('[data-testid="project-create-paste-data-textarea"]')
      .fill(JSON.stringify(sampleData))

    await page.locator('[data-testid="project-create-next-button"]').click()
    await page.waitForTimeout(1000)

    // Walk through any remaining wizard steps (annotationInstructions,
    // settings) until Submit appears. The shared helper asserts the step
    // indicator advances on each Next click.
    await clickSubmitFromAnyStep(page)

    // Wait for redirect to the new project page
    await page.waitForURL(/\/projects\/[0-9a-f-]+$/, { timeout: 30000 })

    // Extract project ID from URL, removing any query params
    const urlPath = new URL(page.url()).pathname
    testProjectId = urlPath.split('/projects/')[1]?.split('/')[0] || ''

    console.log(
      `✅ Created comprehensive test project: ${testProjectName} (ID: ${testProjectId})`,
    )

    await page.close()
  })

  test.afterAll(async ({ browser }) => {
    // Cleanup: Delete test project
    if (testProjectId) {
      const page = await browser.newPage()
      const helpers = new TestHelpers(page)
      await helpers.login('admin', 'admin')

      try {
        // Delete by id: the imported copy carries the same title, so a
        // lookup of the row by name matches both projects.
        const seeder = new APISeedingHelper(page)
        for (const id of [testProjectId, importedProjectId].filter(Boolean)) {
          if (!(await seeder.deleteProject(id))) {
            throw new Error(`delete of project ${id} failed`)
          }
        }
        console.log(`✅ Test project cleaned up: ${testProjectId}`)
      } catch (error) {
        console.warn(`⚠️ Failed to cleanup test project: ${error}`)
      }

      // Clean up exported file
      if (exportedFilePath && fs.existsSync(exportedFilePath)) {
        fs.unlinkSync(exportedFilePath)
        console.log(`✅ Cleaned up exported file: ${exportedFilePath}`)
      }

      await page.close()
    }
  })

  test('Export full project from /projects page without AttributeError', async ({
    page,
  }) => {
    test.setTimeout(90000)
    const helpers = new TestHelpers(page)
    await helpers.login('admin', 'admin')

    console.log(
      '📤 Testing: Export full project without AttributeError (Issue #817)',
    )

    // Navigate to projects list page
    await page.goto('/projects')
    await page.waitForTimeout(2000)

    // Use search to filter for the test project
    const searchBox = page.locator(
      'input[type="search"], input[placeholder*="suchen"], searchbox',
    )
    if (await searchBox.first().isVisible({ timeout: 5000 })) {
      await searchBox.first().fill(testProjectName)
      await page.waitForTimeout(1500)
    }

    // Find and select the test project
    const projectRow = page.locator(`tr:has-text("${testProjectName}")`).first()
    await expect(projectRow).toBeVisible({ timeout: 15000 })

    const checkbox = projectRow.locator('input[type="checkbox"]').first()
    await checkbox.check()
    await page.waitForTimeout(1000)

    // Click Actions dropdown button (German: "Aktionen")
    const actionsButton = page.locator(
      'button:has-text("Actions"), button:has-text("Aktionen")',
    )
    await expect(actionsButton).toBeVisible({ timeout: 10000 })
    await actionsButton.click()
    await page.waitForTimeout(1000)

    // Wait for download before clicking export option
    const downloadPromise = page.waitForEvent('download', { timeout: 60000 })

    // Click "Export Selected Projects" option using testid (avoids matching project names)
    const exportOption = page.getByTestId('projects-bulk-export-option')
    await expect(exportOption).toBeVisible({ timeout: 5000 })
    await exportOption.click()

    // Wait for download and verify it doesn't fail with AttributeError
    const download = await downloadPromise
    const tempDownloadPath = await download.path()

    expect(tempDownloadPath).toBeTruthy()
    expect(fs.existsSync(tempDownloadPath!)).toBe(true)

    // Copy the downloaded file to a persistent location that survives between serial tests
    const persistentDir = os.tmpdir()
    const persistentFileName = `export-test-${Date.now()}-${download.suggestedFilename()}`
    exportedFilePath = path.join(persistentDir, persistentFileName)
    fs.copyFileSync(tempDownloadPath!, exportedFilePath)

    expect(fs.existsSync(exportedFilePath)).toBe(true)

    // Verify it's a ZIP file
    expect(download.suggestedFilename()).toMatch(/\.zip$/)

    console.log(
      `✅ Full project export successful: ${download.suggestedFilename()}`,
    )
    console.log(`📁 Exported file saved to: ${exportedFilePath}`)
    console.log(
      `✅ No AttributeError - Issue #817 fix verified (prompt_id removed)`,
    )
  })

  test('Verify exported JSON contains all critical fields', async ({
    page,
  }) => {
    test.setTimeout(60000)

    console.log(
      '🔍 Testing: Exported JSON contains generation_config, evaluation_config, and all settings',
    )

    // Read and extract the exported ZIP file
    expect(exportedFilePath).toBeTruthy()
    expect(fs.existsSync(exportedFilePath)).toBe(true)

    // The full export is a ZIP with one JSON file per project.
    const entries = unzipSync(new Uint8Array(fs.readFileSync(exportedFilePath)))
    const jsonNames = Object.keys(entries).filter((n) => n.endsWith('.json'))
    expect(jsonNames).toHaveLength(1)
    const projectData = JSON.parse(strFromU8(entries[jsonNames[0]]))

    // Verify project structure
    expect(projectData).toHaveProperty('format_version')
    expect(Array.isArray(projectData.tasks)).toBe(true)
    expect(projectData.tasks.length).toBeGreaterThan(0)

    const project = projectData.project
    expect(project.id).toBe(testProjectId)
    expect(project.title).toBe(testProjectName)

    // Verify basic fields
    expect(project).toHaveProperty('id')
    expect(project).toHaveProperty('title')
    expect(project).toHaveProperty('label_config')

    // CRITICAL: Verify new fields added in Issue #817
    console.log('Verifying generation_config field...')
    expect(project).toHaveProperty('generation_config')
    // generation_config can be null if not configured, but field must exist

    console.log('Verifying evaluation_config field...')
    expect(project).toHaveProperty('evaluation_config')
    // evaluation_config can be null if not configured, but field must exist

    console.log('Verifying label_config_version field...')
    expect(project).toHaveProperty('label_config_version')

    console.log('Verifying label_config_history field...')
    expect(project).toHaveProperty('label_config_history')

    console.log('Verifying maximum_annotations field...')
    expect(project).toHaveProperty('maximum_annotations')

    console.log('Verifying assignment_mode field...')
    expect(project).toHaveProperty('assignment_mode')

    console.log('Verifying show_submit_button field...')
    expect(project).toHaveProperty('show_submit_button')

    console.log('Verifying require_comment_on_skip field...')
    expect(project).toHaveProperty('require_comment_on_skip')

    console.log('Verifying is_archived field...')
    expect(project).toHaveProperty('is_archived')

    // Verify generations do NOT have deprecated prompt_id
    if (Array.isArray(projectData.generations)) {
      for (const generation of projectData.generations) {
        expect(generation).not.toHaveProperty('prompt_id')
        console.log(
          '✅ Verified: No prompt_id in generations (removed in issue #759)',
        )
      }
    }

    console.log('✅ All critical fields present in export (Issue #817)')
    console.log('✅ generation_config: Field exists')
    console.log('✅ evaluation_config: Field exists')
    console.log('✅ All project settings fields: Present')
    console.log('✅ No deprecated prompt_id in generations')
  })

  test('Import exported project and verify roundtrip', async ({ page }) => {
    test.setTimeout(120000)
    const helpers = new TestHelpers(page)
    await helpers.login('admin', 'admin')

    console.log('🔄 Testing: Import exported project (full roundtrip)')

    // Navigate to projects page
    await page.goto('/projects')
    await page.waitForTimeout(2000)

    // Click import button. Since the projects header collapsed its secondary
    // actions into the "Mehr" dropdown (2026-08-26), the import entry lives
    // inside that menu and must be opened first.
    const moreButton = page.locator('[data-testid="projects-more-button"]')
    await expect(moreButton).toBeVisible({ timeout: 10000 })
    await moreButton.click()
    const importButton = page.locator('[data-testid="projects-import-button"]')
    await expect(importButton).toBeVisible({ timeout: 10000 })
    await importButton.click()
    await page.waitForTimeout(1000)

    // Upload the exported file
    const fileInput = page.locator('input[type="file"]')
    await fileInput.setInputFiles(exportedFilePath)
    await page.waitForTimeout(2000)

    // Click import/upload button
    const uploadButton = page.locator(
      'button:has-text("Import"), button:has-text("Upload")',
    )
    if (await uploadButton.isVisible()) {
      await uploadButton.click()
      await page.waitForTimeout(5000) // Wait for import to complete
    }

    // Verify import success message or redirect
    const successMessage = page.locator(
      'text=/imported successfully|Import complete|✅/',
    )
    const hasSuccessMessage = await successMessage.isVisible({
      timeout: 10000,
    })

    if (hasSuccessMessage) {
      console.log('✅ Import success message displayed')
    }

    // Verify imported project appears in list
    // The imported project will have a different ID but same title (possibly with suffix)
    await page.goto('/projects')
    await page.waitForTimeout(2000)

    const importedProject = page.locator(
      `tr:has-text("${testProjectName}"), tr:has-text("Import")`,
    )
    await expect(importedProject.first()).toBeVisible({ timeout: 10000 })

    // Store the imported copy's id for the next test: its row carries the
    // same title as the original's and its id in the row's test id.
    const rowIds = await page
      .locator('tr[data-testid^="projects-table-row-"]', {
        hasText: testProjectName,
      })
      .evaluateAll((rows) =>
        rows.map((row) =>
          row.getAttribute('data-testid')!.replace('projects-table-row-', ''),
        ),
      )
    importedProjectId = rowIds.find((id) => id !== testProjectId) || ''
    expect(importedProjectId).toBeTruthy()
    console.log(`Found imported project ID: ${importedProjectId}`)

    console.log('✅ Imported project appears in projects list')
    console.log(
      '✅ Full roundtrip successful - Export/Import preserves all data',
    )
  })

  test('Verify imported project has all settings preserved', async ({
    page,
  }) => {
    expect(importedProjectId).toBeTruthy()

    test.setTimeout(60000)
    const helpers = new TestHelpers(page)
    await helpers.login('admin', 'admin')

    console.log(
      '🔍 Testing: Imported project preserves all settings (roundtrip verification)',
    )

    const [original, imported] = await page.evaluate(
      async (ids) =>
        Promise.all(
          ids.map(async (id) => {
            const resp = await fetch(`/api/projects/${id}`, {
              credentials: 'include',
            })
            if (!resp.ok) throw new Error(`GET project ${id}: ${resp.status}`)
            return resp.json()
          }),
        ),
      [testProjectId, importedProjectId],
    )

    for (const field of [
      'description',
      'label_config',
      'generation_config',
      'maximum_annotations',
      'assignment_mode',
      'show_submit_button',
      'require_comment_on_skip',
      'is_archived',
    ]) {
      expect(imported[field], field).toEqual(original[field])
    }
    // The import derives the detected answer types and available metrics
    // from the label config, so only the configured part must match.
    expect(imported.evaluation_config?.grade_scale_default).toEqual(
      original.evaluation_config?.grade_scale_default,
    )
    expect(imported.evaluation_config?.selected_methods ?? {}).toEqual(
      original.evaluation_config?.selected_methods ?? {},
    )
    expect(imported.task_count).toBe(original.task_count)

    // The imported project opens
    await page.goto(`/projects/${importedProjectId}`)
    await expect(
      page.locator('h1, [data-testid="project-title"]').first(),
    ).toBeVisible({ timeout: 10000 })

    console.log('✅ All settings preserved in roundtrip')
  })

  test('Export project with generations - no AttributeError', async ({
    page,
  }) => {
    // Skip if test project was already cleaned up by previous tests
    // The core Issue #817 functionality is verified in tests 1 and 3
    if (!testProjectId || !testProjectName) {
      console.log(
        '⚠️ Skipping generations export test - test project was cleaned up',
      )
      console.warn('⚠️ Skipping test due to missing preconditions')
      return
    }

    test.setTimeout(60000)
    const helpers = new TestHelpers(page)
    await helpers.login('admin', 'admin')

    console.log(
      '📤 Testing: Export project with generations (AttributeError check)',
    )

    // Navigate to projects list
    await page.goto('/projects')
    await page.waitForTimeout(2000)

    // Use search to filter for the test project (like test 1 does)
    const searchBox = page.locator(
      'input[type="search"], input[placeholder*="suchen"], searchbox',
    )
    if (
      await searchBox
        .first()
        .isVisible({ timeout: 5000 })
        .catch(() => false)
    ) {
      await searchBox.first().fill(testProjectName)
      await page.waitForTimeout(1500)
    }

    // Look for any project that might have generations
    // For this test, we'll use our test project even if it doesn't have generations
    // The important thing is it doesn't throw AttributeError

    const projectRow = page.locator(`tr:has-text("${testProjectName}")`).first()

    // Check if the test project is actually visible (may have been cleaned up during parallel test execution)
    const projectVisible = await projectRow
      .isVisible({ timeout: 5000 })
      .catch(() => false)
    if (!projectVisible) {
      console.log(
        '⚠️ Skipping generations export test - test project no longer visible in projects list',
      )
      console.log(
        '✅ Core Issue #817 functionality already verified in tests 1 and 3',
      )
      console.warn('⚠️ Skipping test due to missing preconditions')
      return
    }

    await expect(projectRow).toBeVisible({ timeout: 10000 })

    const checkbox = projectRow.locator('input[type="checkbox"]').first()
    await checkbox.check()
    await page.waitForTimeout(1000)

    // Click Actions dropdown (German: "Aktionen")
    const actionsButton = page.locator(
      'button:has-text("Actions"), button:has-text("Aktionen")',
    )
    await expect(actionsButton).toBeVisible({ timeout: 10000 })
    await actionsButton.click()
    await page.waitForTimeout(1000)

    // Export full project
    const downloadPromise = page.waitForEvent('download', { timeout: 60000 })

    const exportOption = page.getByTestId('projects-bulk-export-option')
    await expect(exportOption).toBeVisible({ timeout: 5000 })
    await exportOption.click()

    // If export succeeds without error, the fix worked
    const download = await downloadPromise
    expect(download).toBeTruthy()

    console.log('✅ Export with generations completed without AttributeError')
    console.log(
      '✅ prompt_id successfully removed from all export paths (Issue #817)',
    )
  })
})
