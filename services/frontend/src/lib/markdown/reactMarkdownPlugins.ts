/**
 * Shared ReactMarkdown plugin configuration.
 *
 * `rehype-raw` lets the renderer pass through inline HTML (needed for the
 * `<u>` underline mark produced by MilkdownEditor, and the `<mark
 * data-color>` highlight of its rich-text mode). `rehype-sanitize` with
 * an allowlist that adds `u` and `mark` (only the known highlight colours
 * as `data-color`) to the default schema keeps that escape
 * hatch from turning into an XSS vector — `<script>`, event handlers, and
 * `javascript:` URLs are stripped by the default schema.
 */

import rehypeRaw from 'rehype-raw'
import rehypeSanitize, { defaultSchema } from 'rehype-sanitize'
import remarkGfm from 'remark-gfm'

import remarkDoubleAngles from '@/lib/markdown/remarkDoubleAngles'
import { HIGHLIGHT_COLORS } from '@/lib/markdown/remarkHtmlMarks'

const sanitizeSchema = {
  ...defaultSchema,
  tagNames: [...(defaultSchema.tagNames ?? []), 'u', 'mark'],
  attributes: {
    ...defaultSchema.attributes,
    mark: [['dataColor', ...HIGHLIGHT_COLORS]],
  },
}

export const markdownRemarkPlugins = [remarkDoubleAngles, remarkGfm]
export const markdownRehypePlugins: any[] = [
  rehypeRaw,
  [rehypeSanitize, sanitizeSchema],
]
