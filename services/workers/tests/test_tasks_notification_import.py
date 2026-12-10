"""``import tasks`` loads the worker's own notification_service.

``tasks`` put ``<checkout>/services/api`` on ``sys.path`` to import the
notification service "from the API". In the worker image that path is
``/api`` and does not exist, but in a source checkout it is the API folder,
whose ``notification_service`` has no ``notify_task_completed``: the import
failed, the worker fell back to a service that sends nothing, and every test
that checks a notification failed when run outside the container.

Run in a fresh interpreter, so modules other tests imported cannot mask it.
"""

import os
import subprocess
import sys

WORKERS_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
API_DIR = os.path.normpath(os.path.join(WORKERS_ROOT, "..", "api"))
SHARED_DIR = os.path.normpath(os.path.join(WORKERS_ROOT, "..", "shared"))


def test_import_tasks_uses_the_workers_notification_service():
    code = (
        "import os, sys, tasks, notification_service; "
        "print(tasks.HAS_NOTIFICATION_SERVICE); "
        "print(os.path.dirname(os.path.abspath(notification_service.__file__))); "
        f"print({API_DIR!r} in [os.path.normpath(p) for p in sys.path])"
    )
    env = dict(os.environ, PYTHONPATH=os.pathsep.join([WORKERS_ROOT, SHARED_DIR]))
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        env=env,
        cwd=WORKERS_ROOT,
        timeout=120,
    )
    assert result.returncode == 0, result.stderr[-2000:]
    has_service, module_dir, api_on_path = result.stdout.strip().splitlines()[-3:]
    assert has_service == "True", result.stderr[-2000:]
    assert os.path.normpath(module_dir) == WORKERS_ROOT
    assert api_on_path == "False"
