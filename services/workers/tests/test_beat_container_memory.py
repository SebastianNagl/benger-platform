"""The beat container's memory rules (``scripts/check_celery_queue_pools.py``).

Beat's startup probe ran ``python -c 'from tasks import app'``, a second
import of the Celery app beside beat's own in the 384Mi limit: the container
peaked at ~355 MiB during startup and beat was OOM-killed on staging
(2026-12-13). The chart itself is checked by the script in the Python Lint
job, because this container cannot see ``infra/helm``; these tests pin the
rules the script applies.
"""

import importlib.util
from pathlib import Path

import pytest


def _script():
    path = Path(__file__).resolve().parents[1] / "scripts" / "check_celery_queue_pools.py"
    spec = importlib.util.spec_from_file_location("check_celery_queue_pools", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


TEMPLATE = """\
      containers:
        - name: {{{{ .Values.beat.name }}}}
          command: ["celery", "-A", "tasks", "beat", "--schedule=/tmp/celerybeat-schedule"]
          args: []
          # A comment that names python, celery and tasks is not a command.
{probe}
          env:
            - name: BENGER_APP_VERSION
              value: "python"
"""


def _template(probe: str) -> str:
    return TEMPLATE.format(probe=probe)


class TestBeatProbes:
    def test_the_schedule_file_check_holds_no_second_import(self):
        probe = (
            "          startupProbe:\n"
            "            exec:\n"
            '              command: ["/bin/sh", "-c", "test -s /tmp/celerybeat-schedule"]\n'
            "            periodSeconds: 20"
        )
        assert _script().beat_probe_errors(_template(probe)) == []

    def test_the_former_app_import_probe_is_named(self):
        probe = (
            "          startupProbe:\n"
            "            exec:\n"
            "              command:\n"
            "                - /bin/sh\n"
            "                - -c\n"
            "                - \"python -c 'from tasks import app; print(\\\"ok\\\")'\"\n"
            "            timeoutSeconds: 120"
        )
        errors = _script().beat_probe_errors(_template(probe))
        assert len(errors) == 1
        assert errors[0].startswith(
            "deployment-beat.yaml: the startupProbe starts a second import of the Celery app "
            "(import, python, tasks)"
        )

    @pytest.mark.parametrize("kind", ["livenessProbe", "readinessProbe"])
    def test_a_celery_ping_in_any_probe_is_named(self, kind):
        probe = (
            f"          {kind}:\n"
            "            exec:\n"
            '              command: ["celery", "-A", "tasks", "inspect", "ping"]'
        )
        errors = _script().beat_probe_errors(_template(probe))
        assert errors == [
            (
                f"deployment-beat.yaml: the {kind} starts a second import of the Celery app "
                "(celery, tasks) beside beat's own in its memory limit; check something beat "
                "itself writes instead (its schedule file)"
            )
        ]

    def test_the_container_command_and_env_are_no_probe(self):
        assert _script().beat_probe_errors(_template("")) == []


class TestMemoryQuantity:
    @pytest.mark.parametrize("value, mib", [
        ("384Mi", 384), (" 192Mi ", 192), ("1Gi", 1024), ("0.5Gi", 512), ("2048Ki", 2),
        ("1000M", 1000**3 / 1024**2), (402653184, 384), ("402653184", 384),
    ])
    def test_a_kubernetes_quantity_in_mib(self, value, mib):
        assert _script().memory_mib(value) == pytest.approx(mib)

    @pytest.mark.parametrize("value", [None, "", "viel", "Mi", True, ["384Mi"], {"memory": 1}])
    def test_anything_else_is_no_quantity(self, value):
        assert _script().memory_mib(value) is None


class TestBeatMemoryLimit:
    def test_the_floor_is_the_import_budget_plus_a_third(self):
        script = _script()
        assert script.BEAT_APP_IMPORT_BUDGET_MIB == 288
        assert script.MIN_BEAT_MEMORY_MIB == 384

    def test_a_document_sizing_beat_is_read(self):
        script = _script()
        values = {"beat": {"resources": {"limits": {"memory": "384Mi"}, "requests": {"memory": "192Mi"}}}}
        assert script.beat_memory_limit(values) == (True, "384Mi")
        assert script.beat_memory_limit({"beat": {"resources": {"limits": {"cpu": "1"}}}}) == (True, None)

    def test_a_document_not_sizing_beat_states_nothing(self):
        script = _script()
        assert script.beat_memory_limit({}) == (False, None)
        assert script.beat_memory_limit({"beat": {"enabled": True}}) == (False, None)
        assert script.beat_memory_limit({"beat": {"resources": {"requests": {"memory": "1Gi"}}}}) == (False, None)

    def test_limits_at_the_floor_pass(self):
        assert _script().beat_memory_errors({"values.yaml": "384Mi", "values-staging.yaml": "1Gi"}) == []

    def test_a_limit_below_the_floor_or_unreadable_is_named_with_its_file(self):
        errors = _script().beat_memory_errors({"values-staging.yaml": "256Mi", "values-demo.yaml": None})
        assert errors == [
            (
                "values-staging.yaml: beat is limited to 256Mi memory, below the 384Mi it needs: its "
                "one import of the Celery app may take 288 MiB (test_tasks_import_lightness.py) and "
                "the rest holds the schedule and page cache"
            ),
            "values-demo.yaml: beat states no readable memory limit (None); it needs at least 384Mi",
        ]
