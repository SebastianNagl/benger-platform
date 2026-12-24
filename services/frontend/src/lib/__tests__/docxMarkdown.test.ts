/** Exercise the uploaded Word Markdown contract with real ESM renderers. */
import { execFileSync } from 'node:child_process'

// Native ESM imports avoid replacing the actual Markdown/HTML parsers with Jest mocks.
function render(markdown: string, raw: boolean, gfm = false): HTMLElement {
  const html = execFileSync(
    process.execPath,
    [
      '--input-type=module',
      '-e',
      `import React from 'react';
       import {renderToStaticMarkup} from 'react-dom/server';
       import Markdown from 'react-markdown';
       import rehypeRaw from 'rehype-raw';
       import rehypeSanitize, {defaultSchema} from 'rehype-sanitize';
       import remarkGfm from 'remark-gfm';
       import {readFileSync} from 'node:fs';
       const {markdown, raw, gfm} = JSON.parse(readFileSync(0, 'utf8'));
       // The Markdown views allow <u> on top of the default schema.
       const schema = {...defaultSchema,
         tagNames: [...defaultSchema.tagNames, 'u']};
       process.stdout.write(renderToStaticMarkup(React.createElement(Markdown,
         {remarkPlugins: gfm ? [remarkGfm] : [],
          rehypePlugins: raw ? [rehypeRaw, [rehypeSanitize, schema]] : []},
         markdown)));`,
    ],
    {
      input: JSON.stringify({ markdown, raw, gfm }),
      encoding: 'utf8',
      cwd: process.cwd(),
    },
  )
  const element = document.createElement('div')
  element.innerHTML = html
  return element
}

function editRoundTrip(markdown: string): {
  paragraphs: string[]
  markdown: string
} {
  return JSON.parse(
    execFileSync(
      process.execPath,
      [
        '--input-type=module',
        '-e',
        `
    import {JSDOM} from 'jsdom';
    import {readFileSync} from 'node:fs';
    const dom = new JSDOM('<!doctype html><html><body><div id="root"></div></body></html>',
      {pretendToBeVisual:true,url:'http://localhost'});
    for (const key of Object.getOwnPropertyNames(dom.window)) {
      if (!(key in globalThis)) Object.defineProperty(globalThis,key,
        {value:dom.window[key],configurable:true});
    }
    for (const key of ['Event','CustomEvent','navigator','getComputedStyle']) {
      Object.defineProperty(globalThis,key,{value:dom.window[key],configurable:true});
    }
    for (const key of ['addEventListener','removeEventListener','dispatchEvent',
                      'requestAnimationFrame','cancelAnimationFrame']) {
      Object.defineProperty(globalThis,key,
        {value:dom.window[key].bind(dom.window),configurable:true});
    }
    const {Editor,rootCtx,defaultValueCtx} = await import('@milkdown/core');
    const {commonmark} = await import('@milkdown/preset-commonmark');
    const {gfm} = await import('@milkdown/preset-gfm');
    const {getMarkdown} = await import('@milkdown/utils');
    const root = document.getElementById('root');
    const markdown = JSON.parse(readFileSync(0,'utf8'));
    const editor = await Editor.make().config(ctx => {
      ctx.set(rootCtx,root); ctx.set(defaultValueCtx,markdown);
    }).use(commonmark).use(gfm).create();
    const result = {
      paragraphs: Array.from(root.querySelectorAll('p'), p=>p.textContent),
      markdown: editor.action(getMarkdown()),
    };
    await editor.destroy();
    process.stdout.write(JSON.stringify(result));
  `,
      ],
      { input: JSON.stringify(markdown), encoding: 'utf8', cwd: process.cwd() },
    ),
  )
}

describe.each([false, true])(
  'Word Markdown with raw HTML enabled: %s',
  (raw) => {
    it('displays the exact Word labels and French quotation marks', () => {
      // The API regression pins this Markdown output for french-outline.docx:
      // labels Markdown cannot show stay text, "1." is an ordered list with
      // the lettered item nested inside.
      const markdown =
        '<&lt;bonjour>> « salut »\n\nI. Roman one\n\nII. Roman two\n\nA) Upper A\n\nB) Upper B\n\n1. Decimal one\n\n   a) Lower a'
      const expectLabels = (element: HTMLElement) => {
        expect(
          Array.from(
            element.querySelectorAll(':scope > p'),
            (p) => p.textContent,
          ),
        ).toEqual([
          '<<bonjour>> « salut »',
          'I. Roman one',
          'II. Roman two',
          'A) Upper A',
          'B) Upper B',
        ])
        const list = element.querySelector(':scope > ol')
        expect(list).not.toBeNull()
        // No start attribute: the browser shows "1.".
        expect(list?.getAttribute('start') ?? '1').toBe('1')
        const items = list!.querySelectorAll(':scope > li')
        expect(items).toHaveLength(1)
        expect(
          Array.from(items[0].querySelectorAll('p'), (p) => p.textContent),
        ).toEqual(['Decimal one', 'a) Lower a'])
        expect(element.querySelector('bonjour')).toBeNull()
      }
      expectLabels(render(markdown, raw))

      // The upload is opened and saved in Milkdown before graders read it.
      const saved = editRoundTrip(markdown)
      expect(saved.paragraphs).toEqual([
        '<<bonjour>> « salut »',
        'I. Roman one',
        'II. Roman two',
        'A) Upper A',
        'B) Upper B',
        'Decimal one',
        'a) Lower a',
      ])
      expectLabels(render(saved.markdown, raw))
    })

    it('keeps literal tags and entity-looking text visible', () => {
      const element = render(
        '<< salut >> &lt;em>texte&lt;/em> &amp;lt; GmbH & Co. > 2',
        raw,
      )
      expect(element.textContent).toBe(
        '<< salut >> <em>texte</em> &lt; GmbH & Co. > 2',
      )
      expect(element.querySelector('em')).toBeNull()
    })

    it('keeps markup split across Word runs literal after a save', () => {
      // The API pins this Markdown for runs '<<' | 'bonjour' | '>> fin' and so on.
      const markdown =
        '<&lt;bonjour>> fin\n\n&lt;/b>\n\nGmbH &amp;amp; Co\n\n&amp;#x41; & fin'
      const expected = [
        '<<bonjour>> fin',
        '</b>',
        'GmbH &amp; Co',
        '&#x41; & fin',
      ]
      const element = render(markdown, raw)
      expect(
        Array.from(element.querySelectorAll('p'), (p) => p.textContent),
      ).toEqual(expected)
      expect(element.querySelector('bonjour')).toBeNull()

      const saved = editRoundTrip(markdown)
      expect(saved.paragraphs).toEqual(expected)
      expect(
        Array.from(
          render(saved.markdown, raw).querySelectorAll('p'),
          (p) => p.textContent,
        ),
      ).toEqual(expected)
    })

    it('keeps labels and quotation marks in footnotes and endnotes', () => {
      // The API pins this Markdown for a footnote and an endnote with Word lists.
      const markdown =
        'Body[^1][^2]\n\n[^1]: I. Voir <&lt;bonjour>>\n\n    II. <&lt;salut>> ici\n\n[^2]: a) Fin &lt;/b> &amp;amp;'
      for (const element of [
        render(markdown, raw, true),
        render(editRoundTrip(markdown).markdown, raw, true),
      ]) {
        expect(element.querySelectorAll('sup a')).toHaveLength(2)
        const notes = Array.from(
          element.querySelectorAll('section li'),
          (li) => li.textContent ?? '',
        )
        expect(notes).toHaveLength(2)
        expect(notes[0]).toContain('I. Voir <<bonjour>>')
        expect(notes[0]).toContain('II. <<salut>> ici')
        expect(notes[1]).toContain('a) Fin </b> &amp;')
        expect(element.querySelector('bonjour')).toBeNull()
        expect(element.querySelector('section b')).toBeNull()
      }
    })

    it('does not renumber decimal parenthesis labels', () => {
      const element = render('7\\) First\n\n8\\) Second', raw)
      expect(
        Array.from(element.querySelectorAll('p'), (p) => p.textContent),
      ).toEqual(['7) First', '8) Second'])
      expect(element.querySelector('ol')).toBeNull()
    })

    it('still renders existing Markdown formatting and lists', () => {
      const element = render(
        '**Bold** and *italic* [link](https://example.org)\n\n- One\n- Two',
        raw,
      )
      expect(element.querySelector('strong')?.textContent).toBe('Bold')
      expect(element.querySelector('em')?.textContent).toBe('italic')
      expect(element.querySelector('a')?.getAttribute('href')).toBe(
        'https://example.org',
      )
      expect(element.querySelectorAll('li')).toHaveLength(2)
    })
  },
)

describe('Word formatting in the uploaded Markdown', () => {
  // test_docx_markdown.py pins this Markdown (FORMATTED_SOLUTION) for a Word
  // file with a heading, underline, bold inside a word, a footnote, nested
  // numbered and bullet lists, strikethrough, a table and superscript.
  const markdown =
    '# Lösung\n\n' +
    '<u>Obersatz</u>: K könnte gegen V einen Anspruch auf **Kaufpreis**zahlung haben[^1].\n\n' +
    '1. Angebot\n\n   a) Willenserklärung\n\n   b) Zugang\n\n2. Annahme\n\n' +
    '- Gegenrechte\n  - ~~verjährt~~\n\n' +
    '| Merkmal | Ergebnis |\n| --- | --- |\n| Fläche | 10 m<sup>2</sup> |\n\n' +
    '[^1]: Vgl. § 433 II BGB.'

  const expectFormatting = (element: HTMLElement) => {
    expect(element.querySelector('h1')?.textContent).toBe('Lösung')
    expect(element.querySelector('u')?.textContent).toBe('Obersatz')
    expect(element.querySelector('strong')?.textContent).toBe('Kaufpreis')
    expect(element.querySelector('del')?.textContent).toBe('verjährt')
    expect(element.querySelector('td sup')?.textContent).toBe('2')

    const ordered = element.querySelector(':scope > ol')!
    const items = ordered.querySelectorAll(':scope > li')
    expect(items).toHaveLength(2)
    expect(
      Array.from(items[0].querySelectorAll('p'), (p) => p.textContent),
    ).toEqual(['Angebot', 'a) Willenserklärung', 'b) Zugang'])
    expect(items[1].textContent?.trim()).toBe('Annahme')
    expect(
      element.querySelector(':scope > ul > li > ul > li')?.textContent,
    ).toBe('verjährt')

    expect(
      Array.from(element.querySelectorAll('th'), (th) => th.textContent),
    ).toEqual(['Merkmal', 'Ergebnis'])
    expect(
      Array.from(element.querySelectorAll('td'), (td) => td.textContent),
    ).toEqual(['Fläche', '10 m2'])

    expect(element.querySelector('p sup a')?.textContent).toBe('1')
    expect(element.querySelector('section li')?.textContent).toContain(
      'Vgl. § 433 II BGB.',
    )
  }

  it('renders in the Markdown views (GFM, sanitized inline HTML)', () => {
    expectFormatting(render(markdown, true, true))
  })

  it('keeps its form after a save in the editor', () => {
    expectFormatting(render(editRoundTrip(markdown).markdown, true, true))
  })
})
