# UI style reference

The frontend has one look, set by the shared components in
`services/frontend/src/components/shared/` and the form-control classes in
`services/frontend/src/styles/tailwind.css`. New screens and fixes build on
those components instead of styling elements by hand, so a new feature looks
like the screens around it in light and in dark mode. Overlay packages use
the same components through `@/components/shared/...`.

## Shared components

| Need | Use | Look |
| --- | --- | --- |
| Single-line text, number, date, search | `Input` (`SearchInput` with a search icon) | Pill: `rounded-full`, 32px high, thin zinc ring, emerald focus ring |
| A decimal number (points, a grade) | `DecimalInput` | An `Input` that shows and accepts the page language's decimal separator ("2,5" in German and French) |
| A short text editors change where it is shown (a task title) | `InlineTextEdit` | The text with a pencil; opens an `Input` with save and cancel icons, Enter saves, Escape cancels |
| Multi-line text | `Textarea` | `rounded-2xl`, same ring and focus as `Input` |
| Choice from a list | `Select`, `SelectTrigger`, `SelectContent`, `SelectItem`, `SelectValue` (`searchable` for loaded lists) | Pill trigger like `Input`, floating list |
| Field label | `Label` | `text-sm font-medium` |
| A part that opens and closes | `Collapsible` | No frame: title, optional grey pill badge, chevron that turns; the body sits under the title |
| A long text that may run on (an answer, a reference) | `ExpandableText` | Starts clamped to a few lines with a "Mehr anzeigen" text toggle under it; never a fixed-height scroll box |
| A list that shows only its first entries (landing page people and news) | `ShowAllToggle` | Centred emerald text toggle "Alle anzeigen (n)" / "Weniger anzeigen" under the list |
| One repeated item that groups several fields | `ItemGroup` | `rounded-lg`, zinc-200 border (zinc-700 dark), no shadow |
| Boxed content | `Card` with `CardHeader`, `CardTitle`, `CardContent`, `CardFooter` | `rounded-lg`, zinc-200 border (zinc-800 dark), white (zinc-900 dark), small shadow |
| Actions | `Button` (`primary`, `secondary`, `outline`, `filled`, `danger`, `dangerFilled`, `text`) | Pill, 32px high |
| Switching views | `Tabs`, `TabsList`, `TabsTrigger`, `TabsContent` | Pill bar on zinc-100, active tab white |
| Status or count | `Badge` | Small pill |
| A list entry that opens later (project, exam, task) | `LockedBadge` with `opensAt`, the entry greyed out with `LOCKED_ENTRY_CLASS` and not linked | Warning `Badge` with a lock and the opening date and time |
| The state of a review (open, checked, done, refused) | `ReviewBadge` | A `Badge` in the state's tone: amber, sky, emerald, red |
| The actions of a review, in view while the content scrolls | `ReviewBar` | Sticky bar on top (below the app header on a page) or at the bottom of its scroll area, opaque, neutral or tinted by the review's tone |
| Text written in Markdown (judge feedback, a reference solution) | `MarkdownView` | `prose` text with GFM tables; inline HTML sanitized (underline and highlight marks kept) |
| Notice or hint | `Alert` (`info`, `success`, `warning`, `error`) | Tinted box with icon |
| On/off setting | `Checkbox`, `ToggleSwitch` | Emerald accent |
| Modal | `Dialog`, `ConfirmationDialog`, `AlertDialog` | |
| Search and filters above a list | `FilterToolbar` | One row of pill controls |
| An organisation logo (carousel tiles) | `LogoPlate` | Fixed-size white `rounded-md` plate, also in dark mode, logo kept with `object-contain`; without a logo the name as text in the same slot |
| A row of logos that moves on its own (partners, institutions) | `LogoCarousel` | `Card` tiles with a `LogoPlate` and the name below it, outline pill buttons for previous, pause/play and next; pauses on hover and focus, still under reduced motion |
| A link people scan with a phone (invite links) | `QrCode` | The code on a white `rounded-md` plate, also in dark mode, with outline buttons to download it as PNG and SVG |
| Dropdown menu, filter panel, chart tooltip | `FloatingPanel` (position via `className`) | White (zinc-800 dark), ring, large shadow, like the `Select` list |

The project page shows the reference look: its cards are `Card`s, and the
sections inside a card open and close the way `Collapsible` does (the
project page's own `SubSection` is the same pattern with a larger title).

## Rules

1. Use the shared component for every input, textarea, select, collapsible
   section, card, button, tab bar and badge. Pass a `className` only for
   layout (width, margin, grid placement) or text size, not for borders,
   radii, rings or colours.
2. Form fields and collapsible sections never get a box of their own. A
   collapsible part of a form, card or dialog is a `Collapsible`; the fields
   inside it keep their pill shape. The one allowed bordered group is
   `ItemGroup`, for a repeated item that groups several fields (an
   instruction variant, a per-model limit list).
3. Use the app's colours: zinc for text, borders and surfaces, emerald for
   focus, selection and primary accents, red, amber and emerald tints for
   errors, warnings and success. Every colour needs its `dark:` partner.
4. When something is missing, extend the shared component (a prop, a
   variant) or add a new one to `components/shared/` with a test, then use
   it everywhere, instead of building a local copy.
5. Before finishing a UI change, open it next to a neighbouring original
   screen (the project page, the project list, the creation wizard) in light
   and in dark mode and compare shapes, borders, spacing and colours.

Deliberate exceptions are rare and need a comment that says why, for
example the state exam editors, which copy the look of the exam software of
the federal state.

## Automated guard

ESLint (`services/frontend/eslint.config.mjs`, rule `no-restricted-syntax`,
selectors in `services/frontend/eslint-style-guard.cjs`) reports two things:

- a raw `<input>`, `<textarea>` or `<select>` whose class list gives it its
  own border, rounded corners or ring. Checkboxes, radios and other non-text
  inputs are exempt;
- a hand-made box: a `className` string with rounded corners and a plain
  all-round `border`, the look of a notice, a card, a group of fields or a
  chip. Use `Alert`, `Card`, `ItemGroup`, `Badge` or `Button` instead.
  Separators (`border-t`, `border-b`) and dashed drop zones (`border-2`) are
  not boxes.

The shared components and test files are exempt. The same configuration
lints the extended overlay. A justified exception (an image frame, a `<kbd>`
key, an editor surface) carries an `eslint-disable-next-line
no-restricted-syntax` comment with its reason. The guard's test
(`src/__tests__/eslintStyleGuard.test.ts`) shows what it reports and what it
leaves alone.

The guard only sees classes written in one string, and it cannot tell a
collapsible built from a bordered box or a box made of other classes, so
rules 1 and 2 and the side by side comparison in rule 5 still apply.
