#!/bin/bash

# Template assertions for the Celery worker containers (benger.workerProbes in
# templates/_helpers.tpl, deployment-workers.yaml, deployment-worker-pools.yaml):
# - every worker Deployment, with every pool switched on, has a startup,
#   liveness and readiness probe, and each runs scripts/worker_healthcheck.sh
#   (never `celery inspect ping` or a python import, which re-import tasks.py
#   in the pod on every probe);
# - workers.maxMemoryPerChildKb is off by default, so the bulk pool's command
#   carries no --max-memory-per-child, and set, it adds exactly that flag.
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
if grep -q "inspect ping -d\|from tasks import app; print" <<<"$(grep -v '^ *#' <<<"$render")"; then
    fail "probes: a celery ping or import probe is still rendered"
else
    pass "probes: no celery ping or import probe rendered"
fi

bulk=$(helm template benger . --show-only templates/deployment-workers.yaml)
if grep -q -- "--max-memory-per-child" <<<"$bulk"; then
    fail "default: the bulk pool carries --max-memory-per-child"
else
    pass "default: the bulk pool carries no --max-memory-per-child"
fi
bulk_set=$(helm template benger . --show-only templates/deployment-workers.yaml \
    --set workers.maxMemoryPerChildKb=2000000)
if grep -q '"--max-tasks-per-child=[0-9]*", "--max-memory-per-child=2000000", "-Q"' <<<"$bulk_set"; then
    pass "set: the bulk pool runs with --max-memory-per-child=2000000"
else
    fail "set: --max-memory-per-child=2000000 missing from the bulk pool command"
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
