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

Bump the version whenever a symbol an overlay imports is added, renamed or
removed, and log what changed in docs/core-api-changelog.md.
"""

import os

CORE_API_VERSION = "2.110"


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
