# API keys

Access keys let scripts and other systems call BenGER without a browser
session: the versioned public API under `/api/v1` and, since core 2.45,
every other route of the app that a rule opens for keys (the "full API").
This page describes the model behind them. The endpoints are documented in
[Public API](public-api.md) (`/api/v1`) and [Full API](full-api.md).

## Availability

The whole feature (key management, `/api/v1` with its documentation, and
keys on the full API) is switched on by the platform feature flag
`public_api`, which superadmins set at `/admin/feature-flags`:

* **off**: nobody can use it.
* **everyone**: every user, and anonymous callers for the public v1
  documentation (`/api/v1/docs`, `/api/v1/openapi.json`, `/api/v1/reference`).
* **allowlist**: only the listed users and the members of the listed
  organisations. An organisation key passes when its organisation is listed.
* **everyone_except**: everybody but the listed users and the members of
  the listed organisations; an organisation key of a listed organisation is
  refused ([features/feature-flags.md](features/feature-flags.md)).

A change takes effect at once, without a restart. The setting
`PUBLIC_API_ENABLED` (default `false`) only sets the state the flag row
starts with (`true` gives everyone, `false` off); after that the flag
decides. While the flag is off for the caller, everything gated answers
`404 feature_disabled`, so the routes look as if they did not exist.
`GET /api/access-keys/availability` returns `{"enabled": true}` or
`{"enabled": false}` for the caller, and the web app uses it to show or hide
the *API access* entry points.

## Key format

```
bgr_<live|test>_<kid>_<secret>
```

* `kid` is an 8 character public id, `secret` 43 random characters.
* `bgr_<env>_<kid>` is the key prefix. It is stored in clear and shown in
  every list, so a key can be recognised without revealing it.
* Only a SHA-256 hash of the key (mixed with the server secret
  `API_KEY_PEPPER`) is stored. The full key is shown exactly once, in the
  response that creates it. A lost key cannot be recovered, only replaced.
* Production issues and accepts `live` keys, every other deployment `test`
  keys (`API_KEY_ENVIRONMENT` overrides this). A staging key never works in
  production.

Keys are sent as `Authorization: Bearer bgr_...`. They are never read from a
cookie or a query string, and WebSocket connections refuse them.

## Personal and organisation keys

| | Personal key | Organisation key |
|---|---|---|
| Created by | any user, for themselves | an org admin, or a group admin for their group |
| Acts as | its owner | its own service account |
| Sees | what the owner sees | what the service account's role sees |
| Managed under | `/api/users/me/access-keys` | `/api/organizations/{org_id}/access-keys` |

An organisation key gets a **service account**: a user record that exists
only so the key passes the normal permission checks. It holds an
organisation membership with the key's role (ANNOTATOR, CONTRIBUTOR or
ORG_ADMIN) and, for a group key, a membership in that group. Only an
org-wide admin (or a superadmin) can create an ORG_ADMIN key, and such a key
is always org-wide: a group key never carries ORG_ADMIN. Service
accounts cannot sign in, reset a password or receive notifications, use the
reserved username prefix `svc-`, and do not appear in member lists, member
counts or user lists (superadmins can include them in `GET /api/users` with
`include_service_accounts=true`). Revoking the key deactivates the service
account and ends its memberships.

A user can hold at most 25 active personal keys and an organisation at most
200 active keys; creating one more answers `409 too_many_keys`. Every key
that is not revoked counts, expired ones included, so revoke keys that are no
longer needed.

So that nothing an organisation key creates is stranded when the key is
revoked, a new project (`POST /api/projects`) or a create-new import
(`POST /api/projects/project-imports`) made with an organisation key must
name the key's organisation as
`organization_id` (optionally with one of its groups as
`organization_group_id`); otherwise it is refused with
`400 organization_required`. A custom model registered with an organisation
key starts shared with that organisation instead of private.

A key acts with exactly the rights its user has in the web app; the scopes
only narrow them. Starting evaluation runs, for example, needs admin rights on
the project (an ORG_ADMIN key; CONTRIBUTOR and ANNOTATOR keys cannot start
runs), and a run is billed to an organisation only for a CONTRIBUTOR or higher
member of it.

A key carries its owner's superadmin rights only when it holds the scope
`admin:platform`, which only a superadmin can grant, and only to a personal
key. Any other key of a superadmin acts like a key of a plain user.

## Managing keys in the web UI

* **Organisation keys**: *Users & organizations* → organisation →
  **More** → **API access** (org admins, and group admins for their groups).
* **Personal keys**: the **API Keys** button at the top of the profile
  page opens a dialog whose **My API access keys** tab holds the key
  manager; the other tab, **External models**, keeps the provider keys.
* **All keys** (superadmins): `/admin/access-keys`, with filters by
  organisation, owner type and status, revocation and the usage CSV.

Creating a key starts from a preset (`benchmark_read`, `benchmark_submit`,
`org_full`, `full_access`); *Advanced* lists every scope the caller may
grant. The validity defaults to 90 days (30 days, one year or
unlimited can be chosen instead), and the optional request limits may not
exceed the deployment maximum (see *Rate limits*). A key created through the
API (`POST` on either `access-keys` collection) without `expires_at` also
expires after 90 days; `"expires_at": null` creates a key that never expires,
the UI's "unlimited". The full key
is shown once, together with `curl` and Python snippets and a **Test
connection** button that calls `GET /api/v1/me` with the new key. **Renew**
creates a key with the same settings; the old key keeps working until it is
revoked, so scripts can switch over without downtime. The how-to guide
*API-Zugänge* (`/how-to#api-zugaenge`) walks non-technical users through
the same steps.

## Principal

Every authenticated request records who is calling as a *principal*
(`request.state.principal`): either a browser session or a key. For a key
the principal also carries its scopes, its optional project list, its
organisation and group, and its rate limits. Browser sessions pass every
scope check.

## Scopes

A key only reaches the routes its scopes cover: on `/api/v1` the routes
declare their scopes, everywhere else the rule table in
`services/api/app/core/key_routes.py` does (generated overview:
[full-api-routes.md](full-api-routes.md)). Some scopes imply others
(`projects:write` implies `projects:read`).

| Scope | Allows |
|---|---|
| `org:read` | reading the organisation and the key's own membership |
| `projects:read` | reading projects |
| `tasks:read` | reading tasks, without reference solutions |
| `tasks:read_reference` | reading tasks with reference solutions (implies `tasks:read`; only for personal keys and CONTRIBUTOR or ORG_ADMIN organisation keys) |
| `submissions:read`, `submissions:write` | reading and creating submissions |
| `systems:read`, `systems:manage` | reading and registering systems |
| `runs:read`, `runs:write` | reading and creating runs |
| `evaluations:read`, `evaluations:run` | reading and starting evaluations |
| `results:read` | reading results |
| `exports:read` | downloading exports |
| `keys:manage` | managing access keys through the API (personal keys only; a key never grants more than it holds, and a project- or group-limited key cannot create, list, change or revoke keys) |
| `account:read`, `account:write` | the own account, notifications and settings; joining projects through a share link |
| `org:manage` | members, groups, invitations, storage connections and settings of the organisation (implies `org:read`; personal keys and ORG_ADMIN organisation keys) |
| `projects:write` | creating, configuring, sharing, importing into, archiving and deleting projects |
| `tasks:write` | creating, editing, assigning and deleting tasks, rubrics |
| `annotations:read`, `annotations:write` | annotations, drafts, reviews, human evaluation and grading |
| `models:read`, `models:manage` | the model catalog, own models (BYOM) and provider keys |
| `files:read`, `files:write` | uploaded files and object storage uploads |
| `admin:platform` | superadmin routes (personal keys of superadmins only) |

On the full API the scopes `runs:*` cover generation, `evaluations:*`
evaluation configuration and runs, `results:read` results, statistics,
reports and leaderboards. Routes that return task content need
`tasks:read_reference` there, because the full API does not blind
reference solutions the way `/api/v1` does.

Overlays can add scopes of their own. `GET /api/access-keys/scopes` lists
all scopes with German, English and French descriptions plus the presets
`benchmark_read`, `benchmark_submit`, `org_full` and `full_access`.

A key can additionally be limited to a list of projects. A group key only
sees projects attached to its group, and no key sees a project that
requires the Safe Exam Browser. For a key, every project it may not see
answers 404. On the full API a key limited to projects or a group can only
call routes that name their project (in the path, or in the query or body
field the rule binds); routes that name no project and are not
account-level answer `403 key_project_restricted`. A route that returns
data of several projects counts as project data even when it lists the
user's own (dashboard counters, notification texts, report, share and
marketplace lists, files, key lists, the LMS connection history, the object
listing of an organization's storage bucket): a limited key is refused
there too. A route that loads a record by id (a task, an evaluation run, a
human evaluation session) names the project of that record.

## Deny by default

Every `/api/v1` route must declare its scopes, and every other route must
have a rule in `app/core/key_routes.py`; the API refuses to start when one
does not. A rule can keep keys out entirely (`never`): sign-in, tokens,
passwords, sign-up, e-mail verification, the profile update (it changes the
e-mail address), accepting invitations, LTI launches, the Safe Exam Browser
configuration, billing, test seeding and diagnostics. Such a route answers
`401` with the code `api_key_not_allowed_here`. Overlay routes without a
rule stay closed to keys as well.

On the full API the key is checked by one middleware
(`middleware/key_gate.py`) before any handler runs: route rule, key, the
`public_api` feature gate, scopes, the projects the request names and the
rate limit. The handler's own checks (project roles, organisation admin)
then run for the key's user as they would for a browser session.

A missing scope answers `403 insufficient_scope` with
`WWW-Authenticate: Bearer error="insufficient_scope", scope="..."`.

## Rate limits

Each key has a per-minute and a per-day budget (its own values, or
`API_KEY_DEFAULT_RPM` / `API_KEY_DEFAULT_RPD`, default 120 per minute and
20,000 per day). A key's own values may not
exceed the deployment maximum (`API_KEY_MAX_RPM`, default 600 per minute, and
`API_KEY_MAX_RPD`, default 100,000 per day): a higher value is refused with
`422 rate_limit_too_high`, and a key stored with a higher limit is held to the
maximum when it is used. Responses carry
`X-RateLimit-Limit`, `X-RateLimit-Remaining` and `X-RateLimit-Reset`; an
exhausted budget answers `429` with `Retry-After`. The per-user ceilings on
import upload URLs and active runs apply to key requests as well, counted for
the key's user (for an organisation key, its service account); see
[Limits](full-api.md#limits-and-good-practice).

## Usage log and retention

Every request made with a key (on `/api/v1` and on the full API) is
recorded: key, method, route
template (never the concrete path), project, status, duration, scope, a
shortened client IP (`API_USAGE_IP_MODE`), user agent and byte counts. No
request or response body is stored. Admins see per-key summaries and
events and can export the log as CSV; superadmins can export across all
organisations.

Usage events are deleted after `API_USAGE_RETENTION_DAYS` (default 400) by
a daily task. Deleting a user removes their personal keys and unlinks the
usage history from them; anonymizing a user revokes their personal keys
and removes IP and user agent from their usage history. Deleting an
organisation or a group revokes its keys first.

For alerting, the API also counts key requests and refusals as Prometheus
counters (exported by an extension's `/internal/metrics` endpoint; the
platform serves none itself): `benger_api_key_requests_total{status_class}`
for every request authenticated with a key, by `2xx` ... `5xx`, and
`benger_rate_limited_total{limit}` for every `429` of the abuse limits, with
`limit` one of `api_key` (a key's own budget), `user_bearer`
(`BEARER_TOKEN_RPM`), `upload_url` (`UPLOAD_URLS_PER_DAY`) and `active_runs`
(`MAX_ACTIVE_RUNS_PER_USER`). Every series starts at 0, so `increase()` sees
the first refusal.
