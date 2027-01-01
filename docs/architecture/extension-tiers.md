# Platform and extension overlays: who does what

BenGER is this public platform plus optional extension packages
("overlays"), each kept in a repository of its own. The platform owns every
table, the extension contract and the pieces every tier shares; an overlay
adds routers, workers, flags, slots and screens on top. A deployment layers
the overlays it runs into the platform tree and builds one set of images.

## The tiers and the dependency rule

| Tier | Package (backend / frontend) | Builds on |
| --- | --- | --- |
| Platform (public) | this repository | nothing |
| Rubric overlay (private) | `benger_rubric` / `@benger/rubric`, id `rubric` | the platform |
| Extended overlay (private) | `benger_extended` / `@benger/extended`, id `extended` | the platform and the rubric overlay |
| Compliance overlay (private) | `benger_compliance` / `@benger/compliance`, id `compliance` | the platform |

Dependencies point one way. The platform names no overlay's code; an overlay
imports only the platform's public modules (and, where it declares one in
`REQUIRES_EXTENSIONS`, the public API of the overlay it builds on). A piece
two tiers need is platform code: generic helpers (`shared/judge_output.py`,
`judge_resolution.py`, `model_key_check.py`, `coded_errors.py`,
`task_labels.py`), the written exam answer (`shared/exam_answer.py`, the
`Angabe`, `Notizen`, `Gliederung` and `Loesung` inputs and the structured
exam form), and the frontend's shared components and helpers.

## How the platform keeps the boundary

- **Loading.** `BENGER_EXTENSIONS` lists the backend packages in load order
  (`benger_rubric,benger_extended,benger_compliance`); the registry
  (`shared/extension_registry.py`) refuses a package whose
  `REQUIRES_EXTENSIONS` are not loaded before it. The frontend reads its
  overlays from one manifest, `src/lib/extensions/overlays.js`, and
  `NEXT_PUBLIC_BENGER_EXTENSIONS` picks the ones a build includes (details
  in [the environment variables](../setup/environment-variables.md),
  "Extension overlays").
- **Activation.** Every package has a master flag `extension.<id>`. A
  package is inactive wherever a package it requires is inactive
  (`shared/extension_activation.py`), so switching an overlay off never
  leaves a dependent one offering actions whose routes refuse.
- **Routes.** An overlay other than the extended one mounts under
  `/api/ext/<id>`. Routes it took over from another overlay keep their paths
  only when it declares them in `LEGACY_ROUTES` and the platform lists them
  for it in `shared/legacy_overlay_routes.json`, route by route.
- **Imports.** The stable extension API is the `benger_shared` package
  (`shared/benger_shared/`): the schema, database sessions, authentication
  and access checks, task dispatch, storage, flags and the other primitives
  every overlay needs, under one name each, whatever module holds them
  inside the platform. Of the schema modules it exports the mapped classes
  and enums; their other functions and constants are internal unless it
  names them explicitly. Its names are recorded in
  `shared/benger_shared/surface.json`, which the api and workers suites
  check: removing or renaming one needs a `CORE_API_VERSION` bump, an
  addition only a rewritten record. Each overlay's imports of
  other platform modules are pinned in a pair of contract files of its own
  (`tests/contracts/overlay_imports*.json`), so a platform change that
  breaks one fails platform CI, and the platform PR check
  `.github/workflows/overlay-check.yml` asks the release repository to run
  the overlays' smoke tests against the PR head. That check becomes the gate
  once the release repository's handler for it and the required "Overlay
  Smoke" status on dev are in place, which first needs every PR into dev from a
  branch of this repository to receive that status (success from the handler or a neutral status for PRs
  out of the check's paths, a separate delivery, and success with the reason
  for Dependabot PRs; a fork's PR gets no status and waits until a maintainer
  pushes its branch into this repository, where the normal request runs with
  the overlays); until then a platform symbol an overlay
  imports that is added, renamed or removed, also outside `benger_shared`,
  still needs a bump logged in the core API changelog. Once it is the gate,
  `CORE_API_VERSION` versions only the `benger_shared` surface, the hook
  keys and the registry attributes, and any other import is an internal of
  the platform. The rubric overlay may pin no `routers.*` or private name at
  all.
- **End-to-end tests.** Overlay specs carry their overlay's tag (`@rubric`,
  `@extended`, `@compliance`) and run against a stack built with that
  overlay (`E2E_OVERLAYS`, `services/frontend/e2e/overlayTags.js`).

The contract an overlay programs against is listed version by version in
[the core API changelog](../core-api-changelog.md).
