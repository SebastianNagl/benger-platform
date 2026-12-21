/**
 * Underline mark plugin for MilkdownEditor.
 *
 * CommonMark has no underline syntax, so this round-trips as inline
 * `<u>...</u>` HTML via the remarkUnderline plugin (the parser folds `<u>` html
 * node pairs into a synthetic `underline` mdast node; the stringifier emits them
 * back). Extracted verbatim from MilkdownEditor.tsx — the schema/command/keymap
 * trio is self-contained plugin wiring with no component dependency.
 */

import { commandsCtx } from '@milkdown/core'
import { toggleMark } from '@milkdown/prose/commands'
import { $command, $markSchema, $useKeymap } from '@milkdown/utils'

export const underlineSchema = $markSchema('underline', () => ({
  parseDOM: [{ tag: 'u' }],
  toDOM: () => ['u', 0],
  parseMarkdown: {
    match: (node) => node.type === 'underline',
    runner: (state, node, markType) => {
      state.openMark(markType)
      state.next(node.children)
      state.closeMark(markType)
    },
  },
  toMarkdown: {
    match: (mark) => mark.type.name === 'underline',
    runner: (state, mark) => {
      state.withMark(mark, 'underline')
    },
  },
}))

export const toggleUnderlineCommand = $command(
  'ToggleUnderline',
  (ctx) => () => toggleMark(underlineSchema.type(ctx)),
)

export const underlineKeymap = $useKeymap('underlineKeymap', {
  ToggleUnderline: {
    shortcuts: ['Mod-u'],
    command: (ctx) => {
      const commands = ctx.get(commandsCtx)
      return () => commands.call(toggleUnderlineCommand.key)
    },
  },
})
