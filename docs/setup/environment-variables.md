# Environment Variables Reference

This document outlines all environment variables used in BenGER and their purpose across different environments.

## Frontend Environment Variables

### Required for Production
| Variable | Development Value | Production Value | Description |
|----------|------------------|------------------|-------------|
| `NEXT_PUBLIC_API_URL` | `http://api.localhost` | `https://api.what-a-benger.net` | API base URL for frontend requests |
| `NEXT_PUBLIC_ANNOTATION_SYSTEM` | `native` | `native` | Annotation system type (native) |

### Extension overlays
| Variable | Example | Description |
|----------|---------|-------------|
| `NEXT_PUBLIC_BENGER_EXTENSIONS` | `rubric,extended,compliance` | Comma separated names of the frontend overlays to build in, in load order. Known names: `rubric`, `extended`, `compliance` (the manifest `src/lib/extensions/overlays.js`). Unknown names are ignored with a warning. Unset or blank means "none", unless the legacy flag below is set. |
| `NEXT_PUBLIC_BENGER_EDITION` | `extended` | Legacy flag from before the list existed. `extended` enables the extended overlay alone when `NEXT_PUBLIC_BENGER_EXTENSIONS` is unset or blank; an explicit list always wins. |

Both variables are read at build time (`next build` or `next dev`), not at container start: they carry the `NEXT_PUBLIC_` prefix, so Next inlines them into the bundle, and `next.config.js` derives the Turbopack aliases and `transpilePackages` from them. Pass them as Docker build args (`services/frontend/Dockerfile` declares both).

For each enabled overlay `<name>` the build resolves `@benger/<name>` to `services/frontend/benger-<name>-frontend/` when that tree is present (CI copies it in, the dev compose overlay bind-mounts it) and otherwise to `node_modules/@benger/<name>`; a disabled overlay resolves to a no-op stub so the static imports in `src/lib/extensions/index.ts` always compile. The overlays, their directories and packages are listed once, in `src/lib/extensions/overlays.js`, which `next.config.js`, `tailwind.config.js` and `src/lib/extensions/enabled.ts` read; the import map in `index.ts` and the declarations in `extended.d.ts` name them literally, the type of the import map requires one entry per manifest name, and `src/lib/extensions/__tests__/overlays.test.ts` runs the loader to check that each name imports its own package. Every overlay directory is git-ignored, listed in the Tailwind content globs and excluded from Prettier. At runtime `loadExtensions()` (`src/lib/extensions/index.ts`) imports the overlays one after another in list order and calls each `registerAll()`; a failing overlay logs a warning and does not block the next one. Keyed registries (slots, metrics, metric editors and renderers, wizard kind presets, annotation components, the writing presence reporter) remember which overlay registered each key and log `[extensions] <kind> "<key>" registered by <new> replaces <old>` when a different overlay overwrites it. The community build sets neither variable.

### Development Only
| Variable | Value | Description |
|----------|-------|-------------|
| `API_BASE_URL` | `http://localhost:8000` | Backend URL for API proxy |
| `NEXT_PRIVATE_LOCAL_WEBPACK` | `1` | Development optimization |
| `NEXT_PRIVATE_SKIP_SIZE_LIMIT_CHECK` | `1` | Skip bundle size checks |
| `WATCHPACK_POLLING` | `true` | Improve hot reloading |

## Backend Environment Variables

### Database Configuration
| Variable | Development Value | Production Value | Description |
|----------|------------------|------------------|-------------|
| `DATABASE_URI` | Auto-configured | From secrets | PostgreSQL connection string |
| `POSTGRES_HOST` | `db` | `db` | Database host |
| `POSTGRES_PORT` | `5432` | `5432` | Database port |
| `POSTGRES_USER` | `postgres` | From env | Database username |
| `POSTGRES_PASSWORD` | From env | From env | Database password |
| `POSTGRES_DB` | `benger` | `benger` | Database name |
| `DB_POOL_SIZE` / `DB_MAX_OVERFLOW` | `5` / `5` | `5` / `5` | Sync connection pool of each uvicorn process. Part of the connection budget against Postgres `max_connections` explained in `services/api/database.py`; set through `api.extraEnv` when a deployment runs more processes or replicas. |
| `DB_ASYNC_POOL_SIZE` / `DB_ASYNC_MAX_OVERFLOW` | `3` / `3` | `3` / `3` | Async connection pool of each uvicorn process, same budget. |
| `DB_CONNECT_TIMEOUT` | `3` | `3` | Seconds a new database connection of the API (sync and async engine) may take before the request fails with a retryable 503. Whole seconds, at least 1. |

### External Services
| Variable | Development Value | Production Value | Description |
|----------|------------------|------------------|-------------|
| `ANNOTATION_WEBSOCKET_ENABLED` | `true` | `true` | Enable WebSocket for real-time collaboration |
| `ANNOTATION_CACHE_TTL` | `3600` | `3600` | Cache TTL for annotation data |
| `REDIS_URL` | `redis://redis:6379/0` | From secrets | Redis connection string |

### Security
| Variable | Development Value | Production Value | Description |
|----------|------------------|------------------|-------------|
| `SECRET_KEY` | Auto-generated | From secrets | JWT signing key |
| `ENVIRONMENT` | `development` | `production` | Runtime environment |
| `INTERNAL_DOCS_ENABLED` | `true` (default) | `false` (default) | Serve the interactive API docs (`/docs`, `/redoc`, `/openapi.json`). Defaults to on outside production and off in production; set explicitly to override. The OpenAPI schema lists every internal route, so keep it off on public deployments. |

### Access keys (public API)
See [API keys](../api-keys.md) for the model behind these settings.

| Variable | Default | Description |
|----------|---------|-------------|
| `PUBLIC_API_ENABLED` | `false` | Initial state of the `public_api` feature flag: `true` creates it as everyone, `false` as off. After that the flag at `/admin/feature-flags` decides; see [Availability](../api-keys.md#availability). |
| `API_KEY_PEPPER` | empty | Secret mixed into every key hash before SHA-256. Required in production: with `ENVIRONMENT=production` the API refuses to start while it is empty. Changing it invalidates every existing key. |
| `API_KEY_ENVIRONMENT` | `live` in production, `test` elsewhere | Key tag this deployment issues and accepts (`bgr_live_...` / `bgr_test_...`). A key from another environment is refused. |
| `API_KEY_DEFAULT_RPM` | `120` | Requests per minute per key when the key sets no own limit. |
| `API_KEY_DEFAULT_RPD` | `20000` | Requests per day per key when the key sets no own limit. |
| `API_KEY_MAX_RPM` | `600` | Highest per-minute limit a key may be given. Higher values are refused on create and update; a key stored with a higher limit is held to this one. |
| `API_KEY_MAX_RPD` | `100000` | Highest per-day limit a key may be given, enforced the same way. |
| `API_USAGE_RETENTION_DAYS` | `400` | Age after which key usage events are deleted (daily beat task `tasks.cleanup_api_key_usage_events`; set it on the workers too). |
| `API_USAGE_IP_MODE` | `truncated` | How much of the client IP the usage log keeps: `full`, `truncated` (IPv4 /24, IPv6 /48) or `none`. |
| `SERVICE_ACCOUNT_EMAIL_HOST` | `service-accounts.what-a-benger.net` | Mail domain of the service-account users behind organisation keys. No mail is ever sent to these addresses. |
| `PUBLIC_API_URL` | `https://api.<domain of FRONTEND_URL>` | Base URL announced as `servers` in `/api/v1/openapi.json` and the docs. Unset with a localhost frontend, the spec names the requesting host. See [Public API](../public-api.md). |

### Abuse limits
Per-user ceilings far above heavy legitimate use; they only stop runaway scripts. `0` switches one off, superadmins are exempt, and every refusal is a `429` with `Retry-After`. See [Limits](../full-api.md#limits-and-good-practice).

| Variable | Default | Description |
|----------|---------|-------------|
| `BEARER_TOKEN_RPM` | `1200` | Requests per minute and user made with a session token sent as `Authorization: Bearer` (the script token from `POST /api/auth/token`). Browser sessions (cookie) and access keys are not counted. `429 rate_limited`. |
| `UPLOAD_URLS_PER_DAY` | `200` | Presigned import upload URLs per user in the last 24 hours, both upload-url routes together. `429 upload_url_limit_exceeded`. |
| `MAX_ACTIVE_RUNS_PER_USER` | `50` | Generation and evaluation runs a user may have queued or running at once, checked on start, resume and retry; generation work on one project counts as one run. `429 too_many_active_runs`. |

### Project imports
Set these on the api and the workers alike (the Helm chart sets `IMPORT_UPLOAD_MAX_BYTES` from `minio.importUploadMaxBytes`). See [Project migration](../project-migration.md).

| Variable | Default | Description |
|----------|---------|-------------|
| `IMPORT_UPLOAD_MAX_BYTES` | `5368709120` (5 GiB) | Largest import file in bytes, checked by the presigned upload policy, the cloud import and the `/health/deep` free-space warning. A value above 5 GiB is lowered to 5 GiB, since one presigned POST cannot carry more. |
| `IMPORT_MAX_DECOMPRESSED_BYTES` | `42949672960` (40 GiB) | Largest decompressed size of an import in bytes; a larger import is refused. |

## Workers Environment Variables

### Task Processing
| Variable | Development Value | Production Value | Description |
|----------|------------------|------------------|-------------|
| `CELERY_BROKER_URL` | `redis://redis:6379/0` | From env | Redis broker URL |
| `CELERY_RESULT_BACKEND` | `redis://redis:6379/0` | From env | Redis results backend |
| `API_USAGE_RETENTION_DAYS` | `400` | `400` | Retention of the access-key usage log (see above) |
| `WORKER_DB_POOL_SIZE` / `WORKER_DB_MAX_OVERFLOW` | `2` / `6` | `2` / `6` | Connection pool of each Celery fork (`services/workers/database.py`), part of the budget in `services/api/database.py`. |
| `WORKER_DB_CONNECT_TIMEOUT` | `3` | `3` | Seconds a new database connection of a Celery fork may take before it fails. Whole seconds, at least 1. |

### LLM API Keys
| Variable | Description |
|----------|-------------|
| `OPENAI_API_KEY` | OpenAI API key for GPT models |
| `ANTHROPIC_API_KEY` | Anthropic API key for Claude models |

## Environment-Aware Configuration

### Development (.env.local)
```bash
NEXT_PUBLIC_API_URL=http://api.localhost
API_BASE_URL=http://localhost:8000
```

### Production (Helm values.yaml)
```yaml
frontend:
  env:
    - name: NEXT_PUBLIC_API_URL
      value: "https://api.{{ .Values.global.domain }}"
```

### Production (Docker Compose)
```yaml
environment:
  - NEXT_PUBLIC_API_URL=https://api.${DOMAIN}
```

## CORS Configuration

### Development CORS Origins
- `http://benger.localhost`
- `http://localhost:3000`
- `http://127.0.0.1:3000`

### Production CORS Origins
Should be configured to match the actual production domains.

## Common Issues

### Native Annotation System
The native annotation system is automatically configured and requires no external routing:
1. Check `NEXT_PUBLIC_ANNOTATION_SYSTEM` is set to `native`
2. Verify WebSocket connections are enabled
3. Clear browser cache after changes

### API Connection Issues
If frontend can't connect to API:
1. Verify `NEXT_PUBLIC_API_URL` matches API domain
2. Check CORS configuration in backend
3. Ensure API is accessible from frontend container

### Environment Variable Priority
1. Build-time variables take precedence over runtime
2. Docker environment variables override .env files
3. Kubernetes secrets override configmap values

## Testing Environment Variables

For testing, use separate database and Redis instances:
```bash
REDIS_URL=redis://localhost:6379/1
DATABASE_URI=postgresql://user:pass@localhost/test_db
``` 