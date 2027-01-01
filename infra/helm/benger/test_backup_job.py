#!/usr/bin/env python3
"""Tests of the backup CronJob (templates/cronjob-backup.yaml).

Two groups:

- template: `helm template` assertions (what renders for which values, and
  which values the chart refuses);
- run: the rendered job, end to end. Every container of the rendered pod spec
  runs in order with Docker, with the env, volumes, command and security
  settings the pod would get (secrets resolved from a fake secret store,
  hostPath volumes as directories Docker creates as root, like the kubelet's
  DirectoryOrCreate), against a real PostgreSQL 18, a MinIO source bucket and
  a second MinIO as the offsite store. The archives are then decrypted with
  the test's age key and checked against what was seeded. A run on a Sunday
  the 1st promotes database archives to weekly/ and monthly/, never object
  archives; object retention keeps the newest objectStorage.retention.daily.

Usage:
  test_backup_job.py --image <backup image>            both groups
  test_backup_job.py --template-only                   no Docker needed

The image is the one of infra/backup-image (build it first:
`docker build -t benger-backup:test infra/backup-image`).
"""

from __future__ import annotations

import argparse
import hashlib
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

import yaml

CHART = Path(__file__).resolve().parent
NAMESPACE = "benger"
POSTGRES_IMAGE = "docker.io/library/postgres:18-alpine"
MINIO_IMAGE = "docker.io/pgsty/minio@sha256:b6bfe7239bfc83fb90d31612d9704d86039dd714f7904b3f1ad68f211e602372"
MINIO_USER = "minio-test-user"
MINIO_PASSWORD = "minio-test-password"
BUCKET = "benger-exports"
OFFSITE_BUCKET = "offsite-backups"

# Objects seeded into the source bucket. The durable ones must come back from
# the archive byte for byte, the expiring ones must not be in it.
DURABLE = {
    "uploads/2026/12/31/user-1/a1b2_notes.txt": b"uploaded notes\n",
    "uploads/2026/12/31/user-1/c3d4_with space.txt": b"a key with a space\n",
    "submissions/2026/12/e5f6_solution.pdf": os.urandom(256 * 1024),
    "static/assets/logo.svg": b"<svg/>\n",
    "analysis/2026/12/frame.parquet": os.urandom(4096),
    "bug_reports/2026/12/shot.png": os.urandom(2048),
}
EXPIRING = {
    "exports/2026/12/project.zip": os.urandom(1024),
    "imports/2026/12/upload.zip": os.urandom(1024),
    "temp/scratch.bin": b"temp\n",
}

# Object archives of earlier nights, oldest first; their dates sort before any
# run of this test.
OLD_OBJECTS = [
    f"benger_objects_backup_2026-01-0{d}_02-00-00.tar.gz.age" for d in (1, 2, 3)
]

failed = 0


def check(condition: bool, label: str, detail: str = "") -> None:
    global failed
    if condition:
        print(f"PASS {label}")
    else:
        failed += 1
        print(f"FAIL {label}" + (f"\n     {detail}" if detail else ""))


def run(
    cmd: list[str], *, check_rc: bool = True, input: bytes | None = None
) -> subprocess.CompletedProcess:
    proc = subprocess.run(cmd, input=input, capture_output=True, check=False)
    if check_rc and proc.returncode != 0:
        raise RuntimeError(
            f"{' '.join(cmd)} failed ({proc.returncode}):\n{proc.stdout.decode()}\n{proc.stderr.decode()}"
        )
    return proc


def helm_template(sets: dict[str, str]) -> subprocess.CompletedProcess:
    cmd = [
        "helm",
        "template",
        "benger",
        str(CHART),
        "-n",
        NAMESPACE,
        "--show-only",
        "templates/cronjob-backup.yaml",
    ]
    for key, value in sets.items():
        # Booleans as --set, everything else verbatim as a string.
        cmd += [
            "--set" if value in ("true", "false") else "--set-string",
            f"{key}={value}",
        ]
    return run(cmd, check_rc=False)


def pod_spec(sets: dict[str, str]) -> dict:
    return job_spec(sets)["template"]["spec"]


def job_spec(sets: dict[str, str]) -> dict:
    proc = helm_template(sets)
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.decode())
    docs = [d for d in yaml.safe_load_all(proc.stdout) if d]
    (cronjob,) = [d for d in docs if d["kind"] == "CronJob"]
    return cronjob["spec"]["jobTemplate"]["spec"]


def names(containers: list[dict] | None) -> list[str]:
    return [c["name"] for c in containers or []]


ON = {"backup.enabled": "true"}
FULL = {**ON, "backup.encryption.enabled": "true", "backup.offsite.enabled": "true"}


def template_tests() -> None:
    print("== template")

    proc = run(
        ["helm", "template", "benger", str(CHART), "-n", NAMESPACE], check_rc=False
    )
    rendered = [
        (d["kind"], d["metadata"]["name"])
        for d in yaml.safe_load_all(proc.stdout)
        if proc.returncode == 0 and d
    ]
    check(
        proc.returncode == 0
        and len(rendered) > 0
        and ("CronJob", "benger-backup") not in rendered,
        "default: the chart renders without a backup CronJob",
        proc.stderr.decode()[-300:],
    )

    spec = pod_spec(FULL)
    check(
        names(spec["initContainers"]) == ["dump", "objects", "offsite"]
        and names(spec["containers"]) == ["report"],
        "full: steps dump, objects, offsite, then report",
        f"{names(spec['initContainers'])} {names(spec['containers'])}",
    )
    images = {c["image"] for c in spec["initContainers"] + spec["containers"]}
    check(
        images == {"ghcr.io/sebastiannagl/benger-platform/backup:pg18-r1"},
        "full: every step runs backup.image",
        str(images),
    )
    objects = spec["initContainers"][1]
    env = {e["name"]: e.get("value") for e in objects["env"]}
    check(
        env["EXCLUDE_PREFIXES"] == "exports/ imports/ temp/",
        "objects: the expiring prefixes are excluded",
        str(env["EXCLUDE_PREFIXES"]),
    )
    check(
        env["MINIO_ENDPOINT"] == "http://benger-minio:9000"
        and env["MINIO_BUCKET"] == BUCKET,
        "objects: reads the release's MinIO bucket",
    )
    volumes = {v["name"]: v for v in spec["volumes"]}
    check(
        volumes["textfile"]["hostPath"]["path"] == "/var/lib/node_exporter/textfile",
        "report: writes to the node-exporter textfile directory",
    )
    check(
        volumes["staging"]["emptyDir"]["sizeLimit"] == "20Gi",
        "objects: scratch space defaults to the MinIO volume size",
    )

    check(
        env["RETENTION_OBJECTS"] == "2",
        "objects: keeps the 2 newest object archives by default",
        str(env["RETENTION_OBJECTS"]),
    )
    objects = pod_spec({**ON, "backup.objectStorage.retention.daily": "5"})[
        "initContainers"
    ][1]
    env = {e["name"]: e.get("value") for e in objects["env"]}
    check(
        env["RETENTION_OBJECTS"] == "5",
        "objects: objectStorage.retention.daily sets the object retention",
        str(env["RETENTION_OBJECTS"]),
    )
    deadline = job_spec(ON)["activeDeadlineSeconds"]
    check(deadline == 3600, "a run's deadline defaults to 3600 s", str(deadline))
    deadline = job_spec({**ON, "backup.timeoutSeconds": "7200"})[
        "activeDeadlineSeconds"
    ]
    check(deadline == 7200, "backup.timeoutSeconds sets the deadline", str(deadline))

    spec = pod_spec({**ON, "global.imagePullSecrets[0]": "ghcr-secret"})
    check(
        spec.get("imagePullSecrets") == [{"name": "ghcr-secret"}],
        "the pod uses global.imagePullSecrets",
    )

    spec = pod_spec(
        {
            **FULL,
            "backup.image": "registry.example/backup@sha256:" + "a" * 64,
            "backup.offsite.image": "registry.example/mc:1",
        }
    )
    by_name = {
        c["name"]: c["image"] for c in spec["initContainers"] + spec["containers"]
    }
    check(
        by_name["dump"]
        == by_name["objects"]
        == by_name["report"]
        == "registry.example/backup@sha256:" + "a" * 64
        and by_name["offsite"] == "registry.example/mc:1",
        "backup.image and offsite.image override the images",
        str(by_name),
    )

    spec = pod_spec(ON)
    check(
        names(spec["initContainers"]) == ["dump", "objects"]
        and names(spec["containers"]) == ["report"],
        "no offsite: dump, objects, report",
        str(names(spec["initContainers"])),
    )

    spec = pod_spec({**ON, "backup.objectStorage.enabled": "false"})
    check(
        names(spec["initContainers"]) == ["dump"]
        and "staging" not in {v["name"] for v in spec["volumes"]},
        "objectStorage.enabled=false: no objects step",
    )

    spec = pod_spec({**ON, "minio.enabled": "false"})
    check(
        names(spec["initContainers"]) == ["dump"],
        "minio.enabled=false: no objects step",
    )

    spec = pod_spec({**ON, "backup.metrics.textfileDir": ""})
    report_env = {e["name"]: e.get("value") for e in spec["containers"][0]["env"]}
    check(
        "textfile" not in {v["name"] for v in spec["volumes"]}
        and report_env["TEXTFILE_DIR"] == "",
        "metrics.textfileDir empty: no textfile mount, no metric",
    )

    proc = helm_template({**ON, "backup.offsite.enabled": "true"})
    check(
        proc.returncode != 0 and b"requires backup.encryption.enabled" in proc.stderr,
        "offsite without encryption does not render",
        proc.stderr.decode()[-300:],
    )

    for bad in ("exports", "/exports/", "exports/2026/", "*"):
        proc = helm_template({**ON, "backup.objectStorage.excludePrefixes[0]": bad})
        check(
            proc.returncode != 0 and b"excludePrefixes" in proc.stderr,
            f"excludePrefixes entry {bad!r} does not render",
        )


class Env:
    """The Docker side of a run: network, services, directories, secrets."""

    def __init__(self, image: str) -> None:
        self.image = image
        self.tag = uuid.uuid4().hex[:8]
        self.network = f"benger-backup-test-{self.tag}"
        self.base = Path(tempfile.mkdtemp(prefix="benger-backup-test-"))
        # Docker creates missing bind-mount sources as root, which is what
        # the kubelet does for a DirectoryOrCreate hostPath.
        self.base.chmod(0o777)
        self.containers: list[str] = []
        self.secrets: dict[tuple[str, str], str] = {}
        self.pod_runs = 0

    # -- setup ----------------------------------------------------------
    def start(self) -> None:
        run(["docker", "network", "create", self.network])
        self.service(
            "pg", POSTGRES_IMAGE, ["-e", "POSTGRES_PASSWORD=pg-test-password"], []
        )
        for alias in ("benger-minio", "offsite-s3"):
            self.service(
                alias,
                MINIO_IMAGE,
                [
                    "-e",
                    f"MINIO_ROOT_USER={MINIO_USER}",
                    "-e",
                    f"MINIO_ROOT_PASSWORD={MINIO_PASSWORD}",
                ],
                ["server", "/data"],
            )
        self.wait_ready()

        key = run(["docker", "run", "--rm", "--entrypoint", "age-keygen", self.image])
        self.private_key = key.stdout.decode()
        public = [
            line.split(": ", 1)[1]
            for line in key.stderr.decode().splitlines() + self.private_key.splitlines()
            if "public key: " in line.lower()
        ]
        self.secrets = {
            ("benger-postgres-credentials", "host"): "pg",
            ("benger-postgres-credentials", "port"): "5432",
            ("benger-postgres-credentials", "username"): "postgres",
            ("benger-postgres-credentials", "database"): "benger",
            ("benger-postgres-credentials", "password"): "pg-test-password",
            ("benger-minio-credentials", "access-key"): MINIO_USER,
            ("benger-minio-credentials", "secret-key"): MINIO_PASSWORD,
            ("benger-backup-encryption", "recipient"): public[0],
            ("benger-backup-offsite", "endpoint"): "http://offsite-s3:9000",
            ("benger-backup-offsite", "bucket"): OFFSITE_BUCKET,
            ("benger-backup-offsite", "access-key"): MINIO_USER,
            ("benger-backup-offsite", "secret-key"): MINIO_PASSWORD,
        }
        self.seed()

    def service(self, alias: str, image: str, env: list[str], args: list[str]) -> None:
        name = f"{alias}-{self.tag}"
        run(
            [
                "docker",
                "run",
                "-d",
                "--name",
                name,
                "--network",
                self.network,
                "--network-alias",
                alias,
                *env,
                image,
                *args,
            ]
        )
        self.containers.append(name)

    def wait_ready(self) -> None:
        deadline = time.time() + 120
        while time.time() < deadline:
            pg = (
                run(
                    [
                        "docker",
                        "exec",
                        f"pg-{self.tag}",
                        "pg_isready",
                        "-U",
                        "postgres",
                        "-h",
                        "localhost",
                    ],
                    check_rc=False,
                ).returncode
                == 0
            )
            mc = self.mc("mc ready src && mc ready off", check_rc=False).returncode == 0
            if pg and mc:
                return
            time.sleep(1)
        raise RuntimeError("services did not come up")

    def mc(
        self,
        script: str,
        *,
        check_rc: bool = True,
        mounts: list[str] = (),
        input: bytes | None = None,
    ):
        """Runs a shell script with mc aliases `src` and `off` set."""
        prelude = (
            "export MC_CONFIG_DIR=/tmp/.mc; "
            f"mc alias set src http://benger-minio:9000 {MINIO_USER} {MINIO_PASSWORD} >/dev/null; "
            f"mc alias set off http://offsite-s3:9000 {MINIO_USER} {MINIO_PASSWORD} >/dev/null; "
        )
        cmd = [
            "docker",
            "run",
            "--rm",
            "-i",
            "--network",
            self.network,
            "--entrypoint",
            "sh",
        ]
        for m in mounts:
            cmd += ["-v", m]
        return run(
            [*cmd, self.image, "-c", prelude + script], check_rc=check_rc, input=input
        )

    def seed(self) -> None:
        tables = "".join(
            f"CREATE TABLE t{i} (id serial PRIMARY KEY, note text); INSERT INTO t{i} (note) VALUES ('row-{i}');"
            for i in range(6)
        )
        run(
            [
                "docker",
                "exec",
                f"pg-{self.tag}",
                "psql",
                "-U",
                "postgres",
                "-c",
                "CREATE DATABASE benger",
            ]
        )
        run(
            [
                "docker",
                "exec",
                f"pg-{self.tag}",
                "psql",
                "-U",
                "postgres",
                "-d",
                "benger",
                "-v",
                "ON_ERROR_STOP=1",
                "-c",
                tables,
            ]
        )
        seed_dir = self.base / "seed"
        for key, body in {**DURABLE, **EXPIRING}.items():
            path = seed_dir / key
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(body)
        self.mc(
            f"mc mb src/{BUCKET} off/{OFFSITE_BUCKET} >/dev/null && mc mirror --quiet /seed src/{BUCKET} >/dev/null",
            mounts=[f"{seed_dir}:/seed:ro"],
        )

    def root_sh(
        self, script: str, *, check_rc: bool = True
    ) -> subprocess.CompletedProcess:
        """A root shell with the run directories under /base."""
        return run(
            [
                "docker",
                "run",
                "--rm",
                "-v",
                f"{self.base}:/base",
                "--entrypoint",
                "sh",
                self.image,
                "-c",
                script,
            ],
            check_rc=check_rc,
        )

    # -- running a pod --------------------------------------------------
    def run_pod(
        self,
        spec: dict,
        *,
        hostpaths: dict[str, str],
        shim_day: tuple[str, str] | None = None,
        drop_secrets: tuple[str, ...] = (),
    ) -> dict[str, tuple[int, str]]:
        """Runs the pod's init containers, then its containers, until one fails.

        hostpaths maps a hostPath of the spec to a directory under self.base
        (it must not exist before the first run, so Docker creates it as root).
        shim_day fixes `date +%u` and `date +%d` (day of week, day of month).
        Returns {container: (exit code, output)} for the containers that ran.
        """
        self.pod_runs += 1
        pod_dir = self.base / f"pod-{self.pod_runs}"
        pod_dir.mkdir(mode=0o777)
        pod_dir.chmod(0o777)
        volumes = {}
        for v in spec["volumes"]:
            if "hostPath" in v:
                volumes[v["name"]] = str(self.base / hostpaths[v["hostPath"]["path"]])
            else:
                volumes[v["name"]] = str(pod_dir / v["name"])
        shim = None
        if shim_day:
            shim = pod_dir / "date"
            shim.write_text(
                "#!/bin/sh\n"
                f'case "$*" in "+%u") echo {shim_day[0]} ;; "+%d") echo {shim_day[1]} ;; *) exec /bin/date "$@" ;; esac\n'
            )
            shim.chmod(0o755)
        secrets = {k: v for k, v in self.secrets.items() if k[0] not in drop_secrets}
        pod_sc = spec.get("securityContext", {})
        results = {}
        for c in spec.get("initContainers", []) + spec["containers"]:
            sc = c.get("securityContext", {})
            cmd = [
                "docker",
                "run",
                "--rm",
                "--name",
                f"{c['name']}-{self.tag}-{self.pod_runs}",
                "--network",
                self.network,
            ]
            uid = sc.get("runAsUser", pod_sc.get("runAsUser"))
            gid = sc.get("runAsGroup", pod_sc.get("runAsGroup"))
            if uid is not None:
                cmd += ["--user", f"{uid}:{gid if gid is not None else uid}"]
            for cap in sc.get("capabilities", {}).get("drop", []):
                cmd += ["--cap-drop", cap]
            if sc.get("allowPrivilegeEscalation") is False:
                cmd += ["--security-opt", "no-new-privileges"]
            if sc.get("readOnlyRootFilesystem"):
                cmd += ["--read-only"]
            for e in c.get("env", []):
                if "value" in e:
                    cmd += ["-e", f"{e['name']}={e['value']}"]
                    continue
                ref = e["valueFrom"]["secretKeyRef"]
                value = secrets.get((ref["name"], ref["key"]))
                if value is None:
                    if ref.get("optional"):
                        continue
                    raise RuntimeError(
                        f"{c['name']}: secret {ref['name']}/{ref['key']} missing (not optional)"
                    )
                cmd += ["-e", f"{e['name']}={value}"]
            for m in c.get("volumeMounts", []):
                cmd += [
                    "-v",
                    f"{volumes[m['name']]}:{m['mountPath']}"
                    + (":ro" if m.get("readOnly") else ""),
                ]
            if shim:
                cmd += ["-v", f"{shim}:/usr/local/bin/date:ro"]
            cmd += ["--entrypoint", c["command"][0], c["image"], *c["command"][1:]]
            proc = run(cmd, check_rc=False)
            output = proc.stdout.decode() + proc.stderr.decode()
            results[c["name"]] = (proc.returncode, output)
            if proc.returncode != 0:
                break
        return results

    def cleanup(self) -> None:
        for name in self.containers:
            run(["docker", "rm", "-f", name], check_rc=False)
        run(["docker", "network", "rm", self.network], check_rc=False)
        # Root-owned files from the job; remove them as root.
        self.root_sh("rm -rf /base/* /base/.[!.]*", check_rc=False)
        shutil.rmtree(self.base, ignore_errors=True)


def all_green(results: dict[str, tuple[int, str]], expected: list[str]) -> bool:
    return list(results) == expected and all(rc == 0 for rc, _ in results.values())


def show(results: dict[str, tuple[int, str]]) -> str:
    return "\n".join(
        f"--- {name} (exit {rc})\n{out[-3000:]}" for name, (rc, out) in results.items()
    )


def read_metrics(path: Path) -> dict[str, float]:
    metrics = {}
    for line in path.read_text().splitlines():
        if line and not line.startswith("#"):
            series, value = line.rsplit(" ", 1)
            metrics[series] = float(value)
    return metrics


def listing(env: Env, directory: str) -> dict[str, tuple[str, str]]:
    """{relative path: (octal mode, sha256)} of the files under /base/<directory>."""
    out = env.root_sh(
        f"cd /base/{directory} && find . -type f | sort | while IFS= read -r f; do "
        'echo "$(stat -c %a "$f") $(sha256sum "$f" | cut -d" " -f1) ${f#./}"; done'
    ).stdout.decode()
    result = {}
    for line in out.splitlines():
        mode, digest, path = line.split(" ", 2)
        result[path] = (mode, digest)
    return result


def run_tests(image: str) -> None:
    env = Env(image)
    try:
        env.start()
        full_run(env)
        failing_runs(env)
        plaintext_run(env)
    finally:
        env.cleanup()


def full_run(env: Env) -> None:
    print("== run: encrypted, offsite, objects, on a Sunday the 1st")
    hostpaths = {
        "/opt/benger-backups": "full/backups",
        "/var/lib/node_exporter/textfile": "full/textfile",
    }
    spec = pod_spec({**FULL, "backup.image": env.image})

    # Database archives past retention (7 days daily) go, a recent one stays.
    # Object archives of earlier nights, all with a fresh mtime: only the
    # newest of them stays next to tonight's (2 newest kept).
    env.root_sh(
        "mkdir -p /base/full/backups/daily && cd /base/full/backups/daily && "
        "touch -d '2026-01-01 00:00' benger_db_backup_old.sql.gz.age && "
        "touch benger_db_backup_recent.sql.gz.age " + " ".join(OLD_OBJECTS)
    )

    started = time.time()
    results = env.run_pod(spec, hostpaths=hostpaths, shim_day=("7", "01"))
    check(
        all_green(results, ["dump", "objects", "offsite", "report"]),
        "every step passes",
        show(results),
    )
    if not all_green(results, ["dump", "objects", "offsite", "report"]):
        raise RuntimeError("the full run failed; the checks after it need its archives")

    files = listing(env, "full/backups")
    seeded = {"daily/" + n for n in OLD_OBJECTS} | {
        "daily/benger_db_backup_old.sql.gz.age",
        "daily/benger_db_backup_recent.sql.gz.age",
    }
    new = {p: v for p, v in files.items() if p not in seeded}
    kinds = sorted(p.split("_backup_")[0] for p in new)
    check(
        kinds
        == [
            "daily/benger_db",
            "daily/benger_objects",
            "monthly/benger_db",
            "weekly/benger_db",
        ],
        "database archives in daily/, weekly/ and monthly/, object archives in daily/ only",
        str(sorted(new)),
    )
    check(
        all(p.endswith(".age") for p in new),
        "every archive is encrypted",
        str(sorted(new)),
    )
    check(
        all(mode == "600" for mode, _ in new.values()),
        "archives are 0600",
        str({p: m for p, (m, _) in new.items()}),
    )
    dates = {re.search(r"\d{4}-\d\d-\d\d_\d\d-\d\d-\d\d", p).group(0) for p in new}
    check(len(dates) == 1, "all archives of the run share one date", str(dates))
    check(
        "daily/benger_db_backup_old.sql.gz.age" not in files
        and "daily/benger_db_backup_recent.sql.gz.age" in files,
        "database retention removes archives older than 7 days and keeps newer ones",
        str(sorted(files)),
    )
    kept_objects = sorted(p for p in files if p.startswith("daily/benger_objects"))
    check(
        kept_objects
        == sorted(
            ["daily/" + OLD_OBJECTS[-1]]
            + [p for p in new if p.startswith("daily/benger_objects")]
        ),
        "object retention keeps only the 2 newest object archives",
        str(kept_objects),
    )
    modes = env.root_sh(
        "stat -c '%a %n' /base/full/backups /base/full/backups/daily"
    ).stdout.decode()
    check(
        all(line.startswith("700 ") for line in modes.splitlines()),
        "backup directories are 0700",
        modes,
    )

    key = env.base / "key.txt"
    key.write_text(env.private_key)
    db = next(p for p in new if p.startswith("daily/benger_db"))
    objects = next(p for p in new if p.startswith("daily/benger_objects"))
    sql = env.root_sh(
        f"age -d -i /base/key.txt /base/full/backups/{db} | gunzip"
    ).stdout.decode()
    check(
        sql.count("CREATE TABLE ") == 6 and "row-5" in sql,
        "the dump decrypts and holds every table and row",
    )

    names = (
        env.root_sh(
            f"age -d -i /base/key.txt /base/full/backups/{objects} | tar -tzf - | grep -v '/$' | sed 's|^\\./||' | sort"
        )
        .stdout.decode()
        .splitlines()
    )
    check(
        names == sorted(DURABLE),
        "the object archive holds exactly the durable objects",
        str(names),
    )
    env.root_sh(
        f"mkdir /base/restore && age -d -i /base/key.txt /base/full/backups/{objects} | tar -xzf - -C /base/restore"
    )
    restored = listing(env, "restore")
    check(
        all(
            restored.get(k, ("", ""))[1] == hashlib.sha256(v).hexdigest()
            for k, v in DURABLE.items()
        ),
        "restored objects are byte-identical to the source",
    )

    remote = env.mc(
        f"mc find off/{OFFSITE_BUCKET} | while IFS= read -r o; do "
        f'echo "$(mc cat "$o" | sha256sum | cut -d" " -f1) ${{o#off/{OFFSITE_BUCKET}/}}"; done'
    ).stdout.decode()
    remote_files = {
        line.split(" ", 1)[1]: line.split(" ", 1)[0] for line in remote.splitlines()
    }
    check(
        remote_files == {f"{NAMESPACE}/{p}": digest for p, (_, digest) in new.items()},
        "offsite holds every new archive under <namespace>/, byte-identical",
        f"remote={sorted(remote_files)}\nlocal={sorted(new)}",
    )

    prom = env.base / "full/textfile" / f"benger_backup_{NAMESPACE}.prom"
    check(
        prom.exists() and (prom.stat().st_mode & 0o777) == 0o644,
        "the metric file exists and node-exporter (not root) can read it",
    )
    metrics = read_metrics(prom)
    stamp = metrics.get(
        f'benger_backup_last_success_timestamp_seconds{{release_namespace="{NAMESPACE}"}}',
        0,
    )
    check(
        started - 5 <= stamp <= time.time() + 5,
        "last success timestamp is the end of this run",
        str(metrics),
    )
    sizes = env.root_sh(
        f"wc -c < /base/full/backups/{db}; wc -c < /base/full/backups/{objects}"
    ).stdout.split()
    check(
        metrics.get(
            f'benger_backup_last_size_bytes{{release_namespace="{NAMESPACE}",kind="database"}}'
        )
        == int(sizes[0])
        and metrics.get(
            f'benger_backup_last_size_bytes{{release_namespace="{NAMESPACE}",kind="objects"}}'
        )
        == int(sizes[1]),
        "archive sizes are recorded per kind",
        str(metrics),
    )
    check(
        metrics.get(f'benger_backup_encrypted{{release_namespace="{NAMESPACE}"}}') == 1
        and metrics.get(f'benger_backup_offsite{{release_namespace="{NAMESPACE}"}}')
        == 1,
        "encrypted and offsite flags are 1",
    )
    env.last_stamp = stamp
    env.full_hostpaths = hostpaths


def failing_runs(env: Env) -> None:
    print("== run: failures leave the metric alone")
    prom = env.base / "full/textfile" / f"benger_backup_{NAMESPACE}.prom"
    before = prom.read_text()

    results = env.run_pod(
        pod_spec({**FULL, "backup.image": env.image}),
        hostpaths=env.full_hostpaths,
        drop_secrets=("benger-backup-offsite",),
    )
    check(
        list(results) == ["dump", "objects", "offsite"]
        and results["offsite"][0] != 0
        and "Secret benger-backup-offsite is missing" in results["offsite"][1],
        "missing offsite Secret: the offsite step fails with a clear message",
        show(results),
    )
    check(
        prom.read_text() == before, "missing offsite Secret: no new success timestamp"
    )

    results = env.run_pod(
        pod_spec({**FULL, "backup.image": env.image}),
        hostpaths=env.full_hostpaths,
        drop_secrets=("benger-backup-encryption",),
    )
    check(
        list(results) == ["dump"]
        and results["dump"][0] != 0
        and "benger-backup-encryption (key 'recipient') is missing"
        in results["dump"][1],
        "missing age recipient: the dump step fails and writes nothing",
        show(results),
    )

    run(["docker", "stop", f"benger-minio-{env.tag}"])
    try:
        results = env.run_pod(
            pod_spec({**FULL, "backup.image": env.image}), hostpaths=env.full_hostpaths
        )
        check(
            list(results) == ["dump", "objects"] and results["objects"][0] != 0,
            "MinIO down: the objects step fails",
            show(results),
        )
    finally:
        run(["docker", "start", f"benger-minio-{env.tag}"])
        env.wait_ready()
    check(prom.read_text() == before, "MinIO down: no new success timestamp")

    partial = (
        env.root_sh("find /base/full/backups -name '*.partial'").stdout.decode().strip()
    )
    check(partial == "", "failed steps leave no .partial files", partial)

    results = env.run_pod(
        pod_spec({**FULL, "backup.image": POSTGRES_IMAGE}),
        hostpaths={
            "/opt/benger-backups": "noage/backups",
            "/var/lib/node_exporter/textfile": "noage/textfile",
        },
    )
    check(
        list(results) == ["dump"]
        and results["dump"][0] != 0
        and "age is not in backup.image" in results["dump"][1],
        "an image without age fails the dump instead of installing it",
        show(results),
    )
    check(listing(env, "noage/backups") == {}, "an image without age writes no archive")


def plaintext_run(env: Env) -> None:
    print("== run: plaintext, local only, on a Wednesday the 15th")
    hostpaths = {
        "/opt/benger-backups": "plain/backups",
        "/var/lib/node_exporter/textfile": "plain/textfile",
    }
    results = env.run_pod(
        pod_spec({**ON, "backup.image": env.image}),
        hostpaths=hostpaths,
        shim_day=("3", "15"),
    )
    check(
        all_green(results, ["dump", "objects", "report"]),
        "every step passes",
        show(results),
    )
    if not all_green(results, ["dump", "objects", "report"]):
        return
    check(
        "WARNING: encryption off" in results["dump"][1],
        "the dump warns that it is plaintext",
    )
    files = listing(env, "plain/backups")
    check(
        sorted(p.split("_backup_")[0] for p in files)
        == ["daily/benger_db", "daily/benger_objects"]
        and all(p.endswith((".sql.gz", ".tar.gz")) for p in files),
        "one plaintext database and object archive, daily only",
        str(sorted(files)),
    )
    db = next(p for p in files if "benger_db" in p)
    objects = next(p for p in files if "benger_objects" in p)
    sql = env.root_sh(f"gunzip -c /base/plain/backups/{db}").stdout.decode()
    check(sql.count("CREATE TABLE ") == 6, "the plaintext dump holds every table")
    names = (
        env.root_sh(
            f"tar -tzf /base/plain/backups/{objects} | grep -v '/$' | sed 's|^\\./||' | sort"
        )
        .stdout.decode()
        .splitlines()
    )
    check(
        names == sorted(DURABLE),
        "the plaintext object archive holds the durable objects",
        str(names),
    )
    metrics = read_metrics(
        env.base / "plain/textfile" / f"benger_backup_{NAMESPACE}.prom"
    )
    check(
        metrics.get(f'benger_backup_encrypted{{release_namespace="{NAMESPACE}"}}') == 0
        and metrics.get(f'benger_backup_offsite{{release_namespace="{NAMESPACE}"}}')
        == 0,
        "encrypted and offsite flags are 0",
        str(metrics),
    )


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--image", help="backup image to run the job with")
    group.add_argument(
        "--template-only", action="store_true", help="only the helm template tests"
    )
    args = parser.parse_args()

    template_tests()
    if args.image:
        run_tests(args.image)
    print(f"\n{failed} failed" if failed else "\nall passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
