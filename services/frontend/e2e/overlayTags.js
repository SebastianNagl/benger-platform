/**
 * Playwright tags of the extension overlays: `@rubric`, `@extended`,
 * `@compliance`, one per overlay of the manifest
 * (src/lib/extensions/overlays.js).
 *
 * A spec that needs an overlay carries its tag and lives in that overlay's
 * repository; it is copied into e2e/ to run against a test stack built with
 * the overlay. `E2E_OVERLAYS` names the overlays the stack under test was
 * built with (comma separated, e.g. `rubric` or `rubric,extended`; empty for
 * the community stack). When it is set, playwright.config.ts skips every spec
 * tagged for an overlay the stack lacks. When it is unset nothing is filtered
 * here, so an explicit `--grep @extended` run (the extended overlay's nightly)
 * keeps working unchanged.
 *
 * CommonJS so plain Node (and Jest) can load it as well as Playwright.
 */
const { OVERLAYS } = require('../src/lib/extensions/overlays.js')

/** `{ overlay name: tag }`, in manifest order. */
const OVERLAY_TAGS = Object.fromEntries(
  OVERLAYS.map((o) => [o.name, `@${o.name}`]),
)

/** The overlay names of an `E2E_OVERLAYS` value (trimmed, blanks dropped). */
function parseOverlays(raw) {
  return String(raw || '')
    .split(',')
    .map((name) => name.trim())
    .filter(Boolean)
}

/**
 * The `grepInvert` for a stack built with the overlays in `raw` (an
 * `E2E_OVERLAYS` value): the tags of every other overlay, or undefined when
 * `raw` is undefined (no filter) or the stack has every overlay.
 */
function overlayGrepInvert(raw) {
  if (raw === undefined) return undefined
  const present = new Set(parseOverlays(raw))
  const unknown = [...present].filter((name) => !(name in OVERLAY_TAGS))
  if (unknown.length > 0) {
    throw new Error(
      `E2E_OVERLAYS names unknown overlays: ${unknown.join(', ')} (known: ${Object.keys(OVERLAY_TAGS).join(', ')})`,
    )
  }
  const missing = Object.entries(OVERLAY_TAGS)
    .filter(([name]) => !present.has(name))
    .map(([, tag]) => tag)
  if (missing.length === 0) return undefined
  return new RegExp(`(${missing.join('|')})\\b`)
}

module.exports = { OVERLAY_TAGS, overlayGrepInvert, parseOverlays }
