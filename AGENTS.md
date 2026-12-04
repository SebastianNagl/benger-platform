# Agent notes for benger-platform

## UI styling

Every frontend change keeps the app's existing look; new features and fixes must not bring their own styling.

- Build UI from the shared components in `services/frontend/src/components/shared/` and keep their look: pill-shaped inputs and select triggers (`Input`, `Textarea`, `Select`), `Collapsible` for anything that opens and closes, `Button`, `Card`, `Tabs`, `Badge`, `Alert`.
- No ad-hoc borders, radii, colours or spacing on top of them, and no bordered boxes around form fields or collapsible sections (repeated items that group several fields use the shared ItemGroup).
- When a piece is missing, add it to the shared components (with a test) and use it there, instead of a local copy.
- Before finishing, compare the change with neighbouring original screens in light and dark mode.

The rules, the component list and the lint guard are in [docs/development/ui-style.md](docs/development/ui-style.md).
