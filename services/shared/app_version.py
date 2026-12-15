"""The version of the running deployment, for provenance records.

The Helm chart sets ``BENGER_APP_VERSION`` to the image tag of each
deployment (``v<date>-<extended sha>-<platform sha>``) in the api, every
worker, the beat and the migration job. Rows that record how something was
made (``rubric_generation_jobs.app_version``,
``task_rubric_review_events.app_version``) store it, so a result can be
traced to the code that produced it. Rows a database trigger writes
(``task_rubric_versions.app_version``) read it from the session setting
``benger.app_version``, which every engine sets on its connections from
:func:`postgres_options` / :func:`postgres_server_settings`.

Unset (tests, bare local runs, a compose stack that does not set it) means
"no deployed version": :func:`app_version` returns ``None`` and the column
stays NULL, rather than a made-up label that would look like a release.
"""

from __future__ import annotations

import os
import re
from typing import Dict, Optional

ENV_VAR = "BENGER_APP_VERSION"
#: The PostgreSQL session setting that carries the version to triggers.
SESSION_SETTING = "benger.app_version"
# What a version may look like to be passed on a connection's startup
# options (no spaces or quotes to escape); anything else is not passed.
_SETTING_VALUE = re.compile(r"^[A-Za-z0-9._:+@/-]{1,128}$")


def app_version() -> Optional[str]:
    """The deployed image tag (``v<date>-<extended sha>-<platform sha>``), from the
    env var ``BENGER_APP_VERSION``; None when unset (tests, bare local runs).

    Reads the environment on every call (cheap, and tests can set it per
    case). Surrounding whitespace is stripped; an empty value means None.
    """
    value = os.environ.get(ENV_VAR, "").strip()
    return value or None


def postgres_server_settings() -> Dict[str, str]:
    """``{"benger.app_version": <version>}`` for a new database connection
    (asyncpg ``server_settings``), or ``{}`` when no version is set or it has
    characters a startup option cannot carry plainly."""
    value = app_version()
    if value is None or not _SETTING_VALUE.match(value):
        return {}
    return {SESSION_SETTING: value}


def postgres_options() -> str:
    """:func:`postgres_server_settings` as psycopg2 ``options``
    (``" -c benger.app_version=<version>"``, with a leading space so it can be
    appended to other options), or ``""``."""
    return "".join(f" -c {name}={value}" for name, value in postgres_server_settings().items())
