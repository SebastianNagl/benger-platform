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
| Multi-line text | `Textarea` | `rounded-2xl`, same ring and focus as `Input` |
| Choice from a list | `Select`, `SelectTrigger`, `SelectContent`, `SelectItem`, `SelectValue` (`searchable` for loaded lists) | Pill trigger like `Input`, floating list |
| Field label | `Label` | `text-sm font-medium` |
| A part that opens and closes | `Collapsible` | No frame: title, optional grey pill badge, chevron that turns; the body sits under the title |
| One repeated item that groups several fields | `ItemGroup` | `rounded-lg`, zinc-200 border (zinc-700 dark), no shadow |
| Boxed content | `Card` with `CardHeader`, `CardTitle`, `CardContent`, `CardFooter` | `rounded-lg`, zinc-200 border (zinc-800 dark), white (zinc-900 dark), small shadow |
| Actions | `Button` (`primary`, `secondary`, `outline`, `filled`, `danger`, `dangerFilled`, `text`) | Pill, 32px high |
| Switching views | `Tabs`, `TabsList`, `TabsTrigger`, `TabsContent` | Pill bar on zinc-100, active tab white |
| Status or count | `Badge` | Small pill |
| Notice or hint | `Alert` (`info`, `success`, `warning`, `error`) | Tinted box with icon |
| On/off setting | `Checkbox`, `ToggleSwitch` | Emerald accent |
| Modal | `Dialog`, `ConfirmationDialog`, `AlertDialog` | |
| Search and filters above a list | `FilterToolbar` | One row of pill controls |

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

ESLint (`services/frontend/eslint.config.mjs`, rule `no-restricted-syntax`)
reports a raw `<input>`, `<textarea>` or `<select>` whose class list gives it
its own border, rounded corners or ring. Checkboxes, radios and other
non-text inputs, the shared components and test files are exempt. The same
configuration lints the extended overlay. A justified exception carries an
`eslint-disable-next-line no-restricted-syntax` comment with its reason.
`ItemGroup` lives in the shared components, so the fields inside it are the
normal shared `Input`, `Textarea` and `Select` and the guard needs no
exception for it.

The guard does not cover bordered boxes used as collapsibles or hand-made
cards: those are too varied to match without false alarms, so rules 1 and 2
and the side by side comparison in rule 5 cover them.
