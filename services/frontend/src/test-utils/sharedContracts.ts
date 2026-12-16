import fs from 'fs'
import path from 'path'

/**
 * Absolute path of `services/shared/contracts/<parts>`, the contracts the
 * frontend and the API suites both test against.
 *
 * It walks up from `fromDir` (a test's `__dirname`) to the first ancestor
 * holding `shared/contracts`, instead of counting `..` segments: Stryker runs
 * the tests from a copy in `services/frontend/.stryker-tmp/sandbox-*`, two
 * levels deeper than the checkout, where a fixed relative path points into
 * `.stryker-tmp` and the contract is not found.
 */
export function sharedContractPath(fromDir: string, ...parts: string[]) {
  let dir = path.resolve(fromDir)
  for (;;) {
    const contracts = path.join(dir, 'shared', 'contracts')
    if (fs.existsSync(contracts) && fs.statSync(contracts).isDirectory()) {
      return path.join(contracts, ...parts)
    }
    const parent = path.dirname(dir)
    if (parent === dir) {
      throw new Error(`no shared/contracts above ${fromDir}`)
    }
    dir = parent
  }
}
