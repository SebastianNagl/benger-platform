# BenGER Helm Chart

This Helm chart deploys the BenGER application to Kubernetes.

## Components

- **API**: FastAPI backend service
- **Frontend**: Next.js frontend application
- **Workers**: Celery workers for async tasks
- **PostgreSQL**: Database (optional, can use external)
- **Redis**: Cache and message broker (optional, can use external)

## Installation

```bash
helm install benger ./infra/helm/benger
```

## Configuration

Key configuration values are in `values.yaml`:

- `global.domain`: The base domain for the application (e.g., `example.com`)
- `global.environment`: Environment setting (must be `production` for proper authentication)
- `api.image`, `workers.image`, `frontend.image`: `repository` and `tag`, plus an optional `digest` (`sha256:<64 hex>`). With a digest the image is rendered as `<repository>:<tag>@<digest>`, so the node pulls exactly that image whatever the tag points at; `BENGER_APP_VERSION` stays the plain tag.

The Bitnami PostgreSQL and Redis subcharts are vendored in `charts/` at the exact versions pinned in `Chart.yaml` and `Chart.lock`, so installing or upgrading needs no `helm dependency update`.

## Template Evaluation for Dynamic URLs

This chart uses Helm's `tpl` function to evaluate nested template expressions in environment variables. This is specifically implemented for URL-based environment variables that reference the global domain:

- `FRONTEND_URL`: Evaluates to `https://{{ .Values.global.domain }}`
- `NEXT_PUBLIC_API_URL`: Evaluates to `https://api.{{ .Values.global.domain }}`

### Implementation Pattern

For environment variables that contain template syntax, the deployment templates use conditional logic:

```yaml
{{- if eq .name "FRONTEND_URL" }}
value: {{ tpl .value $ | quote }}
{{- else }}
value: {{ .value | quote }}
{{- end }}
```

This ensures that template expressions within the values are properly evaluated before being set as environment variables in the pods.

### Testing

To verify URL rendering is working correctly:

```bash
./test_helm_url_rendering.sh
```

`./test_helm_priority_class.sh` checks the `priorityClass` value (see
`values.yaml`). CI runs both scripts.

## Secrets

The chart expects the following secrets to be created:

- `benger-postgres-credentials`: PostgreSQL connection details
- `benger-redis-credentials`: Redis connection details
- `benger-api-secrets`: API secret keys
- `benger-email-config`: Email service configuration (optional)

## Ingress

The chart includes ingress configuration for exposing services. Configure TLS and domain settings in `values.yaml`.

## Troubleshooting

### Email Verification Links

If email verification links contain template syntax like `{{ .Values.global.domain }}`, ensure that:
1. The deployment templates are using the `tpl` function for URL environment variables
2. The Helm chart is properly installed/upgraded with the latest templates
3. Run the test scripts to verify URL rendering

For more details, see issue #458.