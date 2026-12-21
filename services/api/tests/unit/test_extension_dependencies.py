"""Dependency-aware activation (core 2.134).

A package that declares ``REQUIRES_EXTENSIONS`` builds on the packages it
names, so it is inactive wherever one of them is inactive: in the backend
gate (``extension_activation.package_active``), in the flag evaluation the
frontend reads (``feature_flags.service``) and in the admin console's
description of the switch. Two fake packages are loaded through the real
registry: ``benger_base`` (id ``base``) and ``benger_top`` (id ``top``),
which requires it.
"""

from __future__ import annotations

import sys
import types

import pytest
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient

import extension_activation as activation
import extension_registry as registry
import extensions
from core_version import CORE_API_VERSION
from feature_flags import registry as flag_registry
from feature_flags import service

BASE = "extension.base"
TOP = "extension.top"


@pytest.fixture(autouse=True)
def _isolate(monkeypatch):
    monkeypatch.setattr(extensions, "_extended", None)
    for var in (
        "BENGER_REQUIRE_EXTENDED",
        "BENGER_REQUIRE_EXTENSIONS",
        "BENGER_EXTENSION_ROUTE_POLICY",
    ):
        monkeypatch.delenv(var, raising=False)
    registry.reset()
    yield
    registry.reset()
    flag_registry.reset_master_flags()
    flag_registry.unregister_flags("benger_top")
    flag_registry.unregister_flags("benger_base")
    extensions._extended = None


def _package(name, ext_id, *, requires=None, routers=()):
    mod = types.ModuleType(name)
    mod.__file__ = f"/fake/{name}/__init__.py"
    mod.COMPATIBLE_CORE_VERSIONS = [CORE_API_VERSION]
    mod.EXTENSION_ID = ext_id
    mod.EXTENSION_API_VERSION = "1"
    mod.DEFAULT_RUNTIME_STATE = "everyone"
    if requires:
        mod.REQUIRES_EXTENSIONS = requires
    mod.get_routers = lambda: list(routers)
    return mod


def _router(path):
    router = APIRouter()

    async def handler():
        return {"ok": True}

    router.add_api_route(path, handler, methods=["GET"])
    return router


def _load(monkeypatch, *, top_routers=()):
    base = _package("benger_base", "base")
    top = _package("benger_top", "top", requires={"benger_base": ["1"]}, routers=top_routers)
    for mod in (base, top):
        monkeypatch.setitem(sys.modules, mod.__name__, mod)
    monkeypatch.setenv("BENGER_EXTENSIONS", "benger_base,benger_top")
    assert extensions.load_extended() is True
    flag_registry.register_flags("benger_top", [flag_registry.FlagDefinition("top_feature", "x", "everyone")])


def _snapshot(base="everyone", top="everyone", *, base_users=(), top_users=()):
    service.invalidate_cache()
    service.cache_set(
        {
            BASE: {"state": base, "users": list(base_users), "orgs": []},
            TOP: {"state": top, "users": list(top_users), "orgs": []},
            "top_feature": {"state": "everyone", "users": [], "orgs": []},
        },
        service.cache_generation(),
    )


class TestRegistry:
    def test_the_master_flag_records_what_its_package_requires(self, monkeypatch):
        _load(monkeypatch)
        assert flag_registry.required_packages("benger_top") == ("benger_base",)
        assert flag_registry.required_packages("benger_base") == ()
        assert flag_registry.required_masters(TOP) == (BASE,)
        assert flag_registry.required_masters(BASE) == ()
        assert flag_registry.coupled_masters(TOP) == (BASE,)
        assert flag_registry.coupled_masters("top_feature") == (TOP, BASE)

    def test_the_description_names_the_requirement(self, monkeypatch):
        _load(monkeypatch)
        assert "baut auf benger_base auf" in flag_registry.flag(TOP).description.lower()
        assert "baut auf" not in flag_registry.flag(BASE).description.lower()

    def test_requirements_are_followed_transitively_and_once(self):
        flag_registry.register_master_flag("benger_a", "a")
        flag_registry.register_master_flag("benger_b", "b", requires=["benger_a"])
        flag_registry.register_master_flag("benger_c", "c", requires=["benger_b", "benger_a", "benger_c"])
        try:
            assert flag_registry.required_masters("extension.c") == ("extension.b", "extension.a")
            assert flag_registry.required_packages("benger_c") == ("benger_b", "benger_a")
        finally:
            for name in ("benger_a", "benger_b", "benger_c"):
                flag_registry.unregister_flags(name)

    def test_a_required_package_without_a_master_flag_is_skipped(self):
        flag_registry.register_master_flag("benger_d", "d", requires=["benger_missing"])
        try:
            assert flag_registry.required_masters("extension.d") == ()
        finally:
            flag_registry.unregister_flags("benger_d")

    def test_reset_forgets_the_requirements(self, monkeypatch):
        _load(monkeypatch)
        flag_registry.reset_master_flags()
        assert flag_registry.required_packages("benger_top") == ()


class TestBackendGate:
    def test_the_dependent_package_is_inactive_where_the_required_one_is(
        self, monkeypatch, mock_redis
    ):
        _load(monkeypatch)
        _snapshot(base="everyone", top="everyone")
        with activation.use_context(user_id="u1", inherit=False):
            assert activation.package_active("benger_top")
        _snapshot(base="allowlist", top="everyone", base_users=["someone-else"])
        with activation.use_context(user_id="u1", inherit=False):
            assert activation.package_active("benger_base") is False
            assert activation.package_active("benger_top") is False
            # ALWAYS surfaces keep running whenever the package is loaded.
            assert activation.package_active("benger_top", activation.ALWAYS)
            # The required package's own switch decides it alone.
        _snapshot(base="everyone", top="off")
        with activation.use_context(user_id="u1", inherit=False):
            assert activation.package_active("benger_base")
            assert activation.package_active("benger_top") is False

    def test_policy_global_follows_the_required_package_too(self, monkeypatch, mock_redis):
        _load(monkeypatch)
        _snapshot(base="off", top="everyone")
        with activation.use_context(user_id="u1", inherit=False):
            assert activation.package_active("benger_top", activation.POLICY_GLOBAL) is False
        _snapshot(base="allowlist", top="everyone", base_users=["someone-else"])
        with activation.use_context(user_id="u1", inherit=False):
            assert activation.package_active("benger_top", activation.POLICY_GLOBAL)

    def test_routes_of_the_dependent_package_answer_feature_disabled(
        self, monkeypatch, mock_redis
    ):
        _load(monkeypatch, top_routers=[(_router("/status"), {"prefix": "/api/ext/top"})])
        app = FastAPI()
        extensions.include_extension_routers(app)
        client = TestClient(app)
        _snapshot(base="off", top="everyone")
        response = client.get("/api/ext/top/status")
        assert response.status_code == 404
        assert response.json()["detail"]["code"] == "feature_disabled"
        _snapshot(base="everyone", top="everyone")
        assert client.get("/api/ext/top/status").json() == {"ok": True}

    def test_flags_of_the_dependent_package_follow_the_chain(self, monkeypatch, mock_redis):
        _load(monkeypatch)
        _snapshot(base="off", top="everyone")
        with activation.use_context(user_id="u1", inherit=False):
            assert activation.flag_active("top_feature") is False
        _snapshot(base="everyone", top="everyone")
        with activation.use_context(user_id="u1", inherit=False):
            assert activation.flag_active("top_feature")


class TestFlagEvaluation:
    def test_the_frontend_view_follows_the_chain(self, monkeypatch, mock_redis):
        _load(monkeypatch)
        snapshot = {
            BASE: {"state": "allowlist", "users": ["u1"], "orgs": []},
            TOP: {"state": "everyone", "users": [], "orgs": []},
            "top_feature": {"state": "everyone", "users": [], "orgs": []},
        }
        names = [BASE, TOP, "top_feature"]
        on = service.evaluate_names(snapshot, names, "u1", set)
        assert on == {BASE: True, TOP: True, "top_feature": True}
        off = service.evaluate_names(snapshot, names, "u2", set)
        assert off == {BASE: False, TOP: False, "top_feature": False}
        assert service.extensions_view(off) == {"base": False, "top": False}

    def test_memberships_of_a_required_master_are_looked_up(self, monkeypatch):
        _load(monkeypatch)
        snapshot = {
            BASE: {"state": "allowlist", "users": [], "orgs": ["o1"]},
            TOP: {"state": "everyone", "users": [], "orgs": []},
        }
        assert service.needs_orgs(snapshot, [TOP], "u1")
        assert service.evaluate_names(snapshot, [TOP], "u1", lambda: {"o1"}) == {TOP: True}
        assert service.evaluate_names(snapshot, [TOP], "u1", lambda: {"o2"}) == {TOP: False}

    def test_on_for_anybody_needs_the_whole_chain(self, monkeypatch):
        _load(monkeypatch)
        snapshot = {
            BASE: {"state": "off", "users": [], "orgs": []},
            TOP: {"state": "everyone", "users": [], "orgs": []},
            "top_feature": {"state": "everyone", "users": [], "orgs": []},
        }
        assert service.on_for_anybody(snapshot, "top_feature") is False
        assert service.on_for_anybody(snapshot, TOP) is False
        snapshot[BASE]["state"] = "everyone"
        assert service.on_for_anybody(snapshot, "top_feature")
