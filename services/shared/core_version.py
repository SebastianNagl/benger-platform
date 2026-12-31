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

What the version covers (core 2.140 on): the stable extension API, that is
the ``benger_shared`` package (its explicit exports and the schema modules
it re-exports, recorded in services/shared/benger_shared/surface.json), the
hook keys in services/api/extensions.py HOOK_SPECS and the attributes the
extension registry reads from an overlay. Bump it when one of those changes,
rewrite the surface record (``python3 services/shared/benger_shared/surface.py
--write``) and log what changed in docs/core-api-changelog.md. Do not bump it
when an overlay starts to import some other platform module: that is an
internal of the platform, guarded by the pinned import lists
(services/api/tests/contracts/overlay_imports*.json) and by the overlays'
smoke tests, which the platform PR check requests for the PR head
(.github/workflows/overlay-check.yml), not by a version.
"""

import os

CORE_API_VERSION = "2.140"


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
