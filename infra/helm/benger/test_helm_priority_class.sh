#!/bin/bash

# Template assertions for priorityClass (values.yaml):
# - unset (the default): no pod carries priorityClassName and no PriorityClass
#   is rendered;
# - name set: every pod spec the chart's own templates produce carries it,
#   with every optional pod template switched on;
# - create: true also renders the PriorityClass as a hook that runs before
#   the migrations job.
# The bitnami subcharts (postgresql, redis) take their own keys and are not
# checked here.

set -euo pipefail

cd "$(dirname "$0")"

RED='\033[0;31m'
GREEN='\033[0;32m'
NC='\033[0m'

CLASS=benger-test-priority
failed=0

pass() { echo -e "${GREEN}✓ PASS${NC} $1"; }
fail() { echo -e "${RED}✗ FAIL${NC} $1"; failed=$((failed + 1)); }

# Every optional template that has a pod spec, switched on.
ALL_PODS=(
    --set backup.enabled=true
    --set demoReset.enabled=true
    --set beat.enabled=true
    --set minio.enabled=true
    --set migrations.enabled=true
)
for pool in $(helm show values . | awk '/^workerPools:/{p=1;next} p&&/^[^ #]/{exit} p&&/^  [a-z][a-z0-9-]*:/{sub(":","",$1);print $1}'); do
    ALL_PODS+=(--set "workerPools.$pool.enabled=true")
done

# Prints "<source>\t<has class: yes|no>" for each rendered document of the
# chart's own templates that holds a pod spec.
pod_docs() {
    awk -v want="priorityClassName: \"$CLASS\"" '
        function flush() {
            if (src ~ /^benger\/templates\// && pods) print src "\t" (has ? "yes" : "no")
            src = ""; pods = 0; has = 0
        }
        /^---/ { flush(); next }
        /^# Source: / { src = $3 }
        /^ *containers:/ { pods = 1 }
        index($0, want) { has = 1 }
        END { flush() }
    '
}

echo "Testing priorityClass rendering..."
echo "======================================="

default_render=$(helm template benger . "${ALL_PODS[@]}")
if grep -q "priorityClassName" <<<"$default_render"; then
    fail "default: a pod carries priorityClassName"
else
    pass "default: no priorityClassName"
fi
if grep -q "^kind: PriorityClass" <<<"$default_render"; then
    fail "default: a PriorityClass is rendered"
else
    pass "default: no PriorityClass"
fi

set_render=$(helm template benger . "${ALL_PODS[@]}" --set priorityClass.name=$CLASS)
docs=$(pod_docs <<<"$set_render")
total=$(grep -c . <<<"$docs" || true)
missing=$(grep -P '\tno$' <<<"$docs" | cut -f1 || true)
if [[ -n "$missing" ]]; then
    fail "name set: pod specs without the class: $(tr '\n' ' ' <<<"$missing")"
else
    pass "name set: all $total pod specs carry priorityClassName"
fi
for tpl in deployment-api deployment-frontend deployment-workers deployment-worker-pools \
           deployment-beat deployment-minio job-migrations job-minio-init \
           cronjob-backup cronjob-demo-reset; do
    if ! grep -qP "^benger/templates/$tpl\.yaml\tyes$" <<<"$docs"; then
        fail "name set: no pod spec with the class from $tpl.yaml"
    fi
done
if grep -q "^kind: PriorityClass" <<<"$set_render"; then
    fail "name set, create false: a PriorityClass is rendered"
else
    pass "name set, create false: no PriorityClass"
fi

pc=$(helm template benger . --show-only templates/priorityclass.yaml \
    --set priorityClass.name=$CLASS --set priorityClass.create=true \
    --set priorityClass.value=1000)
for want in "kind: PriorityClass" "name: \"$CLASS\"" "value: 1000" \
            "preemptionPolicy: PreemptLowerPriority" "globalDefault: false" \
            "\"helm.sh/hook\": pre-install,pre-upgrade" "\"helm.sh/hook-weight\": \"-10\""; do
    if ! grep -qF "$want" <<<"$pc"; then
        fail "create: PriorityClass lacks '$want'"
    fi
done
migrations=$(helm template benger . --show-only templates/job-migrations.yaml)
migrations_hook=$(sed -n 's/.*"helm.sh\/hook": \(.*\)$/\1/p' <<<"$migrations")
if [[ ",$migrations_hook," != *,pre-install,* ]]; then
    fail "create: migrations job is not a pre-install hook ('$migrations_hook')"
fi
migrations_weight=$(sed -n 's/.*"helm.sh\/hook-weight": "\(-\?[0-9]*\)".*/\1/p' <<<"$migrations")
if [[ -n $migrations_weight ]] && (( migrations_weight > -10 )); then
    pass "create: PriorityClass hook (-10) runs before the migrations hook ($migrations_weight)"
else
    fail "create: migrations hook weight $migrations_weight does not run after the PriorityClass (-10)"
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
