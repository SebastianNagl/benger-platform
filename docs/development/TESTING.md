# BenGER Testing Documentation

> **Complete testing guide for BenGER** - Last updated: March 2026

## Quick Start

```bash
# Full test suite (start -> seed -> test all -> stop -> prune)
make test

# Individual suites (requires `make test-start` first)
make test-unit         # API + Workers + Frontend Jest
make test-api          # API tests only
make test-workers      # Worker tests only
make test-frontend     # Frontend Jest only
make test-e2e          # Playwright E2E tests

# The smoke suites CI runs on every PR (needs `make test-start-lite`)
make test-smoke        # API + Workers + Frontend Jest smoke suites
```

### Targeted Test Runs

All test commands support `FILE` and `GREP` parameters:

```bash
# Run a specific test file
make test-api FILE="tests/routers/projects/test_tasks.py"

# Filter by test name pattern
make test-api GREP="bulk_export"

# Specific E2E spec
make test-e2e FILE="e2e/user-journeys/login.spec.ts"

# E2E tests matching a pattern
make test-e2e GREP="annotation"

# Workers by pattern
make test-workers GREP="evaluation_metrics"

# Frontend Jest by pattern
make test-frontend GREP="ProjectListTable"
```

### API Test Workers

`make test-api` runs the API suite on several pytest-xdist workers, and each one builds its own database and needs up to about 1 GB of memory. The default worker count is therefore the number of CPUs, capped at one worker per GB of available memory (`scripts/pytest_workers.py`), so a host with many cores and little free memory does not run out of it; on the CI runners it equals `-n auto`. `PYTEST_WORKERS` sets the count explicitly, also for `make test-unit` and `make test-all`:

```bash
make test-api PYTEST_WORKERS=2                      # two workers
make test-api PYTEST_WORKERS=auto                   # one worker per CPU
make test-api FILE="tests/unit" PYTEST_WORKERS=4
```

---

## Test Infrastructure

### Architecture

Dev and test environments run in parallel on separate Docker networks and ports:

| Service | Dev Port | Test Port |
|---------|----------|-----------|
| PostgreSQL | 5432 | 5433 |
| Redis | 6379 | 6380 |
| API | 8000 | 8002 |
| Frontend | 3000 | 8090 |
| Traefik Dashboard | 8080 | 8091 |
| MinIO | - (internal only) | 9100 |

**Dev network:** `benger-network` (project name: `benger`)
**Test network:** `benger-test-network` (project name: `benger-test`)

With `COMPOSE_PROJECT_NAME=<name>` set (parallel worktree stacks), the Makefile
runs the dev stack as project `<name>` and the test stack as `<name>-test`, so
`make test-prune` never touches the dev stack's volumes. Such a stack's
PostgreSQL and Redis take a free loopback port instead of 5433 and 6380
(`TEST_DB_PORT` and `TEST_REDIS_PORT` pin them). The API, Traefik and MinIO
cannot take a random port, because the API signs presigned MinIO URLs and
builds frontend links for their host ports before the containers start;
they get a fixed block of four ports derived from the project name instead
(`TEST_PORT_BASE` in the Makefile, between 20000 and 29999), the same on
every make call (`TEST_API_PORT`, `TEST_TRAEFIK_PORT`,
`TEST_TRAEFIK_DASHBOARD_PORT` and `TEST_MINIO_PORT` pin them). So several
full test stacks, E2E included, run side by side, `make test-start` and
`make test-status` print their URLs, and `make test-e2e` points Playwright at
the stack's own frontend port. `make test-prune` also
untags the test images built for it
(`<name>-test-test-*:latest`), which would otherwise pile up per worktree; the
default `benger-test` keeps them so the next `make test-start` needs no
rebuild. Every container, image build and network of the test stack carries
the label `managed-by=firstmate`, so a host cleanup job can find leftovers of
an aborted run without touching other stacks.

### Infrastructure Commands

```bash
# Start test containers (reuses existing images, safe for dev)
make test-start

# Rebuild changed images with Docker cache, then start
make test-build

# Full rebuild from scratch (no cache) - use when Dockerfile changes
make test-rebuild

# Stop and remove test containers
make test-stop

# Check health of test services
make test-status

# View test container logs
make test-logs

# Re-seed the test database
make test-seed

# Restart test workers after code changes
make test-restart-workers

# Remove what the test stack created: its containers, volumes, networks and
# dangling images; the default stack's built images are kept so the next
# test-start needs no rebuild, a custom COMPOSE_PROJECT_NAME's are untagged
# (see above; dev data and other stacks on the host are untouched)
make test-prune

# Stop + clean artifacts
make test-clean
```

### Hot-Reload Behavior

| Service | Dev | Test | How to apply changes in test |
|---------|-----|------|------------------------------|
| **API** | Auto (uvicorn `--reload`) | Auto (uvicorn `--reload`) | Automatic on file save |
| **Workers** | Manual restart | Manual restart | `make test-restart-workers` |
| **Frontend** | Auto (watchpack) | Baked into image | `make test-build` (needs rebuild) |

**Why `test-start` doesn't rebuild:** Building test images (especially workers with ML models at ~4.3GB) causes memory spikes that can kill the dev environment. `test-start` reuses existing images. Use `test-build` when you need to pick up code changes that require a rebuild.

### Test Database

- **User:** postgres
- **Password:** postgres_test
- **Database:** test_benger
- **Host:** 127.0.0.1:5433 (a free port for a custom `COMPOSE_PROJECT_NAME`, see above)

Test data is ephemeral — `make test-stop` removes all volumes.

---

## Test Organization

Tests live within each service directory:

### API Tests (`services/api/tests/`)

```
services/api/tests/
├── unit/                    # Fast, isolated unit tests
├── integration/             # Database/Redis integration tests
├── routers/                 # Router-specific tests
│   └── projects/            # Project router tests
├── security/                # OWASP security tests
├── health/                  # Health check tests
└── conftest.py              # Shared pytest fixtures
```

**Test count:** ~1,495 tests

### Frontend Tests (`services/frontend/`)

```
services/frontend/
├── src/__tests__/           # Jest unit tests (381 test suites)
└── e2e/                     # Playwright E2E tests (~178 specs)
    ├── user-journeys/       # Complete user journey tests
    ├── user-workflows/      # Workflow-specific tests
    ├── annotation-types/    # Annotation type tests
    ├── settings/            # Project settings tests
    ├── resilience/          # Network failure recovery
    ├── mobile/              # Mobile device tests
    ├── helpers/             # Test utilities
    ├── factories/           # Test data generation
    └── pages/               # Page Object Models
```

### Workers Tests (`services/workers/tests/`)

```
services/workers/tests/
├── test_evaluation_metrics_accuracy.py
├── test_llm_generation_pipeline.py
├── test_celery_reliability.py
├── test_resource_management.py
└── ... (~558 tests)
```

---

## Testing Strategy

### Test Pyramid

```
        /\
       /  \      E2E Tests (Playwright, ~178 specs)
      /----\     - Complete user workflows
     /      \    - Multi-user scenarios
    /--------\
   /          \  Integration Tests (API + Workers)
  /------------\ - Database/Redis/Celery
 /              \
/________________\ Unit Tests (Jest + pytest)
                   - Fast, isolated
                   - ~2,400+ tests
```

### Pytest Markers (API/Workers)

```python
@pytest.mark.unit           # Fast unit tests
@pytest.mark.integration    # Service integration tests
@pytest.mark.security       # Security/OWASP tests
@pytest.mark.slow           # Long-running tests (>5s)
```

---

## Security Testing

BenGER includes comprehensive security testing covering OWASP Top 10:

**`services/api/tests/security/`**:
- `test_security_comprehensive.py` — SQL injection, XSS, CSRF, access control, rate limiting
- `test_security_owasp.py` — A01-A10 coverage
- `test_security_enhancements.py` — Advanced injection, JWT confusion, timing attacks

```bash
# Run security tests
make test-api GREP="security"
```

---

## E2E Testing

### Test Categories

| Category | Location | Description |
|----------|----------|-------------|
| User Journeys | `e2e/user-journeys/` | Complete workflows (login, project lifecycle, annotation) |
| User Workflows | `e2e/user-workflows/` | Specific features (bulk export, import, label config) |
| Annotation Types | `e2e/annotation-types/` | Comparison, span, QA annotation workflows |
| Settings | `e2e/settings/` | Project settings behavior, randomize task order |
| Resilience | `e2e/resilience/` | Network failures, error recovery |
| Mobile | `e2e/mobile/` | Touch gestures, responsive layout |

### Running E2E Tests

```bash
# All E2E tests
make test-e2e

# Specific spec file
make test-e2e FILE="e2e/user-journeys/qa-project-full-workflow.spec.ts"

# Filter by test name
make test-e2e GREP="annotation"
```

### E2E Test Infrastructure

- **Frontend:** http://benger-test.localhost:8090
- **API:** http://localhost:8002
- **Default users:** admin/admin, contributor/admin, annotator/admin

### E2E Debugging Tips

- `isVisible()` does NOT auto-retry — use `waitFor({ state: 'visible' })` or `expect().toBeVisible()`
- HeadlessUI Dialog portals may not be found by `page.locator()` — use `page.evaluate()` as workaround
- Docker test env is slow — use generous timeouts (30s+) for initial element detection
- `waitForLoadState('domcontentloaded')` does NOT wait for React hydration — use `waitForURL()` or `waitFor()`

---

## CI/CD Testing

### GitHub Actions

**File:** `.github/workflows/ci.yml`

CI follows benger-extended issue #193: the full suites run locally before a PR is opened, a smoke suite runs on the PR, and the nightly runs everything. `ci.yml` runs the same jobs on every PR into `dev` (day-to-day work) or `main` (releases) and on every push to `main`, where a green run dispatches the `core-updated` event to the private release repository, which builds the images and runs the release. A push to `main` whose git tree the merged release PR's last run already tested (every job in `REQUIRED_JOBS` of `scripts/ci_reuse.py` green) skips the gate and dispatches at once (`release-tree` in `ci.yml`, `scripts/ci_reuse.py`); anything else runs the gate as before.

- Lint: Prettier, ESLint and the e2e type check for the frontend; ruff, the uv lockfiles, the Celery queue and workers-base contracts, and the Python client and repo script tests for Python
- API smoke: the tests in `services/api/tests/smoke_manifest.txt`, covering app boot, every migration applied to an empty Postgres up to the one head, login and `/me`, org contexts and org admin scope, project create and list, import job creation, generation and evaluation dispatch, dashboard stats, the extension version handshake and the overlay import surface
- Workers smoke: the tests in `services/workers/tests/smoke_manifest.txt`, covering the generation loop, the evaluation chord and its resume, the judge an LLM judge config grades with (the one it names, else the shared default), project import and export jobs, the Celery queue routing, the overlay import surface and a light `import tasks`
- Frontend smoke: the Jest files in `services/frontend/smoke_manifest.txt`, covering the API proxy, the auth routes, login, the auth and API client contexts, project creation, data import, the generation and evaluation dialogs and the dashboard, plus the drift tests that compare the frontend with the Python sources it mirrors (the shared default judge model and the model catalog, the worker's judge prompts), since a change on the Python side alone breaks them without touching the frontend
- Backup job: `infra/helm/benger/test_backup_job.py` runs the rendered backup CronJob's containers, on the image the job builds from `infra/backup-image`, with Docker against PostgreSQL and MinIO, then decrypts and checks what it wrote

Each smoke suite runs in well under a minute of test time, so a job takes about as long as its setup (installing the runner image and dependencies). A test belongs to a smoke suite through its line in the manifest, which is the only definition of the set: the run takes its tests from the manifest, and there is no marker in the code. `scripts/check_smoke.py` runs after each suite and fails the job when a listed test did not run (renamed or deleted), was skipped or failed, and when a test ran that no manifest entry names. To change a suite, edit its manifest and keep it sorted (`LC_ALL=C sort`). Pick tests by critical flow, not by coverage, and keep the suite small: anything else belongs in the nightly.

For a risky change, such as a migration, a dependency upgrade or an edit to grading, auth or billing, run the full suites in CI as well: `gh workflow run ci.yml --ref <branch> -f full=true` runs the API suite in five shards, the workers suite and Jest in three shards, without coverage and without a deploy. The weekly uv lock refresh (`build-workers-base.yml`) dispatches this full run on its PR branch.

### Nightly

`nightly-tests.yml` runs the full workers and Jest suites with their coverage floors (workers: `--cov-fail-under` in `services/workers/pytest.ini`; Jest: `coverageThreshold` in `jest.config.js`) and the Playwright E2E run; `nightly-coverage.yml` runs the full API suite in five shards with coverage and enforces `API_COVERAGE_FLOOR` from the `Makefile`. Both run on `main`, so a change on `dev` is first measured the night after its release. `nightly-mutation.yml` runs mutation testing once a week (Saturday evening). A scheduled run of any of the three skips its tests when `main` has not moved since the workflow's last finished run on `main` and that run passed (`scripts/ci_reuse.py nightly`); a manual run always runs. A red night sends a mail through Alertmanager and shows in Grafana (benger-extended `nightly-status.yml`), and a red `nightly-tests.yml` also opens or updates a `nightly-failure` issue; neither blocks deploys.

Before opening a PR, run the full suites you touched locally (`make test-api`, `make test-workers`, `make test-frontend`, with `FILE=` for a quick first pass), since CI only runs the smoke suites. The coverage floors are only checked at night, or locally with `make test-frontend`, `make test-workers` and the `COVERAGE=1` API run.

---

## Troubleshooting

### Test Infrastructure Not Starting

```bash
# Check health
make test-status

# View logs
make test-logs

# Clean restart
make test-stop && make test-start
```

### Database Connection Errors

```bash
# Check test DB is running
docker ps | grep benger-test-test-db

# Connect manually
PGPASSWORD=postgres_test psql -h 127.0.0.1 -p 5433 -U postgres -d test_benger
```

### Redis Connection Errors

```bash
redis-cli -p 6380 ping
```

### Tests Pass Locally but Fail in CI

- CI uses fresh images — try `make test-rebuild` locally
- CI has different resource limits — check for timing-sensitive tests

### Dev Environment Crashes During Tests

This was caused by `--build` in `test-start` triggering memory-heavy image rebuilds. Fixed: `test-start` no longer rebuilds. Use `test-build` explicitly when needed.

---

## Testing Policy

### Jest-Only for Frontend

This project uses **Jest exclusively** — no Vitest.

```javascript
// Correct (Jest)
import { jest, describe, it, expect } from '@jest/globals'
jest.mock('@/lib/api')

// Wrong (Vitest) — will be caught by linting
import { vi } from 'vitest'
```

### Test Quality Standards

- Unit tests: <1s
- Integration tests: <10s
- E2E tests: 30s timeout (local), 60s (CI)
- Flaky tests: fix immediately
- Test data: use factories, not hardcoded values

---

## Quick Reference

```bash
# Full suite
make test

# Individual suites
make test-api          make test-workers
make test-frontend     make test-e2e
make test-unit         make test-all

# Targeted
make test-api GREP="pattern" FILE="path"

# Infrastructure
make test-start        make test-stop
make test-build        make test-rebuild
make test-status       make test-logs
make test-seed         make test-restart-workers
make test-clean        make test-prune

# Reports
make test-report       # E2E HTML report
make test-quiet        # Minimal output (for agents/CI)
```

---

**Last Updated:** March 2026
