#!/bin/bash

# Template assertions for releasing while people use the app:
# - api and frontend stop with a preStop sleep (Traefik drops the endpoint
#   before the server stops), start probing after at most 10 s and keep a
#   startup budget of at least 300 s;
# - uvicorn runs with --timeout-graceful-shutdown, which stays well inside the
#   pod's termination grace period;
# - the bulk workers roll with maxUnavailable 0 and maxSurge 1;
# - every Deployment with two or more pods has a PodDisruptionBudget
#   (maxUnavailable 1), single-pod Deployments none, and the frontend gets one
#   once it runs two replicas;
# - /api/ws on the frontend host(s) and the vertretbar host goes to the api at
#   a router priority above the frontend catch-all, and a frontend priority
#   at or above it fails the render;
# - the frontend serves /_next/static from a shared volume that an init
#   container of the same image seeds with its build (previous builds' chunks
#   survive a deploy), and frontend.staticRetention.enabled=false renders the
#   image's own files with no volume.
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

check "api and frontend: preStop sleep, probes start within 10 s, startup budget >= 300 s" '
for name in ("benger-api", "benger-frontend"):
    dep = find("Deployment", name)
    if dep is None:
        print(f"{name}: not rendered"); continue
    c = dep["spec"]["template"]["spec"]["containers"][0]
    pre = ((c.get("lifecycle") or {}).get("preStop") or {}).get("exec", {}).get("command")
    if pre != ["sleep", "5"]:
        print(f"{name}: preStop is {pre!r}")
    for probe in ("startupProbe", "readinessProbe"):
        delay = c[probe].get("initialDelaySeconds", 0)
        if delay > 10:
            print(f"{name}: {probe} initialDelaySeconds {delay} > 10")
    s = c["startupProbe"]
    budget = s.get("initialDelaySeconds", 0) + s.get("periodSeconds", 10) * s.get("failureThreshold", 3)
    if budget < 300:
        print(f"{name}: startup budget {budget} s < 300 s")
' <<<"$render"

check "api: uvicorn --timeout-graceful-shutdown 15, inside the termination grace period" '
dep = find("Deployment", "benger-api")
spec = dep["spec"]["template"]["spec"]
cmd = spec["containers"][0]["command"]
if "--timeout-graceful-shutdown" not in cmd:
    print(f"command has no --timeout-graceful-shutdown: {cmd!r}")
else:
    timeout = int(cmd[cmd.index("--timeout-graceful-shutdown") + 1])
    if timeout != 15:
        print(f"--timeout-graceful-shutdown is {timeout}, expected 15")
    # preStop sleep + the graceful timeout + time for the lifespan shutdown.
    grace = spec["terminationGracePeriodSeconds"]
    if 5 + timeout + 30 > grace:
        print(f"grace period {grace} s leaves no room after {timeout} s")
' <<<"$render"

check "workers: rolling update with maxUnavailable 0, maxSurge 1" '
strategy = find("Deployment", "benger-workers")["spec"]["strategy"]
ru = strategy.get("rollingUpdate") or {}
if strategy.get("type") != "RollingUpdate" or ru.get("maxUnavailable") != 0 or ru.get("maxSurge") != 1:
    print(f"strategy is {strategy!r}")
' <<<"$render"

check "PDBs: one per multi-replica Deployment (api, workers, workers-fast), none for single pods" '
pdbs = {d["metadata"]["name"]: d for d in docs if d.get("kind") == "PodDisruptionBudget"}
for name in ("benger-api", "benger-workers", "benger-workers-fast"):
    pdb = pdbs.get(name)
    if pdb is None:
        print(f"{name}: no PodDisruptionBudget"); continue
    spec = pdb["spec"]
    if spec.get("maxUnavailable") != 1:
        print(f"{name}: maxUnavailable {spec.get('maxUnavailable')!r}")
    want = find("Deployment", name)["spec"]["selector"]["matchLabels"]
    if spec["selector"].get("matchLabels") != want:
        print(f"{name}: selector {spec['selector']!r} does not match the Deployment {want!r}")
for name in pdbs:
    dep = find("Deployment", name)
    if dep is None:
        print(f"{name}: PodDisruptionBudget without a Deployment")
    elif (dep["spec"].get("replicas") or 1) < 2:
        replicas = dep["spec"].get("replicas")
        print(f"{name}: PodDisruptionBudget on a {replicas}-replica Deployment")
' <<<"$render"

check "PDBs: the frontend gets one at 2 replicas, none when disabled" '
names = {d["metadata"]["name"] for d in docs if d.get("kind") == "PodDisruptionBudget"}
if "benger-frontend" not in names:
    print("frontend at 2 replicas has no PodDisruptionBudget")
' <<<"$(helm template benger . --set frontend.replicaCount=2)"

check "PDBs: podDisruptionBudget.enabled=false renders none" '
names = [d["metadata"]["name"] for d in docs if d.get("kind") == "PodDisruptionBudget"]
if names:
    print(f"rendered {names}")
' <<<"$(helm template benger . --set podDisruptionBudget.enabled=false)"

check "/api/ws: frontend and vertretbar hosts route to the api above the catch-all" '
def routes(host, path):
    out = []
    for d in docs:
        if d.get("kind") != "Ingress":
            continue
        prio = int(d["metadata"].get("annotations", {}).get("traefik.ingress.kubernetes.io/router.priority", 0))
        for rule in d["spec"]["rules"]:
            if rule.get("host") != host:
                continue
            for p in rule["http"]["paths"]:
                if p["pathType"] == "Prefix" and path.startswith(p["path"]) or p["path"] == path:
                    out.append((prio, len(p["path"]), p["backend"]["service"]["name"], d["metadata"]["name"]))
    return sorted(out, reverse=True)
for host in ("example.com", "vertretbar.example.org"):
    r = routes(host, "/api/ws/projects/p1/evaluation-progress")
    if not r:
        print(f"{host}: no route"); continue
    if r[0][2] != "benger-api":
        print(f"{host}: /api/ws goes to {r[0][2]} via {r[0][3]}")
    page = routes(host, "/projects/p1")
    if not page or page[0][2] != "benger-frontend":
        print(f"{host}: pages no longer go to the frontend: {page!r}")
ws = find("Ingress", "benger-vertretbar-ws")
if ws is None or "vertretbar-chain" not in ws["metadata"]["annotations"].get("traefik.ingress.kubernetes.io/router.middlewares", ""):
    print("vertretbar /api/ws does not keep the beta lock (vertretbar-chain)")
' <<<"$(helm template benger . --set vertretbar.enabled=true --set vertretbar.host=vertretbar.example.org)"

check "frontend: /_next/static from the shared volume, seeded by retain-static" '
dep = find("Deployment", "benger-frontend")
spec = dep["spec"]["template"]["spec"]
main = spec["containers"][0]
inits = spec.get("initContainers") or []
init = next((c for c in inits if c["name"] == "retain-static"), None)
if init is None:
    print("no retain-static init container")
else:
    if init["image"] != main["image"]:
        print(f"init image {init["image"]} differs from the server image {main["image"]}")
    cmd = init.get("command") or []
    if cmd[:2] != ["node", "/app/scripts/retain-static.js"] or "/shared-static" not in cmd:
        print(f"unexpected init command {cmd!r}")
    if {"name": "static-assets", "mountPath": "/shared-static"} not in init.get("volumeMounts", []):
        print("init does not mount the shared volume at /shared-static")
    if cmd[-1] != "3":
        print(f"keepBuilds default is not 3: {cmd[-1]!r}")
mounts = main.get("volumeMounts") or []
if {"name": "static-assets", "mountPath": "/app/.next/static", "readOnly": True} not in mounts:
    print(f"server does not serve the shared volume read-only: {mounts!r}")
vols = {v["name"]: v for v in spec.get("volumes") or []}
claim = (vols.get("static-assets") or {}).get("persistentVolumeClaim", {}).get("claimName")
if claim != "benger-frontend-static":
    print(f"static-assets volume claim is {claim!r}")
pvc = find("PersistentVolumeClaim", "benger-frontend-static")
if pvc is None:
    print("PVC benger-frontend-static not rendered")
elif pvc["spec"]["accessModes"] != ["ReadWriteOnce"] or "storageClassName" in pvc["spec"]:
    print(f"unexpected PVC spec {pvc["spec"]!r}")
' <<<"$render"

check "frontend: staticRetention.enabled=false serves the image's own files" '
dep = find("Deployment", "benger-frontend")
spec = dep["spec"]["template"]["spec"]
if spec.get("initContainers"):
    print("init containers rendered without staticRetention")
if spec.get("volumes") or spec["containers"][0].get("volumeMounts"):
    print("volumes rendered without staticRetention")
if find("PersistentVolumeClaim", "benger-frontend-static") is not None:
    print("PVC rendered without staticRetention")
' <<<"$(helm template benger . --set frontend.staticRetention.enabled=false)"

if helm template benger . \
    --set-string 'frontend.ingress.annotations.traefik\.ingress\.kubernetes\.io/router\.priority=170' \
    >/dev/null 2>&1; then
    fail "/api/ws: a frontend router priority of 170 rendered (it would capture /api/ws)"
else
    pass "/api/ws: a frontend router priority at the /api/ws priority fails the render"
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
