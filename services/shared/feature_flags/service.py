"""Feature flag evaluation, caching and the lazy registry sync (core 2.42).

Persistence is ``models.FeatureFlag`` / ``models.FeatureFlagTarget``.

Snapshot
    One JSON document holding every registered flag with its state and
    allowlist: ``{name: {"state": ..., "users": [...], "orgs": [...]}}``.
    It is cached in Redis for :data:`SNAPSHOT_TTL` seconds under a key
    versioned by a cache generation (:data:`GENERATION_KEY`). Every write
    starts a new generation (:func:`invalidate_cache`, which also drops the
    unversioned keys of older replicas, :data:`SNAPSHOT_KEY` and the pre-2.42
    :data:`LEGACY_SNAPSHOT_KEY`). A reader takes the generation before it
    reads the database and caches under that generation, so a reader that
    raced a write caches under a generation nobody reads any more instead of
    serving the pre-write state until the TTL expires. Redis being down only
    costs a DB read: a load whose generation read fails skips the cache
    for that load (no writes, no further Redis calls). A
    registered flag without a row (not synced yet) evaluates with its
    registered default, so a missing row never flips a feature.

Evaluation
    ``off`` -> False, ``everyone`` -> True (anonymous callers included),
    ``allowlist`` -> True when the user is listed or any organization the
    user is an active member of is listed (every membership counts, the core
    2.21 rule), ``everyone_except`` -> the opposite of that test: True
    unless the user is listed or any organization the user is an active
    member of is listed (anonymous callers pass; core 2.111). An unknown
    flag name -> False. A flag owned by a package
    with a master flag also needs that master flag on for the same caller
    (owner coupling, ``registry.coupled_master``), and a package's master
    flag needs the master flags of the packages it requires
    (``registry.coupled_masters``).

Lazy registry sync (:func:`sync_registry` / :func:`sync_registry_sync`)
    Runs on the first DB snapshot load per process: inserts missing
    registered flags with their default state (``ON CONFLICT (name) DO
    NOTHING``, so an admin-changed state is never overwritten) and refreshes
    descriptions. Since core 2.42 it never deletes: a row whose name nobody
    registered (a package that is not installed in this process, or a
    retired flag) stays, is listed as ``registered: false`` in the admin
    console and can be deleted there by a superadmin. Every statement is
    idempotent, so concurrent API replicas may run it at the same time. It
    commits the session it is given, so callers load the snapshot before any
    writes of their own.

Sync and async twins share the statement builders (dual-mode pattern).
"""

from __future__ import annotations

import json
import logging
import os
import uuid
from typing import Any, Callable, Dict, Iterable, List, Optional, Set

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from .registry import (
    PUBLIC_API,
    STATE_ALLOWLIST,
    STATE_EVERYONE,
    STATE_EVERYONE_EXCEPT,
    STATE_OFF,
    TARGETED_STATES,
    all_flags,
    coupled_masters,
    flag,
    master_extension_ids,
)

logger = logging.getLogger(__name__)

SNAPSHOT_KEY = "feature_flags:snapshot"
LEGACY_SNAPSHOT_KEY = "ext:feature_flags:snapshot"
SNAPSHOT_TTL = 300
GENERATION_KEY = "feature_flags:generation"
# Far longer than SNAPSHOT_TTL. An expired generation is simply missing, and
# a missing generation makes the next reader start a fresh one.
GENERATION_TTL = 7 * 24 * 3600

# Set once the registry sync committed in this process.
_registry_synced = False


def reset_registry_sync_state() -> None:
    """Forget that this process synced the registry (tests)."""
    global _registry_synced
    _registry_synced = False


# ---------------------------------------------------------------------------
# Statement builders (shared by the sync and async lanes)
# ---------------------------------------------------------------------------


def _models():
    from models import FeatureFlag, FeatureFlagTarget

    return FeatureFlag, FeatureFlagTarget


def _select_flags():
    FeatureFlag, _ = _models()
    return select(FeatureFlag.id, FeatureFlag.name, FeatureFlag.state)


def _select_targets():
    _, FeatureFlagTarget = _models()
    return select(
        FeatureFlagTarget.flag_id,
        FeatureFlagTarget.user_id,
        FeatureFlagTarget.organization_id,
    )


def select_membership_org_ids(user_id: str):
    from models import OrganizationMembership

    return select(OrganizationMembership.organization_id).where(
        OrganizationMembership.user_id == user_id,
        OrganizationMembership.is_active.is_(True),
    )


def _sync_statements() -> List[Any]:
    """INSERT missing, refresh descriptions. Never deletes.

    Updates run in registry order, so two replicas syncing at once lock the
    rows in the same order and cannot deadlock each other.
    """
    FeatureFlag, _ = _models()
    registered = all_flags()
    if not registered:
        return []
    statements: List[Any] = [
        pg_insert(FeatureFlag)
        .values(
            [
                {
                    "id": str(uuid.uuid4()),
                    "name": definition.name,
                    "description": definition.description,
                    "state": definition.default_state,
                }
                for definition in registered
            ]
        )
        .on_conflict_do_nothing(index_elements=["name"])
    ]
    for definition in registered:
        statements.append(
            update(FeatureFlag)
            .where(
                FeatureFlag.name == definition.name,
                FeatureFlag.description.is_distinct_from(definition.description),
            )
            .values(description=definition.description)
        )
    return statements


# ---------------------------------------------------------------------------
# Snapshot building + cache
# ---------------------------------------------------------------------------


def default_entry(name: str) -> Optional[Dict]:
    definition = flag(name)
    if definition is None:
        return None
    return {"state": definition.default_state, "users": [], "orgs": []}


def defaults_snapshot() -> Dict[str, Dict]:
    """Every registered flag at its registered default (no DB, no cache)."""
    return {d.name: {"state": d.default_state, "users": [], "orgs": []} for d in all_flags()}


def build_snapshot(flag_rows: Iterable, target_rows: Iterable) -> Dict[str, Dict]:
    """Registered flags only; a registered flag without a row gets its default."""
    by_id: Dict[str, str] = {}
    snapshot: Dict[str, Dict] = {}
    for row in flag_rows:
        if flag(row.name) is None:
            continue
        by_id[row.id] = row.name
        snapshot[row.name] = {"state": row.state, "users": [], "orgs": []}
    for definition in all_flags():
        snapshot.setdefault(
            definition.name,
            {"state": definition.default_state, "users": [], "orgs": []},
        )
    for row in target_rows:
        name = by_id.get(row.flag_id)
        if name is None:
            continue
        if row.user_id:
            snapshot[name]["users"].append(str(row.user_id))
        if row.organization_id:
            snapshot[name]["orgs"].append(str(row.organization_id))
    return snapshot


class _RedisUrlCache:
    """Minimal JSON cache over ``REDIS_URI`` for processes without the API's
    ``redis_cache`` (the workers). Read and delete only need the same
    serialization the API uses (JSON strings)."""

    def __init__(self, url: str):
        import redis

        self._client = redis.from_url(
            url, decode_responses=True, socket_connect_timeout=2, socket_timeout=2
        )

    def get_or_raise(self, key):
        raw = self._client.get(key)
        return json.loads(raw) if raw else None

    get = get_or_raise

    def set(self, key, value, ttl=300):
        self._client.setex(key, ttl, json.dumps(value, default=str))
        return True

    def delete(self, key):
        self._client.delete(key)
        return True


_url_cache = None


def _cache():
    try:
        from redis_cache import cache

        return cache if getattr(cache, "is_available", True) else None
    except ImportError:
        pass
    except Exception:  # pragma: no cover - redis_cache failed to initialize
        logger.warning("feature flags: redis_cache import failed", exc_info=True)
        return None
    global _url_cache
    if _url_cache is None:
        url = os.environ.get("REDIS_URI")
        if not url:
            return None
        try:
            _url_cache = _RedisUrlCache(url)
        except Exception:
            logger.warning("feature flags: no Redis client", exc_info=True)
            return None
    return _url_cache


def _start_generation(cache) -> Optional[str]:
    """Store a new, never used generation; None when it could not be stored.

    The API's ``redis_cache`` swallows Redis errors and answers ``False``
    instead of raising, so both a raise and ``False`` count as failure."""
    generation = uuid.uuid4().hex
    try:
        stored = cache.set(GENERATION_KEY, generation, ttl=GENERATION_TTL)
    except Exception:
        logger.warning("feature flags: could not start a cache generation", exc_info=True)
        return None
    if stored is False:
        logger.debug("feature flags: could not start a cache generation")
        return None
    return generation


# _read_generation's answer when Redis could not be read (not a miss).
_UNREADABLE = object()


def _read_generation(cache):
    """The current generation, None when it is missing, or
    :data:`_UNREADABLE` when the read failed."""
    try:
        value = cache.get_or_raise(GENERATION_KEY)
    except Exception as exc:
        logger.warning("feature flags: could not read the cache generation: %s", exc)
        return _UNREADABLE
    return str(value) if value else None


def _generation_of(cache) -> Optional[str]:
    """The current generation, a fresh one when it is missing (never set,
    expired, Redis flushed), or None when Redis cannot be read or written.
    Only a genuine miss starts a generation: after a read error the reader
    skips the cache, so an outage costs no write and never falls back to a
    fixed generation."""
    generation = _read_generation(cache)
    if generation is _UNREADABLE:
        return None
    return generation or _start_generation(cache)


def cache_generation() -> Optional[str]:
    """The current cache generation, or None when Redis cannot be used.

    Take it before reading the database and pass it to :func:`cache_set`."""
    cache = _cache()
    if cache is None:
        return None
    return _generation_of(cache)


def _snapshot_key(generation: str) -> str:
    return f"{SNAPSHOT_KEY}:{generation}"


def _cached_snapshot(cache, generation: str) -> Optional[Dict[str, Dict]]:
    try:
        value = cache.get(_snapshot_key(generation))
    except Exception:
        logger.warning("feature flags: could not read the cached snapshot", exc_info=True)
        return None
    return value if isinstance(value, dict) else None


def cache_get() -> Optional[Dict[str, Dict]]:
    """The cached snapshot of the current generation. Read-only: a missing
    generation is a miss, never a write (workers call this)."""
    cache = _cache()
    if cache is None:
        return None
    generation = _read_generation(cache)
    if generation is None or generation is _UNREADABLE:
        return None
    return _cached_snapshot(cache, generation)


def _cache_lookup():
    """``(cache, snapshot)`` for a snapshot load. ``cache`` is None when
    Redis is not to be used for this load (unavailable, or the generation
    read failed: an outage costs that one failed read and nothing more)."""
    cache = _cache()
    if cache is None:
        return None, None
    generation = _read_generation(cache)
    if generation is _UNREADABLE:
        return None, None
    if generation is None:
        return cache, None
    return cache, _cached_snapshot(cache, generation)


def cache_set(snapshot: Dict[str, Dict], generation: Optional[str]) -> None:
    """Cache ``snapshot`` under ``generation``, the :func:`cache_generation`
    taken before the database read (None: Redis was unreadable, skip)."""
    cache = _cache()
    if cache is None or generation is None:
        return
    try:
        cache.set(_snapshot_key(generation), snapshot, ttl=SNAPSHOT_TTL)
    except Exception:
        logger.warning("feature flags: could not cache the snapshot", exc_info=True)


def invalidate_cache() -> None:
    """Start a new cache generation (call after every flag or target write
    has committed). Also drops the unversioned keys so an older replica
    cannot serve stale state during a rollout."""
    cache = _cache()
    if cache is None:
        return
    if _start_generation(cache) is None:
        # Redis refuses writes. Readers that still reach it may serve the
        # current generation's snapshot until its TTL; drop it if we can.
        try:
            current = cache.get(GENERATION_KEY)
            if current:
                cache.delete(_snapshot_key(str(current)))
        except Exception:
            logger.warning("feature flags: could not drop the cached snapshot", exc_info=True)
    for key in (SNAPSHOT_KEY, LEGACY_SNAPSHOT_KEY):
        try:
            cache.delete(key)
        except Exception:
            logger.warning("feature flags: could not drop %s", key, exc_info=True)


# ---------------------------------------------------------------------------
# Registry sync
# ---------------------------------------------------------------------------


def sync_registry_sync(db) -> None:
    """Align the table with the registry (sync lane). Commits ``db``."""
    for stmt in _sync_statements():
        db.execute(stmt)
    db.commit()


async def sync_registry(db) -> None:
    """Align the table with the registry (async lane). Commits ``db``."""
    for stmt in _sync_statements():
        await db.execute(stmt)
    await db.commit()


def _maybe_sync_sync(db) -> None:
    global _registry_synced
    if _registry_synced:
        return
    try:
        sync_registry_sync(db)
    except Exception:
        logger.exception("feature flags: registry sync failed, retrying later")
        db.rollback()
        return
    _registry_synced = True
    invalidate_cache()


async def _maybe_sync(db) -> None:
    global _registry_synced
    if _registry_synced:
        return
    try:
        await sync_registry(db)
    except Exception:
        logger.exception("feature flags: registry sync failed, retrying later")
        await db.rollback()
        return
    _registry_synced = True
    invalidate_cache()


# ---------------------------------------------------------------------------
# Snapshot loading
# ---------------------------------------------------------------------------


def load_snapshot_sync(db, *, use_cache: bool = True, sync: bool = True) -> Dict[str, Dict]:
    """The flag snapshot (sync lane): Redis first, then the database.

    ``use_cache=False, sync=False`` is the worker read: a direct DB read
    that neither touches Redis nor writes.
    """
    cache = None
    if use_cache:
        cache, cached = _cache_lookup()
        if cached is not None:
            return cached
    if sync:
        _maybe_sync_sync(db)
    generation = _generation_of(cache) if cache is not None else None
    snapshot = build_snapshot(
        db.execute(_select_flags()).all(), db.execute(_select_targets()).all()
    )
    cache_set(snapshot, generation)
    return snapshot


async def load_snapshot(db, *, sync: bool = True) -> Dict[str, Dict]:
    """The flag snapshot (async lane): Redis first, then the database.

    ``sync=False`` never writes (the router gates run it before handlers
    that own the session's transaction)."""
    cache, cached = _cache_lookup()
    if cached is not None:
        return cached
    if sync:
        await _maybe_sync(db)
    generation = _generation_of(cache) if cache is not None else None
    flags = (await db.execute(_select_flags())).all()
    targets = (await db.execute(_select_targets())).all()
    snapshot = build_snapshot(flags, targets)
    cache_set(snapshot, generation)
    return snapshot


# ---------------------------------------------------------------------------
# Evaluation
# ---------------------------------------------------------------------------


def user_id_of(user) -> Optional[str]:
    if user is None:
        return None
    if isinstance(user, str):
        return user or None
    uid = getattr(user, "id", None)
    return str(uid) if uid else None


def entry_of(snapshot: Dict[str, Dict], name: str) -> Optional[Dict]:
    """The snapshot entry of a registered flag; a registered flag the
    snapshot does not know yet (registered after it was cached) gets its
    default. Unregistered names -> None."""
    if flag(name) is None:
        return None
    entry = snapshot.get(name)
    return entry if entry else default_entry(name)


def entry_allows(
    entry: Optional[Dict],
    user_id: Optional[str],
    org_ids: Callable[[], Set[str]],
) -> bool:
    """One entry for one caller. Anonymous callers pass ``everyone`` and
    ``everyone_except``, and ``allowlist`` only when ``org_ids`` (an
    organization key, a project's organizations) names a listed
    organization. ``everyone_except`` refuses exactly the callers
    ``allowlist`` would let through."""
    if not entry:
        return False
    state = entry.get("state")
    if state == STATE_EVERYONE:
        return True
    if state not in TARGETED_STATES:
        return False
    listed = _targets_match(entry, user_id, org_ids)
    return not listed if state == STATE_EVERYONE_EXCEPT else listed


def _targets_match(
    entry: Dict, user_id: Optional[str], org_ids: Callable[[], Set[str]]
) -> bool:
    """Whether the caller is one of the entry's targets: the listed user,
    or a member of (or a key of) any listed organization."""
    if user_id and user_id in (entry.get("users") or ()):
        return True
    listed_orgs = entry.get("orgs") or ()
    if not listed_orgs:
        return False
    return bool(org_ids() & {str(o) for o in listed_orgs})


def entry_on_globally(entry: Optional[Dict]) -> bool:
    """The POLICY_GLOBAL reading: anything but ``off``."""
    return bool(entry) and entry.get("state", STATE_OFF) != STATE_OFF


def needs_orgs(snapshot: Dict[str, Dict], names: Iterable[str], user_id: Optional[str]) -> bool:
    """Whether evaluating ``names`` (and their coupled masters) for
    ``user_id`` can depend on the user's memberships."""
    if not user_id:
        return False
    for name in _with_masters(names):
        entry = entry_of(snapshot, name) or {}
        if (
            entry.get("state") in TARGETED_STATES
            and entry.get("orgs")
            and user_id not in (entry.get("users") or ())
        ):
            return True
    return False


def _with_masters(names: Iterable[str]) -> List[str]:
    out: List[str] = []
    for name in names:
        out.append(name)
        out.extend(coupled_masters(name))
    return out


def evaluate_names(
    snapshot: Dict[str, Dict],
    names: Iterable[str],
    user_id: Optional[str],
    org_ids: Callable[[], Set[str]],
) -> Dict[str, bool]:
    """``{name: bool}`` with owner coupling applied."""
    result: Dict[str, bool] = {}
    for name in names:
        ok = entry_allows(entry_of(snapshot, name), user_id, org_ids)
        for master in coupled_masters(name) if ok else ():
            if not entry_allows(entry_of(snapshot, master), user_id, org_ids):
                ok = False
                break
        result[name] = ok
    return result


def evaluate_snapshot_sync(db, snapshot: Dict[str, Dict], user, names: Iterable[str]) -> Dict[str, bool]:
    """Evaluate ``names`` against a loaded snapshot (sync lane)."""
    names = list(names)
    uid = user_id_of(user)
    orgs: Set[str] = set()
    if needs_orgs(snapshot, names, uid):
        orgs = {str(r[0]) for r in db.execute(select_membership_org_ids(uid)).all()}
    return evaluate_names(snapshot, names, uid, lambda: orgs)


async def evaluate_snapshot(db, snapshot: Dict[str, Dict], user, names: Iterable[str]) -> Dict[str, bool]:
    """Evaluate ``names`` against a loaded snapshot (async lane)."""
    names = list(names)
    uid = user_id_of(user)
    orgs: Set[str] = set()
    if needs_orgs(snapshot, names, uid):
        rows = (await db.execute(select_membership_org_ids(uid))).all()
        orgs = {str(r[0]) for r in rows}
    return evaluate_names(snapshot, names, uid, lambda: orgs)


def is_enabled_for_sync(db, user, name: str) -> bool:
    """Whether ``name`` is on for ``user`` (sync lane); ``user`` may be None
    (anonymous). An unregistered name is off."""
    if flag(name) is None:
        return False
    snapshot = load_snapshot_sync(db)
    return evaluate_snapshot_sync(db, snapshot, user, [name])[name]


async def is_enabled_for(db, user, name: str) -> bool:
    """Whether ``name`` is on for ``user`` (async lane); ``user`` may be None
    (anonymous). An unregistered name is off."""
    if flag(name) is None:
        return False
    snapshot = await load_snapshot(db)
    return (await evaluate_snapshot(db, snapshot, user, [name]))[name]


def _with_key_org(orgs: Set[str], organization_id) -> Set[str]:
    if organization_id:
        orgs = set(orgs)
        orgs.add(str(organization_id))
    return orgs


def is_enabled_for_caller_sync(db, user, name: str, *, organization_id=None) -> bool:
    """:func:`is_enabled_for_sync` where an organization access key's
    organization counts like a membership (``organization_id``), the rule
    ``public_api`` follows for organization keys."""
    if flag(name) is None:
        return False
    if not organization_id:
        return is_enabled_for_sync(db, user, name)
    snapshot = load_snapshot_sync(db)
    uid = user_id_of(user)
    orgs: Set[str] = set()
    if uid:
        orgs = {str(r[0]) for r in db.execute(select_membership_org_ids(uid)).all()}
    orgs = _with_key_org(orgs, organization_id)
    return evaluate_names(snapshot, [name], uid, lambda: orgs)[name]


async def is_enabled_for_caller(db, user, name: str, *, organization_id=None) -> bool:
    """Async twin of :func:`is_enabled_for_caller_sync`."""
    if flag(name) is None:
        return False
    if not organization_id:
        return await is_enabled_for(db, user, name)
    snapshot = await load_snapshot(db)
    uid = user_id_of(user)
    orgs: Set[str] = set()
    if uid:
        rows = (await db.execute(select_membership_org_ids(uid))).all()
        orgs = {str(r[0]) for r in rows}
    orgs = _with_key_org(orgs, organization_id)
    return evaluate_names(snapshot, [name], uid, lambda: orgs)[name]


def on_for_anybody(snapshot: Dict[str, Dict], name: str) -> bool:
    """Whether ``name`` is on for at least one possible caller (state
    ``everyone`` or ``everyone_except``, which anonymous callers always
    pass, or ``allowlist`` with a target), the POLICY_GLOBAL reading
    of :func:`entry_on_globally`. Content that was built while the flag was
    on for its author and is read by others (a published report) is served
    while this holds, and hidden once the flag is ``off`` for everybody."""
    entry = entry_of(snapshot, name)
    if not entry_on_globally(entry):
        return False
    if entry.get("state") == STATE_ALLOWLIST and not (entry.get("users") or entry.get("orgs")):
        return False
    return all(
        entry_on_globally(entry_of(snapshot, master)) for master in coupled_masters(name)
    )


def is_on_for_anybody_sync(db, name: str) -> bool:
    """:func:`on_for_anybody` against the current snapshot (sync lane)."""
    if flag(name) is None:
        return False
    return on_for_anybody(load_snapshot_sync(db), name)


async def is_on_for_anybody(db, name: str) -> bool:
    """:func:`on_for_anybody` against the current snapshot (async lane)."""
    if flag(name) is None:
        return False
    return on_for_anybody(await load_snapshot(db), name)


def registered_names() -> List[str]:
    return [d.name for d in all_flags()]


def evaluate_all_for_sync(db, user) -> Dict[str, bool]:
    """``{name: bool}`` for every registered flag, all owners (sync lane)."""
    return evaluate_snapshot_sync(db, load_snapshot_sync(db), user, registered_names())


async def evaluate_all_for(db, user) -> Dict[str, bool]:
    """``{name: bool}`` for every registered flag, all owners (async lane)."""
    return await evaluate_snapshot(db, await load_snapshot(db), user, registered_names())


def extensions_view(flags: Dict[str, bool]) -> Dict[str, bool]:
    """``{EXTENSION_ID: bool}`` of every master flag in ``flags``."""
    return {
        ext_id: bool(flags.get(name, False))
        for name, ext_id in master_extension_ids().items()
    }


async def public_api_enabled(db, user, *, organization_id=None) -> bool:
    """The platform ``public_api`` flag for one caller.

    ``everyone`` opens it for every caller, anonymous ones included. With
    ``allowlist``, an organization key passes when its organization is
    listed; any other caller is evaluated like every flag (listed user, or
    member of a listed organization). ``everyone_except`` is the mirror: an
    organization key of a listed organization is refused, anonymous callers
    pass, any other caller is evaluated like every flag. ``off`` closes it.
    """
    snapshot = await load_snapshot(db)
    entry = entry_of(snapshot, PUBLIC_API) or {}
    state = entry.get("state")
    if state == STATE_EVERYONE:
        return True
    if state not in TARGETED_STATES:
        return False
    key_org_listed = bool(organization_id) and str(organization_id) in {
        str(org) for org in (entry.get("orgs") or ())
    }
    if key_org_listed:
        return state == STATE_ALLOWLIST
    if user_id_of(user) is None:
        return state == STATE_EVERYONE_EXCEPT
    return (await evaluate_snapshot(db, snapshot, user, [PUBLIC_API]))[PUBLIC_API]
