#!/bin/bash

# Template assertions for who migrates the database:
# - with migrations.enabled (the default) the pre-upgrade Job runs
#   `alembic upgrade head` and then the schema check
#   (`python -m app.core.schema_check`), run with stub executables: a failed
#   step fails the Job and the Helm upgrade, the check never runs after a
#   failed upgrade, and it gets the API pods' SCHEMA_VALIDATION_MODE (api.env,
#   then api.extraEnv, the last entry wins);
# - the API pods then skip both in their lifespan: RUN_STARTUP_MIGRATIONS is
#   "false", listed before api.env and api.extraEnv so an explicit entry of
#   the same name still wins;
# - with migrations.enabled=false there is no Job and the API pods migrate
#   themselves (no RUN_STARTUP_MIGRATIONS, the application default is true);
# - with demoReset.enabled the Job still runs, but the API pods also keep
#   migrating on startup, which is what migrates a restored older demo dump.
# Needs helm and python3 with PyYAML.

set -euo pipefail

cd "$(dirname "$0")"

RED='\033[0;31m'
GREEN='\033[0;32m'
NC='\033[0m'

failed=0

pass() { echo -e "${GREEN}✓ PASS${NC} $1"; }
fail() { echo -e "${RED}✗ FAIL${NC} $1"; failed=$((failed + 1)); }

# Runs one python check over the rendered manifests on stdin. The check
# prints one line per problem; no output means it passed.
check() {
    local label=$1 code=$2
    local problems
    if ! problems=$(python3 -c "
import sys, yaml
docs = [d for d in yaml.safe_load_all(sys.stdin) if d]
def find(kind, name):
    for d in docs:
        if d.get('kind') == kind and d['metadata']['name'] == name:
            return d
    return None
def api_env():
    dep = find('Deployment', 'benger-api')
    return dep['spec']['template']['spec']['containers'][0]['env']
$code
" 2>&1); then
        fail "$label: the check itself failed: $(tr '\n' ';' <<<"$problems")"
    elif [[ -n "$problems" ]]; then
        fail "$label: $(tr '\n' ';' <<<"$problems")"
    else
        pass "$label"
    fi
}

render=$(helm template benger .)

check "migration Job: a failed upgrade or schema check fails the Job, the check runs only after an upgrade" '
import os, stat, subprocess, tempfile
job = find("Job", "benger-migrations")
if job is None:
    print("no benger-migrations Job rendered")
    sys.exit()
container = job["spec"]["template"]["spec"]["containers"][0]
command = container["command"]
if command[:2] != ["/bin/sh", "-c"]:
    print(f"command is not /bin/sh -c: {command[:2]!r}")
script = command[-1]
with tempfile.TemporaryDirectory() as tmp:
    log = os.path.join(tmp, "calls")
    # alembic: "upgrade" exits with $UPGRADE_RC, every other subcommand 0.
    # python: exits with $CHECK_RC. Both log their arguments.
    stubs = {
        "alembic": "echo \"alembic $*\" >> \"$CALLS\"\nif [ \"$1\" = upgrade ]; then exit \"$UPGRADE_RC\"; fi\nexit 0\n",
        "python": "echo \"python $*\" >> \"$CALLS\"\nexit \"$CHECK_RC\"\n",
    }
    for name, body in stubs.items():
        path = os.path.join(tmp, name)
        with open(path, "w") as f:
            f.write("#!/bin/sh\n" + body)
        os.chmod(path, os.stat(path).st_mode | stat.S_IEXEC)
    def run(upgrade_rc, check_rc):
        if os.path.exists(log):
            os.remove(log)
        env = dict(os.environ, PATH=tmp + os.pathsep + os.environ["PATH"],
                   CALLS=log, UPGRADE_RC=str(upgrade_rc), CHECK_RC=str(check_rc))
        rc = subprocess.run(["sh", "-c", script], env=env, capture_output=True).returncode
        calls = open(log).read().splitlines() if os.path.exists(log) else []
        return rc, calls
    rc, calls = run(0, 0)
    if rc != 0:
        print(f"all steps pass, yet the script exits {rc}")
    if "alembic upgrade head" not in calls:
        print(f"alembic upgrade head never ran: {calls!r}")
    elif "python -m app.core.schema_check" not in calls[calls.index("alembic upgrade head"):]:
        print(f"the schema check did not run after the upgrade: {calls!r}")
    rc, calls = run(1, 0)
    if rc == 0:
        print("a failed alembic upgrade head exits 0")
    if any(c.startswith("python") for c in calls):
        print(f"the schema check ran after a failed upgrade: {calls!r}")
    rc, calls = run(0, 1)
    if rc == 0:
        print("a failed schema check exits 0")
' <<<"$render"

check "migration Job: checks with the API's SCHEMA_VALIDATION_MODE" '
job = find("Job", "benger-migrations")
env = {e["name"]: e for e in job["spec"]["template"]["spec"]["containers"][0]["env"]}
mode = env.get("SCHEMA_VALIDATION_MODE")
if (mode or {}).get("value") != "strict":
    print(f"SCHEMA_VALIDATION_MODE is {mode!r}, the api.env default is strict")
' <<<"$render"

check "migration Job: follows an overridden SCHEMA_VALIDATION_MODE" '
job = find("Job", "benger-migrations")
env = {e["name"]: e for e in job["spec"]["template"]["spec"]["containers"][0]["env"]}
mode = env.get("SCHEMA_VALIDATION_MODE")
if (mode or {}).get("value") != "lenient":
    print(f"SCHEMA_VALIDATION_MODE is {mode!r}, expected lenient")
' <<<"$(helm template benger . --set 'api.env[0].name=SCHEMA_VALIDATION_MODE' --set 'api.env[0].value=lenient')"

check "api: RUN_STARTUP_MIGRATIONS=false while the Job migrates" '
env = api_env()
names = [e["name"] for e in env]
values = [e.get("value") for e in env if e["name"] == "RUN_STARTUP_MIGRATIONS"]
if values != ["false"]:
    print(f"RUN_STARTUP_MIGRATIONS values {values!r}, expected one false")
elif names.index("RUN_STARTUP_MIGRATIONS") != 1:
    print(f"RUN_STARTUP_MIGRATIONS is not right after BENGER_APP_VERSION: {names[:4]!r}")
' <<<"$render"

check "api: an api.extraEnv RUN_STARTUP_MIGRATIONS comes after the default and wins" '
env = api_env()
values = [e.get("value") for e in env if e["name"] == "RUN_STARTUP_MIGRATIONS"]
if values != ["false", "true"]:
    print(f"RUN_STARTUP_MIGRATIONS values in order {values!r}, expected false then true")
' <<<"$(helm template benger . --set 'api.extraEnv[0].name=RUN_STARTUP_MIGRATIONS' --set-string 'api.extraEnv[0].value=true')"

check "migration Job: follows a SCHEMA_VALIDATION_MODE set in api.extraEnv, which wins in the API pods" '
job = find("Job", "benger-migrations")
modes = [e.get("value") for e in job["spec"]["template"]["spec"]["containers"][0]["env"] if e["name"] == "SCHEMA_VALIDATION_MODE"]
if modes != ["lenient"]:
    print(f"SCHEMA_VALIDATION_MODE values {modes!r}, expected one lenient")
api_modes = [e.get("value") for e in api_env() if e["name"] == "SCHEMA_VALIDATION_MODE"]
if not api_modes or api_modes[-1] != "lenient":
    print(f"the API pods end up with {api_modes!r}, the case expects lenient to win there")
' <<<"$(helm template benger . --set 'api.extraEnv[0].name=SCHEMA_VALIDATION_MODE' --set 'api.extraEnv[0].value=lenient')"

check "migrations.enabled=false: no Job, the API pods migrate themselves" '
if find("Job", "benger-migrations") is not None:
    print("benger-migrations Job rendered although migrations.enabled=false")
if any(e["name"] == "RUN_STARTUP_MIGRATIONS" for e in api_env()):
    print("RUN_STARTUP_MIGRATIONS set although no Job migrates")
' <<<"$(helm template benger . --set migrations.enabled=false)"

check "demoReset.enabled: the Job still migrates, the API pods keep migrating on startup" '
if find("Job", "benger-migrations") is None:
    print("benger-migrations Job missing with demoReset.enabled")
if find("CronJob", "benger-reset") is None:
    print("benger-reset CronJob missing with demoReset.enabled")
if any(e["name"] == "RUN_STARTUP_MIGRATIONS" for e in api_env()):
    print("RUN_STARTUP_MIGRATIONS set although the demo reset needs startup migrations")
' <<<"$(helm template benger . --set demoReset.enabled=true)"

echo ""
echo "======================================="
if [[ $failed -eq 0 ]]; then
    echo -e "${GREEN}All tests passed!${NC}"
    exit 0
else
    echo -e "${RED}$failed test(s) failed${NC}"
    exit 1
fi
