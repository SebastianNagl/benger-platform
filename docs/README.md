# BenGER Documentation

Welcome to the BenGER documentation! This guide will help you understand, use, and contribute to the BenGER project.

## 📚 Documentation Index

### Getting Started
- [**Quick Start Guide**](../README.md#-quick-start) - Get BenGER running in 5 minutes
- [**Installation Guide**](./setup/deployment/DEPLOYMENT.md) - Detailed setup instructions
- [**First Steps Tutorial**](./user-guides/README.md) - Your first annotation project

### User Documentation
- [**User Guide**](./user-guides/README.md) - Complete guide for annotators
- [**Admin Guide**](./user-guides/admin-guide.md) - Administration and management
- [**Organization Management**](./user-guides/organization-management.md) - Multi-tenant setup
- [**Data Import/Export**](./user-guides/data-import-export.md) - Working with data
- [**Data Formats**](./user-guides/data-formats.md) - Supported file formats
- [**Native Annotation System**](./user-guides/native-annotation-system.md) - Full annotation features
- [**Per-item answers**](./user-guides/per-item-answers.md) - `<Repeater>` and indexed fields: one set of answers per case or person
- [**LMS setup guides (German)**](./lms-setup/README.md) - Step by step for org admins, ILIAS and Moodle administrations, and teachers
- [**LMS Integration (LTI 1.3)**](./lms-integration.md) - Moodle and ILIAS reference: registration, grade passback, data protection

### Developer Documentation
- [**Development Setup**](./development/README.md) - Development environment
- [**Testing Guide**](./development/TESTING.md) - Complete testing documentation
- [**UI Style Reference**](./development/ui-style.md) - Shared components and styling rules for the frontend
- [**Tool Calling**](./development/tool-calling.md) - Multi-turn tool calling through the model services (`run_tool_loop`)
- [**LLM cost and batch mode**](./features/llm-cost-and-batch-mode.md) - Cache-aware cost of every call, prompt caching, and the opt-in batch execution mode of evaluation and generation runs
- [**Migration Management**](./development/MIGRATION_MANAGEMENT.md) - Database migrations
- [**API Documentation**](../README.md#quick-start) - Interactive OpenAPI schema at `/docs` on the running API; topic docs in [`api-docs/`](./api-docs/)
- [**Public API (`/api/v1`)**](./public-api.md) - Versioned, key-authenticated API for scripts and integrations: authentication, [scopes](./public-api-scopes.md), endpoints, pagination, errors; spec snapshot in [`api-docs/openapi-v1.json`](./api-docs/openapi-v1.json), live at `/api/v1/docs`
- [**Full API**](./full-api.md) - Access keys on every app route (own models, generation, evaluation, annotation, administration): rules, scopes, research workflow; [route table](./full-api-routes.md), live at `/api/v1/reference`; Python client in [`clients/python`](../clients/python/README.md)
- [**API keys**](./api-keys.md) - Personal and organisation keys, service accounts, usage log
- [**LLM model catalog**](./llm-model-catalog.md) - The model catalog: YAML entries, adding a model at runtime through the superadmin API, precedence with the YAML
- [**ADR-007: API versioning**](./architecture/adr-007-api-versioning-adopted.md) - Why the public API is versioned and how deprecation works
- [**Platform and extension overlays**](./architecture/extension-tiers.md) - What the platform and each overlay do, and how the boundary between them is kept
- [**Core API changelog**](./core-api-changelog.md) - What each version of the extension contract (`CORE_API_VERSION`) added

### Setup & Configuration
- [**Authentication Setup**](./setup/authentication.md) - Auth configuration
- [**Email Configuration**](./setup/environment-variables.md) - Email service settings (see the SendGrid section)
- [**Deployment Guide**](./setup/deployment/DEPLOYMENT.md) - Production deployment

### Troubleshooting
- [**Common Issues**](./TROUBLESHOOTING.md) - Troubleshooting guide
- [**Resource Errors**](./troubleshooting/err-insufficient-resources.md) - Memory issues

## 🚀 Quick Reference

### Common Commands
```bash
# Start development environment
docker-compose -f infra/docker-compose.yml up -d
cd services/frontend && npm run dev

# Run tests
./scripts/testing/run-tests-local.sh
pytest services/api/tests/ -v --cov=.
npm test --prefix services/frontend

# Database operations
cd services/api && alembic upgrade head  # Run migrations
cd services/api && alembic revision -m "description"  # Create migration

# Production deployment: runs from a separate private distribution repository, not from this one
```

### Key Endpoints
- **Frontend**: `http://localhost:3000`
- **API**: `http://localhost:8000`
- **API Docs**: `http://localhost:8000/docs` (development only; production hides `/docs`, `/redoc` and `/openapi.json` unless `INTERNAL_DOCS_ENABLED=true`, see [Environment Variables](setup/environment-variables.md))
- **Database**: `localhost:5432`
- **Redis**: `localhost:6379`

### Environment Variables
Per-service env files live at `services/{api,workers,frontend}/.env(.local)`. Bootstrap them from the committed `.env.example` templates: `bash scripts/bootstrap-env.sh`. LLM provider API keys (OpenAI/Anthropic/Google/DeepInfra) are configured per-organization in the app UI — not in env files. See `docs/setup/environment-variables.md` for the full variable reference.

## 📂 Documentation Structure

```
docs/
├── README.md                    # This file - main index
├── user-guides/                 # End-user documentation
├── api-docs/                    # API reference
├── features/                    # Feature guides
├── setup/                       # Setup & deployment guides
├── development/                 # Developer guides
└── troubleshooting/             # Problem resolution
```

## 🔍 Finding Information

### By Role
- **Annotator**: Start with [User Guide](./user-guides/README.md)
- **Administrator**: See [Admin Guide](./user-guides/admin-guide.md)
- **Developer**: Check [Development Setup](./development/README.md) and [API topic docs](./api-docs/)
- **DevOps**: Read [Deployment Guide](./setup/deployment/DEPLOYMENT.md)

### By Task
- **Set up development**: [Development Setup](./development/README.md)
- **Deploy to production**: [Deployment Guide](./setup/deployment/DEPLOYMENT.md)
- **Import data**: [Data Import/Export](./user-guides/data-import-export.md)
- **Debug issues**: [Troubleshooting](./TROUBLESHOOTING.md)

## 📊 Documentation Coverage

| Section | Status | Last Updated |
|---------|--------|--------------|
| User Guides | ✅ Complete | August 2024 |
| API Reference | ✅ Complete | August 2024 |
| Deployment | ✅ Complete | August 2024 |
| Testing | 🔄 In Progress | August 2024 |

## 🤝 Contributing to Documentation

Found an issue or want to improve the docs?
- [Open an Issue](https://github.com/SebastianNagl/BenGER/issues)
- [Submit a PR](https://github.com/SebastianNagl/BenGER/pulls)
- [Ask Questions](https://github.com/SebastianNagl/BenGER/discussions)