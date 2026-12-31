#!/usr/bin/env python3
"""End-to-end test of the backup CronJob (templates/cronjob-backup.yaml).

Renders the chart with helm and runs every container of the job's pod, in
pod order, with Docker against PostgreSQL 18 and two MinIO servers (the
release's object store and an offsite bucket). Each container gets the env,
command, volumes and security settings the rendered pod spec gives it; the
pod's volumes become directories of one scratch tree. Then the test decrypts
what the job wrote with the age private key and checks it against what was
seeded:

- the database dump replays into an empty database with the seeded rows;
- the object archive holds exactly the durable objects (exports/, imports/,
  temp/ left out, a look-alike prefix kept), byte for byte;
- the run is a Sunday the 1st (a `date` shim in the dump step): database
  archives get weekly/ and monthly/ copies, object archives do not;
- object retention keeps only the 2 newest object archives, the database
  archives keep their age-based policy;
- the offsite bucket holds the same bytes under <namespace>/{daily,...}/;
- the node-exporter textfile metric reports the run;
- with encryption on and no recipient Secret the job fails and writes
  nothing, not even the metric.

Needs helm, docker and python3 with PyYAML. Usage:
  docker build -t benger-backup:test infra/backup-image
  python3 infra/helm/benger/test_backup_job.py --image benger-backup:test
"""

import argparse
import io
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import uuid
from pathlib import Path

import yaml

CHART = Path(__file__).resolve().parent
NAMESPACE = "benger-test"
RUN_DATE = "2026-11-01_02-00-00"  # a Sunday and the 1st of the month
BUCKET = "benger-exports"
OFFSITE_BUCKET = "offsite-backups"
MINIO_USER = "backuptest"
MINIO_PASSWORD = "backuptest-secret"
PG_PASSWORD = "backuptest-pg"

DATE_SHIM = f"""#!/bin/sh
case "$1" in
  +%Y-%m-%d_%H-%M-%S) echo {RUN_DATE} ;;
  +%u) echo 7 ;;
  +%d) echo 01 ;;
  *) exec /bin/date "$@" ;;
esac
"""

DURABLE_OBJECTS = {
    "uploads/project-1/document.pdf": os.urandom(200_000),
    "uploads/with space/a b.txt": b"name with spaces\n",
    "submissions/task-7/answer.json": b'{"answer": 42}\n',
    "static/logo.svg": b"<svg></svg>\n",
    "analysis/report.csv": b"a,b\n1,2\n",
    "exports-archive/keep.txt": b"not the exports/ prefix\n",
}
EXPIRING_OBJECTS = {
    "exports/export-1.zip": b"expiring export\n",
    "imports/import-1.json": b"{}\n",
    "temp/scratch.bin": os.urandom(1000),
}

TABLE_ROWS = {"projects": 3, "tasks": 12, "annotations": 25, "users": 4, "organizations": 2, "evaluations": 7}

failures = []


def check(label, ok, detail=""):
    if ok:
        print(f"PASS {label}")
    else:
        print(f"FAIL {label}{': ' + detail if detail else ''}")
        failures.append(label)


def run(args, input=None, check_rc=True):
    proc = subprocess.run(args, input=input, capture_output=True)
    if check_rc and proc.returncode != 0:
        raise RuntimeError(f"{' '.join(args)} failed ({proc.returncode}):\n{proc.stdout.decode()}\n{proc.stderr.decode()}")
    return proc


def render(sets, check_rc=True):
    args = ["helm", "template", "t", str(CHART), "-n", NAMESPACE, "--show-only", "templates/cronjob-backup.yaml"]
    for key, value in sets.items():
        args += ["--set", f"{key}={value}"]
    proc = run(args, check_rc=check_rc)
    if proc.returncode != 0:
        return None
    docs = [d for d in yaml.safe_load_all(proc.stdout) if d]
    (cronjob,) = [d for d in docs if d["kind"] == "CronJob"]
    return cronjob


class Harness:
    """A Docker network with PostgreSQL, the release's MinIO and the offsite MinIO."""

    def __init__(self, image):
        self.image = image
        self.id = uuid.uuid4().hex[:8]
        self.network = f"benger-backup-test-{self.id}"
        self.containers = []
        self.tmp = Path(tempfile.mkdtemp(prefix="benger-backup-test-"))
        values = yaml.safe_load((CHART / "values.yaml").read_text())
        self.minio_image = f"{values['minio']['image']['repository']}@{values['minio']['image']['digest']}"

    def start(self):
        run(["docker", "network", "create", self.network])
        self._service("pg", self.image, ["-e", f"POSTGRES_PASSWORD={PG_PASSWORD}", "-e", "POSTGRES_DB=benger"], [])
        for alias in ("src-minio", "off-minio"):
            self._service(
                alias,
                self.minio_image,
                ["-e", f"MINIO_ROOT_USER={MINIO_USER}", "-e", f"MINIO_ROOT_PASSWORD={MINIO_PASSWORD}"],
                ["server", "/data"],
            )
        deadline = time.time() + 120
        # TCP only answers once the entrypoint's init server has stopped.
        while run(["docker", "exec", self._name("pg"), "pg_isready", "-h", "127.0.0.1", "-U", "postgres"], check_rc=False).returncode != 0:
            if time.time() > deadline:
                raise RuntimeError("PostgreSQL did not start")
            time.sleep(1)
        self.mc(
            "for a in src-minio off-minio; do n=0; "
            f"until mc alias set $a http://$a:9000 {MINIO_USER} {MINIO_PASSWORD} >/dev/null 2>&1 && mc ls $a >/dev/null 2>&1; do "
            "n=$((n+1)); [ $n -lt 120 ] || exit 1; sleep 1; done; done"
        )

    def _name(self, alias):
        return f"{alias}-{self.id}"

    def _service(self, alias, image, opts, args):
        name = self._name(alias)
        run(["docker", "run", "-d", "--name", name, "--network", self.network, "--network-alias", alias, *opts, image, *args])
        self.containers.append(name)

    def mc(self, script, mounts=(), input=None):
        """Runs a shell script with mc, aliases src (release MinIO) and off (offsite) set."""
        volumes = [arg for host, target in mounts for arg in ("-v", f"{host}:{target}")]
        prelude = (
            "set -eu; export MC_CONFIG_DIR=/tmp/.mc; "
            f"mc alias set src http://src-minio:9000 {MINIO_USER} {MINIO_PASSWORD} >/dev/null 2>&1 || true; "
            f"mc alias set off http://off-minio:9000 {MINIO_USER} {MINIO_PASSWORD} >/dev/null 2>&1 || true; "
        )
        return run(
            ["docker", "run", "--rm", "-i", "--network", self.network, *volumes, "--entrypoint", "/bin/sh", self.image, "-c", prelude + script],
            input=input,
        ).stdout

    def root_sh(self, script, base):
        """Runs a shell script as root with the scratch tree `base` at /w."""
        run(["docker", "run", "--rm", "-v", f"{base}:/w", "--entrypoint", "/bin/sh", self.image, "-c", script])

    def psql(self, database, sql):
        return run(
            ["docker", "exec", "-i", self._name("pg"), "psql", "-U", "postgres", "-d", database, "-v", "ON_ERROR_STOP=1", "-At"],
            input=sql if isinstance(sql, bytes) else sql.encode(),
        ).stdout.decode()

    def seed(self):
        statements = []
        for table, rows in TABLE_ROWS.items():
            statements.append(f"CREATE TABLE {table} (id serial PRIMARY KEY, label text NOT NULL);")
            statements.append(f"INSERT INTO {table} (label) SELECT '{table}-' || g FROM generate_series(1, {rows}) g;")
        self.psql("benger", "\n".join(statements))

        seed_dir = self.tmp / "seed"
        for key, data in {**DURABLE_OBJECTS, **EXPIRING_OBJECTS}.items():
            path = seed_dir / key
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        os.chmod(seed_dir, 0o755)
        self.mc(f"mc mb src/{BUCKET} >/dev/null; mc mb off/{OFFSITE_BUCKET} >/dev/null; mc cp --quiet --recursive /seed/ src/{BUCKET}/ >/dev/null", mounts=[(seed_dir, "/seed")])

    def age_key(self):
        key = run(["docker", "run", "--rm", "--entrypoint", "age-keygen", self.image]).stdout.decode()
        (public,) = [line.split(": ", 1)[1] for line in key.splitlines() if line.startswith("# public key: ")]
        key_dir = self.tmp / "key"
        key_dir.mkdir()
        (key_dir / "key.txt").write_text(key)
        return public, key_dir

    def decrypt(self, key_dir, data):
        """age -d | gunzip of one archive's bytes."""
        return run(
            ["docker", "run", "--rm", "-i", "-v", f"{key_dir}:/k:ro", "--entrypoint", "/bin/sh", self.image, "-c", "age -d -i /k/key.txt | gunzip"],
            input=data,
        ).stdout

    def run_job(self, cronjob, secrets, base):
        """Runs the pod's containers in order like the kubelet; returns the names that ran and the first failure's log."""
        pod = cronjob["spec"]["jobTemplate"]["spec"]["template"]["spec"]
        volumes = {v["name"]: base / v["name"] for v in pod["volumes"]}
        self.root_sh("mkdir -p " + " ".join(f"/w/{name}" for name in volumes), base)
        shim = self.tmp / "date-shim"
        shim.write_text(DATE_SHIM)
        shim.chmod(0o755)
        ran = []
        for container in pod.get("initContainers", []) + pod["containers"]:
            args = ["docker", "run", "--rm", "--network", self.network]
            security = container.get("securityContext", {})
            for cap in security.get("capabilities", {}).get("drop", []):
                args += ["--cap-drop", cap]
            if security.get("allowPrivilegeEscalation") is False:
                args += ["--security-opt", "no-new-privileges"]
            user = security.get("runAsUser", pod.get("securityContext", {}).get("runAsUser"))
            if user is not None:
                args += ["--user", str(user)]
            for env in container.get("env", []):
                if "value" in env:
                    args += ["-e", f"{env['name']}={env['value']}"]
                    continue
                ref = env["valueFrom"]["secretKeyRef"]
                value = secrets.get(ref["name"], {}).get(ref["key"])
                if value is None:
                    if not ref.get("optional"):
                        raise RuntimeError(f"{container['name']}: Secret {ref['name']} key {ref['key']} is required")
                    continue
                args += ["-e", f"{env['name']}={value}"]
            for mount in container.get("volumeMounts", []):
                args += ["-v", f"{volumes[mount['name']]}:{mount['mountPath']}{':ro' if mount.get('readOnly') else ''}"]
            if container["name"] == "dump":
                args += ["-v", f"{shim}:/usr/local/bin/date:ro"]
            command = container["command"]
            args += ["--entrypoint", command[0], container["image"], *command[1:]]
            proc = run(args, check_rc=False)
            ran.append(container["name"])
            if proc.returncode != 0:
                return ran, (proc.stdout + proc.stderr).decode()
        return ran, None

    def readable(self, base):
        self.root_sh("chmod -R a+rX /w", base)

    def stop(self):
        for name in self.containers:
            run(["docker", "rm", "-f", name], check_rc=False)
        run(["docker", "network", "rm", self.network], check_rc=False)
        run(["docker", "run", "--rm", "-v", f"{self.tmp}:/w", "--entrypoint", "/bin/sh", self.image, "-c", "rm -rf /w/*"], check_rc=False)
        shutil.rmtree(self.tmp, ignore_errors=True)


def test_render():
    cronjob = render({"backup.enabled": "true"})
    job = cronjob["spec"]["jobTemplate"]["spec"]
    check("default deadline of a run is 3600 s", job["activeDeadlineSeconds"] == 3600, str(job["activeDeadlineSeconds"]))
    names = [c["name"] for c in job["template"]["spec"]["initContainers"]]
    check("default pod runs dump then objects", names == ["dump", "objects"], str(names))
    no_objects = render({"backup.enabled": "true", "backup.objectStorage.enabled": "false"})
    names = [c["name"] for c in no_objects["spec"]["jobTemplate"]["spec"]["template"]["spec"]["initContainers"]]
    check("objectStorage.enabled=false drops the objects step", names == ["dump"], str(names))
    refused = render({"backup.enabled": "true", "backup.offsite.enabled": "true"}, check_rc=False)
    check("offsite without encryption fails the render", refused is None)


def job_values(image):
    return {
        "backup.enabled": "true",
        "backup.image": image,
        "backup.encryption.enabled": "true",
        "backup.offsite.enabled": "true",
        "minio.internalEndpoint": "http://src-minio:9000",
        "minio.bucket": BUCKET,
    }


def test_full_run(h, public_key, key_dir):
    base = h.tmp / "run"
    base.mkdir()
    cronjob = render(job_values(h.image))
    secrets = {
        "benger-postgres-credentials": {"host": "pg", "port": "5432", "username": "postgres", "database": "benger", "password": PG_PASSWORD},
        "benger-minio-credentials": {"access-key": MINIO_USER, "secret-key": MINIO_PASSWORD},
        "benger-backup-encryption": {"recipient": public_key},
        "benger-backup-offsite": {"endpoint": "http://off-minio:9000", "bucket": OFFSITE_BUCKET, "access-key": MINIO_USER, "secret-key": MINIO_PASSWORD},
    }

    # Archives of earlier nights: four object archives (only the newest one
    # of them survives next to tonight's), a database archive from yesterday
    # and one older than the 7-day database retention.
    old_objects = [f"benger_objects_backup_2026-10-{d}_02-00-00.tar.gz.age" for d in (28, 29, 30, 31)]
    h.root_sh(
        "mkdir -p /w/backup-storage/daily && cd /w/backup-storage/daily && "
        + " && ".join(f"echo old > {name}" for name in old_objects)
        + " && echo old > benger_db_backup_2026-10-31_02-00-00.sql.gz.age"
        + " && echo old > benger_db_backup_2026-10-20_02-00-00.sql.gz.age"
        + " && touch -d \"$(date -d @$(( $(date +%s) - 12 * 86400 )) '+%Y-%m-%d %H:%M:%S')\" benger_db_backup_2026-10-20_02-00-00.sql.gz.age",
        base,
    )

    started = int(time.time())
    ran, error = h.run_job(cronjob, secrets, base)
    finished = int(time.time())
    check("every step of the job passes", error is None, error or "")
    check("steps ran in pod order", ran == ["dump", "objects", "offsite", "report"], str(ran))
    if error is not None:
        return
    h.readable(base)
    store = base / "backup-storage"

    db_name = f"benger_db_backup_{RUN_DATE}.sql.gz.age"
    obj_name = f"benger_objects_backup_{RUN_DATE}.tar.gz.age"
    daily = sorted(p.name for p in (store / "daily").iterdir())
    check(
        "daily/ keeps the 2 newest object archives and the database archives within 7 days",
        daily == sorted([db_name, obj_name, old_objects[-1], "benger_db_backup_2026-10-31_02-00-00.sql.gz.age"]),
        str(daily),
    )
    weekly = sorted(p.name for p in (store / "weekly").iterdir())
    monthly = sorted(p.name for p in (store / "monthly").iterdir())
    check("weekly/ holds only the database copy", weekly == [f"benger_db_backup_weekly_{RUN_DATE}.sql.gz.age"], str(weekly))
    check("monthly/ holds only the database copy", monthly == [f"benger_db_backup_monthly_{RUN_DATE}.sql.gz.age"], str(monthly))
    db_bytes = (store / "daily" / db_name).read_bytes()
    obj_bytes = (store / "daily" / obj_name).read_bytes()
    check(
        "weekly and monthly copies equal the daily dump",
        (store / "weekly" / weekly[0]).read_bytes() == db_bytes == (store / "monthly" / monthly[0]).read_bytes(),
    )
    check("the scratch copy of the bucket is gone", not any((base / "staging").iterdir()))

    h.psql("postgres", "CREATE DATABASE benger_restore;")
    h.psql("benger_restore", h.decrypt(key_dir, db_bytes))
    restored = {t: int(h.psql("benger_restore", f"SELECT count(*) FROM {t};").strip()) for t in TABLE_ROWS}
    check("the dump restores every seeded row", restored == TABLE_ROWS, str(restored))

    with tarfile.open(fileobj=io.BytesIO(h.decrypt(key_dir, obj_bytes))) as tar:
        archived = {m.name.removeprefix("./"): tar.extractfile(m).read() for m in tar.getmembers() if m.isfile()}
    check("the object archive holds exactly the durable objects", sorted(archived) == sorted(DURABLE_OBJECTS), str(sorted(archived)))
    check("every archived object equals its source", all(archived.get(k) == v for k, v in DURABLE_OBJECTS.items()))

    expected_remote = {
        f"{NAMESPACE}/daily/{db_name}": db_bytes,
        f"{NAMESPACE}/daily/{obj_name}": obj_bytes,
        f"{NAMESPACE}/weekly/{weekly[0]}": db_bytes,
        f"{NAMESPACE}/monthly/{monthly[0]}": db_bytes,
    }
    remote_keys = sorted(h.mc(f"cd /tmp && mc find off/{OFFSITE_BUCKET} | sed 's#^off/{OFFSITE_BUCKET}/##'").decode().split())
    check("offsite holds tonight's archives under the namespace", remote_keys == sorted(expected_remote), str(remote_keys))
    check(
        "offsite copies equal the local archives",
        all(h.mc(f"mc cat 'off/{OFFSITE_BUCKET}/{key}'") == data for key, data in expected_remote.items()),
    )

    prom = base / "textfile" / f"benger_backup_{NAMESPACE}.prom"
    check("the metric file is world-readable", prom.exists() and (prom.stat().st_mode & 0o777) == 0o644)
    if not prom.exists():
        return
    samples = {}
    for line in prom.read_text().splitlines():
        if line and not line.startswith("#"):
            series, value = line.rsplit(" ", 1)
            samples[series] = float(value)
    labels = f'release_namespace="{NAMESPACE}"'
    stamp = samples.get(f"benger_backup_last_success_timestamp_seconds{{{labels}}}", 0)
    check("the success timestamp is the end of this run", started <= stamp <= finished, str(stamp))
    check("the database size is the daily dump's size", samples.get(f'benger_backup_last_size_bytes{{{labels},kind="database"}}') == len(db_bytes))
    check("the objects size is the object archive's size", samples.get(f'benger_backup_last_size_bytes{{{labels},kind="objects"}}') == len(obj_bytes))
    check("the run reports encrypted and offsite", samples.get(f"benger_backup_encrypted{{{labels}}}") == 1 and samples.get(f"benger_backup_offsite{{{labels}}}") == 1, str(samples))
    check("no other series", len(samples) == 5, str(sorted(samples)))


def test_missing_recipient(h):
    base = h.tmp / "no-recipient"
    base.mkdir()
    secrets = {
        "benger-postgres-credentials": {"host": "pg", "port": "5432", "username": "postgres", "database": "benger", "password": PG_PASSWORD},
        "benger-minio-credentials": {"access-key": MINIO_USER, "secret-key": MINIO_PASSWORD},
    }
    ran, error = h.run_job(render(job_values(h.image)), secrets, base)
    check("a missing recipient Secret fails the first step", ran == ["dump"] and error is not None and "benger-backup-encryption" in error, f"{ran} {error}")
    h.readable(base)
    written = [p.name for p in (base / "backup-storage").rglob("*") if p.is_file()] + [p.name for p in (base / "textfile").iterdir()]
    check("a failed run writes no archive and no metric", written == [], str(written))


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--image", required=True, help="the image built from infra/backup-image")
    args = parser.parse_args()

    test_render()
    h = Harness(args.image)
    try:
        h.start()
        h.seed()
        public_key, key_dir = h.age_key()
        test_full_run(h, public_key, key_dir)
        test_missing_recipient(h)
    finally:
        h.stop()

    if failures:
        print(f"\n{len(failures)} check(s) failed")
        return 1
    print("\nAll backup job checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
