# BenGER Project Makefile
# Central control for all development, deployment, and maintenance tasks
# Run 'make help' to see all available commands

# ==================== VARIABLES ====================
# Auto-detect docker compose command (v2 plugin "docker compose" vs v1 standalone "docker-compose")
DOCKER_COMPOSE_CMD := $(shell docker compose version >/dev/null 2>&1 && echo "docker compose" || echo "docker-compose")
# Compose project names, passed with -p so the cleanup targets can scope every
# removal to exactly the project they started. The dev stack is
# COMPOSE_PROJECT_NAME (parallel worktree stacks), else the file's `name:`
# (benger); the test stack is $(COMPOSE_PROJECT_NAME)-test, else benger-test.
# They must differ: test cleanup removes every volume of the test project.
# Several stacks share one Docker daemon: never prune host-wide here
# (scripts/tests/test_make_docker_cleanup.py checks it).
DEV_COMPOSE_PROJECT := $(or $(COMPOSE_PROJECT_NAME),benger)
TEST_COMPOSE_PROJECT := $(if $(COMPOSE_PROJECT_NAME),$(COMPOSE_PROJECT_NAME)-test,benger-test)
ifeq ($(DEV_COMPOSE_PROJECT),$(TEST_COMPOSE_PROJECT))
$(error DEV_COMPOSE_PROJECT and TEST_COMPOSE_PROJECT are both "$(DEV_COMPOSE_PROJECT)"; test cleanup would delete the dev stack's containers and volumes, so give them distinct names)
endif
DOCKER_COMPOSE := $(DOCKER_COMPOSE_CMD) -p $(DEV_COMPOSE_PROJECT) -f infra/docker-compose.yml
DOCKER_COMPOSE_DEV := $(DOCKER_COMPOSE_CMD) -p $(DEV_COMPOSE_PROJECT) -f infra/docker-compose.yml -f infra/docker-compose.dev.yml
# A custom test project (one per worktree or run) leaves TEST_DB_PORT and
# TEST_REDIS_PORT empty unless set, so Docker gives its PostgreSQL and Redis a
# free host port and several such stacks never collide on 5433/6380, which
# the default benger-test keeps (docker-compose.test.yml).
TEST_PORTS_ENV := $(if $(filter-out benger-test,$(TEST_COMPOSE_PROJECT)),TEST_DB_PORT=$${TEST_DB_PORT-} TEST_REDIS_PORT=$${TEST_REDIS_PORT-})
# The API, Traefik (the frontend), the Traefik dashboard and MinIO cannot get
# a free port from Docker the same way: the API signs presigned URLs for the
# MinIO host port and builds links from the frontend port, so both must be
# known before the containers start, and stay the same on every make call
# for the stack (a changed value would recreate its containers). benger-test
# keeps 8002, 8090, 8091 and 9100. A custom test project gets four
# consecutive ports from TEST_PORT_BASE, derived from its name (20000-29999,
# below the ephemeral ranges of Linux and macOS), so parallel stacks never
# collide on the defaults. Set TEST_API_PORT, TEST_TRAEFIK_PORT,
# TEST_TRAEFIK_DASHBOARD_PORT or TEST_MINIO_PORT to pick one yourself.
# scripts/tests/test_make_test_ports.py checks this.
TEST_PORT_BASE := $(if $(filter-out benger-test,$(TEST_COMPOSE_PROJECT)),$(shell printf '%s' '$(TEST_COMPOSE_PROJECT)' | cksum | awk '{print 20000 + ($$1 % 2500) * 4}'))
TEST_API_PORT ?= $(if $(TEST_PORT_BASE),$(TEST_PORT_BASE),8002)
TEST_TRAEFIK_PORT ?= $(if $(TEST_PORT_BASE),$(shell expr $(TEST_PORT_BASE) + 1),8090)
TEST_TRAEFIK_DASHBOARD_PORT ?= $(if $(TEST_PORT_BASE),$(shell expr $(TEST_PORT_BASE) + 2),8091)
TEST_MINIO_PORT ?= $(if $(TEST_PORT_BASE),$(shell expr $(TEST_PORT_BASE) + 3),9100)
TEST_APP_PORTS_ENV := TEST_API_PORT=$(TEST_API_PORT) TEST_TRAEFIK_PORT=$(TEST_TRAEFIK_PORT) TEST_TRAEFIK_DASHBOARD_PORT=$(TEST_TRAEFIK_DASHBOARD_PORT) TEST_MINIO_PORT=$(TEST_MINIO_PORT)
TEST_API_URL := http://localhost:$(TEST_API_PORT)
TEST_FRONTEND_URL := http://benger-test.localhost:$(TEST_TRAEFIK_PORT)
DOCKER_COMPOSE_TEST := BENGER_TRAEFIK_PROJECT=$(TEST_COMPOSE_PROJECT) $(TEST_PORTS_ENV) $(TEST_APP_PORTS_ENV) $(DOCKER_COMPOSE_CMD) -p $(TEST_COMPOSE_PROJECT) -f $(CURDIR)/infra/docker-compose.test.yml
TEST_PROJECT_FILTER := label=com.docker.compose.project=$(TEST_COMPOSE_PROJECT)
API_DIR := services/api
FRONTEND_DIR := services/frontend
WORKERS_DIR := services/workers
TIMESTAMP := $(shell date +%Y%m%d_%H%M%S)
# Warns about running containers of any local BenGER stack (every compose
# project on this Docker daemon) whose healthcheck is older than the compose
# files' or still expensive: Docker keeps a container's healthcheck from when
# it was created, so a stack that is never recreated keeps an old one.
# Never fails; see scripts/check_healthchecks.py.
STALE_HEALTHCHECKS := python3 scripts/check_healthchecks.py stale || true

# Colors for output
RED := $(shell printf '\033[0;31m')
GREEN := $(shell printf '\033[0;32m')
YELLOW := $(shell printf '\033[1;33m')
BLUE := $(shell printf '\033[0;34m')
NC := $(shell printf '\033[0m')

# ==================== HEAVY-JOB WRAPPER ====================
# On a host with the heavy-job wrapper ltvm2-heavy-run on PATH (ltvm2), a make
# call whose goals include a heavy test target re-runs itself once inside it,
# so it waits for the host's heavy-job lock and admission (disk, memory, load)
# and runs under its CPU and memory ceiling. The wrapper exports
# LTVM2_HEAVY_RUN=1, so the inner make, and any make started inside an
# already wrapped job, runs the targets directly; so do CI and other machines,
# which lack the wrapper. Wrapper exit status 75 means the host did not admit
# the job; since the wrapper runs here as a recipe, make reports that as
# "Error 75" and itself exits 2, so a caller that needs the bare 75 runs the
# wrapper from outside.
# --project lets the wrapper tear the test stack down on exit; it is passed
# only for goals that end by removing their stack anyway (test, test-quiet,
# test-prune), because test-start-lite and friends leave the stack running
# for the next make call, and never for the owner's own test projects, whose
# built images test-prune keeps on purpose.
# scripts/tests/test_make_heavy_run.py checks the decision.
HEAVY_TARGETS := test test-start test-start-lite test-build test-rebuild test-build-runners \
	test-all test-unit test-quiet test-api test-workers test-workers-gate \
	test-smoke test-smoke-api test-smoke-workers test-smoke-frontend test-e2e
HEAVY_SELF_CLEANING_TARGETS := test test-quiet test-prune
OWNER_TEST_PROJECTS := benger-test benger-risky-test
HEAVY_RUN := $(if $(LTVM2_HEAVY_RUN),,$(shell command -v ltvm2-heavy-run 2>/dev/null))
HEAVY_WRAP := $(if $(HEAVY_RUN),$(filter $(HEAVY_TARGETS),$(MAKECMDGOALS)))
HEAVY_PROJECT_ARG := $(if $(and $(filter $(HEAVY_SELF_CLEANING_TARGETS),$(MAKECMDGOALS)),$(filter-out $(OWNER_TEST_PROJECTS),$(TEST_COMPOSE_PROJECT))),--project $(TEST_COMPOSE_PROJECT))

ifneq ($(HEAVY_WRAP),)
.PHONY: $(MAKECMDGOALS)
$(firstword $(MAKECMDGOALS)):
	@$(HEAVY_RUN) $(HEAVY_PROJECT_ARG) -- $(MAKE) --no-print-directory $(MAKECMDGOALS)
$(wordlist 2,$(words $(MAKECMDGOALS)),$(MAKECMDGOALS)):
	@:
else

.PHONY: help
help: ## Show this help message
	@echo "$(BLUE)BenGER — make [target]$(NC)  (try: make setup | make dev | make stop)"
	@echo ""
	@grep -E '^[a-zA-Z0-9_-]+:.*?## .*$$' $(MAKEFILE_LIST) | sort | awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-18s\033[0m %s\n", $$1, $$2}'

# ==================== SETUP & INSTALLATION ====================

.PHONY: setup
setup: ## Complete initial project setup
	@echo "$(BLUE)🚀 Setting up BenGER project...$(NC)"
	@make install-deps
	@make setup-env
	@make setup-db
	@make install-hooks
	@echo "$(GREEN)✅ Setup complete! Run 'make dev' to start development.$(NC)"

.PHONY: install-deps
install-deps: ## Install all dependencies
	@echo "$(BLUE)📦 Installing dependencies...$(NC)"
	@echo "Installing API dependencies..."
	@cd $(API_DIR) && uv pip install -r requirements.txt -r requirements-test.txt
	@echo "Installing Frontend dependencies..."
	@cd $(FRONTEND_DIR) && npm install
	@echo "Installing Workers dependencies..."
	@cd $(WORKERS_DIR) && uv pip install -r requirements.txt
	@echo "$(GREEN)✅ Dependencies installed$(NC)"

.PHONY: setup-env
setup-env: ## Create services/*/.env files from .env.example templates (no-clobber)
	@bash scripts/bootstrap-env.sh

.PHONY: bootstrap
bootstrap: setup-env ## Alias for setup-env

.PHONY: setup-db
setup-db: ## Initialize database with migrations
	@echo "$(BLUE)🗄️  Setting up database...$(NC)"
	@cd $(API_DIR) && python init_db.py
	@cd $(API_DIR) && alembic upgrade head
	@echo "$(GREEN)✅ Database initialized$(NC)"

.PHONY: install-hooks
install-hooks: ## Install git hooks
	@echo "$(BLUE)🪝 Installing git hooks...$(NC)"
	@pre-commit install
	@pre-commit install --hook-type pre-push
	@echo "$(GREEN)✅ Git hooks installed$(NC)"

# ==================== DEVELOPMENT ====================

.PHONY: dev
dev: ## Start all services in development mode with hot reload
	@echo "$(BLUE)Starting development environment (community edition)...$(NC)"
	@$(DOCKER_COMPOSE_DEV) up -d
	@echo "$(GREEN)Development environment running$(NC)"
	@echo ""
	@echo "  Frontend: http://benger.localhost (hot reload enabled)"
	@echo "  API: http://api.localhost"
	@echo "  API Docs: http://api.localhost/docs"
	@echo "  Traefik Dashboard: http://traefik.localhost:8080"
	@echo ""
	@echo "Run 'make logs' to see logs or 'make stop' to stop services"
	@$(STALE_HEALTHCHECKS)

.PHONY: dev-api
dev-api: ## Start API in development mode (standalone)
	@echo "$(BLUE)🌐 Starting API server...$(NC)"
	@cd $(API_DIR) && uvicorn main:app --reload --port 8000

.PHONY: dev-frontend
dev-frontend: ## Start frontend in development mode (standalone)
	@echo "$(BLUE)🎨 Starting frontend...$(NC)"
	@cd $(FRONTEND_DIR) && npm run dev

.PHONY: dev-workers
dev-workers: ## Start workers in development mode
	@echo "$(BLUE)⚙️  Starting workers...$(NC)"
	@cd $(WORKERS_DIR) && celery -A tasks worker --loglevel=info

.PHONY: stop
stop: ## Stop all running services
	@echo "$(BLUE)🛑 Stopping services...$(NC)"
	@$(DOCKER_COMPOSE) down
	@echo "$(GREEN)✅ Services stopped$(NC)"

.PHONY: restart
restart: stop dev ## Restart all services

.PHONY: clean-docker
clean-docker: ## Remove the dev stack's containers, volumes, networks and dangling images (other stacks untouched)
	@echo "$(BLUE)🧹 Cleaning Docker resources of compose project $(DEV_COMPOSE_PROJECT)...$(NC)"
	@$(DOCKER_COMPOSE_DEV) down -v --remove-orphans
	@$(MAKE) --no-print-directory docker-remove-project-leftovers PROJECT=$(DEV_COMPOSE_PROJECT)
	@echo "$(GREEN)✅ Docker cleaned$(NC)"

# Removes the volumes and dangling (superseded) images that still carry the
# label of compose project PROJECT after `down`, e.g. from services whose
# profile was not active. Build cache carries no project label, so it is left
# alone: pruning the builder cache would clear every stack's cache on the host.
.PHONY: docker-remove-project-leftovers
docker-remove-project-leftovers:
	@test -n "$(PROJECT)" || { echo "$(RED)PROJECT is required$(NC)"; exit 1; }
	@docker volume ls -q --filter "label=com.docker.compose.project=$(PROJECT)" 2>/dev/null | xargs -r docker volume rm 2>/dev/null || true
	@docker image ls -q --filter dangling=true --filter "label=com.docker.compose.project=$(PROJECT)" 2>/dev/null | xargs -r docker image rm 2>/dev/null || true

# Untags the images compose built for the test project PROJECT: the ones with
# its project label named <PROJECT>-test-<service>:latest. Only the tag goes;
# layers another image still uses stay, so nothing else needs a rebuild.
.PHONY: docker-untag-project-images
docker-untag-project-images:
	@test -n "$(PROJECT)" || { echo "$(RED)PROJECT is required$(NC)"; exit 1; }
	@docker image ls --filter "label=com.docker.compose.project=$(PROJECT)" --format '{{.Repository}}:{{.Tag}}' 2>/dev/null | grep -xE '$(PROJECT)-test-[a-z0-9_.-]+:latest' | xargs -r docker image rm 2>/dev/null || true

# ==================== DATABASE ====================

.PHONY: db-migrate
db-migrate: ## Run database migrations
	@echo "$(BLUE)🔄 Running migrations...$(NC)"
	@cd $(API_DIR) && alembic upgrade head
	@echo "$(GREEN)✅ Migrations complete$(NC)"

.PHONY: db-rollback
db-rollback: ## Rollback last migration
	@echo "$(YELLOW)⏪ Rolling back migration...$(NC)"
	@cd $(API_DIR) && alembic downgrade -1
	@echo "$(GREEN)✅ Rollback complete$(NC)"

.PHONY: db-reset
db-reset: ## Reset database (WARNING: destroys all data)
	@echo "$(RED)⚠️  WARNING: This will delete all data!$(NC)"
	@read -p "Are you sure? (y/N): " confirm && [ "$$confirm" = "y" ] || exit 1
	@$(DOCKER_COMPOSE) down -v
	@$(DOCKER_COMPOSE) up -d db redis
	@sleep 5
	@cd $(API_DIR) && python init_db.py
	@cd $(API_DIR) && alembic upgrade head
	@echo "$(GREEN)✅ Database reset complete$(NC)"

.PHONY: db-backup
db-backup: ## Backup database
	@echo "$(BLUE)💾 Creating database backup...$(NC)"
	@mkdir -p backups
	@docker exec $$(docker ps -qf "name=db") pg_dump -U postgres benger > backups/benger_$(TIMESTAMP).sql
	@echo "$(GREEN)✅ Backup saved to backups/benger_$(TIMESTAMP).sql$(NC)"

.PHONY: db-restore
db-restore: ## Restore database from backup (requires BACKUP_FILE=path/to/backup.sql)
	@if [ -z "$(BACKUP_FILE)" ]; then \
		echo "$(RED)Error: BACKUP_FILE not specified$(NC)"; \
		echo "Usage: make db-restore BACKUP_FILE=backups/benger_20240101_120000.sql"; \
		exit 1; \
	fi
	@echo "$(BLUE)📥 Restoring database from $(BACKUP_FILE)...$(NC)"
	@docker exec -i $$(docker ps -qf "name=db") psql -U postgres benger < $(BACKUP_FILE)
	@echo "$(GREEN)✅ Database restored$(NC)"

# ==================== TESTING ====================
# Unified test infrastructure - single environment for all tests
#
# Quick Start:
#   make test           - Full cycle (start -> seed -> test all -> stop)
#   make test-start     - Start test infrastructure (reuses existing images)
#   make test-build     - Rebuild changed images then start (uses Docker cache)
#   make test-rebuild   - Full rebuild from scratch (no cache)
#   make test-stop      - Stop and cleanup
#
# Individual Test Suites:
#   make test-unit      - API + Workers + Frontend Jest
#   make test-e2e       - Playwright E2E tests
#   make test-all       - All tests (requires infra running)
#
# Ports (isolated from dev):
#   PostgreSQL: 5433, Redis: 6380 (a free port for a custom
#   COMPOSE_PROJECT_NAME), API: 8002, Frontend: 8090, MinIO: 9100 (a fixed
#   block per custom COMPOSE_PROJECT_NAME, see TEST_PORT_BASE); test-start
#   and test-status print them
#
# NOTE: test-start does NOT rebuild images to avoid memory spikes that
# can kill the dev environment. Use test-build after code changes.

.PHONY: test
test: ## Run full test suite (clean -> build -> seed -> test all -> stop -> prune) - for CI/CD
	@echo "$(BLUE)🧪 BenGER complete test suite$(NC)"
	@echo "$(BLUE)🧹 Cleaning pre-existing test environment...$(NC)"
	@$(DOCKER_COMPOSE_TEST) down -v 2>/dev/null || true
	@echo ""
	@echo "$(BLUE)🔨 Building and starting fresh test environment...$(NC)"
	@$(DOCKER_COMPOSE_TEST) up -d --build 2>&1 | grep -v "orphan\|Running\|Creating\|Starting\|Started\|Created\|Pulling\|Network\|Volume\|Container\|Building" || true
	@echo "$(YELLOW)⏳ Waiting for services to be healthy...$(NC)"
	@timeout=300; while [ $$timeout -gt 0 ]; do \
		healthy=$$(docker ps --filter "$(TEST_PROJECT_FILTER)" --filter "health=healthy" --format "{{.Names}}" 2>/dev/null | wc -l); \
		if [ "$$healthy" -ge 7 ]; then \
			echo "$(GREEN)  All 7 services healthy!$(NC)"; \
			break; \
		fi; \
		echo "  Waiting... ($$healthy/7 healthy, $${timeout}s remaining)"; \
		sleep 5; \
		timeout=$$((timeout - 5)); \
	done
	@echo "$(YELLOW)⏳ Verifying API responds...$(NC)"
	@for i in 1 2 3 4 5 6 7 8 9 10; do \
		if curl -sf $(TEST_API_URL)/health > /dev/null 2>&1; then \
			echo "$(GREEN)  API responding!$(NC)"; \
			break; \
		fi; \
		sleep 3; \
	done
	@echo "$(BLUE)🔧 Initializing database...$(NC)"
	@$(DOCKER_COMPOSE_TEST) exec -T test-api python init_complete.py > /tmp/test-init.log 2>&1; \
	if [ $$? -ne 0 ]; then \
		echo "$(RED)  Database initialization FAILED:$(NC)"; \
		tail -5 /tmp/test-init.log; \
	else \
		grep -E "✅|Created|🎯" /tmp/test-init.log || true; \
	fi
	@echo ""
	@$(MAKE) test-all; EXIT_CODE=$$?; \
	echo ""; \
	$(MAKE) test-stop; \
	$(MAKE) test-prune; \
	exit $$EXIT_CODE

.PHONY: test-start
test-start: ## Start test infrastructure (all services)
	@echo "$(BLUE)🚀 Starting test infrastructure...$(NC)"
	@$(DOCKER_COMPOSE_TEST) up -d 2>&1 | grep -v "orphan\|Running\|Creating\|Starting\|Started\|Created\|Pulling\|Network\|Volume\|Container\|Building" || true
	@echo "$(YELLOW)⏳ Waiting for services to be healthy...$(NC)"
	@timeout=300; while [ $$timeout -gt 0 ]; do \
		healthy=$$(docker ps --filter "$(TEST_PROJECT_FILTER)" --filter "health=healthy" --format "{{.Names}}" 2>/dev/null | wc -l); \
		if [ "$$healthy" -ge 7 ]; then \
			echo "$(GREEN)  All 7 services healthy!$(NC)"; \
			break; \
		fi; \
		echo "  Waiting... ($$healthy/7 healthy, $${timeout}s remaining)"; \
		sleep 5; \
		timeout=$$((timeout - 5)); \
	done
	@echo "$(YELLOW)⏳ Verifying API responds...$(NC)"
	@for i in 1 2 3 4 5 6 7 8 9 10; do \
		if curl -sf $(TEST_API_URL)/health > /dev/null 2>&1; then \
			echo "$(GREEN)  API responding!$(NC)"; \
			break; \
		fi; \
		sleep 3; \
	done
	@echo "$(BLUE)🔧 Initializing database...$(NC)"
	@$(DOCKER_COMPOSE_TEST) exec -T test-api python init_complete.py > /tmp/test-init.log 2>&1; \
	if [ $$? -ne 0 ]; then \
		echo "$(RED)  Database initialization FAILED:$(NC)"; \
		tail -5 /tmp/test-init.log; \
	else \
		grep -E "✅|Created|🎯" /tmp/test-init.log || true; \
	fi
	@echo "$(YELLOW)⏳ Verifying frontend→API proxy chain...$(NC)"
	@for i in 1 2 3 4 5 6 7 8 9 10 11 12; do \
		if curl -sf -X POST $(TEST_FRONTEND_URL)/api/auth/login \
			-H "Content-Type: application/json" \
			-d '{"username":"admin","password":"admin"}' > /dev/null 2>&1; then \
			echo "$(GREEN)  Frontend→API proxy OK!$(NC)"; \
			break; \
		fi; \
		echo "  Proxy not ready yet... ($$i/12)"; \
		sleep 5; \
	done
	@echo ""
	@echo "$(GREEN)✅ Test infrastructure ready!$(NC)"
	@echo ""
	@echo "  📍 Frontend: $(TEST_FRONTEND_URL)"
	@echo "  📍 API: $(TEST_API_URL)"
	@echo "  📍 MinIO: http://benger-test.localhost:$(TEST_MINIO_PORT)"
	@echo "  📍 PostgreSQL: $$($(DOCKER_COMPOSE_TEST) port test-db 5432 2>/dev/null)"
	@echo "  📍 Redis: $$($(DOCKER_COMPOSE_TEST) port test-redis 6379 2>/dev/null)"
	@echo ""

.PHONY: test-build
test-build: ## Rebuild changed test images (uses cache) then start
	@echo "$(BLUE)🔄 Rebuilding changed test images...$(NC)"
	@$(DOCKER_COMPOSE_TEST) up -d --build 2>&1 | grep -v "orphan\|Running\|Creating\|Starting\|Started\|Created\|Pulling\|Network\|Volume\|Container\|Building" || true
	@echo "$(GREEN)✅ Rebuilt and started$(NC)"

# Lightweight backing services for the pytest suites. `make test-api` and
# `make test-workers` only talk to Postgres and Redis: each pytest-xdist
# worker builds its own empty database (test_benger_gwN) from the models, so
# neither the migrated API container, the seed (init_complete.py), MinIO
# (the runners use STORAGE_TYPE=local), the Celery worker nor the frontend
# build is needed. CI uses this instead of test-build for its pytest shards.
.PHONY: test-start-lite
test-start-lite: ## Start only Postgres + Redis (all make test-api / test-workers need)
	@echo "$(BLUE)🚀 Starting test Postgres + Redis...$(NC)"
	@$(DOCKER_COMPOSE_TEST) up -d --wait test-db test-redis
	@echo "$(GREEN)✅ test-db and test-redis healthy$(NC)"

# The runner images sit behind `--profile test`, so `up -d --build` (and
# therefore test-build) never builds them; `compose run` only builds them
# when the image is missing. This target builds them explicitly and, unlike
# test-build, does not filter the output, so a build failure fails the
# target. RUNNERS picks a subset, e.g. `make test-build-runners RUNNERS=workers`.
RUNNERS ?= api workers

.PHONY: test-build-runners
test-build-runners: ## Build the test runner images (RUNNERS="api workers" by default)
	@$(DOCKER_COMPOSE_TEST) --profile test build $(foreach r,$(RUNNERS),test-$(r)-runner)

.PHONY: test-rebuild
test-rebuild: ## Force rebuild all test images (no cache) then start
	@echo "$(BLUE)🔄 Rebuilding test infrastructure (no cache)...$(NC)"
	@$(DOCKER_COMPOSE_TEST) build --no-cache 2>&1 | grep -v "Pulling\|Waiting\|Extracting\|Downloading" || true
	@$(MAKE) test-start

.PHONY: test-restart-workers
test-restart-workers: ## Restart test workers to pick up code changes (Celery has no hot-reload)
	@$(DOCKER_COMPOSE_TEST) restart test-worker test-scheduler
	@echo "$(GREEN)✅ Test workers restarted$(NC)"

.PHONY: test-stop
test-stop: ## Stop test infrastructure
	@echo "$(BLUE)🛑 Stopping test infrastructure...$(NC)"
	@$(DOCKER_COMPOSE_TEST) down -v 2>/dev/null || true
	@echo "$(GREEN)✅ Test infrastructure stopped$(NC)"

# The default project's built images (benger-test-test-*:latest) are kept so
# the next test-start needs no rebuild. A custom COMPOSE_PROJECT_NAME is
# usually one per worktree or run, and each gets its own
# <project>-test-<service>:latest tags, so test-prune untags those too.
.PHONY: test-prune
test-prune: ## Remove what the test stack created: containers, volumes, networks, dangling images and, for a custom COMPOSE_PROJECT_NAME, its built images (other stacks untouched)
	@echo "$(BLUE)🧹 Removing Docker resources of compose project $(TEST_COMPOSE_PROJECT)...$(NC)"
	@$(DOCKER_COMPOSE_TEST) --profile test down -v --remove-orphans 2>/dev/null || true
	@$(MAKE) --no-print-directory docker-remove-project-leftovers PROJECT=$(TEST_COMPOSE_PROJECT)
	@$(if $(filter-out benger-test,$(TEST_COMPOSE_PROJECT)),$(MAKE) --no-print-directory docker-untag-project-images PROJECT=$(TEST_COMPOSE_PROJECT))
	@echo "$(GREEN)✅ Test Docker resources removed (dev data and other stacks preserved)$(NC)"

.PHONY: test-status
test-status: ## Check test infrastructure health
	@echo "$(BLUE)🔍 Checking test infrastructure status...$(NC)"
	@echo ""
	@if [ -n "$$($(DOCKER_COMPOSE_TEST) ps -q 2>/dev/null)" ]; then \
		echo "$(GREEN)✅ Test infrastructure is running$(NC)"; \
		echo ""; \
		docker ps --filter "$(TEST_PROJECT_FILTER)" --format "table {{.Names}}\t{{.Status}}\t{{.Ports}}"; \
		echo ""; \
		echo "  📍 Frontend: $(TEST_FRONTEND_URL)"; \
		echo "  📍 API: $(TEST_API_URL)"; \
		echo "  📍 MinIO: http://benger-test.localhost:$(TEST_MINIO_PORT)"; \
	else \
		echo "$(YELLOW)⚠️  Test infrastructure is not running$(NC)"; \
		echo "$(YELLOW)💡 Run 'make test-start' to start it$(NC)"; \
	fi
	@echo ""

.PHONY: test-seed
test-seed: ## Re-seed test database
	@echo "$(BLUE)🌱 Re-seeding test database...$(NC)"
	@$(DOCKER_COMPOSE_TEST) exec -T test-api python init_complete.py
	@echo "$(GREEN)✅ Database re-seeded$(NC)"

.PHONY: reseed-llm-models
reseed-llm-models: ## Re-apply seeds/llm_models.yaml to the running dev API DB
	@echo "$(BLUE)🌱 Re-seeding LLM model catalog from YAML...$(NC)"
	@docker exec benger-api-1 sh -c 'rm -f /tmp/.benger_llm_seed_*.done'
	@docker exec -e PYTHONPATH=/shared:/app benger-api-1 python -c "from database import SessionLocal, initialize_llm_models; initialize_llm_models(SessionLocal())"
	@echo "$(GREEN)✅ LLM catalog re-seeded (api logs show the summary).$(NC)"

.PHONY: check-model-drift
check-model-drift: ## Diff seeds/llm_models.yaml against the running dev API DB
	@docker exec benger-api-1 sh -c 'python /app/scripts/check_model_catalog_drift.py --db-url "$$DATABASE_URI"'

.PHONY: check-queue-pools
check-queue-pools: ## Assert every Celery queue is served by exactly one worker pool
	@python3 services/workers/scripts/check_celery_queue_pools.py

.PHONY: test-all
test-all: ## Run all tests (requires test-start first)
	@echo "$(BLUE)🧪 Running all tests...$(NC)"
	@echo ""
	@API_RESULT=0; WORKER_RESULT=0; FRONTEND_RESULT=0; E2E_RESULT=0; \
	\
	echo "$(BLUE)1️⃣  API Tests$(NC)"; \
	$(API_RUNNER_ENV) $(DOCKER_COMPOSE_TEST) --profile test run --rm test-api-runner && API_RESULT=0 || API_RESULT=1; \
	echo ""; \
	\
	echo "$(BLUE)2️⃣  Worker Tests$(NC)"; \
	$(DOCKER_COMPOSE_TEST) --profile test run --rm test-workers-runner && WORKER_RESULT=0 || WORKER_RESULT=1; \
	echo ""; \
	\
	echo "$(BLUE)3️⃣  Frontend Unit Tests (Jest)$(NC)"; \
	cd $(CURDIR)/services/frontend && npm test && FRONTEND_RESULT=0 || FRONTEND_RESULT=1; \
	echo ""; \
	\
	echo "$(BLUE)♻️  Recycling test containers before E2E...$(NC)"; \
	$(DOCKER_COMPOSE_TEST) down 2>/dev/null; \
	$(DOCKER_COMPOSE_TEST) up -d 2>/dev/null; \
	echo "  Waiting for containers to be healthy..."; \
	timeout=300; while [ $$timeout -gt 0 ]; do \
		healthy=$$(docker ps --filter "$(TEST_PROJECT_FILTER)" --filter "health=healthy" --format "{{.Names}}" 2>/dev/null | wc -l | tr -d ' '); \
		if [ "$$healthy" -ge 5 ]; then echo "  $$healthy containers healthy"; break; fi; \
		if [ $$((timeout % 30)) -eq 0 ]; then echo "  $$healthy/5 healthy ($${timeout}s remaining)"; fi; \
		sleep 5; timeout=$$((timeout - 5)); \
	done; \
	$(DOCKER_COMPOSE_TEST) exec -T test-api python init_complete.py > /dev/null 2>&1 || true; \
	echo "$(BLUE)4️⃣  E2E Tests (Playwright)$(NC)"; \
	cd $(CURDIR)/services/frontend && \
	E2E_ISOLATED=true \
	PLAYWRIGHT_BASE_URL=$(TEST_FRONTEND_URL) \
	E2E_OVERLAYS="$(E2E_OVERLAYS)" npx playwright test --reporter=line && E2E_RESULT=0 || E2E_RESULT=1; \
	echo ""; \
	echo "$(BLUE)─── TEST RESULTS ───$(NC)"; \
	if [ $$API_RESULT -eq 0 ]; then echo "  $(GREEN)✅ API Tests:      PASSED$(NC)"; else echo "  $(RED)❌ API Tests:      FAILED$(NC)"; fi; \
	if [ $$WORKER_RESULT -eq 0 ]; then echo "  $(GREEN)✅ Worker Tests:   PASSED$(NC)"; else echo "  $(RED)❌ Worker Tests:   FAILED$(NC)"; fi; \
	if [ $$FRONTEND_RESULT -eq 0 ]; then echo "  $(GREEN)✅ Frontend Tests: PASSED$(NC)"; else echo "  $(RED)❌ Frontend Tests: FAILED$(NC)"; fi; \
	if [ $$E2E_RESULT -eq 0 ]; then echo "  $(GREEN)✅ E2E Tests:      PASSED$(NC)"; else echo "  $(RED)❌ E2E Tests:      FAILED$(NC)"; fi; \
	echo ""; \
	TOTAL=$$((API_RESULT + WORKER_RESULT + FRONTEND_RESULT + E2E_RESULT)); \
	if [ $$TOTAL -eq 0 ]; then \
		echo "$(GREEN)🎉 All tests passed!$(NC)"; \
		exit 0; \
	else \
		echo "$(RED)⚠️  $$TOTAL test suite(s) failed$(NC)"; \
		echo "$(YELLOW)💡 Run 'make test-report' to view E2E test details$(NC)"; \
		exit 1; \
	fi

.PHONY: test-unit
test-unit: ## Run unit tests only (API + Workers + Frontend Jest)
	@echo "$(BLUE)🧪 Running unit tests...$(NC)"
	@API_RESULT=0; WORKER_RESULT=0; FRONTEND_RESULT=0; \
	\
	echo "$(BLUE)1️⃣  API Tests$(NC)"; \
	$(API_RUNNER_ENV) $(DOCKER_COMPOSE_TEST) --profile test run --rm test-api-runner && API_RESULT=0 || API_RESULT=1; \
	echo ""; \
	\
	echo "$(BLUE)2️⃣  Worker Tests$(NC)"; \
	$(DOCKER_COMPOSE_TEST) --profile test run --rm test-workers-runner && WORKER_RESULT=0 || WORKER_RESULT=1; \
	echo ""; \
	\
	echo "$(BLUE)3️⃣  Frontend Unit Tests (Jest)$(NC)"; \
	cd $(CURDIR)/services/frontend && npm test && FRONTEND_RESULT=0 || FRONTEND_RESULT=1; \
	echo ""; \
	\
	TOTAL=$$((API_RESULT + WORKER_RESULT + FRONTEND_RESULT)); \
	if [ $$TOTAL -eq 0 ]; then echo "$(GREEN)✅ All unit tests passed$(NC)"; exit 0; \
	else echo "$(RED)❌ $$TOTAL suite(s) failed$(NC)"; exit 1; fi

# Overlays the test stack was built with, comma separated (e.g. "rubric").
# Without GREP, specs tagged for any other overlay (@rubric, @extended,
# @compliance; e2e/overlayTags.js) are skipped; empty means the community
# stack. GREP="@rubric" (or "@extended") runs one overlay's specs instead.
E2E_OVERLAYS ?=

.PHONY: test-e2e
test-e2e: ## Run E2E Playwright tests (skips tests of overlays not in E2E_OVERLAYS; use GREP=/FILE= to filter)
	@echo "$(BLUE)🎭 Running E2E tests...$(NC)"
	@cd $(FRONTEND_DIR) && npx playwright install chromium --with-deps 2>/dev/null || npx playwright install chromium
	@cd $(FRONTEND_DIR) && \
	E2E_ISOLATED=true \
	PLAYWRIGHT_BASE_URL=$(TEST_FRONTEND_URL) \
	$(if $(GREP),,E2E_OVERLAYS="$(E2E_OVERLAYS)") \
	npx playwright test $(if $(FILE),$(FILE),) $(if $(GREP),--grep "$(GREP)",) --reporter=$(if $(E2E_REPORTER),$(E2E_REPORTER),line)

# COVERAGE=1 adds thread-accurate coverage flags to API test runs. Per-merge
# CI leaves it unset (fast, no coverage); the nightly coverage workflow sets
# it per shard to feed the combined api-coverage-gate. --no-cov-on-fail keeps
# a failing shard from suppressing the data the gate needs.
API_COV_FLAGS := $(if $(COVERAGE),--cov=. --cov-branch --cov-report=term,)

# pytest-xdist workers for the API suite. Each worker builds its own database
# and peaks at about 1 GB, so the default is the CPU count capped at one
# worker per GB of available memory (scripts/pytest_workers.py); on a CI
# runner that equals -n auto. PYTEST_WORKERS=auto runs one worker per CPU,
# PYTEST_WORKERS=2 a fixed number. Computed on first use only, and then kept,
# so the count echoed is the count run.
PYTEST_WORKERS ?= $(eval PYTEST_WORKERS := $(shell python3 scripts/pytest_workers.py 2>/dev/null || echo auto))$(PYTEST_WORKERS)
API_RUNNER_ENV = PYTEST_WORKERS=$(PYTEST_WORKERS)

.PHONY: test-api
test-api: ## Run API tests only (use GREP="pattern" to filter, FILE="path" to target file; COVERAGE=1 for coverage; PYTEST_WORKERS=n|auto for the worker count)
	@echo "$(BLUE)🔍 Running API tests ($(PYTEST_WORKERS) pytest workers)...$(NC)"
ifdef GREP
	@$(DOCKER_COMPOSE_TEST) --profile test run --rm test-api-runner \
		"pip install -q -r requirements-test.txt && pytest -n $(PYTEST_WORKERS) $(if $(FILE),$(FILE),tests/) -v --tb=short --maxfail=10 --ignore=tests/e2e $(API_COV_FLAGS) -k '$(GREP)'"
else ifdef FILE
	@$(DOCKER_COMPOSE_TEST) --profile test run --rm test-api-runner \
		"pip install -q -r requirements-test.txt && pytest -n $(PYTEST_WORKERS) $(FILE) -v --tb=short --maxfail=10 --ignore=tests/e2e $(API_COV_FLAGS)"
else ifdef COVERAGE
	@$(DOCKER_COMPOSE_TEST) --profile test run --rm test-api-runner \
		"pip install -q -r requirements-test.txt && pytest -n $(PYTEST_WORKERS) tests/ -v --tb=short --maxfail=10 --ignore=tests/e2e $(API_COV_FLAGS)"
else
	@$(API_RUNNER_ENV) $(DOCKER_COMPOSE_TEST) --profile test run --rm test-api-runner
endif

.PHONY: test-workers
test-workers: ## Run worker tests only (use GREP="pattern" to filter, FILE="path" to target file)
	@echo "$(BLUE)⚙️  Running worker tests...$(NC)"
# NB: the FILE=/GREP= branches override the compose default command, so they
# must re-do its runtime `pip install -r requirements-test.txt` (hypothesis,
# mutmut, …) — otherwise targeted runs that touch the property/mutation suites
# ERROR on collection while the full `make test-workers` (compose default) passes.
ifdef GREP
	@$(DOCKER_COMPOSE_TEST) --profile test run --rm test-workers-runner \
		"pip install -q -r requirements-test.txt && pytest $(if $(FILE),$(FILE),tests/) -v --tb=short --maxfail=10 --timeout=120 --no-cov -k '$(GREP)'"
else ifdef FILE
	@$(DOCKER_COMPOSE_TEST) --profile test run --rm test-workers-runner \
		"pip install -q -r requirements-test.txt && pytest $(FILE) -v --tb=short --maxfail=10 --timeout=120 --no-cov"
else
	@$(DOCKER_COMPOSE_TEST) --profile test run --rm test-workers-runner
endif

.PHONY: test-workers-gate
test-workers-gate: ## The workers suite as a full CI run (ci.yml with full=true) runs it: no coverage (the ratchet runs at night via test-workers)
	@$(DOCKER_COMPOSE_TEST) --profile test run --rm test-workers-runner \
		"pip install -q -r requirements-test.txt && pytest tests/ --no-cov --maxfail=10"

# Smoke suites (benger-extended issue #193): what ci.yml runs on every PR and
# every push to main. Each target runs the tests its manifest lists (the
# manifest is the only definition of the set), then scripts/check_smoke.py fails
# the run when a listed test did not run, was skipped or failed. The full
# suites run at night (nightly-tests.yml, nightly-coverage.yml) and on demand
# (gh workflow run ci.yml --ref <branch> -f full=true). Serial on purpose: the
# sets are small, and one process builds the test schema once.
SMOKE_PYTEST := pytest -q -p no:cacheprovider -o junit_family=xunit1 --junitxml=.smoke-results.xml @tests/smoke_manifest.txt

.PHONY: test-smoke
test-smoke: test-smoke-api test-smoke-workers test-smoke-frontend ## Run the three smoke suites as CI does (needs make test-start-lite)

.PHONY: test-smoke-api
test-smoke-api: ## Run the API smoke suite (services/api/tests/smoke_manifest.txt) and its check
	@rm -f $(API_DIR)/.smoke-results.xml
	@$(DOCKER_COMPOSE_TEST) --profile test run --rm test-api-runner \
		"pip install -q -r requirements-test.txt && $(SMOKE_PYTEST)"
	@python3 scripts/check_smoke.py api

.PHONY: test-smoke-workers
test-smoke-workers: ## Run the workers smoke suite (services/workers/tests/smoke_manifest.txt) and its check
	@rm -f services/workers/.smoke-results.xml
	@$(DOCKER_COMPOSE_TEST) --profile test run --rm test-workers-runner \
		"pip install -q -r requirements-test.txt && $(SMOKE_PYTEST) -n 0 --no-cov"
	@python3 scripts/check_smoke.py workers

# set -f: the manifest's paths contain [...] and must reach Jest unglobbed.
.PHONY: test-smoke-frontend
test-smoke-frontend: ## Run the Jest smoke suite (services/frontend/smoke_manifest.txt) and its check
	@rm -f $(FRONTEND_DIR)/.smoke-results.json
	@cd $(FRONTEND_DIR) && set -f && npm test -- --ci --coverage=false \
		--json --outputFile=.smoke-results.json --runTestsByPath $$(cat smoke_manifest.txt)
	@python3 scripts/check_smoke.py frontend

# Real-source coverage floor for the platform API (benger-extended issue
# #33 ratchet). Measured 2026-06-14 on the dockerized suite: ~66.5%
# combined line+branch of REAL source — test files and CLI scripts are
# excluded via services/api/.coveragerc `omit` (counting tests had
# inflated the headline to ~89%). The API suite is sharded in CI
# (nightly-coverage.yml), so the floor is NOT enforced per-shard
# (each shard sees only ~1/5 of the tests); instead each shard uploads its
# coverage data and the `api-coverage-gate` job combines them and runs the
# target below. Bump to floor(measured) with every test-adding PR; never
# lower without a comment on issue #33. Target: 90 — REACHED.
# 2026-06-15: measured 91.71% combined line+branch (7129 passed) after the
# leaderboards/evaluations/bulk/import-export/notifications/storage/uploads/
# apikey backfill + excluding init_db.py & routers/test_seeding.py glue. The
# old 63 floor massively understated reality (the API was always ~88%+; 63
# was a deliberately-safe PR-0 placeholder). Set to 90, ~1.7pt under the
# measured 91.71 to absorb thread-traced async coverage nondeterminism.
API_COVERAGE_FLOOR := 90

.PHONY: api-coverage-gate
api-coverage-gate: ## Combine per-shard API coverage (services/api/.coverage.*) and enforce API_COVERAGE_FLOOR
	@cd $(API_DIR) && python3 -m coverage combine && python3 -m coverage report --fail-under=$(API_COVERAGE_FLOOR)

.PHONY: test-frontend
test-frontend: ## Run frontend Jest tests only (use GREP="pattern" to filter, FILE="path" to target file)
	@echo "$(BLUE)🎨 Running frontend tests...$(NC)"
	@rm -rf $(FRONTEND_DIR)/.jest-cache
	@cd $(FRONTEND_DIR) && npm test -- \
		$(if $(FILE),--testPathPatterns="$(FILE)",) $(if $(GREP),--testNamePattern="$(GREP)",) \
		$(if $(FILE)$(GREP),--coverage=false,)
# Targeted runs skip coverage: jest.config.js sets collectCoverage:true with
# full-suite thresholds, so a single file can never meet them and FILE=/GREP=
# would always exit 1 on the threshold check (issue #180).

.PHONY: test-quiet
test-quiet: ## Run tests with minimal output (for agents/CI)
	@echo "$(BLUE)🤖 Running tests (minimal output)...$(NC)"
	@API_RESULT=0; WORKER_RESULT=0; FRONTEND_RESULT=0; E2E_RESULT=0; \
	\
	echo "Starting infrastructure..."; \
	$(DOCKER_COMPOSE_TEST) up -d 2>/dev/null; \
	sleep 30; \
	$(DOCKER_COMPOSE_TEST) exec -T test-api python init_complete.py 2>&1 | grep -E "✅|🎯" || true; \
	\
	echo "Running tests..."; \
	$(DOCKER_COMPOSE_TEST) --profile test run --rm test-api-runner 2>&1 | tail -5 && API_RESULT=0 || API_RESULT=1; \
	$(DOCKER_COMPOSE_TEST) --profile test run --rm test-workers-runner 2>&1 | tail -5 && WORKER_RESULT=0 || WORKER_RESULT=1; \
	cd $(CURDIR)/services/frontend && npm test -- --silent 2>&1 | tail -5 && FRONTEND_RESULT=0 || FRONTEND_RESULT=1; \
	cd $(CURDIR)/services/frontend && E2E_ISOLATED=true PLAYWRIGHT_BASE_URL=$(TEST_FRONTEND_URL) \
	npx playwright test --reporter=dot 2>&1 | tail -10 && E2E_RESULT=0 || E2E_RESULT=1; \
	\
	$(MAKE) -C $(CURDIR) --no-print-directory test-prune >/dev/null 2>&1 || true; \
	\
	echo ""; \
	echo "=== RESULTS ==="; \
	if [ $$API_RESULT -eq 0 ]; then echo "✅ API"; else echo "❌ API"; fi; \
	if [ $$WORKER_RESULT -eq 0 ]; then echo "✅ Workers"; else echo "❌ Workers"; fi; \
	if [ $$FRONTEND_RESULT -eq 0 ]; then echo "✅ Frontend"; else echo "❌ Frontend"; fi; \
	if [ $$E2E_RESULT -eq 0 ]; then echo "✅ E2E"; else echo "❌ E2E"; fi; \
	TOTAL=$$((API_RESULT + WORKER_RESULT + FRONTEND_RESULT + E2E_RESULT)); \
	if [ $$TOTAL -eq 0 ]; then echo "🎉 All passed"; exit 0; else echo "⚠️  $$TOTAL suite(s) failed"; exit 1; fi

.PHONY: test-report
test-report: ## View E2E test HTML report
	@echo "$(BLUE)📊 Opening test report...$(NC)"
	@cd $(FRONTEND_DIR) && npx playwright show-report

.PHONY: test-logs
test-logs: ## View test infrastructure logs
	@echo "$(BLUE)📋 Test infrastructure logs:$(NC)"
	@$(DOCKER_COMPOSE_TEST) logs --tail=100 -f

.PHONY: test-clean
test-clean: test-stop ## Clean test artifacts and stop infrastructure
	@echo "$(BLUE)🧹 Cleaning test environment...$(NC)"
	@cd $(FRONTEND_DIR) && rm -rf playwright-report/ test-results/ test-output.txt
	@echo "$(GREEN)✅ Test environment cleaned$(NC)"

# ==================== CODE QUALITY ====================

.PHONY: format
format: ## Format all code
	@echo "$(BLUE)🎨 Formatting code...$(NC)"
	@cd $(API_DIR) && black . && isort .
	@cd $(WORKERS_DIR) && black . && isort .
	@cd $(FRONTEND_DIR) && npm run format
	@echo "$(GREEN)✅ Code formatted$(NC)"

.PHONY: lint
lint: ## Lint all code
	@echo "$(BLUE)🔍 Linting code...$(NC)"
	@cd $(API_DIR) && flake8 . --max-line-length=100
	@cd $(FRONTEND_DIR) && npm run lint
	@echo "$(GREEN)✅ Linting complete$(NC)"

.PHONY: type-check
type-check: ## Run type checking
	@echo "$(BLUE)🔍 Type checking...$(NC)"
	@cd $(API_DIR) && mypy . || true
	@cd $(FRONTEND_DIR) && npm run type-check
	@echo "$(GREEN)✅ Type checking complete$(NC)"

.PHONY: security-scan
security-scan: ## Run security scans
	@echo "$(BLUE)🔒 Running security scans...$(NC)"
	@cd $(API_DIR) && bandit -r . -x tests/
	@cd $(FRONTEND_DIR) && npm audit
	@echo "$(GREEN)✅ Security scan complete$(NC)"

# ==================== BUILD & DEPLOY ====================

.PHONY: build
build: ## Build all Docker images
	@echo "$(BLUE)🔨 Building Docker images...$(NC)"
	@$(DOCKER_COMPOSE) build
	@echo "$(GREEN)✅ Build complete$(NC)"

.PHONY: build-prod
build-prod: ## Build production images
	@echo "$(BLUE)🔨 Building production images...$(NC)"
	@docker build -t benger-api:latest $(API_DIR)
	@docker build -t benger-frontend:latest $(FRONTEND_DIR)
	@docker build -t benger-workers:latest $(WORKERS_DIR)
	@echo "$(GREEN)✅ Production build complete$(NC)"

# ==================== MONITORING & LOGS ====================

.PHONY: logs
logs: ## Show logs from all services
	@$(DOCKER_COMPOSE) logs -f

.PHONY: logs-api
logs-api: ## Show API logs
	@$(DOCKER_COMPOSE) logs -f api

.PHONY: logs-frontend
logs-frontend: ## Show frontend logs
	@$(DOCKER_COMPOSE) logs -f frontend

.PHONY: logs-workers
logs-workers: ## Show worker logs
	@$(DOCKER_COMPOSE) logs -f worker

.PHONY: status
status: ## Show status of all services
	@echo "$(BLUE)📊 Service Status:$(NC)"
	@$(DOCKER_COMPOSE) ps
	@echo ""
	@echo "$(BLUE)🔍 Port Usage:$(NC)"
	@lsof -i :3000,8000,5432,6379 2>/dev/null | grep LISTEN || echo "No services running on standard ports"
	@$(STALE_HEALTHCHECKS)

.PHONY: health-check
health-check: ## Run health checks
	@echo "$(BLUE)🏥 Running health checks...$(NC)"
	@curl -f http://localhost:8000/health || echo "$(RED)❌ API health check failed$(NC)"
	@curl -f http://localhost:3000 || echo "$(RED)❌ Frontend health check failed$(NC)"
	@echo "$(GREEN)✅ Health check complete$(NC)"

# ==================== MAINTENANCE ====================

.PHONY: clean
clean: ## Clean all generated files and caches
	@echo "$(BLUE)🧹 Cleaning project...$(NC)"
	@find . -type d -name "__pycache__" -exec rm -rf {} + 2>/dev/null || true
	@find . -type d -name ".pytest_cache" -exec rm -rf {} + 2>/dev/null || true
	@find . -type d -name "node_modules/.cache" -exec rm -rf {} + 2>/dev/null || true
	@find . -type f -name "*.pyc" -delete
	@find . -type f -name ".DS_Store" -delete
	@rm -rf htmlcov/ .coverage coverage.xml
	@rm -rf $(FRONTEND_DIR)/.next
	@echo "$(GREEN)✅ Cleanup complete$(NC)"

.PHONY: update-deps
update-deps: ## Update all dependencies
	@echo "$(BLUE)📦 Updating dependencies...$(NC)"
	@cd $(API_DIR) && uv pip list --outdated
	@cd $(FRONTEND_DIR) && npm outdated
	@echo "$(YELLOW)Run 'make upgrade-deps' to actually upgrade$(NC)"

.PHONY: upgrade-deps
upgrade-deps: ## Upgrade all dependencies (use with caution)
	@echo "$(YELLOW)⚠️  Upgrading dependencies...$(NC)"
	@cd $(API_DIR) && uv pip install --upgrade -r requirements.txt
	@cd $(FRONTEND_DIR) && npm update
	@echo "$(GREEN)✅ Dependencies upgraded$(NC)"

.PHONY: validate-env
validate-env: ## Validate environment configuration
	@echo "$(BLUE)🔍 Validating environment...$(NC)"
	@python scripts/core/validate-config.sh
	@echo "$(GREEN)✅ Environment valid$(NC)"

# ==================== UTILITIES ====================

.PHONY: shell-api
shell-api: ## Open shell in API container
	@docker exec -it $$(docker ps -qf "name=api") /bin/bash

.PHONY: shell-db
shell-db: ## Open PostgreSQL shell
	@docker exec -it $$(docker ps -qf "name=db") psql -U postgres benger

.PHONY: shell-redis
shell-redis: ## Open Redis CLI
	@docker exec -it $$(docker ps -qf "name=redis") redis-cli

.PHONY: create-admin
create-admin: ## Create admin user
	@echo "$(BLUE)👤 Creating admin user...$(NC)"
	@cd $(API_DIR) && python -c "from scripts.create_admin import create_admin; create_admin()"

.PHONY: generate-api-docs
generate-api-docs: ## Generate API documentation
	@echo "$(BLUE)📚 Generating API docs...$(NC)"
	@cd $(API_DIR) && python -c "from main import app; import json; print(json.dumps(app.openapi(), indent=2))" > ../../docs/api-docs/openapi.json
	@echo "$(GREEN)✅ API docs generated at docs/api-docs/openapi.json$(NC)"

.PHONY: generate-public-api-docs
generate-public-api-docs: ## Regenerate the public API spec snapshot and scope table
	@echo "$(BLUE)📚 Generating public API docs...$(NC)"
	@cd $(API_DIR) && python scripts/export_public_api_docs.py
	@echo "$(GREEN)✅ docs/api-docs/openapi-v1.json, docs/public-api-scopes.md and docs/full-api-routes.md updated$(NC)"

.PHONY: analyze-bundle
analyze-bundle: ## Analyze frontend bundle size
	@echo "$(BLUE)📊 Analyzing bundle...$(NC)"
	@cd $(FRONTEND_DIR) && npm run analyze

# ==================== GIT WORKFLOWS ====================

.PHONY: pr
pr: format lint ## Prepare for pull request
	@echo "$(BLUE)🔧 Preparing for PR...$(NC)"
	@git status
	@echo "$(GREEN)✅ Ready for PR$(NC)"

.PHONY: release
release: ## Create a new release (requires VERSION=x.y.z)
	@if [ -z "$(VERSION)" ]; then \
		echo "$(RED)Error: VERSION not specified$(NC)"; \
		echo "Usage: make release VERSION=1.2.3"; \
		exit 1; \
	fi
	@echo "$(BLUE)📦 Creating release $(VERSION)...$(NC)"
	@git tag -a v$(VERSION) -m "Release v$(VERSION)"
	@git push origin v$(VERSION)
	@echo "$(GREEN)✅ Release v$(VERSION) created$(NC)"

# ==================== HELP & INFO ====================

.PHONY: info
info: ## Show project information
	@echo "$(BLUE)ℹ️  BenGER Project Information$(NC)"
	@echo ""
	@echo "📁 Project Root: $$(pwd)"
	@echo "🐍 Python Version: $$(python3 --version 2>/dev/null || echo 'Python not found')"
	@echo "📦 Node Version: $$(node --version)"
	@echo "🐳 Docker Version: $$(docker --version)"
	@echo "🔧 Docker Compose Version: $$($(DOCKER_COMPOSE_CMD) version)"
	@echo ""
	@echo "$(GREEN)Run 'make help' to see all available commands$(NC)"

.PHONY: check-deps
check-deps: ## Check if required tools are installed
	@echo "$(BLUE)🔍 Checking dependencies...$(NC)"
	@command -v python3 >/dev/null 2>&1 || { echo "$(RED)❌ Python not installed$(NC)"; exit 1; }
	@command -v node >/dev/null 2>&1 || { echo "$(RED)❌ Node.js not installed$(NC)"; exit 1; }
	@command -v docker >/dev/null 2>&1 || { echo "$(RED)❌ Docker not installed$(NC)"; exit 1; }
	@docker compose version >/dev/null 2>&1 || command -v docker-compose >/dev/null 2>&1 || { echo "$(RED)❌ Docker Compose not installed$(NC)"; exit 1; }
	@command -v uv >/dev/null 2>&1 || { echo "$(YELLOW)⚠️  uv not installed (optional but recommended)$(NC)"; }
	@command -v pre-commit >/dev/null 2>&1 || { echo "$(YELLOW)⚠️  pre-commit not installed (optional)$(NC)"; }
	@echo "$(GREEN)✅ All required dependencies installed$(NC)"

# Default target
.DEFAULT_GOAL := help

endif # HEAVY_WRAP
