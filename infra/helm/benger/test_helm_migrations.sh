#!/bin/bash

# Template assertions for who migrates the database:
# - with migrations.enabled (the default) the pre-upgrade Job runs
#   `alembic upgrade head` and then the schema check
#   (`python -m app.core.schema_check`) under `set -e`, so a failed step fails
#   the Job and the Helm upgrade, and it gets the API's SCHEMA_VALIDATION_MODE;
# - the API pods then skip both in their lifespan: RUN_STARTUP_MIGRATIONS is
#   "false", listed before api.env and api.extraEnv so an explicit entry of
#   the same name still wins;
# - with migrations.enabled=false there is no Job and the API pods migrate
#   themselves (no RUN_STARTUP_MIGRATIONS, the application default is true).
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

check "migration Job: set -e, alembic upgrade head, then the schema check" '
job = find("Job", "benger-migrations")
if job is None:
    print("no benger-migrations Job rendered")
    sys.exit()
script = job["spec"]["template"]["spec"]["containers"][0]["command"][-1]
lines = [l.strip() for l in script.splitlines() if l.strip() and not l.strip().startswith("#")]
for needed in ("set -e", "alembic upgrade head", "python -m app.core.schema_check"):
    if needed not in lines:
        print(f"script lacks the line {needed!r}")
if all(n in lines for n in ("set -e", "alembic upgrade head", "python -m app.core.schema_check")):
    if not lines.index("set -e") < lines.index("alembic upgrade head") < lines.index("python -m app.core.schema_check"):
        print(f"steps out of order: {lines!r}")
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

check "migrations.enabled=false: no Job, the API pods migrate themselves" '
if find("Job", "benger-migrations") is not None:
    print("benger-migrations Job rendered although migrations.enabled=false")
if any(e["name"] == "RUN_STARTUP_MIGRATIONS" for e in api_env()):
    print("RUN_STARTUP_MIGRATIONS set although no Job migrates")
' <<<"$(helm template benger . --set migrations.enabled=false)"

echo ""
echo "======================================="
if [[ $failed -eq 0 ]]; then
    echo -e "${GREEN}All tests passed!${NC}"
    exit 0
else
    echo -e "${RED}$failed test(s) failed${NC}"
    exit 1
fi
