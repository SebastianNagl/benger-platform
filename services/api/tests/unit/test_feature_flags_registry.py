"""The platform flag registry and evaluation rules (core 2.42): owners,
master flags, owner coupling, the anonymous rule, and a registry sync that
never deletes."""

from __future__ import annotations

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
