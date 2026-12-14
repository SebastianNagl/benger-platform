#!/bin/bash

# Template assertions for the Celery worker containers (benger.workerProbes in
# templates/_helpers.tpl, deployment-workers.yaml, deployment-worker-pools.yaml):
# - every worker Deployment, with every pool switched on, has a startup,
#   liveness and readiness probe, and each runs scripts/worker_healthcheck.sh
#   (never `celery inspect ping` or a python import, which re-import tasks.py
#   in the pod on every probe);
# - workers.maxMemoryPerChildKb is off by default, so the bulk pool's command
#   carries no --max-memory-per-child, and set from a values file (bulk and a
#   pool), it adds exactly that flag as an integer.
# Needs helm and python3 with PyYAML.

set -euo pipefail

cd "$(dirname "$0")"

RED='\033[0;31m'
GREEN='\033[0;32m'
NC='\033[0m'

failed=0

pass() { echo -e "${GREEN}✓ PASS${NC} $1"; }
fail() { echo -e "${RED}✗ FAIL${NC} $1"; failed=$((failed + 1)); }

ALL_POOLS=()
for pool in $(helm show values . | awk '/^workerPools:/{p=1;next} p&&/^[^ #]/{exit} p&&/^  [a-z][a-z0-9-]*:/{sub(":","",$1);print $1}'); do
    ALL_POOLS+=(--set "workerPools.$pool.enabled=true")
done

# Prints one line per problem with the worker probes, then "workers=<n>".
check_probes() {
    python3 -c '
import sys, yaml

want = ["sh", "/app/scripts/worker_healthcheck.sh"]
workers = 0
for doc in yaml.safe_load_all(sys.stdin):
    if not doc or doc.get("kind") != "Deployment":
        continue
    if doc["metadata"]["labels"].get("app.kubernetes.io/component") != "workers":
        continue
    workers += 1
    name = doc["metadata"]["name"]
    for c in doc["spec"]["template"]["spec"]["containers"]:
        for probe in ("startupProbe", "livenessProbe", "readinessProbe"):
            spec = c.get(probe)
            if not spec:
                print(f"{name}: no {probe}")
                continue
            cmd = (spec.get("exec") or {}).get("command")
            if cmd != want:
                print(f"{name}: {probe} runs {cmd!r}")
            if spec.get("timeoutSeconds", 1) < 5:
                print(f"{name}: {probe} timeout below 5 s")
print(f"workers={workers}")
'
}

echo "Testing worker probes and --max-memory-per-child..."
echo "======================================="

render=$(helm template benger . "${ALL_POOLS[@]}")
result=$(check_probes <<<"$render")
workers=$(sed -n 's/^workers=//p' <<<"$result")
problems=$(grep -v '^workers=' <<<"$result" || true)
pool_count=$(( ${#ALL_POOLS[@]} / 2 ))
if [[ -n "$problems" ]]; then
    fail "probes: $(tr '\n' ';' <<<"$problems")"
elif (( workers != pool_count + 1 )); then
    fail "probes: found $workers worker Deployments, expected the bulk pool + $pool_count pools"
else
    pass "probes: all $workers worker Deployments run worker_healthcheck.sh in startup, liveness and readiness"
fi

# Prints the --max-memory-per-child flags of one worker Deployment's command.
memory_flags() {
    python3 -c '
import sys, yaml

name = sys.argv[1]
for doc in yaml.safe_load_all(sys.stdin):
    if doc and doc.get("kind") == "Deployment" and doc["metadata"]["name"] == name:
        for arg in doc["spec"]["template"]["spec"]["containers"][0]["command"]:
            if arg.startswith("--max-memory-per-child"):
                print(arg)
' "$1"
}

flags=$(helm template benger . --show-only templates/deployment-workers.yaml | memory_flags benger-workers)
if [[ -z "$flags" ]]; then
    pass "default: the bulk pool carries no --max-memory-per-child"
else
    fail "default: the bulk pool carries $flags"
fi

# Production sets these in a values file, where helm decodes numbers as
# float64; --set would parse them as int64 and hide a 2e+06 rendering.
values_file=$(mktemp)
trap 'rm -f "$values_file"' EXIT
cat >"$values_file" <<'YAML'
workers:
  maxMemoryPerChildKb: 2000000
workerPools:
  aux:
    enabled: true
    maxMemoryPerChildKb: 1000000
YAML
render_set=$(helm template benger . -f "$values_file")
flags=$(memory_flags benger-workers <<<"$render_set")
if [[ "$flags" == "--max-memory-per-child=2000000" ]]; then
    pass "values file: the bulk pool runs with --max-memory-per-child=2000000"
else
    fail "values file: the bulk pool has '${flags}', expected --max-memory-per-child=2000000"
fi
flags=$(memory_flags benger-workers-aux <<<"$render_set")
if [[ "$flags" == "--max-memory-per-child=1000000" ]]; then
    pass "values file: the aux pool runs with --max-memory-per-child=1000000"
else
    fail "values file: the aux pool has '${flags}', expected --max-memory-per-child=1000000"
fi

echo ""
echo "======================================="
if [[ $failed -eq 0 ]]; then
    echo -e "${GREEN}All tests passed!${NC}"
    exit 0
else
    echo -e "${RED}$failed test(s) failed${NC}"
    exit 1
fi
