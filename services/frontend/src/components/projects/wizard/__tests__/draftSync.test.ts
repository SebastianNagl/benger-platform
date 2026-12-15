/**
 * Pure helpers of the wizard's draft mode: the saved state, the row hash and
 * the task-sync plan (match by position, keep / replace / re-import / import
 * / delete).
 */

import type { WizardDraftTask } from '@/lib/api/wizardDrafts'
import {
  affectedTasks,
  canonicalJson,
  draftImportRows,
  hashRows,
  planIsEmpty,
  planTaskSync,
  restoreWizardState,
  rowHash,
  serializeWizardState,
  sha256Hex,
  wizardRowInnerId,
} from '../draftSync'
import { INITIAL_WIZARD_DATA } from '../types'

const task = (
  id: string,
  rowIndex: number | null,
  hash: string | null,
  extra: Partial<WizardDraftTask> = {},
): WizardDraftTask => ({
  id,
  inner_id: rowIndex === null ? 99 : rowIndex + 1,
  row_index: rowIndex,
  row_hash: hash,
  sheets: [],
  generating: 0,
  ...extra,
})

describe('sha256Hex', () => {
  it('matches the FIPS 180-4 test vectors', () => {
    expect(sha256Hex('')).toBe(
      'e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855',
    )
    expect(sha256Hex('abc')).toBe(
      'ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad',
    )
    expect(
      sha256Hex('abcdbcdecdefdefgefghfghighijhijkijkljklmklmnlmnomnopnopq'),
    ).toBe('248d6a61d20638b8e5c026930c3e6039a33ce45964ff2167f6ecedd419db06c1')
  })

  it('hashes the UTF-8 bytes, also beyond one block', () => {
    // Python: hashlib.sha256("Prüfung ✓ 𝄞".encode()).hexdigest()
    expect(sha256Hex('Prüfung ✓ 𝄞')).toBe(
      '9bf53db76a4342862eda5ee0f1dba7aa8175abea00605e40238a6a424204efcc',
    )
    expect(sha256Hex('a'.repeat(1000))).toBe(
      '41edece42d63e8d9bf515a9ba6932e1c20cbc9f5a5d134645adb5db1b9737ea3',
    )
    expect(sha256Hex('Prüfung')).not.toBe(sha256Hex('Prufung'))
  })
})

describe('canonicalJson and rowHash', () => {
  it('sorts keys at every level and drops undefined', () => {
    expect(
      canonicalJson({ b: 1, a: { d: [3, { z: 1, y: 2 }], c: undefined } }),
    ).toBe('{"a":{"d":[3,{"y":2,"z":1}]},"b":1}')
    expect(canonicalJson(undefined)).toBe('null')
    expect(canonicalJson('x')).toBe('"x"')
  })

  it('gives one hash per content whatever the key order', () => {
    expect(rowHash({ data: { a: 1, b: 2 } })).toBe(
      rowHash({ data: { b: 2, a: 1 } }),
    )
    expect(rowHash({ data: { a: 1 } })).not.toBe(rowHash({ data: { a: 2 } }))
  })
})

describe('serializeWizardState / restoreWizardState', () => {
  it('drops the File, keeps the import record and fills missing keys', () => {
    const file = new File(['x'], 'exam.json')
    const state = serializeWizardState(
      { ...INITIAL_WIZARD_DATA, title: 'K', selectedFile: file },
      { rowCount: 2, fileName: 'exam.json' },
    )
    expect(state.selectedFile).toBeUndefined()
    expect(state.title).toBe('K')
    expect(state.draftImport).toEqual({ rowCount: 2, fileName: 'exam.json' })

    const restored = restoreWizardState({
      ...state,
      features: { rubric: true },
      settings: { strict_timer_enabled: true },
      draftCloudImported: ['a', 3, 'b'],
    })
    expect(restored.data.selectedFile).toBeNull()
    expect(restored.data.features).toEqual({
      ...INITIAL_WIZARD_DATA.features,
      rubric: true,
    })
    expect(restored.data.settings.strict_timer_enabled).toBe(true)
    expect(restored.data.settings.assignment_mode).toBe('open')
    expect(restored.draftImport).toEqual({ rowCount: 2, fileName: 'exam.json' })
    expect(restored.cloudImported).toEqual(['a', 'b'])
    expect('draftImport' in restored.data).toBe(false)
  })

  it('keeps the instructions step of a draft that holds instructions', () => {
    // Drafts saved before the instructions switch existed carry no key.
    expect(
      restoreWizardState({
        instructions: 'Lies die Angabe genau.',
        features: { annotation: true },
      }).data.features.annotationInstructions,
    ).toBe(true)
    expect(
      restoreWizardState({
        conditionalInstructions: [{ id: 'v1', content: 'x', weight: 1 }],
        features: { annotation: true },
      }).data.features.annotationInstructions,
    ).toBe(true)
    expect(
      restoreWizardState({
        instructions: '  ',
        features: { annotation: true },
      }).data.features.annotationInstructions,
    ).toBe(false)
    // A stored choice wins.
    expect(
      restoreWizardState({
        instructions: 'x',
        features: { annotation: true, annotationInstructions: false },
      }).data.features.annotationInstructions,
    ).toBe(false)
  })

  it('restores an empty state to the initial wizard state', () => {
    const restored = restoreWizardState(null)
    expect(restored.data).toEqual(INITIAL_WIZARD_DATA)
    expect(restored.draftImport).toBeNull()
    expect(restored.cloudImported).toEqual([])
    expect(
      restoreWizardState({ draftCloudImported: 'x' }).cloudImported,
    ).toEqual([])
  })
})

describe('planTaskSync', () => {
  const rows = hashRows([
    { data: { sv: 'Fall 1' } },
    { data: { sv: 'Fall 2' } },
    { data: { sv: 'Fall 3' } },
  ])

  it('imports every row into an empty draft', () => {
    const plan = planTaskSync(rows, [])
    expect(plan.create.map((r) => r.index)).toEqual([0, 1, 2])
    expect(plan.keep).toEqual([])
    expect(planIsEmpty(plan)).toBe(false)
  })

  it('keeps tasks whose row is unchanged and is empty then', () => {
    const tasks = rows.map((r) => task(`t${r.index}`, r.index, r.hash))
    const plan = planTaskSync(rows, tasks)
    expect(plan.keep.map((k) => k.task.id)).toEqual(['t0', 't1', 't2'])
    expect(planIsEmpty(plan)).toBe(true)
  })

  it('replaces a changed row in place, imports new rows and deletes extra tasks', () => {
    const tasks = [
      task('t0', 0, rows[0].hash),
      task('t1', 1, 'old'),
      task('t2', 2, rows[2].hash),
      task('t3', 3, 'gone'),
      task('manual', null, null),
    ]
    const plan = planTaskSync(rows.slice(0, 2), tasks)
    expect(plan.keep.map((k) => k.task.id)).toEqual(['t0'])
    expect(plan.update.map((u) => u.task.id)).toEqual(['t1'])
    expect(plan.remove.map((t) => t.id).sort()).toEqual(['t2', 't3'])
    expect(plan.create).toEqual([])
    // A task the wizard did not import is never touched.
    expect(JSON.stringify(plan)).not.toContain('manual')
  })

  it('re-imports a changed row that carries more than its data', () => {
    const nested = hashRows([
      { data: { sv: 'Fall 1' }, annotations: [{ result: [] }] },
    ])
    const plan = planTaskSync(nested, [task('t0', 0, 'old')])
    expect(plan.update).toEqual([])
    expect(plan.remove.map((t) => t.id)).toEqual(['t0'])
    expect(plan.create.map((r) => r.index)).toEqual([0])
  })

  it('replaces a row that carries a title in place instead of re-importing it', () => {
    const titled = hashRows([{ data: { sv: 'Fall 1' }, title: 'Neu' }])
    const plan = planTaskSync(titled, [
      task('t0', 0, rowHash({ data: { sv: 'Fall 1' }, title: 'Alt' })),
    ])
    expect(plan.update.map((u) => u.task.id)).toEqual(['t0'])
    expect(plan.remove).toEqual([])
    expect(plan.create).toEqual([])
    // The old draft stored no data hash; its row held only data, so the
    // content is known to be unchanged when the data alone hashes alike.
    const dataOnly = planTaskSync(titled, [
      task('t0', 0, rowHash({ data: { sv: 'Fall 1' } })),
    ])
    expect(dataOnly.update[0].dataChanged).toBe(false)
    expect(plan.update[0].dataChanged).toBe(true)
  })

  it('removes a duplicate task at one position', () => {
    const plan = planTaskSync(rows.slice(0, 1), [
      task('a', 0, rows[0].hash),
      task('b', 0, rows[0].hash),
    ])
    expect(plan.keep.map((k) => k.task.id)).toEqual(['a'])
    expect(plan.remove.map((t) => t.id)).toEqual(['b'])
  })

  it('imports a whole-file envelope again on any change', () => {
    const tasks = [task('t0', 0, rows[0].hash), task('t1', 1, 'old')]
    const plan = planTaskSync(rows.slice(0, 2), tasks, { wholeFile: true })
    expect(plan.create.map((r) => r.index)).toEqual([0, 1])
    expect(plan.remove.map((t) => t.id).sort()).toEqual(['t0', 't1'])
    const same = planTaskSync(
      rows.slice(0, 2),
      [task('t0', 0, rows[0].hash), task('t1', 1, rows[1].hash)],
      { wholeFile: true },
    )
    expect(planIsEmpty(same)).toBe(true)
  })

  it('names the changed or deleted tasks that hold sheets or generations', () => {
    const sheet = { id: 's', status: 'active', review_state: 'confirmed' }
    const plan = planTaskSync(rows.slice(0, 1), [
      task('t0', 0, 'old', { sheets: [sheet] }),
      task('t1', 1, 'x', { generating: 1 }),
      task('t2', 2, 'y'),
    ])
    expect(affectedTasks(plan).map((t) => t.id)).toEqual(['t0', 't1'])
  })
})

describe('planTaskSync with stable row ids', () => {
  // Rows of the structured exam entry: each carries a stable id in its meta.
  const exam = (id: string, sv: string, title?: string) => ({
    data: { sv },
    meta: { wizard_row_id: id },
    ...(title === undefined ? {} : { title }),
  })
  const sheet = { id: 's', status: 'active', review_state: 'confirmed' }
  // The draft's tasks as the server lists them after rows were synced.
  const synced = (rows: ReturnType<typeof hashRows>) =>
    rows.map((r) =>
      task(`t-${r.rowId}`, r.index, r.hash, {
        row_id: r.rowId,
        data_hash: r.dataHash,
        sheets: [sheet],
      }),
    )
  const before = hashRows([
    exam('a', 'Fall A'),
    exam('b', 'Fall B'),
    exam('c', 'Fall C'),
  ])

  it('moves the following tasks when a row is inserted, and keeps their sheets', () => {
    const rows = hashRows([
      exam('n', 'Neu'),
      exam('a', 'Fall A'),
      exam('b', 'Fall B'),
      exam('c', 'Fall C'),
    ])
    const plan = planTaskSync(rows, synced(before))
    expect(plan.create.map((r) => r.rowId)).toEqual(['n'])
    expect(plan.remove).toEqual([])
    expect(
      plan.update.map((u) => [u.task.id, u.row.index, u.dataChanged]),
    ).toEqual([
      ['t-a', 1, false],
      ['t-b', 2, false],
      ['t-c', 3, false],
    ])
    // Nothing is set aside, so there is nothing to confirm.
    expect(affectedTasks(plan)).toEqual([])
  })

  it('deletes only the removed row and moves the rest up', () => {
    const rows = hashRows([exam('a', 'Fall A'), exam('c', 'Fall C')])
    const plan = planTaskSync(rows, synced(before))
    expect(plan.keep.map((k) => k.task.id)).toEqual(['t-a'])
    expect(plan.update.map((u) => [u.task.id, u.row.index])).toEqual([
      ['t-c', 1],
    ])
    expect(plan.remove.map((t) => t.id)).toEqual(['t-b'])
    expect(plan.create).toEqual([])
    expect(affectedTasks(plan).map((t) => t.id)).toEqual(['t-b'])
  })

  it('reorders tasks without touching their content', () => {
    const rows = hashRows([
      exam('c', 'Fall C'),
      exam('a', 'Fall A'),
      exam('b', 'Fall B'),
    ])
    const plan = planTaskSync(rows, synced(before))
    expect(
      plan.update.map((u) => [u.task.id, u.row.index, u.dataChanged]),
    ).toEqual([
      ['t-c', 0, false],
      ['t-a', 1, false],
      ['t-b', 2, false],
    ])
    expect(plan.create).toEqual([])
    expect(plan.remove).toEqual([])
  })

  it('updates a task in place when only its title changed', () => {
    const titled = hashRows([
      exam('a', 'Fall A', 'Kaufvertrag'),
      exam('b', 'Fall B'),
    ])
    const tasks = synced(
      hashRows([exam('a', 'Fall A', 'Alt'), exam('b', 'Fall B')]),
    )
    const plan = planTaskSync(titled, tasks)
    expect(plan.update.map((u) => [u.task.id, u.dataChanged])).toEqual([
      ['t-a', false],
    ])
    expect(plan.remove).toEqual([])
    expect(plan.create).toEqual([])
    expect(affectedTasks(plan)).toEqual([])
  })

  it('names a task whose content changed as setting its sheets aside', () => {
    const rows = hashRows([
      exam('a', 'Fall A, neu'),
      exam('b', 'Fall B'),
      exam('c', 'Fall C'),
    ])
    const plan = planTaskSync(rows, synced(before))
    expect(plan.update.map((u) => [u.task.id, u.dataChanged])).toEqual([
      ['t-a', true],
    ])
    expect(affectedTasks(plan).map((t) => t.id)).toEqual(['t-a'])
  })

  it('matches rows with ids by position to the tasks of an older draft', () => {
    const legacy = hashRows([
      { data: { sv: 'Fall A' } },
      { data: { sv: 'Fall B' } },
    ])
    const tasks = legacy.map((r) => task(`t${r.index}`, r.index, r.hash))
    const rows = hashRows([exam('a', 'Fall A', 'Titel'), exam('b', 'Fall B')])
    const plan = planTaskSync(rows, tasks)
    expect(
      plan.update.map((u) => [u.task.id, u.row.rowId, u.dataChanged]),
    ).toEqual([
      ['t0', 'a', false],
      ['t1', 'b', false],
    ])
    expect(plan.create).toEqual([])
    expect(plan.remove).toEqual([])
  })

  it('never hands a task with one row id to a row with another', () => {
    const tasks = synced(hashRows([exam('a', 'Fall A')]))
    const plan = planTaskSync(hashRows([exam('z', 'Fall A')]), tasks)
    expect(plan.create.map((r) => r.rowId)).toEqual(['z'])
    expect(plan.remove.map((t) => t.id)).toEqual(['t-a'])
  })

  it('treats a repeated row id as no id, and imports that row without it', () => {
    const rows = hashRows([exam('a', 'Fall A'), exam('a', 'Kopie')])
    expect(rows.map((r) => r.rowId)).toEqual(['a', null])
    const out = draftImportRows(rows)
    expect(out[0].meta.wizard_row_id).toBe('a')
    expect(out[1].meta).not.toHaveProperty('wizard_row_id')
    // Synced once, the next run is empty (the copy sits at its position).
    const tasks = [
      task('t-a', 0, rows[0].hash, { row_id: 'a' }),
      task('t-copy', 1, rows[1].hash, { row_id: null }),
    ]
    expect(planIsEmpty(planTaskSync(rows, tasks))).toBe(true)
    // Two tasks with one id: the first one keeps it, the other goes.
    const doubled = planTaskSync(hashRows([exam('a', 'Fall A')]), [
      task('t1', 0, rows[0].hash, { row_id: 'a' }),
      task('t2', 1, rows[0].hash, { row_id: 'a' }),
    ])
    expect(doubled.keep.map((k) => k.task.id)).toEqual(['t1'])
    expect(doubled.remove.map((t) => t.id)).toEqual(['t2'])
  })

  it('carries the row number only for a row without its own string id', () => {
    const rows = hashRows([
      exam('a', 'Fall A'),
      { ...exam('b', 'Fall B'), id: 'task-9' },
    ])
    expect(rows.map((r) => wizardRowInnerId(r))).toEqual([1, undefined])
  })
})

describe('draftImportRows', () => {
  it('carries the position as id and the hash and position in meta', () => {
    const rows = hashRows([
      { data: { sv: 'A' }, meta: { source: 'x' } },
      { id: 7, data: { sv: 'B' } },
      { id: 'export-uuid', data: { sv: 'C' } },
    ])
    const out = draftImportRows(rows)
    expect(out[0]).toEqual({
      id: 1,
      data: { sv: 'A' },
      meta: {
        source: 'x',
        wizard_row_hash: rows[0].hash,
        wizard_row_index: 0,
        wizard_data_hash: rowHash({ sv: 'A' }),
      },
    })
    expect(out[1].id).toBe(2)
    expect(out[2].id).toBe('export-uuid')
    expect(out[2].meta.wizard_row_index).toBe(2)
  })
})
