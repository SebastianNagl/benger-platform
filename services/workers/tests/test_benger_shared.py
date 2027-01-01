"""benger_shared, the stable extension API, in the worker image.

Every export marked ``both`` resolves here to the object its home module
holds, the schema rule works, and the surface record is current. Names
marked ``api`` live in modules only the api image has; the api suite
(services/api/tests/unit/test_benger_shared.py) checks those.
"""

from __future__ import annotations

import importlib

import pytest

import benger_shared
from benger_shared import surface

BOTH = sorted(
    name
    for name, (_, _, images) in benger_shared.exports().items()
    if images == benger_shared.BOTH
)


def test_some_names_are_for_both_images():
    assert {"get_db", "SessionLocal", "register_flags", "flag_enabled_sync"} <= set(
        BOTH
    )


@pytest.mark.parametrize("name", BOTH)
def test_export_resolves_in_the_worker_image(name):
    module, attribute, _ = benger_shared.exports()[name]
    assert getattr(benger_shared, name) is getattr(
        importlib.import_module(module), attribute
    )


def test_schema_rule_resolves_in_the_worker_image():
    import project_models

    assert benger_shared.Task is project_models.Task
    assert "Project" in benger_shared.schema_names()


def test_surface_record_is_current():
    assert surface.problems() == []
