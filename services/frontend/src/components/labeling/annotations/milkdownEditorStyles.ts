/**
 * WYSIWYG editor styles for MilkdownEditor, with Tailwind-compatible design.
 * Extracted verbatim from MilkdownEditor.tsx so the component file stays focused
 * on editor wiring. Injected once via a <style> tag inside the editor. No
 * behavior change — this is the same string the component used inline.
 */
export const editorStyles = `
  /* MilkdownProvider renders an extra wrapper div around .milkdown */
  .milkdown-wrapper > div:has(> .milkdown) {
    flex: 1;
    min-height: 0;
    display: flex;
    flex-direction: column;
  }

  .milkdown-wrapper .milkdown {
    outline: none;
    flex: 1;
    min-height: 0;
    overflow-y: auto;
  }

  .milkdown-wrapper .milkdown .editor {
    outline: none;
    padding: 1rem;
    min-height: var(--editor-min-height, 200px);
  }

  /* ProseMirror focus */
  .milkdown-wrapper .ProseMirror {
    outline: none;
  }

  .milkdown-wrapper .ProseMirror:focus {
    outline: none;
  }

  /* Headers */
  .milkdown-wrapper h1 {
    font-size: 1.875rem;
    font-weight: 700;
    margin-top: 1.5rem;
    margin-bottom: 0.75rem;
    line-height: 1.25;
  }

  .milkdown-wrapper h2 {
    font-size: 1.5rem;
    font-weight: 600;
    margin-top: 1.25rem;
    margin-bottom: 0.5rem;
    line-height: 1.3;
  }

  .milkdown-wrapper h3 {
    font-size: 1.25rem;
    font-weight: 600;
    margin-top: 1rem;
    margin-bottom: 0.5rem;
    line-height: 1.4;
  }

  .milkdown-wrapper h4 {
    font-size: 1.125rem;
    font-weight: 600;
    margin-top: 0.875rem;
    margin-bottom: 0.375rem;
    line-height: 1.4;
  }

  .milkdown-wrapper h5 {
    font-size: 1rem;
    font-weight: 600;
    margin-top: 0.75rem;
    margin-bottom: 0.25rem;
    line-height: 1.5;
  }

  .milkdown-wrapper h6 {
    font-size: 0.9375rem;
    font-weight: 500;
    margin-top: 0.625rem;
    margin-bottom: 0.25rem;
    line-height: 1.5;
  }

  /* Paragraphs */
  .milkdown-wrapper p {
    margin-bottom: 0.75rem;
    line-height: 1.625;
  }

  /* Lists */
  .milkdown-wrapper ul {
    list-style-type: disc;
    padding-left: 1.5rem;
    margin-bottom: 0.75rem;
  }

  .milkdown-wrapper ol {
    list-style-type: decimal;
    padding-left: 1.5rem;
    margin-bottom: 0.75rem;
  }

  .milkdown-wrapper li {
    margin-bottom: 0.25rem;
    line-height: 1.5;
  }

  .milkdown-wrapper li > ul, .milkdown-wrapper li > ol {
    margin-top: 0.25rem;
    margin-bottom: 0;
  }

  /* Inline styles */
  .milkdown-wrapper strong {
    font-weight: 700;
  }

  .milkdown-wrapper em {
    font-style: italic;
  }

  .milkdown-wrapper u {
    text-decoration: underline;
    text-underline-offset: 2px;
  }

  /* Rich-text Lösung (written by a state interface's sheet). */
  .milkdown-wrapper mark { background: #fef08a; color: inherit; }
  .milkdown-wrapper mark[data-color="green"] { background: #bbf7d0; }
  .milkdown-wrapper mark[data-color="blue"] { background: #bfdbfe; }
  .milkdown-wrapper mark[data-color="pink"] { background: #fbcfe8; }
  .milkdown-wrapper sup { font-size: 0.75em; vertical-align: super; line-height: 0; }
  .milkdown-wrapper table { border-collapse: collapse; margin: 0.75rem 0; }
  .milkdown-wrapper th, .milkdown-wrapper td {
    border: 1px solid #d4d4d8; /* zinc-300 */
    padding: 0.25rem 0.5rem;
    min-width: 3rem;
    vertical-align: top;
  }

  .milkdown-wrapper code {
    font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
    font-size: 0.875em;
    padding: 0.125rem 0.375rem;
    border-radius: 0.25rem;
  }

  /* Code blocks */
  .milkdown-wrapper pre {
    font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
    font-size: 0.875rem;
    padding: 1rem;
    border-radius: 0.5rem;
    margin-bottom: 0.75rem;
    overflow-x: auto;
  }

  /* Blockquotes */
  .milkdown-wrapper blockquote {
    border-left-width: 4px;
    padding-left: 1rem;
    margin-bottom: 0.75rem;
    font-style: italic;
  }

  /* Horizontal rule */
  .milkdown-wrapper hr {
    border: none;
    border-top-width: 1px;
    margin: 1.5rem 0;
  }

  /* Links */
  .milkdown-wrapper a {
    text-decoration: underline;
    text-underline-offset: 2px;
  }

  /* Placeholder */
  .milkdown-wrapper .ProseMirror p.is-editor-empty:first-child::before {
    content: attr(data-placeholder);
    float: left;
    pointer-events: none;
    height: 0;
  }

  /* Light mode colors (default) */
  .milkdown-wrapper {
    color: #18181b; /* zinc-900 */
  }

  .milkdown-wrapper h1, .milkdown-wrapper h2, .milkdown-wrapper h3,
  .milkdown-wrapper h4, .milkdown-wrapper h5, .milkdown-wrapper h6 {
    color: #18181b; /* zinc-900 */
  }

  .milkdown-wrapper code {
    background-color: #f4f4f5; /* zinc-100 */
    color: #18181b; /* zinc-900 */
  }

  .milkdown-wrapper pre {
    background-color: #f4f4f5; /* zinc-100 */
    color: #18181b; /* zinc-900 */
  }

  .milkdown-wrapper blockquote {
    border-color: #d4d4d8; /* zinc-300 */
    color: #52525b; /* zinc-600 */
  }

  .milkdown-wrapper hr {
    border-color: #e4e4e7; /* zinc-200 */
  }

  .milkdown-wrapper a {
    color: #059669; /* emerald-600 */
  }

  .milkdown-wrapper a:hover {
    color: #047857; /* emerald-700 */
  }

  .milkdown-wrapper .ProseMirror p.is-editor-empty:first-child::before {
    color: #a1a1aa; /* zinc-400 */
  }

  /* Dark mode colors */
  .dark .milkdown-wrapper {
    color: #fafafa; /* zinc-50 */
  }

  .dark .milkdown-wrapper h1, .dark .milkdown-wrapper h2, .dark .milkdown-wrapper h3,
  .dark .milkdown-wrapper h4, .dark .milkdown-wrapper h5, .dark .milkdown-wrapper h6 {
    color: #f4f4f5; /* zinc-100 */
  }

  .dark .milkdown-wrapper code {
    background-color: #27272a; /* zinc-800 */
    color: #f4f4f5; /* zinc-100 */
  }

  .dark .milkdown-wrapper pre {
    background-color: #27272a; /* zinc-800 */
    color: #f4f4f5; /* zinc-100 */
  }

  .dark .milkdown-wrapper blockquote {
    border-color: #52525b; /* zinc-600 */
    color: #a1a1aa; /* zinc-400 */
  }

  .dark .milkdown-wrapper hr {
    border-color: #3f3f46; /* zinc-700 */
  }

  .dark .milkdown-wrapper a {
    color: #34d399; /* emerald-400 */
  }

  .dark .milkdown-wrapper a:hover {
    color: #6ee7b7; /* emerald-300 */
  }

  .dark .milkdown-wrapper .ProseMirror p.is-editor-empty:first-child::before {
    color: #71717a; /* zinc-500 */
  }
`
