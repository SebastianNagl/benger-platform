/** Exercise the uploaded Word Markdown contract with real ESM renderers. */
import { execFileSync } from 'node:child_process'

// Native ESM imports avoid replacing the actual Markdown/HTML parsers with Jest mocks.
function render(markdown: string, raw: boolean): HTMLElement {
  const html = execFileSync(
    process.execPath,
    [
      '--input-type=module',
      '-e',
      `import React from 'react';
       import {renderToStaticMarkup} from 'react-dom/server';
       import Markdown from 'react-markdown';
       import rehypeRaw from 'rehype-raw';
       import rehypeSanitize from 'rehype-sanitize';
       import {readFileSync} from 'node:fs';
       const {markdown, raw} = JSON.parse(readFileSync(0, 'utf8'));
       process.stdout.write(renderToStaticMarkup(React.createElement(Markdown,
         {rehypePlugins: raw ? [rehypeRaw, rehypeSanitize] : []}, markdown)));`,
    ],
    {
      input: JSON.stringify({ markdown, raw }),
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
      // The API regression pins this Markdown output for french-outline.docx.
      const markdown =
        '<&lt;bonjour>> « salut »\n\nI. Roman one\n\nII. Roman two\n\nA) Upper A\n\nB) Upper B\n\n1\\. Decimal one\n\na) Lower a'
      const element = render(markdown, raw)
      expect(
        Array.from(element.querySelectorAll('p'), (p) => p.textContent),
      ).toEqual([
        '<<bonjour>> « salut »',
        'I. Roman one',
        'II. Roman two',
        'A) Upper A',
        'B) Upper B',
        '1. Decimal one',
        'a) Lower a',
      ])
      expect(element.querySelector('ol')).toBeNull()
      expect(element.querySelector('bonjour')).toBeNull()

      // The upload is opened and saved in Milkdown before graders read it.
      const saved = editRoundTrip(markdown)
      expect(saved.paragraphs).toEqual(
        Array.from(element.querySelectorAll('p'), (p) => p.textContent),
      )
      const savedElement = render(saved.markdown, raw)
      expect(
        Array.from(savedElement.querySelectorAll('p'), (p) => p.textContent),
      ).toEqual(saved.paragraphs)
      expect(savedElement.querySelector('ol')).toBeNull()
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
        'Body\\[1\\]\\[2\\]\n\n1. I. Voir <&lt;bonjour>>\n\nII. <&lt;salut>> ici ↑\n\n\n2. a) Fin &lt;/b> &amp;amp; ↑'
      const element = render(markdown, raw)
      for (const text of [
        'Body[1][2]',
        'I. Voir <<bonjour>>',
        'II. <<salut>> ici ↑',
        'a) Fin </b> &amp; ↑',
      ]) {
        expect(element.textContent).toContain(text)
      }
      expect(element.querySelector('bonjour')).toBeNull()
      expect(element.querySelector('b')).toBeNull()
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
