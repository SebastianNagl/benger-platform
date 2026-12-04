// Import eslint-config-next flat config (16.x)
// Using CommonJS require since the package exports CommonJS
import { createRequire } from 'module'
const require = createRequire(import.meta.url)

const nextConfig = require('eslint-config-next/core-web-vitals')

// Style guard (docs/development/ui-style.md): a raw text field that draws
// its own frame (border, rounded corners or ring) instead of using the
// shared Input, Textarea or Select, which carry the app's pill look.
// Checkboxes, radios and other non-text inputs are not text fields. The
// shared components themselves are exempt below.
const OWN_FRAME = '/(^|\\s)(border|rounded|ring)(-[^\\s]+)?(\\s|$)/'
const RAW_TEXT_FIELD =
  "JSXOpeningElement[name.name=/^(input|textarea|select)$/]:not(:has(JSXAttribute[name.name='type'][value.value=/^(checkbox|radio|file|range|hidden|color)$/])) > JSXAttribute[name.name='className']"
const rawFieldMessage =
  'Use the shared Input, Textarea or Select (components/shared) instead of a raw field with its own border, rounding or ring; see docs/development/ui-style.md.'
const styleGuardRule = [
  'error',
  {
    selector: `${RAW_TEXT_FIELD} Literal[value=${OWN_FRAME}]`,
    message: rawFieldMessage,
  },
  {
    selector: `${RAW_TEXT_FIELD} TemplateElement[value.raw=${OWN_FRAME}]`,
    message: rawFieldMessage,
  },
]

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
