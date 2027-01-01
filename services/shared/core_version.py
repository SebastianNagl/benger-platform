"""Single source of truth for the open-core extension handshake.

CORE_API_VERSION is the contract version the platform exposes to extension
packages (overlays). Each overlay declares COMPATIBLE_CORE_VERSIONS (a list
or a range object answering ``in``); the extension registry
(services/shared/extension_registry.py), which the api and the workers both
use, checks this constant against it at startup.

This module lives in /shared so the api and the workers import the exact
same value.

The extended repo's tests/test_version_handshake.py string-parses this file
(it deliberately avoids importing platform modules), so keep the assignment
on a single line in the form: CORE_API_VERSION = "<version>". The parser
takes the first line that starts with the constant's name, so no line of
this docstring may start with it either.

When to bump it: the stable extension API is the ``benger_shared`` package,
its explicit exports and the mapped classes and enums of the schema modules
(the rest of those modules is internal), recorded in
services/shared/benger_shared/surface.json. Removing or renaming one of
those names needs a bump, a rewritten surface record (``python3
services/shared/benger_shared/surface.py --write``, run where the models
import) and an entry in docs/core-api-changelog.md; an addition (a new
table, enum or explicit export) only rewrites the record. Until the overlay
smoke check is the gate, the rule from before 2.140 also still holds: bump
it, and log it, whenever a platform symbol an overlay imports is added,
renamed or removed, also outside ``benger_shared``.

The overlay smoke check becomes the gate once the release repository has a
handler for the platform PR check's dispatch
(.github/workflows/overlay-check.yml) and "Overlay Smoke" is a required
status on dev. Before it can be required, every PR into dev from a branch
of this repository has to receive the status: the handler reports success for the PRs out of the check's
paths, or a neutral status is posted for them (a separate delivery), and a
Dependabot PR gets success with the reason. A fork's PR gets no status and
waits until a maintainer pushes its branch into this repository, where the
normal request runs with the overlays. From then on
the version covers only the ``benger_shared`` surface, the hook keys in
services/api/extensions.py HOOK_SPECS and the attributes the extension
registry reads from an overlay; an import of some other platform module is
then an internal of the platform, guarded by the pinned import lists
(services/api/tests/contracts/overlay_imports*.json) and by the overlays'
smoke tests, not by a version.
"""

import os

CORE_API_VERSION = "2.145"


def extended_required() -> bool:
    """True when this deployment must run the extended edition.

    Set BENGER_REQUIRE_EXTENDED=true (Helm: {api,workers}.extraEnv, see
    benger-extended/infra/helm/values-extended.yaml) to make a failed
    extended import or a handshake mismatch crash the process at startup
    instead of silently degrading to the community edition. Unset (the
    default) preserves graceful degradation for community installs and
    local development.
    """
    return os.getenv("BENGER_REQUIRE_EXTENDED", "").strip().lower() in ("1", "true", "yes")
