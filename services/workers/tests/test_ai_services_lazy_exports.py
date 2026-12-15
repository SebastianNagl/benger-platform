"""ai_services exports its names lazily (PEP 562) so that importing the package
for a light helper does not load the model provider SDKs. These tests pin the
contract of that table: every exported name resolves to the object its
submodule defines, unknown names still raise AttributeError, and the provider
SDKs stay unloaded until a provider service is asked for."""

import importlib
import os
import subprocess
import sys

import pytest

import ai_services


@pytest.mark.parametrize("name", sorted(ai_services._EXPORTS))
def test_every_export_resolves_to_its_submodule_object(name):
    submodule = importlib.import_module(f"ai_services.{ai_services._EXPORTS[name]}")
    assert getattr(ai_services, name) is getattr(submodule, name)


def test_all_lists_exactly_the_exports():
    assert sorted(ai_services.__all__) == sorted(ai_services._EXPORTS)


def test_unknown_name_raises_attribute_error():
    with pytest.raises(AttributeError):
        ai_services.NoSuchService  # noqa: B018


def test_provider_modules_exist():
    for module_name in ai_services.PROVIDER_MODULES:
        importlib.import_module(f"ai_services.{module_name}")


def test_light_helpers_do_not_load_the_provider_sdks():
    code = (
        "import sys\n"
        "from ai_services import BaseAIService, calculate_cost, ResponseValidator\n"
        "from ai_services.request_capture import request_sha256\n"
        # Walking dir() and reading every name, as freezegun does on each
        # start, must not load them either.
        "import ai_services\n"
        "for name in dir(ai_services):\n"
        "    getattr(ai_services, name)\n"
        "assert 'openai' not in sys.modules and 'anthropic' not in sys.modules\n"
        "from ai_services import OpenAIService\n"
        "assert 'openai' in sys.modules\n"
    )
    env = dict(os.environ, PYTHONPATH=os.pathsep.join(p for p in sys.path if p))
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        env=env,
        timeout=120,
        check=False,
    )
    assert result.returncode == 0, result.stderr[-2000:]
