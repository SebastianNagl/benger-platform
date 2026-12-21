import type { Root } from 'mdast'
import {
  defaultHandlers,
  type Handle,
  type Options,
} from 'mdast-util-to-markdown'
import type { Code, Extension } from 'micromark-util-types'
import type { Plugin } from 'unified'

/** Keep an existing serializer's whitespace policy while preserving <<. */
export function doubleAngleTextHandler(
  handler: Handle = defaultHandlers.text!,
): Handle {
  return (...args) => handler(...args).replace(/(?<![<\\])<\\</g, '<<')
}

/** French quotation marks typed as <<text>> are prose, even when <text>
 * would otherwise be an HTML tag. Consume the opening pair together before
 * CommonMark's HTML tokenizer can take the second angle bracket. Keeping
 * this in the parser also covers Milkdown imports and preserves positions
 * used to anchor comments. Actual HTML still goes through sanitization.
 */
const remarkDoubleAngles: Plugin<[], Root> = function () {
  const data = this.data() as {
    micromarkExtensions?: Extension[]
    toMarkdownExtensions?: Options[]
  }
  ;(data.micromarkExtensions ??= []).push({
    text: {
      60: {
        name: 'doubleAngles',
        tokenize(effects, ok, nok) {
          return first
          function first(code: Code) {
            effects.enter('data')
            effects.consume(code)
            return second
          }
          function second(code: Code) {
            if (code !== 60) return nok(code)
            effects.consume(code)
            effects.exit('data')
            return ok
          }
        },
      },
    },
  })
  ;(data.toMarkdownExtensions ??= []).push({
    handlers: {
      text: doubleAngleTextHandler(),
    },
  })
}

export default remarkDoubleAngles
