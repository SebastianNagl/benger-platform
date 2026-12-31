"""The feature flag registry: which flags exist, who owns them, and the
master flag of every extension package (core 2.42).

The ``feature_flags`` / ``feature_flag_targets`` tables only store each
flag's current state and allowlist; the registry says which names mean
something. Up to core 2.41 this module lived in ``benger_extended``; it is
back in the platform so the platform itself can register flags
(``public_api``) and switch whole extension packages at runtime.

Owners
    A flag belongs to the package that registered it (:data:`PLATFORM_OWNER`
    for the platform's own flags, else the package name, e.g.
    ``benger_extended``). Registering a name under a different owner than
    before raises ``ValueError``; the same owner may register again
    (idempotent, the definition is replaced).

Master flags
    Every loaded extension package gets one flag ``extension.<EXTENSION_ID>``
    (:func:`register_master_flag`), owned by the package itself. It decides
    whether the package is active for a request or task
    (``extension_activation``). A flag owned by a package P that has a master
    flag evaluates as ``master(P) AND flag`` (owner coupling, see
    ``service``).

Dependencies between packages (core 2.134)
    A package that declares ``REQUIRES_EXTENSIONS`` builds on the packages it
    names, so it is never active where one of them is switched off: its
    master flag evaluates as ``master(P) AND master(R)`` for every package R
    it requires (transitively, :func:`required_masters`), and its other flags
    carry the same chain (:func:`coupled_masters`). Switching a required
    package off for an organization therefore also switches off, for that
    organization, every package built on it.

States:

* ``off`` - nobody gets the feature.
* ``everyone`` - everybody gets it, anonymous callers included.
* ``allowlist`` - only the listed users and members of the listed
  organizations get it. There is no implicit superadmin bypass; to try a
  feature, an admin allowlists their own user.
* ``everyone_except`` - everybody gets it, anonymous callers included,
  except the listed users and members of the listed organizations (core
  2.111). The targets are the same rows as an allowlist's, read as a
  denylist; a user with several memberships is left out as soon as one of
  them is listed, the mirror of the allowlist rule.
"""

from __future__ import annotations

import os
import threading
from dataclasses import dataclass
from typing import Dict, Iterable, Optional, Tuple

STATE_OFF = "off"
STATE_EVERYONE = "everyone"
STATE_ALLOWLIST = "allowlist"
STATE_EVERYONE_EXCEPT = "everyone_except"
STATES: Tuple[str, ...] = (
    STATE_OFF,
    STATE_EVERYONE,
    STATE_ALLOWLIST,
    STATE_EVERYONE_EXCEPT,
)
#: The states whose targets decide who gets the feature.
TARGETED_STATES: Tuple[str, ...] = (STATE_ALLOWLIST, STATE_EVERYONE_EXCEPT)

# Error code for a request or job refused because its flag is off (API 404
# detail and worker result alike), and the worker result's message.
FEATURE_DISABLED = "feature_disabled"
FEATURE_DISABLED_MESSAGE = "Diese Funktion ist derzeit nicht verfügbar."

#: Owner of the platform's own flags.
PLATFORM_OWNER = "platform"

#: Prefix of the master flag names (``extension.<EXTENSION_ID>``).
MASTER_PREFIX = "extension."

@dataclass(frozen=True)
class FlagDefinition:
    name: str
    description: str
    default_state: str


PUBLIC_API = "public_api"

#: Controlled variant experiments and their analyses (core 2.75): variant
#: designs, per-item answers, generation fidelity, panel models and the
#: system key, analysis runs, codes and coding validation, the results
#: views, annotator agreement and the report's Analyses section. Off: the
#: routes answer 404 ``feature_disabled``, the jobs do not run, the views
#: and counts are gone, and every changed behaviour follows the platform
#: as it was before (docs/features/feature-flags.md).
VARIANT_EXPERIMENTS = "variant_experiments"

#: The generic compliance records (assessments, suite runs, findings under
#: ``/api/compliance``) and the ``/compliance`` route shells (core 2.75).
COMPLIANCE_RECORDS = "compliance_records"

#: The project report as the project's paper (core 2.75): authorship of
#: project owners and organization admins, the publish rule covering every
#: project type and the data, generation, human evaluation and
#: reproducibility parts. Off: only superadmins author reports, a report
#: needs tasks, LLM generations and completed evaluations, and snapshots
#: have none of those parts.
REPORT_PAPER = "report_paper"

#: In-app problem reports: the "Report a problem" entries, the
#: report endpoint, the delivery of each report as an issue of the
#: configured tracker and the superadmin list. Off: the entries are gone and
#: the routes answer 404 ``feature_disabled``; stored reports stay.
BUG_REPORTS = "bug_reports"

#: The leaderboards (core 2.111): the /leaderboards page with its model,
#: annotator and co-creation rankings, the student leaderboard, a project's
#: cohort leaderboard, their navigation entries and the leaderboard API
#: routes (not one model's scores by project, which the model list shows).
#: On for everyone by default; ``everyone_except`` hides them for single
#: organizations. Off: the pages are not found, the entries are gone
#: and the routes answer 404 ``feature_disabled``.
LEADERBOARDS = "leaderboards"

#: Per-task schedules (core 2.129): an editor gives one task of a project
#: its own access window and time limit (PATCH of a task's window / time
#: limit fields, the task list in the project settings' access window
#: section; the data and task pages show schedules read-only). Off: those
#: writes answer 404 ``feature_disabled`` and the list is gone. A schedule already stored is enforced whatever the flag says, so
#: switching it off never opens a task early.
TASK_SCHEDULES = "task_schedules"

#: Solution graphs on grading sheets (core 2.141): the immutable graph
#: revisions a sheet carries (``task_rubric_graphs``, the ``routes-v1``
#: contract), their read route, and a second active sheet per task
#: (``status = 'second_active'``) for two practice grades per submission.
#: Off: the graph route answers 404 ``feature_disabled`` and a sheet cannot
#: be made a task's second active sheet; graph revisions and second active
#: sheets already stored keep their meaning (a stored revision stays
#: selectable, a second active sheet keeps grading where a config asks for
#: it), so switching the flag off never changes a grade.
SOLUTION_GRAPHS = "solution_graphs"


# ---------------------------------------------------------------------------
# Multi-owner registry
# ---------------------------------------------------------------------------

_lock = threading.RLock()
# name -> definition in registration order, and name -> owning package.
_definitions: Dict[str, FlagDefinition] = {}
_owners: Dict[str, str] = {}
# package name -> master flag name, and the reverse.
_masters: Dict[str, str] = {}
_master_packages: Dict[str, str] = {}
# master flag name -> EXTENSION_ID.
_master_ids: Dict[str, str] = {}
# package name -> the packages it requires (``REQUIRES_EXTENSIONS``), in
# declaration order.
_master_requires: Dict[str, Tuple[str, ...]] = {}


def register_flags(owner: str, flags: Iterable[FlagDefinition]) -> None:
    """Register ``flags`` as owned by ``owner`` (the registering package's
    name, or :data:`PLATFORM_OWNER`).

    Raises ``ValueError`` when a name is already registered by a different
    owner, when ``owner`` or a name is empty, or when a default state is not
    one of :data:`STATES`; nothing is registered in that case. The same owner
    may register a name again: the definition is replaced, the position in
    :func:`all_flags` is kept.
    """
    if not owner:
        raise ValueError("feature flags need an owner (the registering package's name)")
    incoming = list(flags)
    with _lock:
        for definition in incoming:
            if not isinstance(definition, FlagDefinition):
                raise TypeError(
                    f"register_flags expects FlagDefinition, got {type(definition).__name__}"
                )
            if not definition.name:
                raise ValueError("feature flag names must not be empty")
            if definition.default_state not in STATES:
                raise ValueError(
                    f"feature flag {definition.name!r}: default_state "
                    f"{definition.default_state!r} is not one of {STATES}"
                )
            current = _owners.get(definition.name)
            if current is not None and current != owner:
                raise ValueError(
                    f"feature flag {definition.name!r} is already registered by "
                    f"{current!r}; {owner!r} cannot register it too"
                )
        for definition in incoming:
            _definitions[definition.name] = definition
            _owners[definition.name] = owner


def unregister_flags(owner: str) -> None:
    """Forget every flag ``owner`` registered, its master flag included
    (tests and reloads only)."""
    with _lock:
        for name in [n for n, o in _owners.items() if o == owner]:
            del _definitions[name]
            del _owners[name]
            _master_ids.pop(name, None)
            package = _master_packages.pop(name, None)
            if package is not None:
                _masters.pop(package, None)
                _master_requires.pop(package, None)


def all_flags() -> Tuple[FlagDefinition, ...]:
    """Every registered flag, in registration order."""
    return tuple(_definitions.values())


def flag(name: str) -> Optional[FlagDefinition]:
    """The registered definition of ``name``, or ``None``."""
    return _definitions.get(name)


def flag_owner(name: str) -> Optional[str]:
    """The package that registered ``name``, or ``None``."""
    return _owners.get(name)


# ---------------------------------------------------------------------------
# Master flags
# ---------------------------------------------------------------------------


def master_flag_name(extension_id: str) -> str:
    return f"{MASTER_PREFIX}{extension_id}"


def master_default_state(package: str, module=None) -> str:
    """The package's ``DEFAULT_RUNTIME_STATE``, else ``off``."""
    declared = getattr(module, "DEFAULT_RUNTIME_STATE", None) if module is not None else None
    if declared:
        state = str(declared).strip().lower()
        if state not in STATES:
            raise ValueError(
                f"Extension package {package}: DEFAULT_RUNTIME_STATE {declared!r} "
                f"is not one of {STATES}"
            )
        return state
    return STATE_OFF


def register_master_flag(
    package: str,
    extension_id: str,
    default_state: Optional[str] = None,
    requires: Iterable[str] = (),
) -> str:
    """Register ``extension.<extension_id>`` as the master flag of
    ``package`` (owned by the package). Returns the flag name; idempotent.

    ``requires`` names the packages ``package`` builds on (its
    ``REQUIRES_EXTENSIONS``); the master flag then only counts where theirs
    do too (:func:`required_masters`)."""
    name = master_flag_name(extension_id)
    state = default_state or STATE_OFF
    required = tuple(dict.fromkeys(str(r) for r in requires if r and str(r) != package))
    description = (
        f"Erweiterungspaket {package} (Kennung {extension_id}): schaltet das "
        "ganze Paket zur Laufzeit an oder aus. Datenschutz-, Abrechnungs- "
        "und Notenübertragungsregeln des Pakets laufen unabhängig davon "
        "weiter."
    )
    if required:
        description += (
            f" Es baut auf {', '.join(required)} auf und ist nur dort aktiv, "
            "wo auch diese Pakete aktiv sind."
        )
    register_flags(package, [FlagDefinition(name, description, state)])
    with _lock:
        _masters[package] = name
        _master_packages[name] = package
        _master_ids[name] = str(extension_id)
        _master_requires[package] = required
    return name


def required_packages(package: Optional[str]) -> Tuple[str, ...]:
    """The packages ``package`` requires (its ``REQUIRES_EXTENSIONS`` as
    registered with its master flag), in declaration order; empty for the
    platform and for a package without a master flag."""
    if not package or package == PLATFORM_OWNER:
        return ()
    return _master_requires.get(package, ())


def required_masters(name: str) -> Tuple[str, ...]:
    """The master flags the master flag ``name`` depends on: those of the
    packages its package requires, transitively, nearest first, each once.
    Required packages without a registered master flag are skipped (there
    is no switch for them). Empty for any other flag."""
    package = _master_packages.get(name)
    if package is None:
        return ()
    out: Dict[str, None] = {}
    seen = {package}
    queue = list(required_packages(package))
    while queue:
        dep = queue.pop(0)
        if dep in seen:
            continue
        seen.add(dep)
        master = _masters.get(dep)
        if master is not None:
            out[master] = None
        queue.extend(required_packages(dep))
    return tuple(out)


def reset_master_flags() -> None:
    """Forget every master flag (the loaders call it before a (re)load, so
    a package that is no longer loaded keeps no master flag). The packages'
    other flags stay registered."""
    with _lock:
        for name in list(_master_packages):
            _definitions.pop(name, None)
            _owners.pop(name, None)
        _masters.clear()
        _master_packages.clear()
        _master_ids.clear()
        _master_requires.clear()


def master_for_owner(package: Optional[str]) -> Optional[str]:
    """The master flag name of ``package``, or None (platform, or a package
    without a registered master flag)."""
    if not package or package == PLATFORM_OWNER:
        return None
    return _masters.get(package)


def is_master(name: str) -> bool:
    return name in _master_packages


def master_package(name: str) -> Optional[str]:
    """The package a master flag switches, or None."""
    return _master_packages.get(name)


def masters() -> Dict[str, str]:
    """``{package: master flag name}`` of every registered master flag."""
    return dict(_masters)


def master_extension_ids() -> Dict[str, str]:
    """``{master flag name: EXTENSION_ID}``."""
    return dict(_master_ids)


def coupled_master(name: str) -> Optional[str]:
    """The master flag ``name`` is coupled to (its owner's), or None."""
    if is_master(name):
        return None
    return master_for_owner(flag_owner(name))


def coupled_masters(name: str) -> Tuple[str, ...]:
    """Every master flag that must also be on for ``name`` to count: for a
    master flag the masters of the packages its package requires
    (:func:`required_masters`); for any other flag its owner's master
    (:func:`coupled_master`) and that master's own chain."""
    if is_master(name):
        return required_masters(name)
    master = coupled_master(name)
    if master is None:
        return ()
    return (master, *required_masters(master))


# ---------------------------------------------------------------------------
# Platform flags
# ---------------------------------------------------------------------------


def _public_api_default() -> str:
    """``everyone`` when ``PUBLIC_API_ENABLED`` is on, else ``off``."""
    try:
        from app.core.config import get_settings

        enabled = bool(get_settings().public_api_enabled)
    except Exception:
        raw = os.environ.get("PUBLIC_API_ENABLED", "")
        enabled = raw.strip().lower() in ("1", "true", "yes", "on")
    return STATE_EVERYONE if enabled else STATE_OFF


def platform_flags() -> Tuple[FlagDefinition, ...]:
    return (
        FlagDefinition(
            PUBLIC_API,
            "API-Zugänge: persönliche und Organisations-Zugangsschlüssel und die "
            "öffentliche API unter /api/v1. Aus: Verwaltung, Einstiege und API "
            "antworten mit 404. Für Organisations-Schlüssel zählt die Freigabe "
            "der Organisation, für persönliche die der Person.",
            _public_api_default(),
        ),
        FlagDefinition(
            VARIANT_EXPERIMENTS,
            "Variantenexperimente und Analysen: Variantendesigns, Antworten pro "
            "Element, Generierungsprotokoll mit Antwortformat-Optionen und "
            "Formatwiederholung, Panel-Modelle, Analyseläufe, Codes und "
            "Codiervalidierung, Annotator-Übereinstimmung und der Analysen-"
            "Abschnitt der Berichte. Aus: Routen antworten mit 404, Jobs laufen nicht, "
            "Ansichten und Zähler fehlen, alles verhält sich wie zuvor; "
            "gespeicherte Daten bleiben erhalten.",
            STATE_OFF,
        ),
        FlagDefinition(
            COMPLIANCE_RECORDS,
            "Compliance-Datensätze: Bewertungen, Suite-Läufe und Befunde unter "
            "/api/compliance sowie die Seiten unter /compliance. Aus: Routen "
            "antworten mit 404, Navigation und Seiten fehlen. Die Oberfläche "
            "des Compliance-Pakets braucht zusätzlich extension.compliance.",
            STATE_OFF,
        ),
        FlagDefinition(
            REPORT_PAPER,
            "Projektbericht als Paper: Projektinhaber und Organisations-Admins "
            "schreiben und veröffentlichen den Bericht, jedes Projekt mit "
            "Aufgaben und einem Ergebnis kann veröffentlichen, und der Bericht "
            "hat die Teile Daten, Generierung, menschliche Bewertung und "
            "Reproduzierbarkeit. Aus: nur Superadmins schreiben Berichte, ein "
            "Bericht braucht Aufgaben, LLM-Generierungen und abgeschlossene "
            "Evaluationen, und neue Snapshots haben diese Teile nicht.",
            STATE_OFF,
        ),
        FlagDefinition(
            BUG_REPORTS,
            "Problem melden: Einträge in der Fußzeile und auf der Fehlerseite, "
            "ein kurzes Formular mit technischem Kontext und "
            "optionalem Screenshot, die Übergabe jeder Meldung als Issue an den "
            "eingerichteten Tracker und die Liste der Meldungen für Superadmins. "
            "Aus: Einträge fehlen, Routen antworten mit 404; gespeicherte "
            "Meldungen bleiben erhalten.",
            STATE_OFF,
        ),
        FlagDefinition(
            LEADERBOARDS,
            "Bestenlisten: die Seite /leaderboards (Modelle, menschliche "
            "Annotatoren, KI-Zusammenarbeit), die Bestenliste der "
            "Studierenden, die Kohorten-Bestenliste eines Projekts und ihre "
            "Einträge in der Navigation. Aus: Seiten nicht gefunden, Einträge "
            "fehlen, Routen antworten mit 404. Mit „Alle außer“ für einzelne "
            "Organisationen ausblendbar.",
            # Default on: also listed in DEFAULT_ON_FLAGS of
            # services/frontend/src/lib/featureFlags/platformFlags.ts.
            STATE_EVERYONE,
        ),
        FlagDefinition(
            TASK_SCHEDULES,
            "Zeitplan pro Aufgabe: Bearbeitungszeitraum und Bearbeitungszeit "
            "für einzelne Aufgaben eines Projekts, etwa für mehrere Klausuren "
            "in einem Projekt (in den Projekteinstellungen unter „Zeitfenster "
            "für den Zugriff“; Datenansicht und Aufgabenseite zeigen sie an). "
            "Aus: Liste fehlt, Änderungen antworten mit 404. Gespeicherte "
            "Zeitpläne gelten weiter. Erst einschalten, "
            "wenn auch die Erweiterungspakete Zeitpläne pro Aufgabe beachten.",
            STATE_OFF,
        ),
        FlagDefinition(
            SOLUTION_GRAPHS,
            "Lösungsgraphen: unveränderliche Graph-Revisionen eines "
            "Bewertungsbogens (Vertrag routes-v1) mit ihrer Historie und ein "
            "zweiter aktiver Bogen pro Aufgabe für zwei Übungsnoten je Abgabe. "
            "Aus: die Graph-Route antwortet mit 404, und kein Bogen wird zum "
            "zweiten aktiven Bogen. Gespeicherte Revisionen und zweite aktive "
            "Bögen behalten ihre Bedeutung, Noten ändern sich nicht.",
            STATE_OFF,
        ),
    )


def register_platform_flags() -> None:
    """Register the platform's own flags (idempotent)."""
    register_flags(PLATFORM_OWNER, platform_flags())


register_platform_flags()
