"""The platform flag registry and evaluation rules (core 2.42): owners,
master flags, owner coupling, the anonymous rule, and a registry sync that
never deletes."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from sqlalchemy.sql.dml import Delete

from feature_flags import registry, service
from feature_flags.registry import (
    PLATFORM_OWNER,
    STATE_ALLOWLIST,
    STATE_EVERYONE,
    STATE_EVERYONE_EXCEPT,
    STATE_OFF,
    FlagDefinition,
)


@pytest.fixture(autouse=True)
def _isolated_registry():
    yield
    registry.unregister_flags("benger_fake")
    registry.unregister_flags("benger_other")
    registry.reset_master_flags()


def _fake_flags(*names, default=STATE_EVERYONE):
    registry.register_flags(
        "benger_fake", [FlagDefinition(n, f"{n} description", default) for n in names]
    )


class TestRegistry:
    def test_public_api_is_a_platform_flag(self):
        assert registry.flag("public_api") is not None
        assert registry.flag_owner("public_api") == PLATFORM_OWNER

    def test_owner_conflicts_are_refused(self):
        _fake_flags("fake_one")
        with pytest.raises(ValueError):
            registry.register_flags(
                "benger_other", [FlagDefinition("fake_one", "x", STATE_OFF)]
            )
        # Same owner again replaces the definition.
        registry.register_flags("benger_fake", [FlagDefinition("fake_one", "new", STATE_OFF)])
        assert registry.flag("fake_one").description == "new"

    def test_invalid_state_is_refused(self):
        with pytest.raises(ValueError):
            registry.register_flags("benger_fake", [FlagDefinition("bad", "x", "sometimes")])
        assert registry.flag("bad") is None

    def test_master_flag_belongs_to_the_package(self):
        name = registry.register_master_flag("benger_fake", "fake", STATE_OFF)
        assert name == "extension.fake"
        assert registry.flag_owner(name) == "benger_fake"
        assert registry.is_master(name)
        assert registry.master_for_owner("benger_fake") == name
        assert registry.master_for_owner(PLATFORM_OWNER) is None
        # The master flag is not coupled to itself.
        assert registry.coupled_master(name) is None

    def test_default_state_from_the_package_else_off(self):
        class Pkg:
            DEFAULT_RUNTIME_STATE = "allowlist"

        assert registry.master_default_state("benger_fake", Pkg) == STATE_ALLOWLIST
        # Without a declaration every package starts off, benger_extended too.
        assert registry.master_default_state("benger_extended", object()) == STATE_OFF
        assert registry.master_default_state("benger_compliance", object()) == STATE_OFF

        class Bad:
            DEFAULT_RUNTIME_STATE = "maybe"

        with pytest.raises(ValueError):
            registry.master_default_state("benger_fake", Bad)

    def test_reset_master_flags_keeps_the_package_flags(self):
        _fake_flags("fake_one")
        registry.register_master_flag("benger_fake", "fake", STATE_OFF)
        registry.reset_master_flags()
        assert registry.flag("extension.fake") is None
        assert registry.flag("fake_one") is not None


class TestEvaluation:
    def _eval(self, snapshot, names, user_id=None, orgs=()):
        return service.evaluate_names(snapshot, names, user_id, lambda: set(orgs))

    def test_anonymous_callers_get_everyone_only(self):
        _fake_flags("fake_on", "fake_list")
        snapshot = {
            "fake_on": {"state": STATE_EVERYONE, "users": [], "orgs": []},
            "fake_list": {"state": STATE_ALLOWLIST, "users": ["u1"], "orgs": ["o1"]},
        }
        assert self._eval(snapshot, ["fake_on", "fake_list"]) == {
            "fake_on": True,
            "fake_list": False,
        }
        assert self._eval(snapshot, ["fake_list"], "u1") == {"fake_list": True}
        assert self._eval(snapshot, ["fake_list"], "u2", orgs=["o1"]) == {"fake_list": True}
        assert self._eval(snapshot, ["fake_list"], "u2", orgs=["o2"]) == {"fake_list": False}

    def test_owner_coupling(self):
        _fake_flags("fake_on")
        master = registry.register_master_flag("benger_fake", "fake", STATE_OFF)
        snapshot = {
            "fake_on": {"state": STATE_EVERYONE, "users": [], "orgs": []},
            master: {"state": STATE_OFF, "users": [], "orgs": []},
        }
        assert self._eval(snapshot, ["fake_on", master], "u1") == {
            "fake_on": False,
            master: False,
        }
        snapshot[master] = {"state": STATE_ALLOWLIST, "users": ["u1"], "orgs": []}
        assert self._eval(snapshot, ["fake_on"], "u1") == {"fake_on": True}
        assert self._eval(snapshot, ["fake_on"], "u2") == {"fake_on": False}
        # The platform's flags are never coupled.
        assert registry.coupled_master("public_api") is None

    def test_missing_entries_fall_back_to_the_registered_default(self):
        _fake_flags("fake_on")
        registry.register_master_flag("benger_fake", "fake", STATE_EVERYONE)
        assert self._eval({}, ["fake_on", "unknown"]) == {"fake_on": True, "unknown": False}

    def test_extensions_view(self):
        master = registry.register_master_flag("benger_fake", "fake", STATE_OFF)
        assert service.extensions_view({master: True}) == {"fake": True}


class TestEveryoneExcept:
    """``everyone_except``: on for everybody but the listed users and the
    members of the listed organizations, the mirror of ``allowlist``."""

    def _eval(self, entry, user_id=None, orgs=()):
        _fake_flags("fake_deny")
        return service.evaluate_names(
            {"fake_deny": entry}, ["fake_deny"], user_id, lambda: set(orgs)
        )["fake_deny"]

    def test_the_state_is_registered(self):
        assert STATE_EVERYONE_EXCEPT == "everyone_except"
        assert STATE_EVERYONE_EXCEPT in registry.STATES
        assert set(registry.TARGETED_STATES) == {STATE_ALLOWLIST, STATE_EVERYONE_EXCEPT}
        registry.register_flags(
            "benger_fake", [FlagDefinition("fake_default", "x", STATE_EVERYONE_EXCEPT)]
        )

    def test_without_targets_everybody_gets_it(self):
        entry = {"state": STATE_EVERYONE_EXCEPT, "users": [], "orgs": []}
        assert self._eval(entry) is True
        assert self._eval(entry, "u1", ["o1"]) is True

    def test_members_of_a_listed_organization_are_left_out(self):
        entry = {"state": STATE_EVERYONE_EXCEPT, "users": [], "orgs": ["o1"]}
        assert self._eval(entry, "u1", ["o1"]) is False
        assert self._eval(entry, "u2", ["o2"]) is True
        assert self._eval(entry, "u3", []) is True

    def test_one_listed_membership_of_several_is_enough(self):
        # The allowlist counts every membership; leaving out mirrors it.
        entry = {"state": STATE_EVERYONE_EXCEPT, "users": [], "orgs": ["o1"]}
        assert self._eval(entry, "u1", ["o2", "o1", "o3"]) is False

    def test_a_listed_user_is_left_out(self):
        entry = {"state": STATE_EVERYONE_EXCEPT, "users": ["u1"], "orgs": []}
        assert self._eval(entry, "u1") is False
        assert self._eval(entry, "u2") is True

    def test_anonymous_callers_get_it(self):
        entry = {"state": STATE_EVERYONE_EXCEPT, "users": ["u1"], "orgs": ["o1"]}
        assert self._eval(entry) is True
        # An organization key of a listed organization does not.
        assert self._eval(entry, None, ["o1"]) is False

    def test_it_is_the_exact_opposite_of_the_allowlist(self):
        _fake_flags("fake_deny")
        cases = [
            (None, []),
            (None, ["o1"]),
            ("u1", []),
            ("u2", []),
            ("u2", ["o1"]),
            ("u2", ["o2"]),
            ("u2", ["o2", "o1"]),
        ]
        for user_id, orgs in cases:
            allow = {"state": STATE_ALLOWLIST, "users": ["u1"], "orgs": ["o1"]}
            deny = dict(allow, state=STATE_EVERYONE_EXCEPT)
            assert self._eval(deny, user_id, orgs) is (not self._eval(allow, user_id, orgs))

    def test_memberships_are_read_only_when_an_organization_is_listed(self):
        _fake_flags("fake_deny")
        listed = {"fake_deny": {"state": STATE_EVERYONE_EXCEPT, "users": [], "orgs": ["o1"]}}
        users_only = {"fake_deny": {"state": STATE_EVERYONE_EXCEPT, "users": ["u1"], "orgs": []}}
        assert service.needs_orgs(listed, ["fake_deny"], "u2") is True
        assert service.needs_orgs(listed, ["fake_deny"], None) is False
        assert service.needs_orgs(users_only, ["fake_deny"], "u2") is False

    def test_it_counts_as_on_for_anybody(self):
        _fake_flags("fake_deny")
        snapshot = {"fake_deny": {"state": STATE_EVERYONE_EXCEPT, "users": [], "orgs": ["o1"]}}
        assert service.on_for_anybody(snapshot, "fake_deny") is True
        assert service.entry_on_globally(snapshot["fake_deny"]) is True

    def test_owner_coupling_still_applies(self):
        _fake_flags("fake_deny")
        master = registry.register_master_flag("benger_fake", "fake", STATE_EVERYONE_EXCEPT)
        snapshot = {
            "fake_deny": {"state": STATE_EVERYONE, "users": [], "orgs": []},
            master: {"state": STATE_EVERYONE_EXCEPT, "users": [], "orgs": ["o1"]},
        }
        assert service.evaluate_names(snapshot, ["fake_deny"], "u1", lambda: {"o1"}) == {
            "fake_deny": False
        }
        assert service.evaluate_names(snapshot, ["fake_deny"], "u1", lambda: {"o2"}) == {
            "fake_deny": True
        }


class TestPublicApiEveryoneExcept:
    """``public_api`` in ``everyone_except``: an organization key of a listed
    organization is refused, anonymous callers pass."""

    @pytest.fixture
    def snapshot(self, monkeypatch):
        entry = {"state": STATE_EVERYONE_EXCEPT, "users": ["u1"], "orgs": ["o1"]}

        async def _load(db, **kwargs):
            return {registry.PUBLIC_API: entry}

        async def _evaluate(db, snap, user, names):
            uid = service.user_id_of(user)
            return service.evaluate_names(snap, names, uid, lambda: set())

        monkeypatch.setattr(service, "load_snapshot", _load)
        monkeypatch.setattr(service, "evaluate_snapshot", _evaluate)
        return entry

    async def test_a_key_of_a_listed_organization_is_refused(self, snapshot):
        assert await service.public_api_enabled(None, None, organization_id="o1") is False

    async def test_a_key_of_another_organization_passes(self, snapshot):
        assert await service.public_api_enabled(None, None, organization_id="o2") is True

    async def test_anonymous_callers_pass(self, snapshot):
        assert await service.public_api_enabled(None, None) is True

    async def test_a_listed_user_is_refused(self, snapshot):
        assert await service.public_api_enabled(None, "u1") is False
        assert await service.public_api_enabled(None, "u2") is True

    async def test_the_allowlist_reading_is_unchanged(self, snapshot):
        snapshot["state"] = STATE_ALLOWLIST
        assert await service.public_api_enabled(None, None, organization_id="o1") is True
        assert await service.public_api_enabled(None, None) is False
        assert await service.public_api_enabled(None, "u1") is True


class TestLeaderboardsFlag:
    def test_it_is_a_platform_flag_on_for_everyone(self):
        definition = registry.flag(registry.LEADERBOARDS)
        assert definition is not None
        assert definition.name == "leaderboards"
        assert definition.default_state == STATE_EVERYONE
        assert registry.flag_owner(registry.LEADERBOARDS) == PLATFORM_OWNER
        assert registry.coupled_master(registry.LEADERBOARDS) is None

    def test_without_a_row_it_is_on_for_every_caller(self):
        names = [registry.LEADERBOARDS]
        assert service.evaluate_names({}, names, None, set) == {registry.LEADERBOARDS: True}
        assert service.evaluate_names({}, names, "u1", lambda: {"o1"}) == {
            registry.LEADERBOARDS: True
        }


class TestSync:
    def test_sync_never_deletes(self):
        _fake_flags("fake_on")
        statements = service._sync_statements()
        assert statements
        assert not any(isinstance(stmt, Delete) for stmt in statements)

    def test_invalidation_drops_the_legacy_key(self, mock_redis):
        mock_redis.set(service.SNAPSHOT_KEY, "{}")
        mock_redis.set(service.LEGACY_SNAPSHOT_KEY, "{}")
        service.invalidate_cache()
        assert mock_redis.get(service.SNAPSHOT_KEY) is None
        assert mock_redis.get(service.LEGACY_SNAPSHOT_KEY) is None


class _FlagTables:
    """The two feature flag tables of a database, as plain rows."""

    def __init__(self, state, orgs=()):
        self.flags = [SimpleNamespace(id="f1", name=registry.LEADERBOARDS, state=state)]
        self.targets = [
            SimpleNamespace(flag_id="f1", user_id=None, organization_id=org) for org in orgs
        ]


class _Result:
    def __init__(self, rows):
        self._rows = list(rows)

    def all(self):
        return self._rows


class _RacingSession:
    """A session whose snapshot read races an admin write: right after the
    reader has fetched the target rows, the write commits (the tables change)
    and the router drops the cache, before the reader caches its snapshot."""

    def __init__(self, tables, write):
        self._tables = tables
        self._write = write
        self._calls = 0

    def execute(self, _stmt):
        self._calls += 1
        if self._calls == 1:
            return _Result(self._tables.flags)
        rows = list(self._tables.targets)
        self._write()
        service.invalidate_cache()
        return _Result(rows)


class _Session:
    def __init__(self, tables):
        self._tables = tables
        self._calls = 0

    def execute(self, _stmt):
        self._calls += 1
        return _Result(self._tables.flags if self._calls == 1 else self._tables.targets)


class _AsyncSession(_Session):
    async def execute(self, stmt):
        return _Session.execute(self, stmt)


class _AsyncRacingSession(_RacingSession):
    async def execute(self, stmt):
        return _RacingSession.execute(self, stmt)


class TestSnapshotCacheRace:
    """A reader that read the database before a write must not publish its
    snapshot after that write's invalidation: the next read has to see the
    written state, not the pre-write one for the rest of the cache TTL."""

    def _exclude_tum(self, tables):
        def write():
            tables.targets = [
                SimpleNamespace(flag_id="f1", user_id=None, organization_id="tum")
            ]

        return write

    def test_sync_reader_cannot_cache_a_pre_write_snapshot(self, mock_redis):
        tables = _FlagTables(STATE_EVERYONE_EXCEPT)
        racing = _RacingSession(tables, self._exclude_tum(tables))
        first = service.load_snapshot_sync(racing, sync=False)
        assert first[registry.LEADERBOARDS]["orgs"] == []

        after = service.load_snapshot_sync(_Session(tables), sync=False)
        assert after[registry.LEADERBOARDS] == {
            "state": STATE_EVERYONE_EXCEPT,
            "users": [],
            "orgs": ["tum"],
        }
        assert service.evaluate_names(after, [registry.LEADERBOARDS], "u1", lambda: {"tum"}) == {
            registry.LEADERBOARDS: False
        }

    async def test_async_reader_cannot_cache_a_pre_write_snapshot(self, mock_redis):
        tables = _FlagTables(STATE_EVERYONE_EXCEPT, orgs=["tum"])

        def switch_to_allowlist():
            tables.flags = [
                SimpleNamespace(id="f1", name=registry.LEADERBOARDS, state=STATE_ALLOWLIST)
            ]

        await service.load_snapshot(_AsyncRacingSession(tables, switch_to_allowlist), sync=False)
        after = await service.load_snapshot(_AsyncSession(tables), sync=False)
        assert after[registry.LEADERBOARDS]["state"] == STATE_ALLOWLIST
        assert service.evaluate_names(after, [registry.LEADERBOARDS], "u1", lambda: {"tum"}) == {
            registry.LEADERBOARDS: True
        }

    def test_an_unraced_read_is_served_from_the_cache(self, mock_redis):
        tables = _FlagTables(STATE_EVERYONE_EXCEPT, orgs=["tum"])
        service.load_snapshot_sync(_Session(tables), sync=False)
        tables.targets = []  # changed without a write through the router
        cached = service.load_snapshot_sync(_Session(tables), sync=False)
        assert cached[registry.LEADERBOARDS]["orgs"] == ["tum"]

    @staticmethod
    def _fail_generation_reads(fake_redis, monkeypatch):
        """Make every read of the generation key fail. The API's
        redis_cache catches the error and answers None, exactly as for a
        missing key."""
        real_get = fake_redis.get

        def get(key):
            if key == service.GENERATION_KEY:
                raise ConnectionError("blip")
            return real_get(key)

        monkeypatch.setattr(fake_redis, "get", get)
        return lambda: monkeypatch.setattr(fake_redis, "get", real_get)

    def test_a_swallowed_generation_read_error_never_serves_a_pre_write_snapshot(
        self, mock_redis, monkeypatch
    ):
        tables = _FlagTables(STATE_EVERYONE_EXCEPT)
        restore = self._fail_generation_reads(mock_redis, monkeypatch)
        # Reader A misses the generation and caches the pre-write state.
        service.load_snapshot_sync(_Session(tables), sync=False)
        restore()
        # The admin leaves TUM out; the write starts a new generation.
        tables.targets = [SimpleNamespace(flag_id="f1", user_id=None, organization_id="tum")]
        service.invalidate_cache()
        # Reader B misses the generation too and must still see the write.
        self._fail_generation_reads(mock_redis, monkeypatch)
        after = service.load_snapshot_sync(_Session(tables), sync=False)
        assert after[registry.LEADERBOARDS]["orgs"] == ["tum"]
        assert service.evaluate_names(after, [registry.LEADERBOARDS], "u1", lambda: {"tum"}) == {
            registry.LEADERBOARDS: False
        }

    def test_a_failed_generation_write_drops_the_current_snapshot(self, mock_redis, monkeypatch):
        tables = _FlagTables(STATE_EVERYONE_EXCEPT)
        service.load_snapshot_sync(_Session(tables), sync=False)
        real_setex = mock_redis.setex

        def setex(key, ttl, value):
            if key == service.GENERATION_KEY:
                raise ConnectionError("read-only replica")
            return real_setex(key, ttl, value)

        monkeypatch.setattr(mock_redis, "setex", setex)
        tables.targets = [SimpleNamespace(flag_id="f1", user_id=None, organization_id="tum")]
        service.invalidate_cache()
        after = service.load_snapshot_sync(_Session(tables), sync=False)
        assert after[registry.LEADERBOARDS]["orgs"] == ["tum"]

    def test_without_redis_every_read_goes_to_the_database(self, mock_redis):
        import redis_cache

        redis_cache.cache.is_available = False
        tables = _FlagTables(STATE_EVERYONE_EXCEPT, orgs=["tum"])
        service.load_snapshot_sync(_Session(tables), sync=False)
        tables.targets = []
        fresh = service.load_snapshot_sync(_Session(tables), sync=False)
        assert fresh[registry.LEADERBOARDS]["orgs"] == []

    def test_without_redis_reads_and_writes_log_no_warning(self, mock_redis, caplog):
        import redis_cache

        redis_cache.cache.is_available = False
        tables = _FlagTables(STATE_EVERYONE_EXCEPT, orgs=["tum"])
        with caplog.at_level("WARNING"):
            service.load_snapshot_sync(_Session(tables), sync=False)
            service.invalidate_cache()
        assert [r for r in caplog.records if r.levelno >= 30] == []

    @staticmethod
    def _drop_redis_mid_life(monkeypatch):
        """Redis goes away while the API runs: ``is_available`` stays True
        (it is only set at connect time) and the client raises on every
        call. Returns the list of calls the client received."""
        import redis_cache

        calls = []

        class _DownClient:
            def __getattr__(self, name):
                def call(*args, **kwargs):
                    calls.append((name, args[:1]))
                    raise ConnectionError("Redis went away")

                return call

        monkeypatch.setattr(redis_cache.cache, "redis_client", _DownClient())
        assert redis_cache.cache.is_available is True
        return calls

    def _assert_one_failed_read_per_load(self, calls, caplog, loads):
        # Before the cache generation, a load with Redis down cost one failed
        # GET of the snapshot key (and a failed SET); now at most one failed
        # GET of the generation key, and never a write.
        assert calls == [("get", (service.GENERATION_KEY,))] * loads
        warnings = [r for r in caplog.records if r.levelno >= 30]
        assert len(warnings) <= loads

    def test_redis_dropping_mid_life_costs_one_failed_read_per_load(
        self, mock_redis, monkeypatch, caplog
    ):
        calls = self._drop_redis_mid_life(monkeypatch)
        tables = _FlagTables(STATE_EVERYONE_EXCEPT, orgs=["tum"])
        with caplog.at_level("WARNING"):
            first = service.load_snapshot_sync(_Session(tables), sync=False)
            tables.targets = []
            second = service.load_snapshot_sync(_Session(tables), sync=False)
        assert service.evaluate_names(first, [registry.LEADERBOARDS], "u1", lambda: {"tum"}) == {
            registry.LEADERBOARDS: False
        }
        assert service.evaluate_names(second, [registry.LEADERBOARDS], "u1", lambda: {"tum"}) == {
            registry.LEADERBOARDS: True
        }
        self._assert_one_failed_read_per_load(calls, caplog, loads=2)

    async def test_redis_dropping_mid_life_async_costs_one_failed_read_per_load(
        self, mock_redis, monkeypatch, caplog
    ):
        calls = self._drop_redis_mid_life(monkeypatch)
        tables = _FlagTables(STATE_EVERYONE_EXCEPT, orgs=["tum"])
        with caplog.at_level("WARNING"):
            snapshot = await service.load_snapshot(_AsyncSession(tables), sync=False)
        assert snapshot[registry.LEADERBOARDS]["orgs"] == ["tum"]
        self._assert_one_failed_read_per_load(calls, caplog, loads=1)

    def test_a_worker_read_never_writes_to_redis(self, mock_redis):
        from feature_flags.worker import worker_snapshot

        tables = _FlagTables(STATE_EVERYONE_EXCEPT, orgs=["tum"])
        snapshot = worker_snapshot(_Session(tables))
        assert snapshot[registry.LEADERBOARDS]["orgs"] == ["tum"]
        assert mock_redis.keys("*") == []

    def test_a_worker_reads_the_snapshot_an_api_reader_cached(self, mock_redis):
        from feature_flags.worker import worker_snapshot

        tables = _FlagTables(STATE_EVERYONE_EXCEPT, orgs=["tum"])
        service.load_snapshot_sync(_Session(tables), sync=False)
        tables.targets = []
        cached = worker_snapshot(_Session(tables))
        assert cached[registry.LEADERBOARDS]["orgs"] == ["tum"]
