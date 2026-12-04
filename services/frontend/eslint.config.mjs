// Import eslint-config-next flat config (16.x)
// Using CommonJS require since the package exports CommonJS
import { createRequire } from 'module'
const require = createRequire(import.meta.url)

const nextConfig = require('eslint-config-next/core-web-vitals')

// Style guard (docs/development/ui-style.md): raw text fields and hand-made
// bordered boxes that should be shared components. The selectors live in
// eslint-style-guard.cjs, where a test runs them on examples.
const { styleGuardRule } = require('./eslint-style-guard.cjs')

const eslintConfig = [
  ...nextConfig,
  {
    ignores: [
      '.next/**',
      'out/**',
      'build/**',
      'node_modules/**',
      'coverage/**',
      'playwright-report/**',
    ],
  },
  {
    rules: {
      // Custom overrides
      'react/no-unescaped-entities': 'off',

      // React Hooks 7.x React Compiler rules - all violations fixed
      // Keep exhaustive-deps as warning (some patterns are intentional, with eslint-disable comments)
      'react-hooks/exhaustive-deps': 'warn',
      // Keep no-img-element as warning (dynamic/external images use eslint-disable)
      '@next/next/no-img-element': 'warn',

      'no-restricted-imports': [
        'error',
        {
          paths: [
            {
              name: 'vitest',
              message:
                'Please use Jest instead of Vitest. This project uses Jest for all testing.',
            },
          ],
          patterns: [
            {
              group: ['vitest', 'vitest/*'],
              message:
                'Vitest is not allowed. Use Jest for testing (jest.fn(), jest.mock(), etc.)',
            },
          ],
        },
      ],

      'no-restricted-syntax': styleGuardRule,
    },
  },
  {
    // The shared components are where the field styles live; test doubles
    // are not UI.
    files: [
      'src/components/shared/**',
      '**/__tests__/**',
      '**/__mocks__/**',
      '**/*.test.{ts,tsx}',
    ],
    rules: {
      'no-restricted-syntax': 'off',
    },
  },
]

export default eslintConfig
