"""Either ORM module alone is enough to configure every mapper.

project_models' relationships name classes of models.py by string ("User",
"Organization"). A process that imported only project_models used to fail its
first query with ``InvalidRequestError: ... expression 'User' failed to locate
a name``, so scripts, tests and overlay code had to know to import models
first. project_models now imports models itself.

Each case runs in a fresh interpreter: this test process has long imported
both modules.
"""

from __future__ import annotations

import os
import subprocess
import sys

import pytest

SCRIPT = """
import {module}
from sqlalchemy.orm import configure_mappers
configure_mappers()
print("configured")
"""


@pytest.mark.parametrize("module", ["project_models", "models"])
def test_single_orm_module_configures_all_mappers(module):
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(p for p in sys.path if p)}
    result = subprocess.run(
        [sys.executable, "-c", SCRIPT.format(module=module)],
        capture_output=True,
        text=True,
        env=env,
        timeout=120,
    )
    assert result.returncode == 0, result.stderr[-2000:]
    assert "configured" in result.stdout
