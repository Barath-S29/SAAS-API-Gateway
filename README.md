# SaaS API Gateway

A single-provider SaaS API gateway in front of OpenWeatherMap: JWT auth,
per-tenant API keys, Redis-backed rate limiting and response caching,
async usage-based billing via Celery, and production-oriented
observability (structured logging, Prometheus/Grafana).

Built as a learning project to demonstrate backend engineering
fundamentals - concurrency-safe rate limiting, cache correctness,
idempotent async billing - not as a commercial product. Full V1 scope
and non-goals are documented in [`docs/architecture_decisions.md`](docs/architecture_decisions.md).

## Status

**Phase 3 (first gateway request) - in progress.**
Identity (Phase 2) is complete: signup, login, access tokens (JWT) and
API-key management. The weather endpoint now works end to end: it
authenticates an API key, validates the request and calls OpenWeatherMap.
Rate limiting, caching, usage tracking and billing are not yet implemented,
so for now every request is a cache miss and nothing is counted or billed.
Both APIs are specified before they are built:
[`docs/api_contract_identity.md`](docs/api_contract_identity.md) and
[`docs/api_contract_gateway.md`](docs/api_contract_gateway.md).

### Gateway API (`/api/v1`)

| Method and path | Auth | Purpose |
|---|---|---|
| `GET /weather?lat=&lon=&units=` | `X-API-Key` header | Current weather for a coordinate. `units` is `metric` (default), `imperial` or `standard`. |

Errors: `401` bad or missing key, `403` deactivated account, `422` bad
parameters, `502`/`504` the weather provider failed or timed out. Failures
never reveal provider details, and the provider credential never leaves the server.

### Identity API (`/api/v1`)

| Method and path | Auth | Purpose |
|---|---|---|
| `POST /auth/signup` | none | Create a tenant on the Free plan and its first API key (shown once). `409` if the email is taken. |
| `POST /auth/login` | none | Exchange email and password for a 15-minute access token. Every failure returns the same `401`. |
| `POST /keys` | Bearer token | Create an API key (shown once). `409` when the active-key limit is reached. |
| `GET /keys` | Bearer token | List the tenant's keys (prefix and status only, never the secret). |
| `DELETE /keys/{key_id}` | Bearer token | Revoke a key. Idempotent; another tenant's key returns `404`. |

Security properties that are implemented and tested:

- Passwords are hashed with argon2id, off the event loop, with a cap on
  concurrent hashes; unknown emails cost the same time as wrong passwords.
- API keys are random, stored only as a SHA-256 hash plus a short prefix, and
  returned exactly once. Responses carrying secrets send `Cache-Control: no-store`.
- Access tokens are HS256 JWTs with pinned algorithm, issuer, audience and
  required claims; the tenant's active flag is re-checked on every request.
- Signup uniqueness and the active-key limit hold under concurrent requests
  (database constraint and a row lock, both covered by concurrency tests).
- Error responses share one generic shape and never echo request input.

## Stack

FastAPI · SQLAlchemy 2.0 · Alembic · PostgreSQL · Redis · Celery ·
argon2-cffi · PyJWT · Docker · Nginx · GitHub Actions · Pytest · Loguru ·
Prometheus/Grafana

Redis, Celery, Nginx, GitHub Actions, Loguru and Prometheus/Grafana are
planned for later phases; Redis runs locally but is not used by the app yet.

## Getting started 

Requires Python 3.12 and Docker Desktop.

```bash

git clone https://github.com/Barath-S29/SAAS-API-Gateway.git && cd SAAS-API-Gateway

python -m venv .venv
.venv\Scripts\Activate.ps1          # Windows PowerShell
# source .venv/bin/activate         # Linux / macOS
pip install -r requirements.txt

cp .env.example .env                # Windows: Copy-Item .env.example .env
docker compose up -d                # Postgres 18 + Redis 8.6, localhost only
alembic upgrade head                # schema + seeded Free/Pro plans
```

If port 5432 is already in use or reserved on your machine, set `POSTGRES_PORT`
in `.env` (for example `5433`) and use the same port in `DATABASE_URL`.

## Running the API and the tests

`.env` needs a `JWT_SECRET_KEY` (32+ random characters; `.env.example` shows how to generate one)
and an `OPENWEATHER_API_KEY` from your own [OpenWeatherMap](https://openweathermap.org/api)
account (a new key can take up to two hours to activate). Tests use a fake
upstream and never need a real key.

```powershell
uvicorn app.main:app --reload                 # interactive docs at http://127.0.0.1:8000/docs

pip install -r requirements-dev.txt
docker compose exec postgres psql -U gateway -d gateway -c "CREATE DATABASE gateway_test"   # once
pytest
```

Tests run against the separate `gateway_test` database (same server and
credentials as `.env`, different database name) and never touch your
development data. Database tests are skipped if Postgres is not running.

## Project structure

Files marked *(planned)* do not exist yet; the phase that adds each is in brackets.

```
gateway/
├── app/
│   ├── main.py                  # FastAPI app, error handlers, router wiring
│   ├── core/config.py           # Settings (env-driven, secrets as SecretStr)
│   ├── db/                      # Declarative Base, engine, session, get_db()
│   ├── models/                  # tenant, plan, api_key, usage_log, invoice
│   ├── schemas/                 # request/response models (auth, keys)
│   ├── api/
│   │   ├── auth.py              # signup, login
│   │   ├── keys.py              # create / list / revoke API keys
│   │   ├── deps.py              # authentication: bearer token and X-API-Key
│   │   ├── errors.py            # one generic error shape, no input echo
│   │   └── gateway.py           # GET /weather
│   ├── services/                # business logic: password, token, api key,
│   │                            # auth (signup/login), key management,
│   │                            # gateway key lookup, OpenWeatherMap client
│   │   ├── rate_limiter.py      # (planned) Redis sliding window [Phase 4]
│   │   ├── cache.py             # (planned) Redis response cache [Phase 5]
│   │   └── billing.py           # (planned) invoices [Phase 7]
│   └── workers/celery_app.py    # (planned) Celery + Beat [Phase 7]
├── alembic/versions/            # 4 migrations: schema, seed plans, key prefix, identity columns
├── tests/                       # pytest suite (runs against the gateway_test database)
├── docs/
│   ├── architecture_decisions.md
│   ├── api_contract_identity.md
│   └── api_contract_gateway.md
├── docker-compose.yml           # Postgres 18 + Redis 8.6 for local development
├── requirements.txt             # runtime dependencies (exact pins)
├── requirements-dev.txt         # adds pytest
├── .env.example                 # placeholders only; copy to .env
├── Dockerfile                   # (planned) [Phase 9]
└── .github/workflows/ci.yml     # (planned) [Phase 9]
```

## License


