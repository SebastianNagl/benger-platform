/**
 * The extension overlays a frontend build can enable, in their usual load
 * order: the one place that names them.
 *
 * Each overlay is a private frontend tree that CI copies (or the dev stack
 * bind-mounts) into `dir` next to next.config.js and that the build imports
 * as `pkg`. The overlay for rubric functionality comes first because the
 * extended overlay builds on it; compliance builds on neither.
 *
 * CommonJS on purpose: next.config.js and tailwind.config.js are loaded by
 * Node directly, and src/lib/extensions/enabled.ts reads the same list. Two
 * places still name the overlays literally because they need static
 * specifiers: the import map in ./index.ts and the module declarations in
 * ./extended.d.ts. The type of the import map requires one entry per name
 * here, the type check requires a declaration for each specifier it imports,
 * and __tests__/overlays.test.ts runs the loader to check that each name
 * imports its own package.
 */
const OVERLAYS = /** @type {const} */ ([
  { name: 'rubric', dir: 'benger-rubric-frontend', pkg: '@benger/rubric' },
  {
    name: 'extended',
    dir: 'benger-extended-frontend',
    pkg: '@benger/extended',
  },
  {
    name: 'compliance',
    dir: 'benger-compliance-frontend',
    pkg: '@benger/compliance',
  },
])

module.exports = { OVERLAYS }
