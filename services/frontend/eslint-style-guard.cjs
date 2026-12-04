/**
 * The style guard of eslint.config.mjs (rule `no-restricted-syntax`), kept
 * apart so src/__tests__/eslintStyleGuard.test.ts can run it on examples.
 * See docs/development/ui-style.md.
 */

// A raw text field that draws its own frame (border, rounded corners or
// ring) instead of using the shared Input, Textarea or Select, which carry
// the app's pill look. Checkboxes, radios and other non-text inputs are not
// text fields. The shared components themselves are exempt (eslint.config.mjs).
const OWN_FRAME = '/(^|\\s)(border|rounded|ring)(-[^\\s]+)?(\\s|$)/'
const RAW_TEXT_FIELD =
  "JSXOpeningElement[name.name=/^(input|textarea|select)$/]:not(:has(JSXAttribute[name.name='type'][value.value=/^(checkbox|radio|file|range|hidden|color)$/])) > JSXAttribute[name.name='className']"
const rawFieldMessage =
  'Use the shared Input, Textarea or Select (components/shared) instead of a raw field with its own border, rounding or ring; see docs/development/ui-style.md.'
// A hand-made bordered box: one class string with rounded corners and a
// plain all-round border, the look of a notice, a card, a group of fields
// or a chip that the shared Alert, Card, ItemGroup, Badge and Button
// already have. Separators (border-t, border-b) and dashed drop zones
// (border-2) are not boxes. Only classes written in one string are seen.
const HAND_MADE_BOX =
  '/^(?=.*(^|\\s)rounded(-[^\\s]+)?(\\s|$))(?=.*(^|\\s)border(\\s|$))/'
const CLASS_NAME = "JSXAttribute[name.name='className']"
const handMadeBoxMessage =
  'Use the shared Alert (notice), Card (boxed content), ItemGroup (repeated group of fields), Badge or Button (chip) instead of a hand-made box with rounded corners and a border; see docs/development/ui-style.md.'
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
  {
    selector: `${CLASS_NAME} Literal[value=${HAND_MADE_BOX}]`,
    message: handMadeBoxMessage,
  },
  {
    selector: `${CLASS_NAME} TemplateElement[value.raw=${HAND_MADE_BOX}]`,
    message: handMadeBoxMessage,
  },
]

module.exports = { styleGuardRule }
