import { readFileSync } from 'fs'
import { join } from 'path'

import { keepPastedListLabels } from '@/components/labeling/annotations/pastedListLabels'

const fixture = (name: string) =>
  readFileSync(join(__dirname, 'fixtures', name), 'utf8')

/** What ProseMirror sees after the transform: block texts and list items. */
function pasted(html: string) {
  const body = new DOMParser().parseFromString(
    keepPastedListLabels(html),
    'text/html',
  ).body
  return {
    paragraphs: Array.from(body.querySelectorAll('p')).map((p) =>
      p.textContent!.replace(/ /g, ' ').trim(),
    ),
    orderedItems: Array.from(body.querySelectorAll('ol > li')).map((li) =>
      li.textContent!.trim(),
    ),
  }
}

/** One item as Word for the web copies it: its own <ol> per item. */
function wordItem(
  level: number,
  style: string,
  pattern: string,
  n: number,
  text: string,
  listId = '1',
): string {
  return (
    `<div class="ListContainerWrapper"><ol role="list" start="${n}" style="list-style-type: ${style};">` +
    `<li data-leveltext="${pattern}" data-listid="${listId}" data-aria-level="${level}" role="listitem">` +
    `<p class="Paragraph"><span class="TextRun"><span class="NormalTextRun">${text}</span></span></p></li></ol></div>`
  )
}

// Oracle: the labels Word shows for an outline numbered I. / A) / B), as
// stored in the clipboard (list-style-type, start, data-leveltext).
describe('keepPastedListLabels', () => {
  it('keeps Word for the web outline labels instead of Markdown "1."', () => {
    expect(pasted(fixture('word-web-outline.html'))).toEqual({
      paragraphs: ['I. Introduction', 'A) Analyse', 'B) Critique'],
      orderedItems: [],
    })
  })

  it('leaves Word desktop paragraphs, whose labels are already text, alone', () => {
    const html = fixture('word-desktop-outline.html')
    expect(keepPastedListLabels(html)).toBe(html)
    expect(pasted(html).paragraphs.map((p) => p.split(/\s+/)[0])).toEqual([
      'I.',
      'A)',
      'a)',
      'B)',
    ])
  })

  // Oracle: CSS list counters (roman, alphabetic after Z is AA, start and
  // value attributes), i.e. what the source page displayed.
  it('numbers type attributes, item styles, start and value like the browser', () => {
    const body = new DOMParser().parseFromString(
      keepPastedListLabels(
        '<ol type="i" start="3"><li>trois</li><li value="9">neuf</li></ol>' +
          '<ol><li style="list-style-type:lower-alpha"><p>premier</p></li></ol>' +
          '<ol style="list-style-type:upper-roman" start="27"><li>vingt-sept</li></ol>' +
          '<ol style="list-style-type:upper-alpha" start="27"><li>z</li></ol>',
      ),
      'text/html',
    ).body
    expect(Array.from(body.children).map((block) => block.textContent)).toEqual(
      ['iii. trois', 'ix. neuf', 'a. premier', 'XXVII. vingt-sept', 'AA. z'],
    )
  })

  it('keeps labels of nested outline levels', () => {
    expect(
      pasted(
        '<ol type="A"><li><p>Analyse</p><ol type="a"><li><p>Les faits</p></li></ol></li></ol>',
      ),
    ).toEqual({ paragraphs: ['A. Analyse', 'a. Les faits'], orderedItems: [] })
  })

  // Oracle: Word's label pattern (data-leveltext) for decimal levels
  // numbered 1), (1) and 1. as Word displays them.
  it('keeps decimal Word labels that are not plain "N."', () => {
    expect(
      pasted(
        wordItem(1, 'decimal', '%1)', 1, 'Les faits') +
          wordItem(1, 'decimal', '%1)', 2, 'Le droit') +
          wordItem(1, 'decimal', '(%1)', 3, 'Note'),
      ),
    ).toEqual({
      paragraphs: ['1) Les faits', '2) Le droit', '(3) Note'],
      orderedItems: [],
    })
    const plain =
      wordItem(1, 'decimal', '%1.', 1, 'Erstens') +
      wordItem(1, 'decimal', '%1.', 2, 'Zweitens')
    expect(keepPastedListLabels(plain)).toBe(plain)
  })

  // Oracle: Word multi-level numbering, where %k shows the current number
  // of level k in that level's format and a new parent restarts its
  // children: 1. / 1.1. / 1.2. / 2. / 2.1. and II. / II.A) / II.B).
  it('resolves multi-level and mixed-format Word labels', () => {
    expect(
      pasted(
        wordItem(1, 'decimal', '%1.', 1, 'Partie') +
          wordItem(2, 'decimal', '%1.%2.', 1, 'Section') +
          wordItem(2, 'decimal', '%1.%2.', 2, 'Suite') +
          wordItem(1, 'decimal', '%1.', 2, 'Autre partie') +
          wordItem(2, 'decimal', '%1.%2.', 1, 'Nouvelle section'),
      ),
    ).toEqual({
      paragraphs: [
        'Partie',
        '1.1. Section',
        '1.2. Suite',
        'Autre partie',
        '2.1. Nouvelle section',
      ],
      orderedItems: ['Partie', 'Autre partie'],
    })
    expect(
      pasted(
        wordItem(1, 'upper-roman', '%1.', 2, 'Discussion', '7') +
          wordItem(2, 'upper-alpha', '%1.%2)', 1, 'Principe', '7') +
          wordItem(2, 'upper-alpha', '%1.%2)', 2, 'Exception', '7'),
      ).paragraphs,
    ).toEqual(['II. Discussion', 'II.A) Principe', 'II.B) Exception'])
  })

  it('keeps ordinary numbered lists as Markdown lists', () => {
    const html = '<ol><li><p>Erstens</p></li><li><p>Zweitens</p></li></ol>'
    expect(keepPastedListLabels(html)).toBe(html)
    expect(pasted(html).orderedItems).toEqual(['Erstens', 'Zweitens'])
  })
})
